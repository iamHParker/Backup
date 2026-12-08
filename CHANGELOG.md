# Changelog

Version numbers follow MAJOR.MINOR.PATCH (see `version.py`).

## 1.3.0 (2026-12-08) - deletions and virus check. Not yet field-tested.
* **Sync record** on each USB folder (`.backup_checker_sync.json`), one per
  drive, so rotating several drives works. Files deleted from the source since
  that drive's last backup are moved to `_Recycle` on the drive instead of
  being copied back. Deletions on the USB are passed on only if the
  *...and from USB* option is ticked. Never used when a side is empty; warning
  before recycling more than 10% of a side.
* **Virus check** of files coming from the USB: Microsoft Defender on Windows,
  ClamAV on Mint (offers to install it). Infected or unchecked files are not
  copied and are listed.
* Options moved to a second row. 10 new tests; fuzz test now uses the sync record.

## 1.2.0 (2026-12-08) - safety review and hardening. Not yet field-tested.
Everything below came out of the review in `docs/REVIEW_1.2.0.md`.

**Data-loss fixes**
* A folder that can't be read during the scan (e.g. NAS hiccup) no longer looks
  "missing". Nothing inside it is copied in either direction. Before, older USB
  copies could be written over the newer originals without going to `_Recycle`.
* A "missing" file is never written over a file that has appeared since the
  scan, or one that was hidden or differed only in upper/lower case.
* Every copy re-checks both files against the scan; anything changed since is skipped.
* Names are matched ignoring upper/lower case. Before, `Report.PDF` vs
  `report.pdf` could overwrite one another without a `_Recycle` copy. Two names
  differing only in case on one side are flagged, not copied.
* A pulled USB stick that leaves an empty folder behind (Linux) stops the run.
  Before, copying could carry on onto the internal disk.
* Copies are forced onto the drive (fsync) before they replace anything.
* Two copy threads can no longer pick the same `_Recycle` name.
* File/folder name clashes, future dates, whole-hour time-zone shifts, names
  USB sticks can't store, files over 4 GB on FAT32, and pre-1980 dates on FAT
  are all flagged orange instead of being copied or failing half-way.

**Other improvements**
* Copies no longer fail on drives that don't allow Linux permissions (FAT on Mint).
* Short temporary names (`.bk~xxxxxxxxxxxx.tmp`), so long file names still copy.
  Leftover temp files are tidied at the next Commit.
* Free-space check counts the drive's minimum space per file.
* Warnings before copying into an empty source or replacing most of it.
* Optional *Verify copies*. Links and junctions listed instead of silently skipped.
* Closing the window during a copy finishes the files in progress first.
* Version number in the title, About box, every log and crash.log; yellow
  "under construction" banner until field-tested.
* Windows build uses Python 3.8 so it runs on Windows 7 to 11.
* New tests: 26 targeted tests, random stress and crash tests, GUI smoke test.

## 1.1 (2026-12-08)
Error handling in plain words, hidden/system files skipped by default, long
Windows paths, read-only targets, crash log, full user guide.

## 1.0 (2026-12-08)
First version: scan, side-by-side trees, two-way newest-wins copy with `_Recycle`.
