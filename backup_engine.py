"""
backup_engine.py  -  scan / compare / copy engine for BackupWindow and BackupMint.

No GUI code lives here, so the logic can be tested on its own.

Rules (agreed with Homer):
  * A file is "changed" when its modified date or size differs.
  * Both directions: the newer copy wins, wherever it is.
  * A file that exists on only one side is copied to the other side.
    Nothing is ever deleted.
  * Before a file is overwritten, the older copy is moved to a
    "_Recycle" folder inside the same directory (created if needed).
"""

import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

RECYCLE_NAME = "_Recycle"
TIME_TOLERANCE = 2.0          # seconds; FAT32/exFAT USB sticks round to 2 s
DST_OFFSET = 3600.0           # FAT32 stores local time, so DST can shift 1 h

# Status codes
SAME = "same"
SRC_ONLY = "missing on destination"     # copy  source -> destination
DST_ONLY = "missing on source"          # copy  destination -> source
SRC_NEWER = "newer on source"           # copy  source -> destination
DST_NEWER = "newer on destination"      # copy  destination -> source
CONFLICT = "same date, different size"  # left alone, reported only

SKIP_NAMES = {RECYCLE_NAME, "System Volume Information", "$RECYCLE.BIN",
              ".Trash-1000", "Thumbs.db", "desktop.ini", ".DS_Store"}


def scan_tree(root, progress=None, cancel=None):
    """Return {relative_path: (size, mtime)} for every file under root.

    Uses os.scandir, which gets size and date from the directory listing
    itself on Windows, so it is fast even over a mapped NAS drive.
    Folders that cannot be read are listed in the second return value.
    """
    files = {}
    errors = []
    stack = [""]
    count = 0
    while stack:
        if cancel and cancel():
            break
        rel_dir = stack.pop()
        abs_dir = os.path.join(root, rel_dir) if rel_dir else root
        try:
            with os.scandir(abs_dir) as it:
                for entry in it:
                    if entry.name in SKIP_NAMES:
                        continue
                    rel = os.path.join(rel_dir, entry.name) if rel_dir else entry.name
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(rel)
                        elif entry.is_file(follow_symlinks=False):
                            st = entry.stat(follow_symlinks=False)
                            files[rel] = (st.st_size, st.st_mtime)
                            count += 1
                            if progress and count % 500 == 0:
                                progress(count)
                    except OSError as e:
                        errors.append(f"{rel}: {e}")
        except OSError as e:
            errors.append(f"{rel_dir or '.'}: {e}")
    if progress:
        progress(count)
    return files, errors


def _times_match(t1, t2, allow_dst=True):
    d = abs(t1 - t2)
    if d <= TIME_TOLERANCE:
        return True
    if allow_dst and abs(d - DST_OFFSET) <= TIME_TOLERANCE:
        return True
    return False


def compare(src_files, dst_files, allow_dst=True):
    """Return {relative_path: status} for the union of both trees."""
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
                result[rel] = SAME if s_size == d_size else CONFLICT
            elif s_time > d_time:
                result[rel] = SRC_NEWER
            else:
                result[rel] = DST_NEWER
    return result


def build_actions(statuses, src_root, dst_root):
    """Turn statuses into a list of (from_path, to_path, overwrite, rel)."""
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


def _recycle(path):
    """Move an existing file into _Recycle in its own folder.
    If a file of that name is already there, add a date stamp."""
    folder, name = os.path.split(path)
    rdir = os.path.join(folder, RECYCLE_NAME)
    os.makedirs(rdir, exist_ok=True)
    target = os.path.join(rdir, name)
    if os.path.exists(target):
        base, ext = os.path.splitext(name)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        target = os.path.join(rdir, f"{base}_{stamp}{ext}")
        n = 1
        while os.path.exists(target):
            target = os.path.join(rdir, f"{base}_{stamp}_{n}{ext}")
            n += 1
    shutil.move(path, target)
    return target


def _copy_one(src, dst, overwrite):
    """Copy to a temporary name first, then rename, so a pulled USB stick
    never leaves a half-written file under the real name."""
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    tmp = dst + ".bk_tmp"
    shutil.copy2(src, tmp)            # copy2 keeps the modified date
    recycled = None
    if overwrite and os.path.exists(dst):
        recycled = _recycle(dst)
    os.replace(tmp, dst)
    return recycled


def run_actions(actions, workers=4, progress=None, log=None, cancel=None):
    """Copy files using a few threads (helps a lot with many small files
    on a NAS or USB). Returns (copied_count, bytes_copied, errors)."""
    total = len(actions)
    done = 0
    copied = 0
    nbytes = 0
    errors = []

    def job(a):
        if cancel and cancel():
            return a, None, "cancelled"
        src, dst, overwrite, rel = a
        try:
            recycled = _copy_one(src, dst, overwrite)
            return a, recycled, None
        except OSError as e:
            try:
                if os.path.exists(dst + ".bk_tmp"):
                    os.remove(dst + ".bk_tmp")
            except OSError:
                pass
            return a, None, str(e)

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(job, a) for a in actions]
        for f in as_completed(futures):
            a, recycled, err = f.result()
            src, dst, overwrite, rel = a
            done += 1
            if err == "cancelled":
                pass
            elif err:
                errors.append(f"{rel}: {err}")
                if log:
                    log(f"ERROR   {src} -> {dst}: {err}")
            else:
                copied += 1
                try:
                    nbytes += os.path.getsize(dst)
                except OSError:
                    pass
                if log:
                    log(f"COPIED  {src} -> {dst}")
                    if recycled:
                        log(f"        old copy moved to {recycled}")
            if progress:
                progress(done, total)
    return copied, nbytes, errors
