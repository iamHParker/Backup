# How it works (technical notes)

For anyone reading or changing the code. User instructions are in `README.md`.

## Structure
```
backup_app.py      window (tkinter); runs engine calls on background threads
backup_engine.py   pure file logic; no window code; tested by tests/test_engine.py
```

## Engine pipeline
| Step | Function | Output |
|---|---|---|
| 1 | `scan_tree(root, progress, cancel, include_hidden)` | `{rel_path: (size, mtime)}`, error list, hidden count |
| 2 | `compare(src_files, dst_files, allow_dst)` | `{rel_path: status}` |
| 3 | `build_actions(statuses, src_root, dst_root)` | list of `(from, to, overwrite, rel)` |
| 4 | `space_check(actions, sizes)` | warnings if a target drive is short of space |
| 5 | `run_actions(actions, workers, progress, log, cancel)` | `(copied, bytes, errors, stopped_reason)` |

**Statuses:** `SAME`, `SRC_ONLY`, `DST_ONLY`, `SRC_NEWER`, `DST_NEWER`, `CONFLICT`.

### Scanning
`os.scandir` with an explicit stack (no recursion limit). On Windows the
directory listing already includes size and time, so no extra disk call is
needed per file, which matters over SMB. Both trees are scanned in parallel
because they are on different devices.

### Hidden detection
* Windows: `st_file_attributes & (HIDDEN | SYSTEM)`, plus a leading dot.
* Linux: leading dot.
Hidden folders are pruned, so their contents are not walked at all.

### Copy sequence (`copy_one`)
1. `shutil.copy2(src, dst + ".bk_tmp")`, which keeps the mtime
2. compare the sizes of the temp file and the source, raising if different
3. if overwriting: clear read-only, `os.replace(dst, folder/_Recycle/name[_stamp])`
4. `os.replace(tmp, dst)`, which is atomic on the same volume
5. if step 4 fails, move the recycled file back, then remove the temp file

### Long paths
On Windows every file call goes through `long_path()`, which adds the
`\\?\` (or `\\?\UNC\`) prefix, so paths over 260 characters work without
the registry setting.

### Error policy
`describe_error()` maps `errno` / `winerror` codes to plain text.
`_is_fatal()` selects the errors that stop a run: disk full (ENOSPC / 112) and
a lost device or network (21, 53, 64, 67, 1167, ENODEV, ENXIO). All other
errors skip the single file. Unexpected exceptions in a worker are caught and
reported as that file's error.

## Window threading
Worker threads never call tkinter. They post `(kind, data)` tuples to
`App.q`, and `poll_queue()` (every 100 ms, main thread) applies them. Worker
bodies are wrapped in `try/except` and post `worker_error` with the traceback.
`root.report_callback_exception` catches errors in event handlers. Both
write to `crash.log`.

Commit uses the folder paths captured at scan time (`scanned_paths`). If the
entry boxes were edited after the scan, Commit refuses and asks for a rescan.

## Tests
`tests/test_engine.py` builds a temporary tree covering every status, hidden
files, read-only targets, a vanished source file, a `_Recycle` name clash and
a 1-hour DST shift, then checks the results. CI runs it on `windows-latest`
and `ubuntu-22.04` before PyInstaller.

## Builds
`.github/workflows/build.yml`: a matrix of Windows and Ubuntu 22.04
(glibc 2.35, so the binary runs on Mint 21 and 22), Python 3.12, PyInstaller
`--onefile --windowed`. The executables are uploaded as workflow artifacts.
