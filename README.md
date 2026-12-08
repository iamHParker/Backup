# Backup

Program to sync files from local storage (or a NAS) to removable storage,
copying the newer file in each direction and placing the older copy in a
recycle folder.

**Backup Checker** runs on Windows (`BackupWindow.exe`) and Linux Mint
(`BackupMint`). It compares a source folder with a folder on a USB drive and
shows both trees side by side, so you can see what is missing or out of date
before anything is copied. Then it copies only what changed, in both directions.

Licensed under the GNU GPL v3 (see `LICENSE`).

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
| Show differences only | On (default): show only files that need copying. Off: show every file. |
| Include hidden and system files | Off (default): hidden and system files are left out. See section 6. |
| Ignore 1-hour daylight-saving shift | On (default): see section 4. |
| Open log folder | Opens the folder holding the log files. |

**Colours in the trees**

| Colour | Meaning | Action column |
|---|---|---|
| Red | Missing on one side. The other side shows the name in grey with "(missing)". | `copy →` or `← copy` |
| Blue | The source copy is newer. | `newer →` |
| Purple | The USB copy is newer. | `← newer` |
| Orange | Same date but different size. It is left alone because it can't be told which copy is right. | `check by hand` |
| Black | Identical. Shown only when *Show differences only* is off. | |

Folders containing differences are red and show how many files inside them
need copying. Selecting or opening a folder on one side does the same on the other.

## 4. How files are compared
A file is matched by its path relative to the chosen folder. Two copies are
the **same** when their sizes match and their modified dates are within
**2 seconds**. USB drives formatted FAT32 or exFAT store times rounded to
2 seconds, so a smaller tolerance would report false changes.

**Daylight-saving shift.** FAT32 drives store local time. After a daylight
saving change, every file on a FAT32 stick can appear exactly one hour off.
With the option on (default), a difference of exactly 1 hour (± 2 s) counts as
the same. Turn it off if you edit files and back them up within the same hour.

Contents are not compared byte by byte. Date and size catch normal edits and
keep a scan of 100,000 files to about a second.

## 5. What Commit does
* **Missing on one side:** the file is copied to the other side, creating folders as needed.
* **Newer on one side:** the newer copy replaces the older one, in either direction.
* **Older copies are never lost.** Before a file is replaced, the older copy is moved
  into a `_Recycle` folder inside the same directory, e.g.
  `E:\Projects\Job12\calc.xlsx` goes to `E:\Projects\Job12\_Recycle\calc.xlsx`.
  If `_Recycle` already holds a file of that name, a date and time are added
  (`calc_20261208_053000.xlsx`) so earlier versions are kept too.
* **Nothing is deleted.** A file deleted from one side is copied back from the
  other side the next time you commit. To remove a file for good, delete it on both sides.
* Copies keep their original modified dates.
* Four files are copied at a time, which is much faster for many small files on a NAS or USB drive.
* After the copy, the folders are scanned again so the trees show the new state.

**Safe copying.** Each file is first written under a temporary name
(`name.bk_tmp`). It is checked to be the same size as the original, and only
then renamed into place. If the USB drive is pulled out, or the power fails,
the real file is either the complete old version or the complete new one, never
a broken half-copy. If the rename fails, the older copy is moved back out of `_Recycle`.

`_Recycle` folders are never scanned or copied. Empty them by hand when you are
sure you don't need the older versions.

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
`.DS_Store`, `.Trashes`, `.fseventsd`, `.Spotlight-V100`, and leftover `*.bk_tmp` files.

## 7. Errors and how they are handled
**A problem with one file never stops the whole job.** The file is skipped and
the reason is recorded in plain words, and the next file is copied. The
original of a skipped file is always left untouched.

| Message | Usual cause | What to do |
|---|---|---|
| file is in use or locked by another program | The file is open (Excel, AutoCAD, Revit...) or a system file | Close the program and run Scan / Commit again |
| access denied (locked, read-only or no permission) | No permission on that folder or file | Check permissions, or skip it |
| not enough free space on the drive | Target drive is full | Free some space. **The run stops** |
| drive or network location is not available | USB unplugged, NAS disconnected or asleep | Reconnect it. **The run stops** |
| path or file name is too long | Very deep folders | Long paths are supported on Windows. If this still appears, shorten the folder names |
| file is too large for this drive | A file over 4 GB on a FAT32 USB stick | Reformat the stick as exFAT or NTFS |
| file disappeared before it could be copied | Deleted or renamed after the scan | Scan again |
| copy is N bytes but source is M bytes | The file changed while it was being copied | Scan and commit again |

**Before copying**, the program also checks:
* both folders exist and neither is inside the other
* the folders haven't been changed since the scan (otherwise it asks you to Scan again)
* each target drive has enough free space (it warns you and lets you decide)

**During a scan**, folders or files that can't be read are left out and
listed in a warning, with the full list saved to a `scan_problems_...txt` log.

**Unexpected errors** (a bug) never close the window silently. A message is
shown and the details are written to `crash.log` in the log folder. Please
include that file if you report a problem.

## 8. Logs and settings
| Location | Contents |
|---|---|
| `~/BackupChecker_logs/backup_YYYYMMDD_HHMMSS.txt` | One per Commit: every file copied, where each older copy went, every failure and its reason, and totals |
| `~/BackupChecker_logs/scan_problems_YYYYMMDD_HHMMSS.txt` | Items a scan couldn't read |
| `~/BackupChecker_logs/crash.log` | Details of unexpected errors |
| `~/.backup_checker.json` | Last folders and options used |

`~` is your home folder: `C:\Users\<you>` on Windows, `/home/<you>` on Mint.

## 9. Troubleshooting
* **"Destination folder not found"**: the USB drive is not plugged in, or it got a different drive letter. Browse to it again.
* **Every file shows as newer by one hour**: tick *Ignore 1-hour daylight-saving shift*.
* **Every file shows as different after copying to a new stick**: check the stick's clock format. FAT32 is handled. Some network drives round times differently, so report it with a log.
* **Mint program won't start**: make it executable (section 1). It needs Mint 21 or newer.
* **Upper/lower case**: Windows and USB sticks ignore case, Linux does not. On Mint, `Report.pdf` and `report.pdf` are two different files.
* **Leftover `.bk_tmp` files**: these remain only if the program was closed or the computer stopped mid-copy. They are ignored and safe to delete.

## 10. Limits
* Symbolic links and shortcuts to folders are not followed.
* Files that are the same date but a different size are reported, never overwritten.
* Deletions are not synchronised (by design, see section 5).
* Designed for up to a few hundred thousand files. A scan of 100,000 files takes about a second on a local disk, longer over a network.

## 11. Building from source
The GitHub workflow (`.github/workflows/build.yml`) runs the engine
self-test on Windows and Linux, then builds both programs with PyInstaller.
To build by hand:

**Windows:** install Python 3.10+ from python.org (tick *Add python.exe to PATH*),
then double-click `build_BackupWindow.bat`. The result is `BackupWindow.exe`.

**Mint:** run `bash build_BackupMint.sh`. The result is `BackupMint`.

**Run without building:** `python backup_app.py` (on Mint you need `sudo apt install python3-tk` first).

**Self-test:** `python tests/test_engine.py`.

## 12. Files in this repository
| File | Purpose |
|---|---|
| `backup_app.py` | The window: layout, buttons, trees, background threads, logs |
| `backup_engine.py` | Scan, compare and copy logic, and error descriptions. Has no window code |
| `tests/test_engine.py` | Self-test of the engine, run on every build |
| `build_BackupWindow.bat` | Builds the Windows program |
| `build_BackupMint.sh` | Builds the Mint program |
| `.github/workflows/build.yml` | Automatic build on GitHub |
| `docs/HOW_IT_WORKS.md` | Technical notes for anyone changing the code |
