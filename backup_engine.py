"""
backup_engine.py - scan, compare and copy engine for Backup Checker
====================================================================

This module holds all of the file logic for BackupWindow (Windows) and
BackupMint (Linux Mint).  It has no window code, so it can be tested on
its own (see tests/) and reused from a script.

Overview of a run
-----------------
1. probe_drive()    looks at each drive once: what file system it is
                    (NTFS, FAT32, exFAT, ext4...), whether it ignores
                    upper/lower case, and whether we can write to it.
2. scan_tree()      walks one folder tree and records (size, modified time)
                    for every file.  Called once for each side.
3. compare()        puts the two scans side by side and gives every file a
                    status (same, missing on one side, newer on one side,
                    or "needs a person to look at it").
4. build_actions()  turns those statuses into a list of copy jobs.
5. run_actions()    performs the copies, a few at a time, with checks.

Rules
-----
* A file is "changed" when its modified date or its size differs.
* Copying works in both directions: the newer copy wins, wherever it is.
* A file that exists on only one side is copied to the other side.
* Nothing is ever deleted.  Before a file is overwritten, the older copy
  is moved into a "_Recycle" folder inside the same directory.
* When in doubt, do nothing and tell the user.  Every situation where the
  program cannot be sure which copy is right gets an "attention" status
  (see ATTENTION below): it is shown in orange and never copied.

Safety design (why the code looks the way it does)
--------------------------------------------------
* Names are matched ignoring upper/lower case, because Windows and USB
  sticks ignore case.  Two names on one side that differ only in case
  (possible on Linux) are flagged, not copied, because a USB stick can only
  hold one of them.
* If a folder could not be read during the scan, nothing inside it is
  copied in either direction.  Otherwise a folder that was briefly
  unreadable (NAS hiccup) would look "missing" and old USB copies would be
  copied back over it.
* Every copy job remembers the size and date seen at scan time.  At copy
  time both files are checked again; if anything changed since the scan,
  that file is skipped and the user is told to scan again.
* A copy is written to a short temporary name, flushed to the drive
  (fsync), checked, and only then renamed into place.  A pulled USB stick
  or power cut therefore leaves either the complete old file or the complete
  new one under the real name, never a half-written file.
* A "missing" file is never written over something that has appeared
  since the scan.
"""

import errno
import hashlib
import json
import platform
import os
import re
import shutil
import stat
import sys
import threading
import time
import unicodedata
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

from version import __version__  # noqa: F401  (re-exported for callers)

# ----------------------------------------------------------------------------
# Settings
# ----------------------------------------------------------------------------
RECYCLE_NAME = "_Recycle"     # folder that receives the older copies
TMP_PREFIX = ".bk~"           # temporary names look like  .bk~1a2b3c4d5e6f.tmp
TMP_SUFFIX = ".tmp"
_TMP_RE = re.compile(r"^\.bk~[0-9a-f]{12}\.tmp$")
LEGACY_TMP_SUFFIX = ".bk_tmp"  # temporary name used by versions 1.0 and 1.1
TIME_TOLERANCE = 2.0          # seconds; FAT32 stores times rounded to 2 s
HOUR = 3600.0
MAX_SHIFT_HOURS = 14          # largest time-zone difference looked for
FUTURE_SLACK = 86400.0        # a date more than 1 day in the future is "bad"
FAT_EPOCH = 315532800.0 + 86400.0   # 1980-01-02; FAT cannot store earlier dates
FAT32_MAX_FILE = 4 * 1024 ** 3 - 1  # largest file a FAT32 drive can hold
COPY_WORKERS = 4

IS_WINDOWS = sys.platform.startswith("win")

# Status codes given to each file by compare()
SAME = "same"
SRC_ONLY = "missing on destination"     # copy  source -> destination
DST_ONLY = "missing on source"          # copy  destination -> source
SRC_NEWER = "newer on source"           # copy  source -> destination
DST_NEWER = "newer on destination"      # copy  destination -> source
# "Attention" statuses: shown in orange, never copied
CONFLICT = "same date, different size"
TIME_SHIFT = "dates differ by whole hours"
BAD_DATE = "date is out of range"
NAME_CLASH = "names differ only in upper/lower case"
TYPE_CLASH = "file on one side, folder on the other"
UNREADABLE = "could not be read"
BAD_NAME = "name not allowed on target drive"
TOO_BIG = "too large for target drive"

# Deletions, recognised with the sync record kept on the USB drive (see below)
DELETED_ON_SRC = "deleted on source"        # move the USB copy to _Recycle
DELETED_ON_DST = "deleted on destination"   # move the source copy to _Recycle

COPY_TO_DST = (SRC_ONLY, SRC_NEWER)
COPY_TO_SRC = (DST_ONLY, DST_NEWER)
ATTENTION = (CONFLICT, TIME_SHIFT, BAD_DATE, NAME_CLASH, TYPE_CLASH,
             UNREADABLE, BAD_NAME, TOO_BIG)

RECYCLE_ON_DST = (DELETED_ON_SRC,)
RECYCLE_ON_SRC = (DELETED_ON_DST,)

# One-line explanations, for the window and the logs
EXPLAIN = {
    DELETED_ON_SRC: "This file was deleted from the source after the last backup to this USB "
                    "drive. The USB copy will be moved to _Recycle on the USB drive (not erased).",
    DELETED_ON_DST: "This file was deleted from the USB drive after the last backup. The source "
                    "copy will be moved to _Recycle on the source (not erased).",
    CONFLICT: "Both copies have the same date but different sizes, so it can't be told "
              "which is right. Compare them by hand.",
    TIME_SHIFT: "Same size, but the dates differ by an exact number of hours. This is "
                "usually a time-zone or clock setting, not an edit. Check by hand.",
    BAD_DATE: "The newer copy's date is in the future (or before 1980, which a USB "
              "stick can't store). Check the computer's clock.",
    NAME_CLASH: "Two files have names that differ only in upper/lower case. Windows and "
                "USB sticks can hold only one of them. Rename one.",
    TYPE_CLASH: "A file on one side has the same name as a folder on the other side.",
    UNREADABLE: "The file or its folder could not be read during the scan, so it is left "
                "alone to be safe. See the scan problems log.",
    BAD_NAME: "The name contains characters that Windows / USB sticks don't allow "
              "( < > : \" / \\ | ? * ), ends with a dot or space, or is a reserved name.",
    TOO_BIG: "The file is larger than 4 GB and the target drive is FAT32, which can't "
             "hold it. Reformat the USB drive as exFAT or NTFS.",
}

# Names that are always skipped (system folders and thumbnail caches).
SYNC_FILE = ".backup_checker_sync.json"   # the sync record, kept in the USB folder

ALWAYS_SKIP = {
    RECYCLE_NAME, SYNC_FILE, "System Volume Information", "$RECYCLE.BIN", "RECYCLER",
    "Thumbs.db", "desktop.ini", ".DS_Store", ".Trashes", ".fseventsd",
    ".Spotlight-V100",
}

# Windows file attribute bits and reparse tags (from the Windows API)
_FILE_ATTRIBUTE_HIDDEN = 0x2
_FILE_ATTRIBUTE_SYSTEM = 0x4
_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003     # "junction"
_IO_REPARSE_TAG_SYMLINK = 0xA000000C

_WIN_BAD_CHARS = set('<>:"/\\|?*') | {chr(i) for i in range(32)}
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} \
                | {f"LPT{i}" for i in range(1, 10)}
_FAT_TYPES = {"vfat", "msdos", "fat", "fat32", "fat16", "fat12", "umsdos"}
_WINDOWS_STYLE_TYPES = _FAT_TYPES | {"exfat", "ntfs", "ntfs3", "fuseblk", "cifs",
                                     "smb3", "smbfs"}


class FatalCopyError(Exception):
    """Raised for problems that make the rest of the run pointless."""


class SkipCopy(Exception):
    """A file was deliberately not copied because something changed since the
    scan.  Nothing was touched.  The message says why, in plain words."""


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


def is_temp_name(name):
    """True for temporary files this program creates (or created in 1.0/1.1)."""
    return bool(_TMP_RE.match(name)) or name.endswith(LEGACY_TMP_SUFFIX)


def safe_text(s):
    """Make any file name printable.  Linux allows names that are not valid
    text; those characters are shown as the replacement character."""
    return s.encode("utf-8", "surrogatepass").decode("utf-8", "replace")


def path_key(rel):
    """The key two paths are matched by: upper/lower case and the two ways of
    writing accented letters (as macOS and Windows do) are treated as equal."""
    s = unicodedata.normalize("NFC", rel)
    u = s.upper()
    if len(u) != len(s):            # e.g. German sharp s -> "SS"; keep such letters
        u = "".join(c.upper() if len(c.upper()) == 1 else c for c in s)
    return u


def name_problem(name):
    """Return why `name` cannot be stored on Windows / FAT / exFAT, or None."""
    if any(c in _WIN_BAD_CHARS for c in name):
        return "contains a character Windows does not allow"
    if name.endswith(".") or name.endswith(" "):
        return "ends with a dot or a space"
    if name.split(".")[0].upper().rstrip() in _WIN_RESERVED:
        return "is a reserved Windows name"
    if any(0xD800 <= ord(c) <= 0xDFFF for c in name):
        return "contains bytes that are not valid text"
    if len(name) > 255:
        return "is longer than 255 characters"
    return None


def describe_error(exc):
    """Turn an OSError into a short plain-English explanation."""
    if isinstance(exc, SkipCopy):
        return str(exc)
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
        return "file or folder not found (removed, renamed, or name not allowed on this drive)"
    if code == errno.EIO:
        msg = exc.strerror if isinstance(exc.strerror, str) and len(exc.strerror) > 20 else ""
        return msg or "read/write error on the drive (drive removed or failing?)"
    if code == errno.ENOSYS or code == errno.ENOTSUP:
        return "this drive does not support a needed operation (setting the file date)"
    return str(exc)


def _is_fatal(exc):
    """Errors after which carrying on would only produce more errors."""
    code = getattr(exc, "errno", None)
    win = getattr(exc, "winerror", None)
    return (code == errno.ENOSPC or win in (112, 21, 53, 64, 67, 1167)
            or code in (errno.ENODEV, errno.ENXIO))


def _same_stat(st, expect):
    """Does a fresh os.stat() result match the (size, mtime) seen at scan time?"""
    size, mtime = expect
    return st.st_size == size and abs(st.st_mtime - mtime) < 0.01


# ----------------------------------------------------------------------------
# 1. Drive information
# ----------------------------------------------------------------------------
class DriveInfo:
    """What we know about the drive a folder is on."""

    def __init__(self, root):
        self.root = root
        self.fstype = ""            # "ntfs", "vfat", "exfat", "ext4", "FAT32" ...
        self.case_sensitive = None  # True / False / None (unknown)
        self.writable = None        # True / False / None (unknown)
        self.error = ""             # why it is not writable
        self.cluster = 4096         # allocation unit, for space estimates

    @property
    def fat32(self):
        return self.fstype.lower() in _FAT_TYPES

    @property
    def fat_family(self):
        return self.fat32 or self.fstype.lower() == "exfat"

    @property
    def windows_names(self):
        """True if names must follow the Windows rules on this drive."""
        return (IS_WINDOWS or self.fstype.lower() in _WINDOWS_STYLE_TYPES
                or self.case_sensitive is False)

    def describe(self):
        case = {True: "case-sensitive", False: "ignores case", None: "case unknown"}
        w = {True: "writable", False: "NOT writable", None: "write unknown"}
        return (f"{self.fstype or 'unknown type'}, {case[self.case_sensitive]}, "
                f"{w[self.writable]}" + (f" ({self.error})" if self.error else ""))


def _fstype_linux(path):
    try:
        real = os.path.realpath(path)
        best, best_type = "", ""
        with open("/proc/self/mounts", encoding="utf-8", errors="replace") as f:
            for line in f:
                parts = line.split()
                if len(parts) < 3:
                    continue
                mnt = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), parts[1])
                if (real == mnt or real.startswith(mnt.rstrip("/") + "/")) and len(mnt) >= len(best):
                    best, best_type = mnt, parts[2]
        return best_type
    except OSError:
        return ""


def _fstype_windows(path):
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        vol = ctypes.create_unicode_buffer(1024)
        if not k32.GetVolumePathNameW(os.path.abspath(path), vol, 1024):
            return "", 4096
        name = ctypes.create_unicode_buffer(256)
        if not k32.GetVolumeInformationW(vol.value, None, 0, None, None, None, name, 256):
            name.value = ""
        spc, bps = wintypes.DWORD(), wintypes.DWORD()
        nf, tc = wintypes.DWORD(), wintypes.DWORD()
        cluster = 4096
        if k32.GetDiskFreeSpaceW(vol.value, ctypes.byref(spc), ctypes.byref(bps),
                                 ctypes.byref(nf), ctypes.byref(tc)):
            cluster = spc.value * bps.value or 4096
        return name.value, cluster
    except Exception:
        return "", 4096


def probe_drive(root):
    """Find out about the drive `root` is on.  Writes and removes one tiny
    temporary file to test whether the drive is writable and ignores case."""
    info = DriveInfo(root)
    if IS_WINDOWS:
        info.fstype, info.cluster = _fstype_windows(root)
    else:
        info.fstype = _fstype_linux(root)
        try:
            vfs = os.statvfs(root)
            info.cluster = vfs.f_frsize or vfs.f_bsize or 4096
        except (OSError, AttributeError):
            pass
    probe = os.path.join(root, TMP_PREFIX + uuid.uuid4().hex[:12] + TMP_SUFFIX)
    try:
        with open(long_path(probe), "x"):
            pass
    except OSError as e:
        info.writable = False
        info.error = describe_error(e)
        return info
    try:
        info.writable = True
        folder, name = os.path.split(probe)
        info.case_sensitive = not os.path.exists(long_path(os.path.join(folder, name.upper())))
    finally:
        _remove_quietly(probe)
    return info


# ----------------------------------------------------------------------------
# 2. Scan
# ----------------------------------------------------------------------------
class ScanResult:
    """Everything one scan_tree() call found.

    files           {relative_path: (size_in_bytes, modified_time)}
    errors          list of "path: reason" strings for anything unreadable
    bad_dirs        relative paths of folders that could not be read
                    ("" means the top folder itself)
    bad_files       relative paths of files whose details could not be read
    links           relative paths of symbolic links / junctions (not followed)
    leftovers       relative paths of temporary files left by an interrupted run
    skipped_hidden  number of hidden/system files and folders left out
    cancelled       True if the scan was stopped early
    """

    def __init__(self, root):
        self.root = root
        self.files = {}
        self.errors = []
        self.bad_dirs = set()
        self.bad_files = set()
        self.links = []
        self.leftovers = []
        self.skipped_hidden = 0
        self.cancelled = False
        self.dev = None             # (device, inode) of the top folder: its identity


    @property
    def top_unreadable(self):
        return "" in self.bad_dirs


def _is_link(entry):
    """Symbolic links and Windows junctions are not followed (they can point
    outside the folder, or back into it and loop forever)."""
    try:
        if entry.is_symlink():
            return True
        if hasattr(entry, "is_junction") and entry.is_junction():
            return True
        if IS_WINDOWS:
            tag = getattr(entry.stat(follow_symlinks=False), "st_reparse_tag", 0)
            return tag in (_IO_REPARSE_TAG_MOUNT_POINT, _IO_REPARSE_TAG_SYMLINK)
    except OSError:
        return False
    return False


def scan_tree(root, progress=None, cancel=None, include_hidden=False):
    """Walk the folder tree under `root` and return a ScanResult.

    os.scandir is used because on Windows it gets the size and date straight
    from the directory listing, which keeps it fast over a mapped NAS drive.
    progress(count) is called every 500 files; cancel() is polled between
    folders and stops the scan early when it returns True.
    """
    res = ScanResult(root)
    try:
        st = os.stat(long_path(root))
        res.dev = (st.st_dev, st.st_ino)
    except OSError:
        pass
    stack = [""]
    count = 0
    while stack:
        if cancel and cancel():
            res.cancelled = True
            break
        rel_dir = stack.pop()
        abs_dir = os.path.join(root, rel_dir) if rel_dir else root
        try:
            with os.scandir(long_path(abs_dir)) as it:
                for entry in it:
                    name = entry.name
                    rel = os.path.join(rel_dir, name) if rel_dir else name
                    if name in ALWAYS_SKIP or name.startswith(".Trash-"):
                        continue
                    if is_temp_name(name):
                        res.leftovers.append(rel)
                        continue
                    try:
                        if not include_hidden and is_hidden(entry):
                            res.skipped_hidden += 1
                            continue
                        if _is_link(entry):
                            res.links.append(rel)
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(rel)
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            res.files[rel] = (st.st_size, st.st_mtime)
                            count += 1
                            if progress and count % 500 == 0:
                                progress(count)
                        # devices, sockets and other special entries are ignored
                    except OSError as e:
                        res.errors.append(f"{safe_text(rel)}: {describe_error(e)}")
                        res.bad_files.add(rel)
        except OSError as e:
            res.errors.append(f"{safe_text(rel_dir) or '(top folder)'}: {describe_error(e)}")
            res.bad_dirs.add(rel_dir)
    if progress:
        progress(count)
    return res


# ----------------------------------------------------------------------------
# 3. Compare
# ----------------------------------------------------------------------------
class Entry:
    """One line of the comparison.

    rel      the path shown to the user (source spelling if it exists)
    src_rel  the path as spelled on the source, or None if missing there
    dst_rel  the path as spelled on the destination, or None
    status   one of the status codes above
    note     extra detail for attention statuses (may be "")
    """
    __slots__ = ("rel", "src_rel", "dst_rel", "status", "note")

    def __init__(self, rel, src_rel, dst_rel, status, note=""):
        self.rel, self.src_rel, self.dst_rel = rel, src_rel, dst_rel
        self.status, self.note = status, note

    def __repr__(self):
        return f"Entry({self.rel!r}, {self.status!r})"


def _parent_keys(key):
    """'A\\B\\C.TXT' -> ['A', 'A\\B']"""
    parts = key.split(os.sep)
    return [os.sep.join(parts[:i]) for i in range(1, len(parts))]


def _hour_multiple(diff):
    """If diff (seconds) is a whole number of hours (within the tolerance),
    return that number of hours, else 0."""
    hours = round(abs(diff) / HOUR)
    if 1 <= hours <= MAX_SHIFT_HOURS and abs(abs(diff) - hours * HOUR) <= TIME_TOLERANCE:
        return hours
    return 0


def _target_problem(rel, size, mtime, target, now):
    """Can this file be written to the target drive?  Returns (status, note)
    or None."""
    if mtime > now + FUTURE_SLACK:
        return BAD_DATE, "date is in the future"
    if target is not None:
        if target.windows_names:
            for part in rel.split(os.sep):
                why = name_problem(part)
                if why:
                    return BAD_NAME, f"'{safe_text(part)}' {why}"
        if target.fat32 and size > FAT32_MAX_FILE:
            return TOO_BIG, "larger than 4 GB (FAT32 limit)"
        if (target.fat_family or target.fstype.startswith("fuse")) and mtime < FAT_EPOCH:
            return BAD_DATE, "date is before 1980"
    return None


def _matches(info, size, mtime):
    return info[0] == size and abs(info[1] - mtime) <= TIME_TOLERANCE


def compare(src, dst, allow_dst=True, src_drive=None, dst_drive=None, now=None, record=None,
            usb_deletions=False):
    """Compare two ScanResults.  Returns {rel: Entry} for every file found
    on either side.

    src_drive / dst_drive are DriveInfo objects from probe_drive(); they are
    optional, but without them name and size limits of the target drive
    are not checked in advance.

    record is the sync record for this source/USB pair ({key: [src size,
    src date, USB size, USB date]} of every file that was identical on both
    sides after the last commit), from load_sync_record().  With it, a file
    missing on one side that is unchanged on the other is recognised as
    deleted instead of being copied back.  It is ignored if either side has
    no files at all (a disconnected NAS must never look like "everything
    was deleted").

    Deletions made on the source are always passed on to the USB drive (its
    copy goes to _Recycle).  Deletions made on the USB drive are passed on to
    the source only when usb_deletions=True; otherwise the file is copied
    back to the USB.  This is deliberate: files can vanish from a USB stick
    by accident (a damaged FAT file system after it was pulled out too soon),
    and that must not remove the originals.
    """
    if not record or not src.files or not dst.files:
        record = {}
    now = time.time() if now is None else now
    by_key_s, by_key_d = {}, {}
    for rel in src.files:
        by_key_s.setdefault(path_key(rel), []).append(rel)
    for rel in dst.files:
        by_key_d.setdefault(path_key(rel), []).append(rel)

    dirs_s = {p for k in by_key_s for p in _parent_keys(k)}
    dirs_d = {p for k in by_key_d for p in _parent_keys(k)}
    bad = {path_key(d) for d in src.bad_dirs | dst.bad_dirs}
    bad_files = {path_key(f) for f in src.bad_files | dst.bad_files}
    all_bad = "" in bad

    result = {}
    for key in by_key_s.keys() | by_key_d.keys():
        srels = by_key_s.get(key, [])
        drels = by_key_d.get(key, [])

        # Two spellings of the same name on one side
        if len(srels) > 1 or len(drels) > 1:
            names = sorted(set(srels) | set(drels))
            for r in names:
                result[r] = Entry(r, r if r in srels else None, r if r in drels else None,
                                  NAME_CLASH, " / ".join(safe_text(n) for n in names))
            continue

        srel = srels[0] if srels else None
        drel = drels[0] if drels else None
        rel = srel or drel

        def put(status, note=""):
            result[rel] = Entry(rel, srel, drel, status, note)

        if all_bad or key in bad_files or key in bad or \
                any(p in bad for p in _parent_keys(key)):
            put(UNREADABLE, "a folder or file here could not be read during the scan")
            continue
        parents = _parent_keys(key)
        if (srel and key in dirs_d) or (drel and key in dirs_s) or \
                any(p in by_key_s or p in by_key_d for p in parents):
            put(TYPE_CLASH)
            continue

        rec = record.get(key)
        if drel is None:
            s_size, s_time = src.files[srel]
            if rec and _matches(src.files[srel], rec[0], rec[1]):
                if usb_deletions:
                    put(DELETED_ON_DST)      # was backed up, then deleted on the USB
                    continue
                note = "was deleted on the USB drive; copied back"
            else:
                note = "changed since it was deleted on the USB drive" if rec else ""
            prob = _target_problem(srel, s_size, s_time, dst_drive, now)
            put(*prob) if prob else put(SRC_ONLY, note)
            continue
        if srel is None:
            d_size, d_time = dst.files[drel]
            if rec and _matches(dst.files[drel], rec[2], rec[3]):
                put(DELETED_ON_SRC)          # was backed up, then deleted on the source
                continue
            prob = _target_problem(drel, d_size, d_time, src_drive, now)
            note = "changed since it was deleted on the source" if rec else ""
            put(*prob) if prob else put(DST_ONLY, note)
            continue

        (s_size, s_time), (d_size, d_time) = src.files[srel], dst.files[drel]
        diff = s_time - d_time
        if abs(diff) <= TIME_TOLERANCE:
            # Same date: equal if same size, otherwise a person must decide.
            put(SAME if s_size == d_size else CONFLICT)
            continue
        hours = _hour_multiple(diff) if allow_dst else 0
        if hours == 1:
            # Daylight-saving shift on a FAT drive.
            put(SAME if s_size == d_size else CONFLICT,
                "" if s_size == d_size else "dates exactly 1 hour apart")
            continue
        if hours and s_size == d_size:
            put(TIME_SHIFT, f"{hours} hours apart")
            continue
        if diff > 0:
            prob = _target_problem(srel, s_size, s_time, dst_drive, now)
            put(*prob) if prob else put(SRC_NEWER)
        else:
            prob = _target_problem(drel, d_size, d_time, src_drive, now)
            put(*prob) if prob else put(DST_NEWER)
    return result


def count_statuses(entries):
    c = {}
    for e in entries.values():
        c[e.status] = c.get(e.status, 0) + 1
    return c


def looks_like_time_shift(entries):
    """True if many files differ by whole hours: almost certainly a clock or
    time-zone setting, not real edits."""
    c = count_statuses(entries)
    return c.get(TIME_SHIFT, 0) >= 10


# ----------------------------------------------------------------------------
# 4. Plan the copies
# ----------------------------------------------------------------------------
class Action:
    """One copy job."""
    __slots__ = ("rel", "from_path", "to_path", "overwrite", "from_stat", "to_stat",
                 "from_root", "to_root", "to_dst", "devs", "kind")

    def __init__(self, rel, from_path, to_path, overwrite, from_stat, to_stat,
                 from_root, to_root, to_dst, devs=None, kind="copy"):
        self.kind = kind            # "copy", or "recycle" (to_path moves to _Recycle)
        self.rel, self.from_path, self.to_path = rel, from_path, to_path
        self.overwrite, self.from_stat, self.to_stat = overwrite, from_stat, to_stat
        self.from_root, self.to_root, self.to_dst = from_root, to_root, to_dst
        self.devs = devs or {}      # {root: (device, inode) seen at scan time}

    @property
    def size(self):
        return self.from_stat[0] if self.kind == "copy" else 0

    def __repr__(self):
        return f"Action({self.from_path!r} -> {self.to_path!r}, overwrite={self.overwrite})"


def _dir_spellings(files):
    """{folder key: folder path as spelled on this side}"""
    m = {}
    for rel in files:
        parts = rel.split(os.sep)
        for i in range(1, len(parts)):
            p = os.sep.join(parts[:i])
            m.setdefault(path_key(p), p)
    return m


def _target_rel(rel, spellings):
    """Spell a new file's folders the way they are already spelled on the
    target side, so 'Projects\\a.txt' goes into an existing 'projects' folder
    instead of creating a second folder that differs only in case."""
    parts = rel.split(os.sep)
    out = []
    for i in range(1, len(parts)):
        sp = spellings.get(path_key(os.sep.join(parts[:i])))
        out.append(sp.split(os.sep)[-1] if sp else parts[i - 1])
    out.append(parts[-1])
    return os.sep.join(out)


def build_actions(entries, src, dst):
    """Turn compare() results into a list of Action objects.
    `src` and `dst` are the two ScanResults."""
    actions = []
    sp_s = sp_d = None
    for e in entries.values():
        st = e.status
        if st == SRC_ONLY:
            if sp_d is None:
                sp_d = _dir_spellings(dst.files)
            trel = _target_rel(e.src_rel, sp_d)
            actions.append(Action(e.rel, os.path.join(src.root, e.src_rel),
                                  os.path.join(dst.root, trel), False,
                                  src.files[e.src_rel], None, src.root, dst.root, True))
        elif st == SRC_NEWER:
            actions.append(Action(e.rel, os.path.join(src.root, e.src_rel),
                                  os.path.join(dst.root, e.dst_rel), True,
                                  src.files[e.src_rel], dst.files[e.dst_rel],
                                  src.root, dst.root, True))
        elif st == DST_ONLY:
            if sp_s is None:
                sp_s = _dir_spellings(src.files)
            trel = _target_rel(e.dst_rel, sp_s)
            actions.append(Action(e.rel, os.path.join(dst.root, e.dst_rel),
                                  os.path.join(src.root, trel), False,
                                  dst.files[e.dst_rel], None, dst.root, src.root, False))
        elif st == DST_NEWER:
            actions.append(Action(e.rel, os.path.join(dst.root, e.dst_rel),
                                  os.path.join(src.root, e.src_rel), True,
                                  dst.files[e.dst_rel], src.files[e.src_rel],
                                  dst.root, src.root, False))
        elif st == DELETED_ON_SRC:           # move the USB copy to _Recycle
            actions.append(Action(e.rel, None, os.path.join(dst.root, e.dst_rel), True,
                                  None, dst.files[e.dst_rel], src.root, dst.root, True,
                                  kind="recycle"))
        elif st == DELETED_ON_DST:           # move the source copy to _Recycle
            actions.append(Action(e.rel, None, os.path.join(src.root, e.src_rel), True,
                                  None, src.files[e.src_rel], dst.root, src.root, False,
                                  kind="recycle"))
    devs = {src.root: src.dev, dst.root: dst.dev}
    for a in actions:
        a.devs = devs
    return actions


def space_check(actions, clusters=None):
    """Check there is room on each target drive before copying.

    Returns a list of warnings such as "E:\\ needs 3.2 GB but has 1.1 GB
    free"; empty if all is well.  Each file is rounded up to the drive's
    allocation unit (`clusters` maps root -> bytes): on a large exFAT stick
    every small file really takes 128 KB or more.  Files that replace an
    older copy are counted in full, because the older copy is kept in _Recycle.
    """
    clusters = clusters or {}
    need = {}
    for a in actions:
        if a.kind != "copy":
            continue
        c = clusters.get(a.to_root, 4096) or 4096
        need[a.to_root] = need.get(a.to_root, 0) + (-(-a.size // c)) * c + c
    warnings = []
    for root, n in need.items():
        try:
            free = shutil.disk_usage(long_path(root)).free
        except OSError:
            continue
        if n > free * 0.98:                        # leave a little headroom
            warnings.append(f"{root} needs about {n / 1e9:.2f} GB but has {free / 1e9:.2f} GB free")
    return warnings


# ----------------------------------------------------------------------------
# 5. Copy
# ----------------------------------------------------------------------------
_recycle_lock = threading.Lock()


def _recycle(path):
    """Move an existing file into _Recycle in its own folder and return the
    new location.  If a file of that name is already in _Recycle, a date and
    time stamp (and a counter if needed) is added so earlier versions are
    never overwritten.  The lock stops two copy threads picking the same name."""
    folder, name = os.path.split(path)
    rdir = os.path.join(folder, RECYCLE_NAME)
    os.makedirs(long_path(rdir), exist_ok=True)
    with _recycle_lock:
        target = os.path.join(rdir, name)
        if os.path.lexists(long_path(target)):
            base, ext = os.path.splitext(name)
            if len(ext) > 20:
                base, ext = name, ""
            base = base[: max(1, 230 - len(ext))]      # keep under 255 characters
            stamp = time.strftime("%Y%m%d_%H%M%S")
            target = os.path.join(rdir, f"{base}_{stamp}{ext}")
            n = 1
            while os.path.lexists(long_path(target)):
                target = os.path.join(rdir, f"{base}_{stamp}_{n}{ext}")
                n += 1
        _make_writable(path)
        os.rename(long_path(path), long_path(target))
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
    """Remove one of our own temporary files, ignoring errors."""
    try:
        if os.path.lexists(long_path(path)):
            _make_writable(path)
            os.remove(long_path(path))
    except OSError:
        pass


def _fsync_path(lpath):
    """Force a file's data and date onto the drive (not just into memory)."""
    try:
        if IS_WINDOWS:
            with open(lpath, "rb+") as f:
                os.fsync(f.fileno())
        else:
            fd = os.open(lpath, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    except OSError as e:
        if e.errno not in (errno.EINVAL, errno.ENOTSUP, errno.ENOSYS, errno.EBADF):
            raise


def _fsync_dir(folder):
    """Make a rename permanent on Linux.  Not needed (or possible) on Windows."""
    if IS_WINDOWS:
        return
    try:
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _file_hash(lpath):
    h = hashlib.sha256()
    with open(lpath, "rb") as f:
        while True:
            b = f.read(1024 * 1024)
            if not b:
                break
            h.update(b)
    return h.digest()


def _copy_data(lsrc, ltmp, st_src):
    """Copy the bytes, then the modified date, then flush to the drive.
    The date is essential (it is how files are compared), so failing to set
    it is an error.  Permissions are copied on Linux if the drive allows it."""
    shutil.copyfile(lsrc, ltmp)
    try:
        os.utime(ltmp, ns=(st_src.st_atime_ns, st_src.st_mtime_ns))
    except OSError as e:
        raise OSError(e.errno, "could not set the file date on the copy: " + describe_error(e))
    if not IS_WINDOWS:
        try:
            os.chmod(ltmp, stat.S_IMODE(st_src.st_mode))
        except OSError:
            pass                      # FAT/exFAT have no Linux permissions
    _fsync_path(ltmp)


def _place_new(ltmp, ldst):
    """Rename the finished temporary file to its real name WITHOUT ever
    overwriting a file that has appeared there in the meantime."""
    if IS_WINDOWS:
        try:
            os.rename(ltmp, ldst)          # Windows rename refuses to overwrite
        except FileExistsError:
            raise SkipCopy("a file with this name appeared since the scan; it was not overwritten")
        return
    try:
        os.link(ltmp, ldst)                # also refuses to overwrite
        os.remove(ltmp)
        return
    except FileExistsError:
        raise SkipCopy("a file with this name appeared since the scan; it was not overwritten")
    except OSError:
        pass                               # drive has no hard links (FAT/exFAT)
    if os.path.lexists(ldst):
        raise SkipCopy("a file with this name appeared since the scan; it was not overwritten")
    os.rename(ltmp, ldst)


def copy_one(src, dst, overwrite, expect_src=None, expect_dst=None, verify=False):
    """Copy one file safely.

    Returns (recycled_path_or_None, warning_or_None).  Raises SkipCopy if the
    file was deliberately left alone, OSError if the copy failed.  In both
    cases the destination is left exactly as it was.

    Steps:
      1. check both files still look as they did at the scan
      2. copy to a short temporary name in the target folder, set its date,
         and flush it to the drive
      3. check the copy's size (and contents, if verify=True), and that the
         source did not change while it was being read
      4. move the existing older copy (if any) into _Recycle
      5. rename the temporary copy to the real name
      If step 5 fails, the older copy is moved back from _Recycle.
    """
    lsrc, ldst = long_path(src), long_path(dst)

    # 1. still as scanned?
    try:
        st_src = os.stat(lsrc)
    except FileNotFoundError:
        raise SkipCopy("the file has disappeared since the scan")
    if expect_src and not _same_stat(st_src, expect_src):
        raise SkipCopy("the file was changed after the scan (press Scan again)")
    if os.path.isdir(ldst):
        raise SkipCopy("a folder with this name exists on the other side")
    exists = os.path.lexists(ldst)
    if not overwrite and exists:
        raise SkipCopy("a file with this name appeared on the other side since the scan "
                       "(or is hidden there); it was not overwritten")
    if overwrite:
        if not exists:
            raise SkipCopy("the older copy has disappeared since the scan")
        if expect_dst and not _same_stat(os.stat(ldst), expect_dst):
            raise SkipCopy("the copy on the other side was changed after the scan (press Scan again)")

    # 2. copy to a temporary file
    folder = os.path.dirname(dst)
    os.makedirs(long_path(folder), exist_ok=True)
    tmp = os.path.join(folder, TMP_PREFIX + uuid.uuid4().hex[:12] + TMP_SUFFIX)
    ltmp = long_path(tmp)
    warning = None
    try:
        _copy_data(lsrc, ltmp, st_src)
        # 3. checks
        st_tmp = os.stat(ltmp)
        if st_tmp.st_size != st_src.st_size:
            raise OSError(errno.EIO, f"the copy is {st_tmp.st_size} bytes but the original is "
                                     f"{st_src.st_size} bytes")
        st_after = os.stat(lsrc)
        if st_after.st_size != st_src.st_size or st_after.st_mtime_ns != st_src.st_mtime_ns:
            raise SkipCopy("the file was being changed while it was copied; try again later")
        if verify and _file_hash(lsrc) != _file_hash(ltmp):
            raise OSError(errno.EIO, "verification failed: the copy does not match the original")
        if abs(st_tmp.st_mtime - st_src.st_mtime) > TIME_TOLERANCE:
            warning = "the target drive could not store the file's date exactly"
    except BaseException:
        _remove_quietly(tmp)
        raise

    # 4 + 5. swap it into place
    recycled = None
    try:
        if overwrite:
            recycled = _recycle(dst)
            os.replace(ltmp, ldst)
        else:
            _place_new(ltmp, ldst)
    except BaseException as exc:
        if recycled:                       # put the old copy back
            try:
                os.rename(long_path(recycled), ldst)
            except OSError:
                _remove_quietly(tmp)
                raise OSError(getattr(exc, "errno", errno.EIO),
                              f"{describe_error(exc)}; the older copy is safe in {recycled}")
        _remove_quietly(tmp)
        raise
    _fsync_dir(long_path(folder))
    return recycled, warning


def root_problem(root, dev=None):
    """Is a top folder still there, and still the same drive as at the scan?

    The second check matters on Linux: when a USB stick is pulled out, its
    folder under /media can remain as an empty folder on the internal disk.
    Without this check the copy would quietly carry on into that folder."""
    try:
        st = os.stat(long_path(root))
    except OSError:
        return f"{root} is no longer available (unplugged or disconnected?)"
    if not stat.S_ISDIR(st.st_mode):
        return f"{root} is no longer a folder"
    if dev is not None:
        d0, i0 = dev
        if st.st_dev != d0 or (i0 and st.st_ino and st.st_ino != i0):
            return f"{root} is no longer the same folder as at the scan (drive unplugged or remounted?)"
    return None


def recycle_one(path, expect=None):
    """Move a file that was deleted on the other side into _Recycle, after
    checking it is still exactly as it was at the scan."""
    lp = long_path(path)
    try:
        st = os.stat(lp)
    except FileNotFoundError:
        raise SkipCopy("the file has already gone")
    if expect and not _same_stat(st, expect):
        raise SkipCopy("the file was changed after the scan, so it was kept (press Scan again)")
    to = _recycle(path)
    _fsync_dir(long_path(os.path.dirname(path)))
    return to


class RunResult:
    """What run_actions() did.

    copied      number of files copied
    recycled    number of files moved to _Recycle because they were deleted
                on the other side
    nbytes      bytes copied
    errors      "rel: reason" for files that failed (originals untouched)
    skipped     "rel: reason" for files deliberately left alone because they
                changed since the scan
    warnings    "rel: reason" for files copied with a remark
    stopped     None, "cancelled", or why the run stopped early
    """

    def __init__(self):
        self.copied = 0
        self.recycled = 0
        self.nbytes = 0
        self.errors = []
        self.skipped = []
        self.warnings = []
        self.stopped = None


def run_actions(actions, workers=COPY_WORKERS, progress=None, log=None, cancel=None,
                verify=False):
    """Perform the copy jobs from build_actions().

    Several copies run at once (workers=4), which is much faster than one
    at a time for many small files on a NAS or USB drive.

    progress(done, total)  is called after each file.
    log(line)              receives one line per file copied, skipped or failed.
    cancel()               is polled; return True to stop after the files
                           already in progress.
    verify                 also compare the contents of each copy (slower).

    Returns a RunResult.
    """
    total = len(actions)
    done = 0
    res = RunResult()
    stop = {"reason": None}
    lock = threading.Lock()

    def halt(reason):
        with lock:
            if not stop["reason"]:
                stop["reason"] = reason

    def job(a):
        if stop["reason"] or (cancel and cancel()):
            return a, None, None, "not started"
        for r in (a.to_root, a.from_root):
            why = root_problem(r, a.devs.get(r))
            if why:
                halt("Stopped early: " + why)
                return a, None, None, "not started"
        try:
            if a.kind == "recycle":
                return a, recycle_one(a.to_path, a.to_stat), None, None
            recycled, warning = copy_one(a.from_path, a.to_path, a.overwrite,
                                         a.from_stat, a.to_stat, verify)
            return a, recycled, warning, None
        except SkipCopy as e:
            return a, None, None, ("skip", str(e))
        except OSError as e:
            gone = [w for w in (root_problem(r, a.devs.get(r)) for r in (a.from_root, a.to_root)) if w]
            if gone:
                halt("Stopped early: " + gone[0])
            elif _is_fatal(e):
                halt(f"Stopped early: {describe_error(e)} ({a.to_root})")
            return a, None, None, ("fail", describe_error(e))
        except Exception as e:                 # anything unexpected
            return a, None, None, ("fail", f"unexpected error: {e!r}")

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(job, a) for a in actions]
        for f in as_completed(futures):
            a, recycled, warning, err = f.result()
            done += 1
            src, dst, rel = safe_text(a.from_path or ""), safe_text(a.to_path), safe_text(a.rel)
            if err == "not started":
                pass
            elif a.kind == "recycle" and not err:
                res.recycled += 1
                if log:
                    log(f"DELETED {dst}  (deleted on the other side)\n"
                        f"        moved to {safe_text(recycled)}")
            elif err and err[0] == "skip":
                res.skipped.append(f"{rel}: {err[1]}")
                if log:
                    log(f"SKIPPED {src or dst}\n        reason: {err[1]}")
            elif err:
                res.errors.append(f"{rel}: {err[1]}")
                if log:
                    log(f"FAILED  {src} -> {dst}\n        reason: {err[1]}")
            else:
                res.copied += 1
                res.nbytes += a.size
                if log:
                    log(f"COPIED  {src} -> {dst}")
                    if recycled:
                        log(f"        older copy moved to {safe_text(recycled)}")
                if warning:
                    res.warnings.append(f"{rel}: {warning}")
                    if log:
                        log(f"        note: {warning}")
            if progress:
                progress(done, total)

    res.stopped = stop["reason"]
    if not res.stopped and cancel and cancel():
        res.stopped = "cancelled"
    return res


def tidy_leftovers(scan, log=None):
    """Deal with temporary files left behind by an interrupted run.
    Our own short temporary files (.bk~xxxxxxxxxxxx.tmp) are incomplete
    copies and are removed.  Old-style "*.bk_tmp" files from versions 1.0
    and 1.1 are moved into _Recycle instead, to be extra careful.
    Returns the number handled."""
    n = 0
    for rel in scan.leftovers:
        path = os.path.join(scan.root, rel)
        try:
            if _TMP_RE.match(os.path.basename(rel)):
                os.remove(long_path(path))
                if log:
                    log(f"REMOVED unfinished temporary file {safe_text(path)}")
            else:
                to = _recycle(path)
                if log:
                    log(f"MOVED   old temporary file {safe_text(path)} -> {safe_text(to)}")
            n += 1
        except OSError as e:
            if log:
                log(f"NOTE    could not tidy {safe_text(path)}: {describe_error(e)}")
    return n


# ----------------------------------------------------------------------------
# 6. Sync record (lets deletions be recognised; one per USB folder)
# ----------------------------------------------------------------------------
# The record is a small file, SYNC_FILE, in the chosen USB folder.  Because it
# lives on the USB drive, each drive in a rotation has its own record and
# knows exactly what it held after ITS last backup, however long it sat on
# the shelf.  Inside, there is one section per source folder, so the same
# drive can be used with several sources (or with the same NAS seen from
# Windows and from Mint) without mixing them up.
SYNC_FORMAT = 1


def _pair_id(src_root):
    return path_key(os.path.normpath(os.path.abspath(src_root)))


def load_sync_record(src_root, dst_root):
    """Return (document, record_for_this_source, problem).
    record_for_this_source is {key: [src size, src date, USB size, USB date]};
    empty when there is no record yet.  problem is "" or a description of why
    the record could not be used (it is then ignored, which is the old,
    safe "copy back" behaviour)."""
    path = os.path.join(dst_root, SYNC_FILE)
    try:
        with open(long_path(path), encoding="utf-8") as f:
            doc = json.load(f)
        if not isinstance(doc, dict) or doc.get("format") != SYNC_FORMAT:
            return {"format": SYNC_FORMAT, "pairs": {}}, {}, "the sync record has an unknown format"
        pair = doc.get("pairs", {}).get(_pair_id(src_root), {})
        files = pair.get("files", {})
        if not isinstance(files, dict):
            return {"format": SYNC_FORMAT, "pairs": {}}, {}, "the sync record is damaged"
        return doc, files, ""
    except FileNotFoundError:
        return {"format": SYNC_FORMAT, "pairs": {}}, {}, ""
    except (OSError, ValueError, AttributeError) as e:
        return {"format": SYNC_FORMAT, "pairs": {}}, {}, f"the sync record could not be read ({e})"


def update_sync_record(old, src, dst, entries):
    """Work out the new record after a commit, from a fresh scan.
    Files identical on both sides are recorded; files gone from both sides
    are dropped; everything else keeps its previous entry."""
    new = {}
    present = set()
    for e in entries.values():
        k = path_key(e.rel)
        present.add(k)
        if e.status == SAME and e.src_rel and e.dst_rel:
            ss, st = src.files[e.src_rel]
            ds, dt = dst.files[e.dst_rel]
            new[k] = [ss, round(st, 3), ds, round(dt, 3)]
        elif k in old:
            new[k] = old[k]
    # keep entries hidden by an unreadable folder (they are not in entries
    # only if both sides lack them, in which case they really are gone)
    for k, v in old.items():
        if k not in new and k not in present and (src.bad_dirs or dst.bad_dirs):
            new[k] = v
    return new


def save_sync_record(src_root, dst_root, doc, files):
    """Write the record safely (temporary file, flush, rename)."""
    doc = dict(doc)
    doc["format"] = SYNC_FORMAT
    pairs = dict(doc.get("pairs", {}))
    pairs[_pair_id(src_root)] = {
        "source": src_root,
        "computer": platform.node(),
        "saved": time.strftime("%Y-%m-%d %H:%M:%S"),
        "program_version": __version__,
        "files": files,
    }
    doc["pairs"] = pairs
    path = os.path.join(dst_root, SYNC_FILE)
    tmp = os.path.join(dst_root, TMP_PREFIX + uuid.uuid4().hex[:12] + TMP_SUFFIX)
    try:
        with open(long_path(tmp), "w", encoding="utf-8") as f:
            json.dump(doc, f, separators=(",", ":"))
            f.flush()
            os.fsync(f.fileno())
        os.replace(long_path(tmp), long_path(path))
    finally:
        _remove_quietly(tmp)
