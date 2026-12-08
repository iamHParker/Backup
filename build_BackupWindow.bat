@echo off
REM ---------------------------------------------------------------
REM  Builds BackupWindow.exe from backup_app.py + backup_engine.py
REM  Put this file in the same folder as the two .py files and
REM  double-click it.  Python is needed only for this one-time build;
REM  the finished BackupWindow.exe runs without Python.
REM ---------------------------------------------------------------
cd /d "%~dp0"
where py >nul 2>nul
if errorlevel 1 (
  echo Python was not found.
  echo Install it once from https://www.python.org/downloads/windows/
  echo and tick "Add python.exe to PATH" during setup, then run this again.
  pause
  exit /b 1
)
py -m venv buildenv
call buildenv\Scripts\activate.bat
python -m pip install --upgrade pip pyinstaller
pyinstaller --onefile --windowed --name BackupWindow backup_app.py
call buildenv\Scripts\deactivate.bat
copy /y dist\BackupWindow.exe . >nul
echo.
echo Done.  BackupWindow.exe is in this folder.
pause
