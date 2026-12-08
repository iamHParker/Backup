# Backup

> ⚠️ **UNDER CONSTRUCTION – not yet field-tested.** Version 1.3.0 passes an
> extensive automatic test suite on made-up files, but has not yet been tried
> on real data. Until it has, test it on **copies** of your files or a spare
> USB stick. The program shows a yellow banner saying the same thing.

Program to sync files from local storage (or a NAS) to removable storage,
copying the newer file in each direction and placing the older copy in a
recycle folder.

**Backup Checker** runs on Windows (`BackupWindow.exe`) and Linux Mint
(`BackupMint`). It compares a source folder with a folder on a USB drive and
shows both trees side by side, so you can see what is missing or out of date
before anything is copied. Then it copies only what changed, in both directions.

Licensed under the GNU GPL v3 (see `LICENSE`).

**Current version: 1.3.0** (see `CHANGELOG.md`). The version number is shown in
the window title, in the **About** box, and at the top of every log file.
Please quote it when reporting a problem.

---

## Contents
1. [Download](#1-download)
2. [Quick start](#2-quick-start)
3. [The window](#3-the-window)
4. [How files are compared](#4-how-files-are-compared)
5. [What Commit does](#5-what-commit-does)
6. [Hidden and system files](#6-hidden-and-system-files)
7. [Errors and how they are handled](#7-errors-and-how-they-are-handled)
8. [Logs and settings](#8-logs-and-settings)
9. [Troubleshooting](#9-troubleshooting)
10. [Limits](#10-limits)
11. [Building from source](#11-building-from-source)
12. [Files in this repository](#12-files-in-this-repository)

---

## 1. Download
Every push to this repository builds both programs automatically.

1. Open the **Actions** tab and click the latest green **Build executables** run.
2. Under **Artifacts** at the bottom, download **BackupWindow** or **BackupMint**
   (you need to be signed in to GitHub). Each download is a .zip with the program inside.

Neither program needs Python or anything else installed.

**Supported systems:** Windows 7 SP1, 8.1, 10 and 11 (64-bit), and Linux Mint 21
or newer (64-bit). The Windows program is built with Python 3.8, the last
version that runs on Windows 7.

**Windows 7 only:** the computer needs Service Pack 1 and the Windows update
KB2533623 (included in almost every updated Windows 7). If the program says
`api-ms-win-core-path` or a similar DLL is missing, install that update from
Microsoft, or run Windows Update.

**Mint only:** make the program executable once. Right-click `BackupMint` >
Properties > Permissions > tick *Allow executing file as program*, or run
`chmod +x BackupMint` in a terminal.

**Windows only:** the first time you run it, Windows SmartScreen may say
"Windows protected your PC" because the program is not signed. Click
*More info* > *Run anyway*.

## 2. Quick start
1. **Source:** click *Browse...* and choose the folder to protect, e.g.
   `D:\Projects`, `Z:\Projects` (a NAS mapped as drive Z:) or `/home/you/Projects`.
2. **Destination:** choose the matching folder on the USB drive, e.g.
   `E:\Projects` or `/media/you/USB/Projects`. Create an empty folder the first time.
3. Press **Scan**. Nothing is changed.
4. Check the two trees, then press **Commit (copy)** and confirm.

The folders and options you used last are remembered.

## 3. The window
| Part | What it does |
|---|---|
| Source / Destination | The two folders being compared. Each tree shows its folder path above it. |
| **Scan** | Reads both folders and compares them. Changes nothing. |
| **Commit (copy)** | Copies everything shown as missing or newer. It asks you to confirm first. |
| **Cancel** | Stops a scan or a copy. Files already being copied finish. Nothing is left half-written. |
| Show differences only | On (default): show only files that differ. Off: show every file. |
| Include hidden and system files | Off (default): hidden and system files are left out. See section 6. |
| Ignore daylight-saving / time-zone shifts | On (default): see section 4. |
| Pass on deletions from source | On (default): a file you deleted from the source since this USB drive's last backup is moved to `_Recycle` on the USB drive instead of being copied back. See section 5. |
| ...and from USB | Off (default): also pass on deletions made on the USB drive to the source. |
| Virus-check files from USB | On (default): files coming from the USB drive into the source are checked for viruses first. See section 5. |
| Verify copies (slower) | Off (default). On: after each copy, the copy is read back and compared byte by byte with the original. |
| Open log folder | Opens the folder holding the log files. |
| About | Shows the version number. |

**Colours in the trees**

| Colour | Meaning | Action column |
|---|---|---|
| Red | Missing on one side. The other side shows the name in grey with "(missing)". | `copy →` or `← copy` |
| Blue | The source copy is newer. | `newer →` |
| Purple | The USB copy is newer. | `← newer` |
| Dark red | Deleted on one side since the last backup; the other copy will be moved to `_Recycle`. | `recycle →` or `← recycle` |
| Orange | **Check by hand.** The program can't be sure what is right, so it leaves the file alone. Click the row to see the reason under the status line. | `check: ...` |
| Black | Identical. Shown only when *Show differences only* is off. | |

Folders containing differences are red and show how many files inside them
differ. Selecting or opening a folder on one side does the same on the other.

**Orange "check by hand" reasons** (none of these is ever copied):

| Action column | Reason | What to do |
|---|---|---|
| `check: size` | Same date, different size | Open both and keep the right one |
| `check: hours` | Same size, dates exactly 2 to 14 hours apart | Usually a clock or time-zone setting. Check the computer's clock |
| `check: date` | The newer copy is dated in the future, or before 1980 (a USB stick can't store that) | Fix the computer's clock, or re-save the file |
| `check: case` | Two names differing only in upper/lower case, e.g. `Report.pdf` and `report.pdf` (possible on Linux) | Rename one. A USB stick or Windows can hold only one |
| `check: folder` | A file on one side has the same name as a folder on the other | Rename one |
| `unreadable` | The file or its folder couldn't be read during the scan | See the scan problems log, fix access, Scan again |
| `check: name` | The name has a character Windows / USB sticks don't allow (`< > : " / \ \| ? *`), ends in a dot or space, or is a reserved name (`CON`, `NUL`, `COM1`...) | Rename it |
| `too big` | Over 4 GB and the USB drive is FAT32 | Reformat the USB drive as exFAT |

## 4. How files are compared
A file is matched by its path relative to the chosen folder, **ignoring
upper/lower case** (Windows and USB sticks ignore case, so `Report.PDF` on one
side and `report.pdf` on the other are the same file). Two copies are the
**same** when their sizes match and their modified dates are within
**2 seconds**. USB drives formatted FAT32 store times rounded to 2 seconds, so
a smaller tolerance would report false changes.

**Daylight-saving and time-zone shifts.** FAT32 drives store local time. After
a daylight-saving change, every file on a FAT32 stick can appear exactly one
hour off; after changing a computer's time zone, files can appear several
hours off. With the option on (default):
* a difference of exactly 1 hour (± 2 s) with the same size counts as the same;
* a difference of exactly 2 to 14 whole hours with the same size is marked
  orange (`check: hours`) and not copied. If many files show this, the program
  warns you that a clock or time-zone setting is probably wrong.

Turn the option off only if you edit files and back them up within the same hour.

**Dates in the future** (more than one day ahead) are never trusted: such a
file is marked orange instead of overwriting the other copy. This protects you
from a computer whose clock is set wrong.

Contents are not compared byte by byte during a scan. Date and size catch
normal edits and keep a scan of 75,000 files under a second on a local disk.

## 5. What Commit does
* **Missing on one side:** the file is copied to the other side, creating
  folders as needed (using the folder names already on that side, whatever
  their upper/lower case).
* **Newer on one side:** the newer copy replaces the older one, in either direction.
* **Orange files are left alone** (see section 3).
* **Older copies are never lost.** Before a file is replaced, the older copy is moved
  into a `_Recycle` folder inside the same directory, e.g.
  `E:\Projects\Job12\calc.xlsx` goes to `E:\Projects\Job12\_Recycle\calc.xlsx`.
  If `_Recycle` already holds a file of that name, a date and time are added
  (`calc_20261208_053000.xlsx`, then `calc_20261208_053000_1.xlsx` ...) so
  every earlier version is kept too.
* **Nothing is erased.** Files are only ever moved into `_Recycle` folders.
  Deleted files are handled with the sync record, below.
* Copies keep their original modified dates.
* Four files are copied at a time, which is much faster for many small files on a NAS or USB drive.
* After the copy, the folders are scanned again so the trees show the new state.

**Safe copying.** For each file the program:
1. checks that both the original and the copy it will replace are still exactly
   as they were at the scan. If either was changed, deleted or newly created
   since then, the file is **skipped** and listed ("changed since the scan").
   A "missing" file is never written over a file that has appeared since the scan;
2. writes the copy under a short temporary name (`.bk~1a2b3c4d5e6f.tmp`) in the
   target folder, sets its date, and forces it out of the computer's memory onto
   the drive itself;
3. checks the copy is the same size as the original (and, with *Verify copies*
   on, the same bytes), and that the original was not being changed while it was read;
4. moves the older copy into `_Recycle`, then renames the temporary copy to the real name.
   If that rename fails, the older copy is moved straight back.

If the USB drive is pulled out, the power fails, or the program is closed, the
real file is either the complete old version or the complete new one, never a
broken half-copy. This was tested by killing the program in the middle of
copying (see section 11). Unfinished temporary files are tidied up at the next Commit.

**Before copying**, the program also checks:
* both folders exist and neither is inside the other, and they are the same
  folders, on the same drives, as at the scan;
* the folder paths weren't edited since the scan (otherwise it asks you to Scan again);
* each target drive has enough free space, counting the drive's minimum space
  per file (a large exFAT stick uses at least 128 KB per file, however small);
* the source isn't empty, and more than half the source isn't about to be
  replaced from the USB drive (both usually mean a wrong folder or a NAS that
  isn't connected). It asks before carrying on.

`_Recycle` folders are never scanned or copied. Empty them by hand when you are
sure you don't need the older versions.

### Deleted files and rotating several USB drives
Each USB folder holds a small hidden file, `.backup_checker_sync.json`, the
**sync record**. After every Commit it lists the files that were identical on
both sides. Because it lives on the USB drive, every drive in a rotation has its
own record, so a drive that sat on the shelf for a month still knows exactly what
it held at its last backup.

At the next Scan with that drive:
* a file that is in the record, still unchanged on the USB, but gone from the
  source was **deleted on the source**. Its USB copy is moved to `_Recycle` on
  the USB drive (dark red, `recycle →`);
* a file that is new on either side (not in the record) is copied as usual;
* a file deleted on one side but **edited** on the other since the last backup
  is copied back, because the edit is newer than the deletion.

Deletions made **on the USB drive** are copied back to it by default, because
files can vanish from a USB stick by accident (a FAT stick pulled out too soon
can lose files). Tick *...and from USB* if you really delete files on the USB
drive and want that passed on; the source copy then goes to `_Recycle`.

Safety rules: the record is never used when either folder is empty (a NAS that
isn't connected must not look like "everything was deleted"); you are warned
before more than 10% of a side would be moved to `_Recycle`; the first backup to
a drive (no record yet) passes on no deletions; one USB drive can hold records
for several source folders. If the record is damaged it is ignored (files are
copied back, the old safe behaviour) and rewritten at the next Commit.

### Virus check of files coming from the USB drive
Files copied **from the USB drive into the source** are scanned first. Files
going to the USB drive are not, because they are already on your computer under
your normal antivirus.

* **Windows:** Microsoft Defender's scanner (`MpCmdRun.exe`), part of Windows 8,
  10 and 11. On Windows 7 it comes with *Microsoft Security Essentials*. Each
  folder with incoming files is scanned once; if something is found, its files
  are scanned one by one to find which.
* **Mint:** ClamAV. If it is not installed, the program offers to download and
  install it (it asks for your password), then you press Commit again. You can
  also install it yourself: `sudo apt install clamav clamav-freshclam`. The
  virus list updates itself automatically after that.

An infected file, or one the scanner couldn't check, is **not copied**. It is
left where it is on the USB drive and listed in the result and the log
(`VIRUS ...`). Deal with it using your antivirus. If no scanner is available you
are asked whether to copy without a check.

## 6. Hidden and system files
By default, hidden and system files and folders are **left out** of the scan
and the copy. This avoids locked files the system is using (`pagefile.sys`,
`hiberfil.sys`, `$RECYCLE.BIN`, `System Volume Information`) and clutter such as
thumbnail caches. The status line says how many were skipped.

* **Windows:** an item is hidden if its *Hidden* or *System* attribute is set.
* **Linux:** an item is hidden if its name starts with a dot (`.config`, `.cache`).

If you need them (for example a project that keeps settings in a dot-folder),
tick **Include hidden and system files** and press **Scan** again. Changing
this option clears the old results so a stale comparison can't be committed.
Locked files that still can't be read are reported as errors, as below.

These are always skipped, whatever the setting: `_Recycle`, `$RECYCLE.BIN`,
`RECYCLER`, `System Volume Information`, `Thumbs.db`, `desktop.ini`,
`.DS_Store`, `.Trashes`, `.fseventsd`, `.Spotlight-V100`, `.Trash-*`, and the
program's own temporary files (`.bk~*.tmp`, and `*.bk_tmp` from versions 1.0/1.1).

**Links and shortcuts.** Symbolic links and Windows folder junctions are not
followed (they can point outside the folder, or loop back into it forever).
Each one is listed in the scan problems log so you know it was not backed up.

## 7. Errors and how they are handled
**A problem with one file never stops the whole job.** The file is skipped and
the reason is recorded in plain words, and the next file is copied. The
original of a skipped file is always left untouched.

| Message | Usual cause | What to do |
|---|---|---|
| file is in use or locked by another program | The file is open (Excel, AutoCAD, Revit...) or a system file | Close the program and run Scan / Commit again |
| access denied (locked, read-only or no permission) | No permission on that folder or file | Check permissions, or skip it |
| not enough free space on the drive | Target drive is full | Free some space. **The run stops** |
| ... is no longer available / no longer the same folder as at the scan | USB unplugged, NAS disconnected or asleep, or the USB stick came back under a different drive letter or path | Reconnect it and Scan again. **The run stops** |
| path or file name is too long | Very deep folders | Long paths are supported on Windows. If this still appears, shorten the folder names |
| file is too large for this drive | A file over 4 GB on a FAT32 USB stick (normally caught at the scan) | Reformat the stick as exFAT |
| the file was changed after the scan / appeared since the scan | Someone saved or created a file between Scan and Commit | Scan and commit again (listed as *skipped*, not failed) |
| the file was being changed while it was copied | The file was saved during the copy | Scan and commit again |
| verification failed | *Verify copies* found the copy differs from the original | Check the USB drive; it may be failing |
| could not set the file date on the copy | The drive does not allow file dates to be set | Use a drive formatted NTFS, exFAT or FAT32 |

**During a scan**, folders or files that can't be read are left out, and
**nothing inside an unreadable folder is copied in either direction**. (Without
this rule, a NAS folder that couldn't be read for a moment would look "missing",
and old copies from the USB drive would be copied into it.) They are listed in
a warning, with the full list saved to a `scan_problems_...txt` log together
with every orange file and the reason.

If the top folder itself can't be read, nothing at all is copied.

**Unexpected errors** (a bug) never close the window silently. A message is
shown and the details are written to `crash.log` in the log folder, with the
version number. Please include that file if you report a problem.

**Closing the window during a copy** finishes the files being copied (a few
seconds), then closes. Nothing is left half-written.

## 8. Logs and settings
| Location | Contents |
|---|---|
| `~/BackupChecker_logs/backup_YYYYMMDD_HHMMSS.txt` | One per Commit: version, computer, drive types, options, every file copied, where each older copy went, every skip and failure with its reason, the orange files left alone, and totals |
| `~/BackupChecker_logs/scan_problems_YYYYMMDD_HHMMSS.txt` | Items a scan couldn't read, links not followed, and every orange file with its reason |
| `~/BackupChecker_logs/crash.log` | Details of unexpected errors |
| `~/.backup_checker.json` | Last folders and options used |

`~` is your home folder: `C:\Users\<you>` on Windows, `/home/<you>` on Mint.

## 9. Troubleshooting
* **"Destination folder not found"**: the USB drive is not plugged in, or it got a different drive letter. Browse to it again.
* **Every file shows as newer by one hour**: tick *Ignore daylight-saving / time-zone shifts*.
* **Many files orange with `check: hours`**: a computer's clock or time zone is set differently from when the files were last copied. Fix the clock; if the files really are identical, copy one side over by hand.
* **Every file shows as different after copying to a new stick**: check the stick's clock format. FAT32 is handled. Some network drives round times differently, so report it with a log.
* **Mint program won't start**: make it executable (section 1). It needs Mint 21 or newer.
* **Upper/lower case**: Windows and USB sticks ignore case, Linux does not. On Mint, `Report.pdf` and `report.pdf` can both exist; they are marked orange (`check: case`) because a USB stick can hold only one. Rename one of them.
* **Leftover `.bk~….tmp` or `.bk_tmp` files**: these remain only if the program was closed or the computer stopped mid-copy. They are ignored by the scan and tidied up at the next Commit.

## 10. Limits
* Symbolic links and folder junctions are not followed (they are listed in the scan problems log).
* Files that are the same date but a different size are reported, never overwritten.
* Two files with the same date and size but different contents can't be told
  apart without reading every byte, so they count as the same. (Normal edits
  always change the date.)
* Deletions are passed on only with a sync record (see section 5). A renamed
  file counts as one deletion plus one new file.
* Third-party antivirus programs (Norton, Avast...) are not used for the
  virus check; their real-time protection still checks files as they are written.
* `_Recycle` folders grow over time; empty them by hand.
* Designed for up to a few hundred thousand files. A scan of 75,000 files takes
  under a second on a local disk, longer over a network.
* Each copy is forced onto the drive before the next step. This is what makes
  pulling the USB stick safe, but it makes copying many small files slower
  than a plain Explorer copy.

## 11. Building from source
The GitHub workflow (`.github/workflows/build.yml`) runs the tests on Windows
and Linux, then builds both programs with PyInstaller. The downloads are named
with the version, e.g. `BackupWindow-1.3.0`.

To build by hand:

**Windows:** install Python from python.org (tick *Add python.exe to PATH*),
then double-click `build_BackupWindow.bat`. The result is `BackupWindow.exe`.
To make a program that also runs on Windows 7, use Python **3.8.10** (the last
3.8 with a Windows installer); a newer Python builds a program that needs Windows 8.1 or newer.

**Mint:** run `bash build_BackupMint.sh`. The result is `BackupMint`.

**Run without building:** `python backup_app.py` (on Mint you need `sudo apt install python3-tk` first).
`python backup_app.py --version` prints the version.

**Tests** (all use made-up files in temporary folders; your real files are never touched):

| Command | What it does | Time |
|---|---|---|
| `python tests/test_engine.py` | 36 targeted tests: one per known way to lose or damage data, plus deletions, drive rotation and virus check | seconds |
| `python tests/stress_test.py quick` | Short random stress test (run by every GitHub build) | ~30 s |
| `python tests/stress_test.py` | Full stress test: 2,400 rounds of random changes with injected failures, 40 runs killed mid-copy, and a 75,000-file run | ~6 min |
| `python tests/stress_test.py usb E:\BackupTest` | Checks names, dates and case on a real USB stick. The folder must exist and be empty | seconds |
| `python tests/gui_smoke_test.py` | Opens the real window and clicks through Scan and Commit | seconds |

**Version number.** It is kept in one place, `version.py`. Change it there and
add a line to `CHANGELOG.md` whenever a new build is handed out
(1.3.0 → 1.3.1 for a bug fix, 1.4.0 for new features).

## 12. Files in this repository
| File | Purpose |
|---|---|
| `backup_app.py` | The window: layout, buttons, trees, background threads, logs |
| `backup_engine.py` | Scan, compare and copy logic, and error descriptions. Has no window code |
| `version.py` | The version number (one place only) |
| `virus_scan.py` | Virus check of incoming files (Defender / ClamAV) |
| `CHANGELOG.md` | What changed in each version |
| `tests/test_engine.py` | Targeted self-test of the engine, run on every build |
| `tests/stress_test.py` | Random and crash stress tests |
| `tests/gui_smoke_test.py` | Clicks through the real window |
| `build_BackupWindow.bat` | Builds the Windows program |
| `build_BackupMint.sh` | Builds the Mint program |
| `.github/workflows/build.yml` | Automatic test and build on GitHub |
| `docs/HOW_IT_WORKS.md` | Technical notes for anyone changing the code |
| `docs/REVIEW_1.2.0.md` | The safety review behind version 1.2.0: every weakness found and how it was fixed |
