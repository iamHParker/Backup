"""
Self-test of the scan / compare / copy engine.

Run with:  python tests/test_engine.py
The GitHub build runs this on Windows and Linux before building, so a
broken engine never produces a downloadable program.
"""
import os
import stat
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import backup_engine as e

j = os.path.join


def write(path, text, age_days=0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    t = time.time() - age_days * 86400
    os.utime(path, (t, t))


def make_hidden(path):
    """Hide a file the Windows way (on Linux the leading dot does it)."""
    if e.IS_WINDOWS:
        subprocess.run(["attrib", "+h", path], check=True)


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("  ok -", msg)


with tempfile.TemporaryDirectory() as tmp:
    s, d = j(tmp, "src"), j(tmp, "dst")
    write(j(s, "A", "same.txt"), "one", 5)
    write(j(d, "A", "same.txt"), "one", 5)
    write(j(s, "A", "changed.txt"), "new")
    write(j(d, "A", "changed.txt"), "old", 2)
    write(j(s, "A", "usb.txt"), "old", 3)
    write(j(d, "A", "usb.txt"), "newer")
    write(j(s, "B", "onlysrc.txt"), "b")
    write(j(d, "C", "onlydst.txt"), "c")
    write(j(s, "B", ".hidden.txt"), "secret")
    make_hidden(j(s, "B", ".hidden.txt"))
    write(j(s, "A", "readonly.txt"), "new")            # destination copy is read-only
    write(j(d, "A", "readonly.txt"), "old", 2)
    os.chmod(j(d, "A", "readonly.txt"), stat.S_IREAD)
    write(j(s, "B", "left.bk_tmp"), "leftover")        # leftover temp files are ignored

    print("scan:")
    sf, err, hidden = e.scan_tree(s)
    df, err2, _ = e.scan_tree(d)
    check(not err and not err2, "no scan errors")
    check(hidden == 1 and j("B", ".hidden.txt") not in sf, "hidden file skipped by default")
    check(j("B", "left.bk_tmp") not in sf, "temporary .bk_tmp files ignored")
    sf_all, _, hidden_all = e.scan_tree(s, include_hidden=True)
    check(hidden_all == 0 and j("B", ".hidden.txt") in sf_all, "hidden file included when asked")
    missing, merr, _ = e.scan_tree(j(tmp, "no_such_folder"))
    check(not missing and len(merr) == 1, "missing folder reported, not crashed")

    print("compare:")
    st = e.compare(sf, df)
    check(st[j("A", "same.txt")] == e.SAME, "same file")
    check(st[j("A", "changed.txt")] == e.SRC_NEWER, "newer on source")
    check(st[j("A", "usb.txt")] == e.DST_NEWER, "newer on USB")
    check(st[j("B", "onlysrc.txt")] == e.SRC_ONLY, "missing on USB")
    check(st[j("C", "onlydst.txt")] == e.DST_ONLY, "missing on source")
    check(e.compare({"x": (1, 1000.0)}, {"x": (1, 1000.0 + 3600)})["x"] == e.SAME,
          "1-hour daylight-saving shift ignored")
    check(e.compare({"x": (1, 1000.0)}, {"x": (1, 1000.0 + 3600)}, allow_dst=False)["x"] == e.DST_NEWER,
          "1-hour shift counted when option is off")
    check(e.compare({"x": (1, 1000.0)}, {"x": (2, 1001.0)})["x"] == e.CONFLICT,
          "same date, different size flagged")

    print("copy:")
    actions = e.build_actions(st, s, d)
    # add a job whose source has vanished, to prove the run carries on
    actions.append((j(s, "gone.txt"), j(d, "gone.txt"), False, "gone.txt"))
    copied, _, errors, stopped = e.run_actions(actions)
    check(copied == 5, f"5 files copied (got {copied})")
    check(len(errors) == 1 and "gone.txt" in errors[0], "vanished file reported, run continued")
    check(stopped is None, "run not stopped early")
    check(open(j(d, "A", "_Recycle", "changed.txt")).read() == "old", "older USB copy in _Recycle")
    check(open(j(s, "A", "_Recycle", "usb.txt")).read() == "old", "older source copy in _Recycle")
    check(open(j(d, "A", "readonly.txt")).read() == "new", "read-only file replaced")
    check(not os.path.exists(j(d, "gone.txt.bk_tmp")), "no temp file left behind")

    print("recycle name clash:")
    write(j(s, "A", "changed.txt"), "newest")
    os.utime(j(s, "A", "changed.txt"), (time.time() + 100, time.time() + 100))
    e.run_actions(e.build_actions(e.compare(e.scan_tree(s)[0], e.scan_tree(d)[0]), s, d))
    names = os.listdir(j(d, "A", "_Recycle"))
    check(len([n for n in names if n.startswith("changed")]) == 2, "second old copy kept with date stamp")

    print("re-scan:")
    sf, _, _ = e.scan_tree(s)
    df, _, _ = e.scan_tree(d)
    check(set(e.compare(sf, df).values()) == {e.SAME}, "everything matches after copy")

print("\nengine self-test passed")
