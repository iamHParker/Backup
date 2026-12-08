"""
virus_scan.py - check files coming FROM the USB drive before they are copied
into the source folder.

Files going the other way (source -> USB) are not scanned: they are already
on your computer, where your normal antivirus watches them.

Scanners used
-------------
Windows   Microsoft Defender's command-line scanner, MpCmdRun.exe.  It comes
          with Windows 8, 10 and 11.  On Windows 7 it comes with Microsoft
          Security Essentials (the free Microsoft antivirus for Windows 7).
          Each folder holding incoming files is scanned once; only if
          something is found are its files scanned one by one, to find out
          which.
Mint      ClamAV's "clamscan".  If it is not installed, the program offers to
          install it (it asks for your password, then runs apt).  All
          incoming files are scanned in one go, because ClamAV takes 10-30
          seconds to load its virus list each time it starts.

Result for each file: clean, infected (with the virus name), or could not
be checked.  Infected files and files that could not be checked are NOT
copied; they are left where they are on the USB drive and listed.
"""

import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile

IS_WINDOWS = sys.platform.startswith("win")
CLAMSCAN_EXTRA = []          # extra clamscan arguments (used by the tests)
CLAM_DB_DIRS = ["/var/lib/clamav"]

# Hide the black console window when running MpCmdRun from the window program
_NO_WINDOW = 0x08000000 if IS_WINDOWS else 0


class Scanner:
    """A virus scanner found on this computer.

    kind     "defender" or "clamav"
    path     the scanner program
    ready    True if it can scan now (ClamAV also needs its virus list)
    problem  why it is not ready, in plain words
    """

    def __init__(self, kind, path, ready=True, problem=""):
        self.kind, self.path, self.ready, self.problem = kind, path, ready, problem

    @property
    def name(self):
        return "Microsoft Defender" if self.kind == "defender" else "ClamAV"

    def __repr__(self):
        return f"Scanner({self.kind}, {self.path}, ready={self.ready})"


class ScanReport:
    """infected {path: virus name};  failed {path: reason};  clean count."""

    def __init__(self):
        self.infected = {}
        self.failed = {}
        self.clean = 0


# --------------------------------------------------------------- finding
def _defender_candidates():
    env = os.environ
    pf = env.get("ProgramFiles", r"C:\Program Files")
    pd = env.get("ProgramData", r"C:\ProgramData")
    plat = sorted(glob.glob(os.path.join(pd, "Microsoft", "Windows Defender", "Platform", "*",
                                         "MpCmdRun.exe")), reverse=True)
    return plat + [os.path.join(pf, "Windows Defender", "MpCmdRun.exe"),
                   os.path.join(pf, "Microsoft Security Client", "MpCmdRun.exe"),
                   os.path.join(pf, "Microsoft Security Client", "Antimalware", "MpCmdRun.exe")]


def _clam_db_present():
    for d in CLAM_DB_DIRS:
        for pat in ("*.cvd", "*.cld"):
            if glob.glob(os.path.join(d, pat)):
                return True
    return False


def find_scanner():
    """Return a Scanner, or None if no scanner is installed."""
    if IS_WINDOWS:
        for p in _defender_candidates():
            if os.path.isfile(p):
                return Scanner("defender", p)
        return None
    p = shutil.which("clamscan")
    if not p:
        return None
    if not CLAMSCAN_EXTRA and not _clam_db_present():
        return Scanner("clamav", p, False, "ClamAV is installed but its virus list has not "
                                           "been downloaded yet")
    return Scanner("clamav", p)


# -------------------------------------------------- installing (Mint only)
def install_command():
    """Command that installs ClamAV and downloads its virus list, asking for
    the password in a window (pkexec).  None if pkexec is not available."""
    if IS_WINDOWS or not shutil.which("pkexec"):
        return None
    script = ("apt-get update && apt-get install -y clamav clamav-freshclam && "
              "(systemctl stop clamav-freshclam 2>/dev/null; freshclam; "
              "systemctl start clamav-freshclam 2>/dev/null; true)")
    return ["pkexec", "sh", "-c", script]


def update_command():
    """Command that downloads the ClamAV virus list (asks for the password)."""
    if IS_WINDOWS or not shutil.which("pkexec"):
        return None
    script = ("(systemctl stop clamav-freshclam 2>/dev/null; freshclam; "
              "systemctl start clamav-freshclam 2>/dev/null; true)")
    return ["pkexec", "sh", "-c", script]


MANUAL_INSTALL = "sudo apt install clamav clamav-freshclam"


def run_command(cmd, timeout=1800):
    """Run an install/update command.  Returns (ok, output text)."""
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        out = (r.stdout or "") + (r.stderr or "")
        return r.returncode == 0, out[-3000:]
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)


# --------------------------------------------------------------- scanning
def _run(cmd, timeout):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                          creationflags=_NO_WINDOW, errors="replace")


_CLAM_LINE = re.compile(r"^(.*): (.+) (FOUND|ERROR)$")


def _scan_clamav(scanner, paths, report, cancel):
    listfile = tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8",
                                           errors="surrogateescape")
    try:
        for p in paths:
            listfile.write(p + "\n")
        listfile.close()
        cmd = [scanner.path, "--no-summary", "--infected", "--stdout", "-f", listfile.name] \
            + CLAMSCAN_EXTRA
        try:
            r = _run(cmd, timeout=6 * 3600)
        except (OSError, subprocess.SubprocessError) as e:
            for p in paths:
                report.failed[p] = f"virus scanner could not run ({e})"
            return
        wanted = set(paths)
        for line in ((r.stdout or "") + "\n" + (r.stderr or "")).splitlines():
            line = line.strip()
            if line.startswith("WARNING: "):
                line = line[9:]
            m = _CLAM_LINE.match(line)
            if m and m.group(1) in wanted:
                p, what, kind = m.groups()
                if kind == "FOUND":
                    report.infected[p] = what
                elif p not in report.infected:
                    report.failed[p] = f"could not be checked for viruses ({what})"
                continue
            # other messages about a file, e.g. "path: No such file or directory"
            head, sep, tail = line.rpartition(": ")
            if sep and head in wanted and head not in report.infected:
                report.failed[head] = f"could not be checked for viruses ({tail})"
        if r.returncode not in (0, 1):
            # 2 = some error.  Anything not explicitly reported is treated as
            # "could not be checked" unless the scan clearly covered it.
            if not report.infected and not report.failed:
                msg = (r.stderr or r.stdout or "").strip().splitlines()
                msg = msg[-1] if msg else f"exit code {r.returncode}"
                for p in paths:
                    report.failed[p] = f"virus scanner failed ({msg})"
        report.clean = len(paths) - len(report.infected) - len(report.failed)
    finally:
        try:
            os.remove(listfile.name)
        except OSError:
            pass


def _defender_scan_one(scanner, target):
    """0 = clean, 2 = threat found, anything else = error."""
    cmd = [scanner.path, "-Scan", "-ScanType", "3", "-File", target, "-DisableRemediation"]
    r = _run(cmd, timeout=3600)
    threat = ""
    for line in (r.stdout or "").splitlines():
        if "Threat" in line and ":" in line:
            threat = line.split(":", 1)[1].strip() or threat
    return r.returncode, threat


def _scan_defender(scanner, paths, report, cancel, progress):
    by_dir = {}
    for p in paths:
        by_dir.setdefault(os.path.dirname(p), []).append(p)
    done = 0
    for folder, files in by_dir.items():
        if cancel and cancel():
            for p in files:
                report.failed[p] = "virus check cancelled"
            continue
        try:
            rc, _ = _defender_scan_one(scanner, folder)
        except (OSError, subprocess.SubprocessError):
            rc = -1
        if rc == 0:
            # Note: a folder scan also looks at files that are not being copied;
            # that only costs time.
            report.clean += len(files)
        else:
            for p in files:                     # find out exactly which file
                try:
                    rc1, threat = _defender_scan_one(scanner, p)
                except (OSError, subprocess.SubprocessError) as e:
                    rc1, threat = -1, str(e)
                if rc1 == 0:
                    report.clean += 1
                elif rc1 == 2:
                    report.infected[p] = threat or "threat found by Microsoft Defender"
                else:
                    report.failed[p] = f"could not be checked for viruses (Defender code {rc1})"
        done += len(files)
        if progress:
            progress(done, len(paths))


def scan_files(scanner, paths, progress=None, cancel=None):
    """Scan the given files.  Returns a ScanReport."""
    report = ScanReport()
    paths = list(paths)
    if not paths:
        return report
    if scanner.kind == "clamav":
        _scan_clamav(scanner, paths, report, cancel)
    else:
        _scan_defender(scanner, paths, report, cancel, progress)
    return report
