"""
backup_engine.py - scan, compare and copy engine for Backup Checker
====================================================================

This module holds all of the file logic for BackupWindow (Windows) and
BackupMint (Linux Mint).  It has no window code, so it can be tested on
its own (see tests/test_engine.py) and reused from a script.

Overview of a run
-----------------
1. scan_tree()      walks one folder tree and records (size, modified time)
                    for every file.  It is called once for the source and
                    once for the destination.
2. compare()        puts the two scans side by side and gives every file a
                    status (same, missing on one side, newer on one side...).
3. build_actions()  turns those statuses into a list of copy jobs.
4. run_actions()    performs the copies, a few at a time, with checks.

Rules
-----
* A file is "changed" when its modified date or its size differs.
* Copying works in both directions: the newer copy wins, wherever it is.
* A file that exists on only one side is copied to the other side.
* Nothing is ever deleted.  Before a file is overwritten, the older copy
  is moved into a "_Recycle" folder inside the same directory (the folder
  is created when it is first needed).
* Hidden and system files are skipped unless include_hidden=True.

Error handling
--------------
Every problem with a single file or folder is caught, described in plain
words (see describe_error) and reported back; the run carries on with the
next file.  Only problems that make carrying on pointless stop the run
early: the destination drive is full, or a drive has disappeared (USB
stick pulled out, NAS connection lost).

Copies are written to a temporary name ("<name>.bk_tmp"), checked for the
right size, and only then renamed into place, so an interrupted copy can
never leave a half-written file under the real name.
"""

import errno
import os
import shutil
import stat
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

# ----------------------------------------------------------------------------
# Settings
# ----------------------------------------------------------------------------
RECYCLE_NAME = "_Recycle"     # folder that receives the older copies
TMP_SUFFIX = ".bk_tmp"        # temporary name used while a copy is running
TIME_TOLERANCE = 2.0          # seconds; FAT32/exFAT USB sticks round to 2 s
DST_OFFSET = 3600.0           # FAT32 stores local time, so a daylight-saving
                              # change can make every file look 1 h different

IS_WINDOWS = sys.platform.startswith("win")

# Status codes given to each file by compare()
SAME = "same"
SRC_ONLY = "missing on destination"     # copy  source -> destination
DST_ONLY = "missing on source"          # copy  destination -> source
SRC_NEWER = "newer on source"           # copy  source -> destination
DST_NEWER = "newer on destination"      # copy  destination -> source
CONFLICT = "same date, different size"  # left alone, reported only

# Names that are always skipped (system folders and thumbnail caches).
ALWAYS_SKIP = {
    RECYCLE_NAME, "System Volume Information", "$RECYCLE.BIN", "RECYCLER",
    "Thumbs.db", "desktop.ini", ".DS_Store", ".Trashes", ".fseventsd",
    ".Spotlight-V100",
}

# Windows file attribute bits (from the Windows API)
_FILE_ATTRIBUTE_HIDDEN = 0x2
_FILE_ATTRIBUTE_SYSTEM = 0x4


class FatalCopyError(Exception):
    """Raised for problems that make the rest of the run pointless."""


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------
def long_path(path):
    """Return a path Windows will accept even when it is longer than the
    old 260-character limit.  Windows accepts long paths when they start
    with the special prefix \\\\?\\ .  On Linux the path is returned unchanged."""
    if not IS_WINDOWS:
        return path
    path = os.path.abspath(path)
    if path.startswith("\\\\?\\"):
        return path
    if path.startswith("\\\\"):                    # network share \\server\share
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def is_hidden(entry):
    """True if a directory entry is hidden or a system file.

    Windows: the Hidden or System attribute is set (this also catches
    locked system files such as pagefile.sys and hiberfil.sys).
    Linux:   the name starts with a dot.
    """
    if entry.name.startswith("."):
        return True
    if IS_WINDOWS:
        try:
            attrs = entry.stat(follow_symlinks=False).st_file_attributes
            return bool(attrs & (_FILE_ATTRIBUTE_HIDDEN | _FILE_ATTRIBUTE_SYSTEM))
        except (OSError, AttributeError):
            return False
    return False


def describe_error(exc):
    """Turn an OSError into a short plain-English explanation."""
    code = getattr(exc, "errno", None)
    win = getattr(exc, "winerror", None)
    if win in (32, 33):
        return "file is in use or locked by another program"
    if win == 112 or code == errno.ENOSPC:
        return "not enough free space on the drive"
    if win in (3, 21, 53, 59, 64, 67, 1167) or code in (errno.ENODEV, errno.ENXIO):
        return "drive or network location is not available (unplugged or disconnected?)"
    if win == 206 or code == errno.ENAMETOOLONG:
        return "path or file name is too long"
    if code == errno.EFBIG or win == 223:
        return "file is too large for this drive (FAT32 drives are limited to 4 GB per file)"
    if isinstance(exc, PermissionError) or code in (errno.EACCES, errno.EPERM) or win == 5:
        return "access denied (locked, read-only or no permission)"
    if isinstance(exc, FileNotFoundError):
        return "file disappeared before it could be copied"
    if code == errno.EIO:
        return "read/write error on the drive (drive removed or failing?)"
    return str(exc)


def _is_fatal(exc):
    """Errors after which carrying on would only produce more errors."""
    code = getattr(exc, "errno", None)
    win = getattr(exc, "winerror", None)
    return (code == errno.ENOSPC or win in (112, 21, 53, 64, 67, 1167)
            or code in (errno.ENODEV, errno.ENXIO))


# ----------------------------------------------------------------------------
# 1. Scan
# ----------------------------------------------------------------------------
def scan_tree(root, progress=None, cancel=None, include_hidden=False):
    """Walk the folder tree under `root`.

    Returns (files, errors, skipped_hidden)
        files           {relative_path: (size_in_bytes, modified_time)}
        errors          list of "path: reason" strings for anything unreadable
        skipped_hidden  number of hidden/system files and folders left out

    os.scandir is used because on Windows it gets the size and date straight
    from the directory listing, which keeps it fast over a mapped NAS drive.
    progress(count) is called every 500 files; cancel() is polled between
    folders and stops the scan early when it returns True.
    """
    files = {}
    errors = []
    skipped_hidden = 0
    stack = [""]
    count = 0
    while stack:
        if cancel and cancel():
            break
        rel_dir = stack.pop()
        abs_dir = os.path.join(root, rel_dir) if rel_dir else root
        try:
            with os.scandir(long_path(abs_dir)) as it:
                for entry in it:
                    name = entry.name
                    if name in ALWAYS_SKIP or name.endswith(TMP_SUFFIX):
                        continue
                    rel = os.path.join(rel_dir, name) if rel_dir else name
                    try:
                        if not include_hidden and is_hidden(entry):
                            skipped_hidden += 1
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(rel)
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            files[rel] = (st.st_size, st.st_mtime)
                            count += 1
                            if progress and count % 500 == 0:
                                progress(count)
                        # links, devices and other special entries are ignored
                    except OSError as e:
                        errors.append(f"{rel}: {describe_error(e)}")
        except OSError as e:
            errors.append(f"{rel_dir or '(top folder)'}: {describe_error(e)}")
    if progress:
        progress(count)
    return files, errors, skipped_hidden


# ----------------------------------------------------------------------------
# 2. Compare
# ----------------------------------------------------------------------------
def _times_match(t1, t2, allow_dst=True):
    """Two modified times count as equal if within TIME_TOLERANCE, or (when
    allow_dst is on) exactly one hour apart give or take the tolerance."""
    d = abs(t1 - t2)
    if d <= TIME_TOLERANCE:
        return True
    if allow_dst and abs(d - DST_OFFSET) <= TIME_TOLERANCE:
        return True
    return False


def compare(src_files, dst_files, allow_dst=True):
    """Return {relative_path: status} for every file found on either side.

    File names are matched exactly as written.  (On Windows, and on most USB
    sticks, upper/lower case is not significant; on Linux it is.)
    """
    result = {}
    for rel in src_files.keys() | dst_files.keys():
        s = src_files.get(rel)
        d = dst_files.get(rel)
        if d is None:
            result[rel] = SRC_ONLY
        elif s is None:
            result[rel] = DST_ONLY
        else:
            (s_size, s_time), (d_size, d_time) = s, d
            if _times_match(s_time, d_time, allow_dst):
                # Same date: equal if same size, otherwise flag for a person
                # to look at, because we cannot tell which one is right.
                result[rel] = SAME if s_size == d_size else CONFLICT
            elif s_time > d_time:
                result[rel] = SRC_NEWER
            else:
                result[rel] = DST_NEWER
    return result


# ----------------------------------------------------------------------------
# 3. Plan the copies
# ----------------------------------------------------------------------------
def build_actions(statuses, src_root, dst_root):
    """Turn statuses into copy jobs.

    Each job is a tuple (from_path, to_path, overwrite, relative_path).
    overwrite=True means a copy already exists at to_path and must first be
    moved to _Recycle.
    """
    actions = []
    for rel, st in statuses.items():
        s = os.path.join(src_root, rel)
        d = os.path.join(dst_root, rel)
        if st == SRC_ONLY:
            actions.append((s, d, False, rel))
        elif st == SRC_NEWER:
            actions.append((s, d, True, rel))
        elif st == DST_ONLY:
            actions.append((d, s, False, rel))
        elif st == DST_NEWER:
            actions.append((d, s, True, rel))
    return actions


def space_check(actions, sizes):
    """Check there is room on each target drive before copying.

    `sizes` maps from_path -> size in bytes.  Returns a list of warnings
    such as "E:\\ needs 3.2 GB but has 1.1 GB free"; empty if all is well.
    Files that will replace an older copy are counted in full, because the
    older copy is kept in _Recycle on the same drive.
    """
    need = {}
    for src, dst, overwrite, rel in actions:
        root = _existing_parent(dst)
        need[root] = need.get(root, 0) + sizes.get(src, 0)
    warnings = []
    for root, n in need.items():
        try:
            free = shutil.disk_usage(long_path(root)).free
        except OSError:
            continue
        if n > free * 0.98:                        # leave a little headroom
            warnings.append(f"{root} needs {n / 1e9:.2f} GB but has {free / 1e9:.2f} GB free")
    return warnings


def _existing_parent(path):
    p = os.path.dirname(path)
    while p and not os.path.isdir(p):
        parent = os.path.dirname(p)
        if parent == p:
            break
        p = parent
    return p


# ----------------------------------------------------------------------------
# 4. Copy
# ----------------------------------------------------------------------------
def _recycle(path):
    """Move an existing file into _Recycle in its own folder and return the
    new location.  If a file of that name is already in _Recycle, a date and
    time stamp is added so earlier versions are never overwritten."""
    folder, name = os.path.split(path)
    rdir = os.path.join(folder, RECYCLE_NAME)
    os.makedirs(long_path(rdir), exist_ok=True)
    target = os.path.join(rdir, name)
    if os.path.exists(long_path(target)):
        base, ext = os.path.splitext(name)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        target = os.path.join(rdir, f"{base}_{stamp}{ext}")
        n = 1
        while os.path.exists(long_path(target)):
            target = os.path.join(rdir, f"{base}_{stamp}_{n}{ext}")
            n += 1
    _make_writable(path)
    os.replace(long_path(path), long_path(target))
    return target


def _make_writable(path):
    """Clear the read-only flag so a file can be moved or replaced."""
    try:
        lp = long_path(path)
        mode = os.stat(lp).st_mode
        if not mode & stat.S_IWRITE:
            os.chmod(lp, mode | stat.S_IWRITE)
    except OSError:
        pass


def _remove_quietly(path):
    try:
        if os.path.exists(long_path(path)):
            _make_writable(path)
            os.remove(long_path(path))
    except OSError:
        pass


def copy_one(src, dst, overwrite):
    """Copy one file safely.  Returns the _Recycle path of the old copy, or
    None.  Raises OSError if anything goes wrong; the destination is then
    left exactly as it was.

    Steps:
      1. copy src to dst + ".bk_tmp" (shutil.copy2 keeps the modified date)
      2. check the temporary copy has the same size as the source
      3. move the existing dst (if any) into _Recycle
      4. rename the temporary copy to dst
      If step 4 fails, the old copy is moved back from _Recycle.
    """
    lsrc, ldst = long_path(src), long_path(dst)
    tmp = dst + TMP_SUFFIX
    ltmp = long_path(tmp)
    os.makedirs(os.path.dirname(ldst), exist_ok=True)
    try:
        shutil.copy2(lsrc, ltmp)
        src_size = os.path.getsize(lsrc)
        tmp_size = os.path.getsize(ltmp)
        if src_size != tmp_size:
            raise OSError(errno.EIO, f"copy is {tmp_size} bytes but source is {src_size} bytes "
                                     f"(source changed during copy?)")
    except BaseException:
        _remove_quietly(tmp)
        raise

    recycled = None
    if overwrite and os.path.exists(ldst):
        try:
            recycled = _recycle(dst)
        except BaseException:
            _remove_quietly(tmp)
            raise
    try:
        os.replace(ltmp, ldst)
    except BaseException:
        if recycled:                       # put the old copy back
            try:
                os.replace(long_path(recycled), ldst)
            except OSError:
                pass
        _remove_quietly(tmp)
        raise
    return recycled


def run_actions(actions, workers=4, progress=None, log=None, cancel=None):
    """Perform the copy jobs from build_actions().

    Several copies run at once (workers=4), which is much faster than one
    at a time for many small files on a NAS or USB drive.

    progress(done, total)  is called after each file.
    log(line)              receives one line per file copied or failed.
    cancel()               is polled; return True to stop after the files
                           already in progress.

    Returns (copied_count, bytes_copied, errors, stopped_reason)
        errors          list of "relative_path: reason" strings
        stopped_reason  None, "cancelled", or a description of the fatal
                        problem (disk full, drive gone) that stopped the run
    """
    total = len(actions)
    done = 0
    copied = 0
    nbytes = 0
    errors = []
    stop = {"reason": None}
    lock = threading.Lock()

    def job(a):
        src, dst, overwrite, rel = a
        if stop["reason"] or (cancel and cancel()):
            return a, None, None, True
        try:
            recycled = copy_one(src, dst, overwrite)
            return a, recycled, None, False
        except OSError as e:
            if _is_fatal(e):
                with lock:
                    if not stop["reason"]:
                        stop["reason"] = f"Stopped early: {describe_error(e)} ({os.path.dirname(dst)})"
            return a, None, describe_error(e), False
        except Exception as e:                 # anything unexpected
            return a, None, f"unexpected error: {e!r}", False

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(job, a) for a in actions]
        for f in as_completed(futures):
            a, recycled, err, skipped = f.result()
            src, dst, overwrite, rel = a
            done += 1
            if skipped:
                pass
            elif err:
                errors.append(f"{rel}: {err}")
                if log:
                    log(f"FAILED  {src} -> {dst}\n        reason: {err}")
            else:
                copied += 1
                try:
                    nbytes += os.path.getsize(long_path(dst))
                except OSError:
                    pass
                if log:
                    log(f"COPIED  {src} -> {dst}")
                    if recycled:
                        log(f"        older copy moved to {recycled}")
            if progress:
                progress(done, total)

    reason = stop["reason"]
    if not reason and cancel and cancel():
        reason = "cancelled"
    return copied, nbytes, errors, reason
