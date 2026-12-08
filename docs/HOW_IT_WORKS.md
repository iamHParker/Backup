# How it works (technical notes)

For anyone reading or changing the code. User instructions are in `README.md`.
The safety review behind version 1.2.0 is in `docs/REVIEW_1.2.0.md`.

## Structure
```
backup_app.py      window (tkinter); runs engine calls on background threads
backup_engine.py   pure file logic; no window code
version.py         __version__ (semantic versioning) and FIELD_TESTED flag
tests/             test_engine.py (targeted), stress_test.py, gui_smoke_test.py
```
The code must stay compatible with **Python 3.8** (the Windows build uses it so
the program runs on Windows 7). `vermin -t=3.8- backup_engine.py backup_app.py`
checks this.

## Engine pipeline
| Step | Function | Output |
|---|---|---|
| 1 | `probe_drive(root)` | `DriveInfo`: file-system type, case sensitivity (tested by writing a probe file), writable, cluster size |
| 2 | `scan_tree(root, progress, cancel, include_hidden)` | `ScanResult`: `files {rel: (size, mtime)}`, `errors`, `bad_dirs`, `bad_files`, `links`, `leftovers`, `skipped_hidden`, `dev` |
| 3 | `compare(src_scan, dst_scan, allow_dst, src_drive, dst_drive)` | `{rel: Entry(rel, src_rel, dst_rel, status, note)}` |
| 4 | `build_actions(entries, src_scan, dst_scan)` | list of `Action` (paths, overwrite flag, expected stats, roots, root identities) |
| 5 | `space_check(actions, clusters)` | warnings if a target drive is short of space |
| 6 | `tidy_leftovers(scan)` | removes our own unfinished temp files |
| 7 | `run_actions(actions, workers, progress, log, cancel, verify)` | `RunResult`: copied, nbytes, errors, skipped, warnings, stopped |

**Statuses.** Copy: `SRC_ONLY`, `DST_ONLY`, `SRC_NEWER`, `DST_NEWER`. No-op: `SAME`.
Attention (never copied): `CONFLICT`, `TIME_SHIFT`, `BAD_DATE`, `NAME_CLASH`,
`TYPE_CLASH`, `UNREADABLE`, `BAD_NAME`, `TOO_BIG`. `EXPLAIN` holds the user text.

## Matching
Paths are matched by `path_key()`: Unicode NFC, then upper-case (per character,
so `ß` stays one character). Two names with the same key on one side give
`NAME_CLASH` for all of them. A one-sided file's folders are re-spelled with
the target side's existing folder spelling (`_target_rel`).

## Compare rules (in order)
1. any name clash on the key → `NAME_CLASH`
2. key, or any parent folder, unreadable on either side (or the top folder) → `UNREADABLE`
3. file vs folder of the same key, or a parent that is a file on either side → `TYPE_CLASH`
4. one-sided: target checks (`_target_problem`) else copy
5. |Δt| ≤ 2 s → `SAME` (equal size) or `CONFLICT`
6. allow_dst and |Δt| = 1 h ± 2 s → `SAME` / `CONFLICT`
7. allow_dst and |Δt| = 2..14 h ± 2 s with equal size → `TIME_SHIFT`
8. otherwise the newer side wins, subject to target checks

Target checks: winner's mtime > now + 1 day → `BAD_DATE`; target needs Windows
names (Windows, FAT/exFAT/NTFS/fuseblk/SMB, or probed case-insensitive) and a
path part is invalid → `BAD_NAME`; target FAT32 and size > 4 GiB − 1 → `TOO_BIG`;
target FAT family (or unknown FUSE) and mtime < 1980-01-02 → `BAD_DATE`.

## Copy sequence (`copy_one`)
1. `stat` source and target; compare with the scan (`_same_stat`). Changed,
   vanished, or (for a "missing" file) now existing → `SkipCopy`
2. `shutil.copyfile` to `<target folder>/.bk~<12 hex>.tmp`, `os.utime(ns=...)`
   (failure is an error: dates drive the comparison), best-effort `chmod`
   on Linux, `fsync`
3. temp size == source size; source size/mtime unchanged since step 1;
   optional SHA-256 compare (`verify`)
4. overwrite: `_recycle()` (under a lock, unique name, `os.rename`), then
   `os.replace(tmp, dst)`; on failure rename the recycled file back.
   New file: `_place_new()` never overwrites (Windows `rename`, POSIX `link`
   with a fallback for FAT)
5. `fsync` the folder on Linux

Before every job, `root_problem()` checks both top folders still exist and have
the same (device, inode) as at the scan. This stops a run when a USB stick is
pulled and Linux leaves an empty mount-point folder behind. Fatal errors
(disk full, device gone) stop the run; any other error skips one file.

## Sync record (deletions)
`SYNC_FILE` in the USB folder: `{"format":1, "pairs": {path_key(abs source): {source,
computer, saved, program_version, files: {key: [src size, src mtime, usb size,
usb mtime]}}}}`. `load_sync_record` returns the pair's `files`;
`compare(record=..., usb_deletions=...)` turns a one-sided key into
`DELETED_ON_SRC` / `DELETED_ON_DST` when the remaining copy still matches the
record (size equal, mtime within 2 s). The record is ignored if either scan has
no files. `update_sync_record` (run by the post-commit scan in the app) records
every `SAME` pair, drops keys gone from both sides, and keeps the rest.
`save_sync_record` writes temp + fsync + replace. Deletion jobs are `Action`s with
`kind="recycle"`; `recycle_one` re-checks the file against the scan first.

## Virus check (`virus_scan.py`)
Only USB to source copies. `find_scanner()`: Windows `MpCmdRun.exe` (Defender
platform folder, Program Files, or Security Essentials on Windows 7); Linux
`clamscan` (not ready without a `.cvd/.cld` database). Defender: one scan per
parent folder (`-Scan -ScanType 3 -File <folder> -DisableRemediation`; exit 0
clean, 2 threat), per file only if the folder is not clean. ClamAV: one call
with `-f listfile`; `FOUND` lines are infections, other messages about a listed
file mean "not checked". Blocked files are removed from the job list in
`commit_worker` and logged. Install on Mint: `pkexec sh -c "apt-get install -y
clamav clamav-freshclam && freshclam"`.

## Long paths
On Windows every file call goes through `long_path()` (`\\?\` or `\\?\UNC\`),
so paths over 260 characters work without the registry setting.

## Window threading
Worker threads never call tkinter (not even `Variable.get()`); option values
are passed in as arguments. They post `(kind, data)` tuples to `App.q`, and
`poll_queue()` (every 100 ms, main thread) applies them. Worker bodies are
wrapped in `try/except` and post `worker_error`; `report_callback_exception`
catches handler errors. Both write `crash.log` with the version.

Closing during a job sets `closing` and `cancel_flag`; the window is destroyed
when the worker reports back, so in-progress copies always finish.

Commit uses the folder paths captured at scan time (`scanned_paths`), refuses
if the entry boxes changed, and re-checks root identity.

## Version number
`version.py` is the only place. `FIELD_TESTED = False` shows the yellow
"under construction" banner and a note in each log. Bump the version and add a
`CHANGELOG.md` line for every build handed out. CI names the downloads
`BackupWindow-<version>` / `BackupMint-<version>`.

## Tests
* `tests/test_engine.py`: 36 targeted tests, each simulating one failure
  (monkey-patched `os.scandir`, `shutil.copyfile`, `os.replace`; a 1 MB tmpfs
  for disk-full on Linux root; renaming the target mid-run for an unplug).
* `tests/stress_test.py`: random fuzzing with invariant checks, SIGKILL crash
  testing in a subprocess, 75,000-file scale run, and a real-USB check (`usb PATH`).
* `tests/gui_smoke_test.py`: drives the real window under Xvfb.

CI (`.github/workflows/build.yml`) runs test_engine and `stress_test.py quick`
on both systems (plus the GUI test on Linux) before building.

## Builds
Windows: Python 3.8 (last for Windows 7) + PyInstaller (supports 3.8; "should work
on Windows 7 or newer"). Linux: Ubuntu 22.04 runner (glibc 2.35, so Mint 21+),
Python 3.12. Both `--onefile --windowed`.
