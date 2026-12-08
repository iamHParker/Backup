"""
Smoke test of the window (backup_app.py) on made-up folders.

    python tests/gui_smoke_test.py          (on Linux without a screen:
                                             xvfb-run python tests/gui_smoke_test.py)

It opens the real window, fills in the two folders, presses Scan and
Commit the way a person would (answering every question box with "yes"),
waits for the copy, and checks the result.  It also checks the version
number is in the title and closes the window in the middle of a copy.
"""
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
os.environ["HOME"] = tempfile.mkdtemp(prefix="bk_home_")       # keep logs/settings out of the real home
os.environ["USERPROFILE"] = os.environ["HOME"]

import tkinter as tk  # noqa: E402
from tkinter import messagebox  # noqa: E402
import backup_app as app  # noqa: E402
import backup_engine as eng  # noqa: E402
import virus_scan as vs  # noqa: E402
import shutil  # noqa: E402

EICAR = (r"X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*")
CLAM = shutil.which("clamscan") and not eng.IS_WINDOWS

asked = []


def answer(kind):
    def f(title, msg, **kw):
        asked.append((kind, msg))
        return True
    return f


for name in ("showinfo", "showwarning", "showerror"):
    setattr(messagebox, name, answer(name))
for name in ("askyesno", "askokcancel"):
    setattr(messagebox, name, answer(name))


def pump(root, cond, timeout=60):
    t0 = time.time()
    while not cond():
        root.update()
        time.sleep(0.01)
        if time.time() - t0 > timeout:
            raise AssertionError("timed out")


def put(path, text, age=0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    t = time.time() - age
    os.utime(path, (t, t))


def main():
    tmp = tempfile.mkdtemp(prefix="bk_gui_")
    s, d = os.path.join(tmp, "src"), os.path.join(tmp, "dst")
    for i in range(300):
        put(os.path.join(s, f"Job{i % 7}", f"calc {i}.txt"), f"source {i}" * 50, 1000)
    put(os.path.join(s, "Job0", "Report.pdf"), "new", 10)
    put(os.path.join(d, "job0", "report.pdf"), "old", 5000)
    put(os.path.join(d, "usb_only", "note.txt"), "from usb", 100)
    if not eng.IS_WINDOWS:
        put(os.path.join(s, "Clash.txt"), "a")
        put(os.path.join(s, "clash.txt"), "b")

    if CLAM:
        # a private one-line virus list that recognises the harmless EICAR test file
        import hashlib
        db = os.path.join(tmp, "test.hdb")
        with open(db, "w") as f:
            f.write(f"{hashlib.md5(EICAR.encode()).hexdigest()}:{len(EICAR)}:EICAR-Test-File\n")
        vs.CLAMSCAN_EXTRA[:] = ["-d", db]
        print("  (using ClamAV with a test virus list)")
    else:
        vs.find_scanner = lambda: None          # no scanner: the user is asked
        vs.install_command = lambda: None

    root = tk.Tk()
    a = app.App(root)
    assert app.APP_VERSION in root.title(), root.title()
    print("  ok - version in title:", root.title())
    a.src_var.set(s)
    a.dst_var.set(d)

    a.start_scan()
    pump(root, lambda: a.entries and not a.busy)
    c = eng.count_statuses(a.entries)
    print("  ok - scan:", a.status.cget("text"))
    assert c[eng.SRC_ONLY] == 300 and c[eng.SRC_NEWER] == 1 and c[eng.DST_ONLY] == 1, c
    if not eng.IS_WINDOWS:
        assert c[eng.NAME_CLASH] == 2 and any("attention" in m for k, m in asked), asked
        print("  ok - case clash reported to the user")
    assert str(a.btn_commit.cget("state")) == "normal"

    # select an orange row: an explanation appears
    if not eng.IS_WINDOWS:
        iid = next(i for i, r in a.iids.items() if a.entries[r].status == eng.NAME_CLASH)
        a.src_tree.selection_set(iid)
        root.update()
        assert "upper/lower case" in a.detail.cget("text"), a.detail.cget("text")
        print("  ok - orange row explained:", a.detail.cget("text")[:70], "...")

    asked.clear()
    a.start_commit()
    pump(root, lambda: any(m.startswith("Copied") for k, m in asked) and not a.busy)
    done = [m for k, m in asked if m.startswith("Copied")][-1]
    print("  ok - commit:", done.splitlines()[0])
    assert "Copied 302 files" in done, done
    pump(root, lambda: not a.busy)                        # automatic re-scan
    c = eng.count_statuses(a.entries)
    assert c.get(eng.SRC_ONLY, 0) == 0 and c.get(eng.SRC_NEWER, 0) == 0, c
    with open(os.path.join(d, "job0", "report.pdf")) as f:
        assert f.read() == "new"
    assert os.path.exists(os.path.join(d, "job0", "_Recycle", "report.pdf"))
    logs = sorted(os.listdir(app.LOG_DIR))
    backup_log = [x for x in logs if x.startswith("backup_")][-1]
    with open(os.path.join(app.LOG_DIR, backup_log), encoding="utf-8") as f:
        text = f.read()
    assert f"{app.APP_TITLE} {app.APP_VERSION}" in text.splitlines()[0]
    print("  ok - log written with version:", text.splitlines()[0])
    assert os.path.exists(os.path.join(d, eng.SYNC_FILE))
    print("  ok - sync record saved on the USB folder")

    # a file deleted from the source is recognised and its USB copy recycled
    os.remove(os.path.join(s, "Job1", "calc 1.txt"))
    if CLAM:
        put(os.path.join(d, "usb_only", "infected.com"), EICAR, 50)
    a.start_scan()
    pump(root, lambda: not a.busy)
    st = a.entries[os.path.join("Job1", "calc 1.txt")].status
    assert st == eng.DELETED_ON_SRC, st
    asked.clear()
    a.start_commit()
    pump(root, lambda: any(m.startswith("Copied") or "virus" in m for k, m in asked if k != "askokcancel") and not a.busy)
    pump(root, lambda: not a.busy)
    assert not os.path.exists(os.path.join(d, "Job1", "calc 1.txt"))
    assert os.path.exists(os.path.join(d, "Job1", "_Recycle", "calc 1.txt"))
    assert not os.path.exists(os.path.join(s, "Job1", "calc 1.txt")), "deleted file came back"
    print("  ok - deletion passed on: USB copy moved to _Recycle, not copied back")
    if CLAM:
        assert not os.path.exists(os.path.join(s, "usb_only", "infected.com")), "virus copied in!"
        assert any("VIRUS FOUND" in m for k, m in asked), asked
        print("  ok - test virus on the USB was found and NOT copied to the source")

    # close the window during a copy: must finish cleanly, no temp files
    for i in range(2000):
        put(os.path.join(s, "More", f"m{i}.txt"), "x" * 2000)
    a.start_scan()
    pump(root, lambda: not a.busy)
    asked.clear()
    a.start_commit()
    pump(root, lambda: a.progress.cget("value") > 50)
    a.on_close()
    t0 = time.time()
    try:
        while time.time() - t0 < 60:
            root.update()
            time.sleep(0.01)
    except tk.TclError:
        pass                                              # window destroyed: closed cleanly
    left = [f for dp, dn, fn in os.walk(d) for f in fn if eng.is_temp_name(f)]
    assert not left, left
    print("  ok - closed during a copy: finished cleanly, no temporary files")
    print("GUI SMOKE TEST PASSED")


if __name__ == "__main__":
    main()
