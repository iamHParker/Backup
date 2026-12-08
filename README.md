# Backup
Program to sync from local storage files to removable storage files, copy the newer in each direction, place in the recycle folder the older copy.


Compares a source folder (local disk or mapped NAS drive) with a USB drive,
shows both trees side by side, and copies only what changed, in both directions.

## Files
| File | What it is |
|---|---|
| `BackupMint` | Ready-to-run program for Linux Mint 22 |
| `build_BackupWindow.bat` | Double-click on Windows to make `BackupWindow.exe` (one time) |
| `build_BackupMint.sh` | Rebuilds `BackupMint` if the code is changed |
| `backup_app.py` | The window |
| `backup_engine.py` | Scan, compare and copy logic |

## Using it
1. Pick the **Source** (e.g. `Z:\Projects` or `/home/homer/Projects`) and the
   **Destination** on the USB drive (e.g. `E:\Projects` or `/media/homer/USB/Projects`).
2. Press **Scan**. Nothing is changed. Both trees show only the differences
   (untick *Show differences only* to see every file).
   * Red = missing on one side, blue = newer on source, purple = newer on USB,
     orange = same date but different size (left alone, check by hand).
   * Selecting or opening a folder on one side does the same on the other.
3. Press **Commit (copy)** and confirm. Newer files overwrite older ones; each
   older copy is moved to a `_Recycle` folder in its own directory first.
   Nothing is ever deleted. The trees rescan when the copy finishes.
4. Each commit writes a log to `BackupChecker_logs` in your home folder.

## Rules
* "Changed" means the modified date or the size differs. Dates within 2 s are
  treated as equal (USB sticks round to 2 s), and an exact 1-hour gap is ignored
  by default (FAT32 daylight-saving shift).
* A file on only one side is copied to the other side.
* `_Recycle`, `$RECYCLE.BIN`, `System Volume Information`, `Thumbs.db` and
  `desktop.ini` are skipped.
* Copies keep their original dates, are written to a temporary name first, and
  run four at a time for speed on NAS and USB drives.
* The last folders used are remembered in `~/.backup_checker.json`.

## First run on Mint
Make it executable once: right-click `BackupMint` > Properties > Permissions >
"Allow executing file as program", or run `chmod +x BackupMint`.

## Downloading the ready-built programs
Every push to GitHub builds both programs automatically. Open the
**Actions** tab, click the latest **Build executables** run, and download
`BackupWindow` and `BackupMint` from the **Artifacts** section at the bottom.
Each download is a .zip holding the program.
