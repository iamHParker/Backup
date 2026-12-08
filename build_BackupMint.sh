#!/bin/bash
# Rebuilds BackupMint from backup_app.py + backup_engine.py on Linux Mint.
# Only needed if you change the code; a ready-built BackupMint is supplied.
# Run from this folder:   bash build_BackupMint.sh
set -e
cd "$(dirname "$0")"
sudo apt install -y python3-tk python3-venv
python3 -m venv buildenv
./buildenv/bin/pip install --upgrade pip pyinstaller
./buildenv/bin/pyinstaller --onefile --windowed --name BackupMint backup_app.py
cp dist/BackupMint . && chmod +x BackupMint
echo "Done.  ./BackupMint is ready."
