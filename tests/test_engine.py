"""Quick self-test of the scan/compare/copy engine (run by the build)."""
import os, sys, tempfile, time
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import backup_engine as e


def write(path, text, age_days=0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    t = time.time() - age_days * 86400
    os.utime(path, (t, t))


with tempfile.TemporaryDirectory() as tmp:
    s, d = os.path.join(tmp, "src"), os.path.join(tmp, "dst")
    write(os.path.join(s, "A", "same.txt"), "one", 5)
    write(os.path.join(d, "A", "same.txt"), "one", 5)
    write(os.path.join(s, "A", "changed.txt"), "new")
    write(os.path.join(d, "A", "changed.txt"), "old", 2)
    write(os.path.join(s, "A", "usb.txt"), "old", 3)
    write(os.path.join(d, "A", "usb.txt"), "newer")
    write(os.path.join(s, "B", "onlysrc.txt"), "b")
    write(os.path.join(d, "C", "onlydst.txt"), "c")

    sf, _ = e.scan_tree(s)
    df, _ = e.scan_tree(d)
    st = e.compare(sf, df)
    j = os.path.join
    assert st[j("A", "same.txt")] == e.SAME
    assert st[j("A", "changed.txt")] == e.SRC_NEWER
    assert st[j("A", "usb.txt")] == e.DST_NEWER
    assert st[j("B", "onlysrc.txt")] == e.SRC_ONLY
    assert st[j("C", "onlydst.txt")] == e.DST_ONLY

    copied, _, errors = e.run_actions(e.build_actions(st, s, d))
    assert copied == 4 and not errors, errors
    assert open(j(d, "A", "_Recycle", "changed.txt")).read() == "old"
    assert open(j(s, "A", "_Recycle", "usb.txt")).read() == "old"

    sf, _ = e.scan_tree(s)
    df, _ = e.scan_tree(d)
    assert set(e.compare(sf, df).values()) == {e.SAME}

print("engine self-test passed")
