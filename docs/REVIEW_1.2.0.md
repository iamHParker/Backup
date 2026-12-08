# Safety review of Backup Checker, leading to version 1.2.0

Reviewed: versions 1.0 and 1.1 (`backup_engine.py`, `backup_app.py`) on 2026-12-08.
Focus: any way a file could be lost, damaged, or silently left un-backed-up.

Severity: **High** = could destroy or overwrite real data. **Medium** = could
leave a bad or misleading backup, or make a mess that's hard to clean up.
**Low** = an annoyance or a confusing message.

## Weaknesses found and how each was fixed

| # | Weakness in 1.0 / 1.1 | Severity | Fix in 1.2.0 | Test |
|---|---|---|---|---|
| 1 | If a source folder couldn't be read during the scan (NAS asleep, permission blip), its files looked "missing on source". At Commit the older USB copies were copied into the source, and because a "missing" copy didn't expect a file there, it **replaced the newer original without moving it to `_Recycle`**. | High | Unreadable folders and files are recorded. Nothing inside them is copied either way (`unreadable`, orange). If the top folder can't be read, nothing is copied. | `unreadable_folder_is_left_alone`, `unreadable_top_folder_blocks_everything` |
| 2 | Names were matched exactly, but Windows and USB sticks ignore upper/lower case. `Report.PDF` on one side and `report.pdf` on the other became two "missing" jobs that **overwrote each other in both directions, with no `_Recycle` copy**. | High | Names matched ignoring case (and the two Unicode spellings of accents). Two names on one side differing only in case are flagged `check: case`. New files use the target's folder spelling. | `case_difference_across_sides`, `case_clash_on_one_side`, `nfc_nfd_names_match` |
| 3 | Between Scan and Commit, a file could be edited, deleted or created. The copy used the old plan regardless, so a "missing" file could **overwrite a file created since the scan**, and an edit made after the scan could be replaced by an older copy. | High | Each job carries the size and date seen at the scan; both files are re-checked just before copying. Any change → skipped and reported. A "missing" file is placed with an operation that refuses to overwrite. | `missing_file_never_overwrites_new_arrival`, `changed_after_scan_is_skipped` |
| 4 | Same as 2 and 3 for hidden files: a file hidden on one side and visible on the other looked "missing" and **could be overwritten**. | High | Covered by the re-check in 3 (an existing target is never overwritten by a "missing" job). | `missing_file_never_overwrites_new_arrival` |
| 5 | On Linux, when a USB stick is pulled out, its folder under `/media` can remain as an empty folder. The copy would carry on, **re-creating the folders on the internal disk** and "backing up" there. | High | Before every file the program checks both top folders are still the same folder on the same drive as at the scan (device and inode). The run stops otherwise. | `drive_unplugged_mid_run` |
| 6 | The copy was renamed into place without being forced onto the drive. After a pulled stick or power cut the new name could point at **an empty or half-written file** while the old copy was already in `_Recycle`. | High | Each copy is flushed to the drive (fsync), with its date, before anything is replaced; the folder is flushed after the rename (Linux). | crash test (40 kills) |
| 7 | Two copy threads recycling the same file name at the same moment could pick the same `_Recycle` name, and the second **overwrote the first older copy**. | Medium | `_Recycle` naming and the move happen under a lock, with a counter, and the move refuses to overwrite on Windows. | `every_old_version_kept` (20 versions in a row) |
| 8 | Future-dated files (a computer with a wrong clock) always "won" and **overwrote good copies**. | Medium | A newer copy dated more than a day in the future is flagged `check: date`. | `time_rules` |
| 9 | After a time-zone change, FAT drives show every file several whole hours off, so **every file would be copied over its twin**. | Medium | Same size and an exact 2 to 14 hour difference → `check: hours`, with a warning when many files show it. | `time_rules` |
| 10 | A file on one side with the same name as a folder on the other caused failures part-way through. | Medium | Flagged `check: folder`. | `file_versus_folder` |
| 11 | On Mint, `shutil.copy2` fails on drives that don't support Linux permissions (some FAT mounts): **every copy to the USB could fail**. Seen on the FAT32 test image. | Medium | Data and date are copied; permissions are copied only if the drive allows it. | FAT32 test image |
| 12 | Names USB sticks/Windows can't store (`:`, `?`, trailing dot, `CON`...) from Linux, files over 4 GB on FAT32, and dates before 1980 on FAT failed at copy time, or (dates) were re-copied on every run. | Medium | Checked at the scan against the actual target drive type: `check: name`, `too big`, `check: date`. | `target_drive_limits`, exFAT and FAT32 images |
| 13 | The temporary name was `<name>.bk_tmp`, which makes long names exceed 255 characters, and could clash with a real file. Leftover temp files from a crash stayed forever. | Low | Short fixed-length name `.bk~<12 hex>.tmp`; leftovers are ignored by the scan and tidied at the next Commit. | `leftover_temp_files`, crash test |
| 14 | Symbolic links and folder junctions were skipped silently, so the user thought they were backed up. Junction loops were possible on Windows. | Low | Not followed (no loops); every one is listed in the scan problems log. | `links_are_not_followed` |
| 15 | Free-space check ignored the drive's minimum space per file (128 KB+ on large exFAT sticks), so 75,000 small files could need ~10 GB more than estimated. | Low | Each file is rounded up to the drive's cluster size. | `space_check_counts_clusters`, `disk_full` |
| 16 | Choosing the wrong folder, or a NAS that isn't connected (empty source), would copy the whole USB into the source without a second look. | Low | Extra warnings before copying into an empty source or replacing more than half of it. | GUI test |
| 17 | Closing the window during a copy killed the copy threads mid-file. | Low | The window waits for the files in progress to finish, then closes. | GUI test |
| 18 | The copy worker read tkinter settings from a background thread (can crash Tk). | Low | Settings passed in as values. | GUI test |
| 19 | No way to check a copy really matches. | Low | Optional *Verify copies* (reads both back and compares). | `verify_catches_bad_copy` |
| 20 | No version number for bug reports. | Low | `version.py` (1.2.0), shown in the title, About box, each log and crash.log; downloads named with the version. | GUI test |

## Kept by design (not changed)
* Deletions and renames are not synchronised: a file deleted on one side is
  copied back. This is the agreed "nothing is ever deleted" rule.
* Same date and size but different contents counts as the same (only a full
  byte comparison could tell, which would make every scan very slow).
* `_Recycle` folders are never emptied automatically.

## How it was tested (all on made-up files)
| Test | Result |
|---|---|
| 26 targeted tests (`tests/test_engine.py`), on Python 3.8, 3.12 and 3.13 | all pass |
| Random fuzzing: 4 × 600 rounds of random edits on both sides, with injected read errors, failed renames and cancels (~8,700 copies, ~1,700 injected failures). Checked after every round: no version lost from either side, no temp files, "same" really means same contents, orange files untouched, a clean run leaves nothing to do | all pass |
| Crash test: copy process killed (like a power cut) 32 times at random moments | no half-written file under a real name, nothing lost, next run completes |
| Scale: 150 folders × 500 files (75,003 files, 704 MB) | scan 0.3 s, compare 0.6 s, copy 45 s, all files byte-identical, second run has nothing to do |
| Real exFAT file system (disk image) | case clash and bad names flagged; dates OK; second run has nothing to do |
| FAT32 file system (experimental driver) | showed issue 11; after the fix copies work, nothing left half-written when the driver refused names |
| The real window driven automatically (Scan, Commit, close during copy) | passes |

Not yet done: a run on real hardware (Windows 7 PC, Mint 21, real USB stick and
NAS). Until then the program shows an "under construction" banner.
`python tests/stress_test.py usb E:\BackupTest` runs the USB check on a real stick.
