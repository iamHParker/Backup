"""
Self-test of the scan / compare / copy engine.

Run with:  python tests/test_engine.py
The GitHub build runs this on Windows and Linux before building, so a
broken engine never produces a downloadable program.

Every test builds its own small folder trees in a temporary folder that is
deleted afterwards.  No real files are ever touched.  Each test targets one
specific way data could be lost or damaged.
"""
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import backup_engine as e  # noqa: E402

j = os.path.join
IS_WIN = e.IS_WINDOWS
NOW = time.time()


# ---------------------------------------------------------------- helpers
def write(path, text, age_days=0.0, mtime=None):
    path = e.long_path(path)          # test paths can be over 260 characters on Windows
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    t = mtime if mtime is not None else NOW - age_days * 86400
    os.utime(path, (t, t))


def read(path):
    with open(e.long_path(path), encoding="utf-8") as f:
        return f.read()


def make_hidden(path):
    """Hide a file the Windows way (on Linux the leading dot does it)."""
    if IS_WIN:
        subprocess.run(["attrib", "+h", path], check=True)


def scan_both(s, d, hidden=False):
    return e.scan_tree(s, include_hidden=hidden), e.scan_tree(d, include_hidden=hidden)


def plan(s, d, allow_dst=True, drives=True):
    ss, ds = scan_both(s, d)
    sd = e.probe_drive(s) if drives else None
    dd = e.probe_drive(d) if drives else None
    ent = e.compare(ss, ds, allow_dst, sd, dd)
    return ss, ds, ent, e.build_actions(ent, ss, ds)


def sync(s, d, **kw):
    ss, ds, ent, acts = plan(s, d)
    return ent, e.run_actions(acts, **kw)


def statuses(ent):
    return {k: v.status for k, v in ent.items()}


def fake_scan(root, files):
    r = e.ScanResult(root)
    r.files = dict(files)
    return r


def all_files(root):
    out = []
    for dp, dn, fn in os.walk(root):
        for f in fn:
            out.append(os.path.relpath(j(dp, f), root))
    return sorted(out)


def check(cond, msg):
    if not cond:
        raise AssertionError(msg)
    print("    ok -", msg)


TESTS = []


def test(fn):
    TESTS.append(fn)
    return fn


class patched:
    """Temporarily replace an attribute (used to simulate failures)."""

    def __init__(self, obj, name, value):
        self.obj, self.name, self.value = obj, name, value

    def __enter__(self):
        self.old = getattr(self.obj, self.name)
        setattr(self.obj, self.name, self.value)

    def __exit__(self, *a):
        setattr(self.obj, self.name, self.old)


# ------------------------------------------------------------------ tests
@test
def basic_two_way(tmp):
    s, d = j(tmp, "src"), j(tmp, "dst")
    write(j(s, "A", "same.txt"), "one", 5)
    write(j(d, "A", "same.txt"), "one", 5)
    write(j(s, "A", "changed.txt"), "new")
    write(j(d, "A", "changed.txt"), "old", 2)
    write(j(s, "A", "usb.txt"), "old", 3)
    write(j(d, "A", "usb.txt"), "newer")
    write(j(s, "B", "onlysrc.txt"), "b")
    write(j(d, "C", "onlydst.txt"), "c")
    ent, res = sync(s, d)
    st = statuses(ent)
    check(st[j("A", "same.txt")] == e.SAME, "same file")
    check(st[j("A", "changed.txt")] == e.SRC_NEWER, "newer on source")
    check(st[j("A", "usb.txt")] == e.DST_NEWER, "newer on USB")
    check(st[j("B", "onlysrc.txt")] == e.SRC_ONLY, "missing on USB")
    check(st[j("C", "onlydst.txt")] == e.DST_ONLY, "missing on source")
    check(res.copied == 4 and not res.errors and not res.skipped, f"4 copied ({res.copied})")
    check(read(j(d, "A", "_Recycle", "changed.txt")) == "old", "older USB copy in _Recycle")
    check(read(j(s, "A", "_Recycle", "usb.txt")) == "old", "older source copy in _Recycle")
    check(abs(os.stat(j(d, "B", "onlysrc.txt")).st_mtime - os.stat(j(s, "B", "onlysrc.txt")).st_mtime) < 0.01,
          "copy keeps the modified date")
    _, _, ent2, acts2 = plan(s, d)
    check(set(statuses(ent2).values()) == {e.SAME} and not acts2, "second run: nothing to do")


@test
def every_old_version_kept(tmp):
    s, d = j(tmp, "src"), j(tmp, "dst")
    write(j(d, "f.txt"), "v0", mtime=NOW - 1000)
    for i in range(1, 21):
        write(j(s, "f.txt"), f"v{i}", mtime=NOW - 1000 + i * 10)
        ent, res = sync(s, d)
        assert res.copied == 1, (i, res.errors, res.skipped)
    kept = sorted(read(j(d, "_Recycle", n)) for n in os.listdir(j(d, "_Recycle")))
    check(kept == sorted(f"v{i}" for i in range(0, 20)), "20 overwrites in a row: all 20 older versions kept")
    check(read(j(d, "f.txt")) == "v20", "latest version in place")


@test
def case_clash_on_one_side(tmp):
    if IS_WIN:
        print("    (skipped: Windows cannot hold two names differing only in case)")
        return
    s, d = j(tmp, "src"), j(tmp, "dst")
    write(j(s, "Report.pdf"), "upper")
    write(j(s, "report.pdf"), "lower")
    os.makedirs(d)
    ent, res = sync(s, d)
    check({v.status for v in ent.values()} == {e.NAME_CLASH}, "both flagged as name clash")
    check(res.copied == 0 and os.listdir(d) == [], "nothing copied to the USB")


@test
def case_difference_across_sides(tmp):
    s, d = j(tmp, "src"), j(tmp, "dst")
    write(j(s, "Proj", "Report.PDF"), "new version")
    write(j(d, "proj", "report.pdf"), "old version", 2)
    write(j(s, "Proj", "new.txt"), "n")
    ent, res = sync(s, d)
    check(statuses(ent)[j("Proj", "Report.PDF")] == e.SRC_NEWER, "matched despite different case")
    check(res.copied == 2, "2 copied")
    check(all_files(d) == sorted([j("proj", "report.pdf"), j("proj", "new.txt"),
                                  j("proj", "_Recycle", "report.pdf")]),
          "updated in place under the USB's own spelling; no duplicate folder")
    check(read(j(d, "proj", "report.pdf")) == "new version", "content updated")


@test
def unreadable_folder_is_left_alone(tmp):
    # A NAS folder that cannot be read for a moment must NOT look "missing",
    # or older USB copies would be copied back over the newer originals.
    s, d = j(tmp, "src"), j(tmp, "dst")
    write(j(s, "A", "x.txt"), "precious new work")
    write(j(d, "A", "x.txt"), "old", 10)
    write(j(d, "A", "only_usb.txt"), "u")
    write(j(s, "B", "y.txt"), "y")
    real = os.scandir
    bad = os.path.normcase(j(s, "A"))

    def flaky(path):
        if os.path.normcase(str(path)).endswith(bad):
            raise PermissionError(13, "Permission denied")
        return real(path)

    with patched(os, "scandir", flaky):
        ss, ds = scan_both(s, d)
    check(ss.errors and j("A") in ss.bad_dirs, "unreadable folder recorded")
    ent = e.compare(ss, ds)
    st = statuses(ent)
    check(st[j("A", "x.txt")] == e.UNREADABLE and st[j("A", "only_usb.txt")] == e.UNREADABLE,
          "files under it are flagged, not copied")
    res = e.run_actions(e.build_actions(ent, ss, ds))
    check(res.copied == 1, "only the readable folder B is copied")
    check(read(j(s, "A", "x.txt")) == "precious new work", "original untouched")


@test
def unreadable_top_folder_blocks_everything(tmp):
    d = j(tmp, "dst")
    write(j(d, "a.txt"), "a")
    ss, ds = scan_both(j(tmp, "no_such_folder"), d)
    check(ss.top_unreadable, "missing top folder reported")
    ent = e.compare(ss, ds)
    check({v.status for v in ent.values()} == {e.UNREADABLE}, "nothing would be copied")
    check(not e.build_actions(ent, ss, ds), "no copy jobs")


@test
def missing_file_never_overwrites_new_arrival(tmp):
    s, d = j(tmp, "src"), j(tmp, "dst")
    write(j(s, "a.txt"), "from source")
    os.makedirs(d)
    ss, ds, ent, acts = plan(s, d)
    write(j(d, "a.txt"), "created on USB after the scan")
    res = e.run_actions(acts)
    check(res.copied == 0 and len(res.skipped) == 1, "skipped, reported")
    check(read(j(d, "a.txt")) == "created on USB after the scan", "new arrival untouched")


@test
def changed_after_scan_is_skipped(tmp):
    s, d = j(tmp, "src"), j(tmp, "dst")
    write(j(s, "a.txt"), "v2")
    write(j(d, "a.txt"), "v1", 1)
    write(j(s, "b.txt"), "v2")
    write(j(d, "b.txt"), "v1", 1)
    ss, ds, ent, acts = plan(s, d)
    write(j(s, "a.txt"), "v3 edited after scan", mtime=NOW + 5)
    write(j(d, "b.txt"), "USB edited after scan", mtime=NOW + 5)
    res = e.run_actions(acts)
    check(res.copied == 0 and len(res.skipped) == 2, "both skipped")
    check(read(j(d, "b.txt")) == "USB edited after scan", "USB edit not overwritten")
    check(not os.path.exists(j(d, "_Recycle")), "nothing recycled")


@test
def interrupted_copy_leaves_target_intact(tmp):
    s, d = j(tmp, "src"), j(tmp, "dst")
    write(j(s, "a.txt"), "new" * 1000)
    write(j(d, "a.txt"), "old", 1)

    def half_copy(a, b, *k, **kw):
        with open(b, "w") as f:
            f.write("partial")
        raise OSError(5, "Input/output error")      # like a USB stick pulled out

    ss, ds, ent, acts = plan(s, d)
    with patched(shutil, "copyfile", half_copy):
        res = e.run_actions(acts)
    check(res.copied == 0 and len(res.errors) == 1, "copy reported as failed")
    check(read(j(d, "a.txt")) == "old", "old file intact under the real name")
    check(all_files(d) == ["a.txt"], "no temporary file left behind, nothing recycled")


@test
def failed_rename_puts_old_copy_back(tmp):
    s, d = j(tmp, "src"), j(tmp, "dst")
    write(j(s, "a.txt"), "new")
    write(j(d, "a.txt"), "old", 1)
    real = os.replace

    def bad_replace(a, b):
        if os.path.basename(str(a)).startswith(e.TMP_PREFIX):
            raise PermissionError(13, "Permission denied")
        return real(a, b)

    ss, ds, ent, acts = plan(s, d)
    with patched(os, "replace", bad_replace):
        res = e.run_actions(acts)
    check(len(res.errors) == 1, "failure reported")
    check(read(j(d, "a.txt")) == "old", "old copy moved back into place")
    check(os.listdir(j(d, "_Recycle")) == [], "_Recycle empty again")
    check(all_files(d) == ["a.txt"], "no temporary file left behind")


@test
def source_changing_during_copy_is_skipped(tmp):
    s, d = j(tmp, "src"), j(tmp, "dst")
    write(j(s, "a.txt"), "aaaa")
    os.makedirs(d)
    real = shutil.copyfile

    def copy_then_edit(a, b, *k, **kw):
        r = real(a, b)
        write(j(s, "a.txt"), "someone saved meanwhile", mtime=NOW + 50)
        return r

    ss, ds, ent, acts = plan(s, d)
    with patched(shutil, "copyfile", copy_then_edit):
        res = e.run_actions(acts)
    check(res.copied == 0 and len(res.skipped) == 1, "skipped as 'being changed'")
    check(os.listdir(d) == [], "no file and no temp file on USB")


@test
def verify_catches_bad_copy(tmp):
    s, d = j(tmp, "src"), j(tmp, "dst")
    write(j(s, "a.txt"), "good data")
    os.makedirs(d)
    real = shutil.copyfile

    def corrupt(a, b, *k, **kw):
        real(a, b)
        with open(b, "r+b") as f:
            f.write(b"X")                  # same size, different content

    ss, ds, ent, acts = plan(s, d)
    with patched(shutil, "copyfile", corrupt):
        res = e.run_actions(acts, verify=True)
    check(res.copied == 0 and "verification failed" in res.errors[0], "corruption detected")
    check(os.listdir(d) == [], "bad copy discarded")


@test
def leftover_temp_files(tmp):
    s, d = j(tmp, "src"), j(tmp, "dst")
    write(j(s, "a.txt"), "a")
    write(j(d, ".bk~0123456789ab.tmp"), "partial from a crash")
    write(j(d, "sub", "b.txt.bk_tmp"), "old-style partial")
    ss, ds = scan_both(s, d, hidden=True)
    check(len(ds.leftovers) == 2 and not ds.files, "leftovers found, not treated as files")
    n = e.tidy_leftovers(ds)
    check(n == 2 and not os.path.exists(j(d, ".bk~0123456789ab.tmp")), "new-style temp removed")
    check(os.path.exists(j(d, "sub", "_Recycle", "b.txt.bk_tmp")), "old-style temp moved to _Recycle")


@test
def time_rules(tmp):
    S = lambda f: fake_scan("s", f)
    T = 1_700_000_000.0

    def st(a, b, allow=True):
        return e.compare(S({"x": a}), S({"x": b}), allow, now=T + 10)["x"].status

    check(st((1, T), (1, T + 1.9)) == e.SAME, "within 2 s: same")
    check(st((1, T), (1, T + 3600)) == e.SAME, "1-hour shift ignored")
    check(st((1, T), (1, T + 3600), allow=False) == e.DST_NEWER, "1-hour shift counted when option off")
    check(st((1, T), (2, T + 3601)) == e.CONFLICT, "1 h apart and different size: check by hand")
    check(st((1, T), (2, T + 1)) == e.CONFLICT, "same date, different size: check by hand")
    check(st((1, T + 3 * 3600), (1, T)) == e.TIME_SHIFT, "same size, exactly 3 h apart: time-zone shift")
    check(st((1, T + 3 * 3600), (2, T)) == e.SRC_NEWER, "different size 3 h apart: real edit")
    check(st((1, T + 5 * 86400), (1, T)) == e.BAD_DATE, "date in the future: not copied")
    ent = e.compare(S({"x": (1, T + 9 * 86400)}), S({}), now=T)
    check(ent["x"].status == e.BAD_DATE, "future-dated new file: not copied")


@test
def target_drive_limits(tmp):
    fat = e.DriveInfo("u")
    fat.fstype, fat.case_sensitive = "vfat", False
    T = NOW - 100
    src = fake_scan("s", {"a:b.txt": (1, T), "CON.txt": (1, T), "trailing. ": (1, T),
                          "big.iso": (5 * 1024 ** 3, T), "old.txt": (1, 100.0), "ok.txt": (1, T),
                          j("bad?dir", "f.txt"): (1, T)})
    st = statuses(e.compare(src, fake_scan("d", {}), dst_drive=fat))
    check(st["a:b.txt"] == st["CON.txt"] == st["trailing. "] == st[j("bad?dir", "f.txt")] == e.BAD_NAME,
          "names FAT/Windows can't store are flagged")
    check(st["big.iso"] == e.TOO_BIG, "file over 4 GB to FAT32 flagged")
    check(st["old.txt"] == e.BAD_DATE, "pre-1980 date to FAT flagged")
    check(st["ok.txt"] == e.SRC_ONLY, "normal file still copied")
    ext4 = e.DriveInfo("u")
    ext4.fstype, ext4.case_sensitive = "ext4", True
    if not IS_WIN:
        st2 = statuses(e.compare(src, fake_scan("d", {}), dst_drive=ext4))
        check(st2["a:b.txt"] == e.SRC_ONLY and st2["big.iso"] == e.SRC_ONLY,
              "no such limits on a Linux-formatted drive")


@test
def links_are_not_followed(tmp):
    if IS_WIN:
        print("    (skipped: creating links needs admin rights on Windows)")
        return
    s, d = j(tmp, "src"), j(tmp, "dst")
    write(j(s, "real", "a.txt"), "a")
    os.symlink(j(s, "real"), j(s, "loop_to_real"))
    os.symlink(s, j(s, "real", "loop_to_top"))     # would loop forever if followed
    os.symlink(j(s, "real", "a.txt"), j(s, "link.txt"))
    os.makedirs(d)
    ss, ds = scan_both(s, d)
    check(list(ss.files) == [j("real", "a.txt")], "only the real file is listed")
    check(len(ss.links) == 3, "the 3 links are reported as skipped")


@test
def file_versus_folder(tmp):
    s, d = j(tmp, "src"), j(tmp, "dst")
    write(j(s, "Docs"), "a file called Docs")
    write(j(d, "Docs", "x.txt"), "a folder called Docs")
    ent, res = sync(s, d)
    check(statuses(ent)["Docs"] == e.TYPE_CLASH, "flagged")
    check(res.copied == 0 and read(j(s, "Docs")) == "a file called Docs", "neither side changed")


@test
def special_characters_and_long_paths(tmp):
    s, d = j(tmp, "src"), j(tmp, "dst")
    names = ["résumé café.txt", "日本語ファイル.txt", "emoji 😀 file.txt", "spaces   in  name .txt",
             "it's & (copy) [1] {x} #%.txt", "a" * 200 + ".txt", "Ünïcödé Äöü ß.txt",
             "semi;colon,comma=eq+plus.txt", "  leading spaces.txt"]
    deep = j(*(["folder_with_a_long_name_%02d" % i for i in range(12)]))
    for n in names:
        write(j(s, n), n)
    write(j(s, deep, "deep file.txt"), "deep")
    check(len(j(d, deep, "deep file.txt")) > 300, "test path longer than 300 characters")
    os.makedirs(d)
    ent, res = sync(s, d)
    check(res.copied == len(names) + 1 and not res.errors, f"all {len(names) + 1} copied {res.errors}")
    check(read(j(d, deep, "deep file.txt")) == "deep", "deep file content correct")
    _, _, ent2, acts2 = plan(s, d)
    check(not acts2, "second run: nothing to do")


@test
def nfc_nfd_names_match(tmp):
    import unicodedata
    S = lambda root, f: fake_scan(root, f)
    nfc = unicodedata.normalize("NFC", "café.txt")
    nfd = unicodedata.normalize("NFD", "café.txt")
    ent = e.compare(S("s", {nfc: (1, NOW)}), S("d", {nfd: (1, NOW)}))
    check(len(ent) == 1 and list(ent.values())[0].status == e.SAME,
          "accented name written two ways (Mac vs Windows) treated as one file")


@test
def read_only_target_is_replaced(tmp):
    s, d = j(tmp, "src"), j(tmp, "dst")
    write(j(s, "ro.txt"), "new")
    write(j(d, "ro.txt"), "old", 2)
    os.chmod(j(d, "ro.txt"), stat.S_IREAD)
    ent, res = sync(s, d)
    check(res.copied == 1 and read(j(d, "ro.txt")) == "new", "read-only file replaced")
    check(read(j(d, "_Recycle", "ro.txt")) == "old", "old read-only copy kept")


@test
def hidden_files_option(tmp):
    s, d = j(tmp, "src"), j(tmp, "dst")
    write(j(s, ".hidden.txt"), "secret")
    make_hidden(j(s, ".hidden.txt"))
    write(j(s, "v.txt"), "v")
    os.makedirs(d)
    ss = e.scan_tree(s)
    check(ss.skipped_hidden == 1 and list(ss.files) == ["v.txt"], "hidden skipped by default")
    ss2 = e.scan_tree(s, include_hidden=True)
    check(".hidden.txt" in ss2.files, "hidden included when asked")


@test
def vanished_file_does_not_stop_run(tmp):
    s, d = j(tmp, "src"), j(tmp, "dst")
    write(j(s, "a.txt"), "a")
    write(j(s, "b.txt"), "b")
    os.makedirs(d)
    ss, ds, ent, acts = plan(s, d)
    os.remove(j(s, "a.txt"))
    res = e.run_actions(acts)
    check(res.copied == 1 and len(res.skipped) == 1 and res.stopped is None, "other file still copied")


@test
def drive_unplugged_mid_run(tmp):
    s, d = j(tmp, "src"), j(tmp, "dst")
    for i in range(200):
        write(j(s, f"f{i:03}.txt"), "x" * 100)
    os.makedirs(d)
    ss, ds, ent, acts = plan(s, d)
    state = {"n": 0}
    real = shutil.copyfile

    def copy_and_unplug(a, b, *k, **kw):
        state["n"] += 1
        if state["n"] == 20:
            os.rename(d, d + "_gone")        # like pulling the USB stick out
            os.makedirs(d)                   # ...leaving an empty folder behind (Linux /media)
        return real(a, b)

    with patched(shutil, "copyfile", copy_and_unplug):
        res = e.run_actions(acts, workers=1)
    check(res.stopped and "no longer" in res.stopped, f"run stopped early: {res.stopped}")
    check(res.copied < 40, f"stopped promptly ({res.copied} copied)")
    left = [n for n in os.listdir(d + "_gone") if e.is_temp_name(n)]
    check(not left, "no temporary files left on the unplugged drive")
    check(len(os.listdir(d)) <= 1, "did not carry on copying into the empty leftover folder")


@test
def disk_full(tmp):
    if IS_WIN or os.geteuid() != 0:
        print("    (skipped: needs Linux root to make a tiny test drive)")
        return
    d = j(tmp, "small")
    os.makedirs(d)
    if subprocess.run(["mount", "-t", "tmpfs", "-o", "size=1m", "tmpfs", d]).returncode:
        print("    (skipped: cannot mount a test drive here)")
        return
    try:
        s = j(tmp, "src")
        for i in range(10):
            with open(j(s, f"big{i}.bin") if os.path.isdir(s) else (os.makedirs(s) or j(s, f"big{i}.bin")), "wb") as f:
                f.write(os.urandom(300 * 1024))
        ss, ds, ent, acts = plan(s, d)
        warn = e.space_check(acts, {d: 4096})
        check(warn, "space check warns before copying")
        res = e.run_actions(acts, workers=2)
        check(res.stopped and "space" in res.stopped, f"run stopped: {res.stopped}")
        for n in os.listdir(d):
            check(not e.is_temp_name(n), f"no temp file: {n}")
            check(os.path.getsize(j(d, n)) == 300 * 1024, f"{n} is complete, not half-written")
    finally:
        subprocess.run(["umount", d])


@test
def space_check_counts_clusters(tmp):
    os.makedirs(j(tmp, "u"))
    acts = [e.Action(f"f{i}", "x", j(tmp, "u", f"f{i}"), False, (1, 0), None, "s", j(tmp, "u"), True)
            for i in range(1000)]
    free = shutil.disk_usage(j(tmp, "u")).free
    big = max(1, free // 500)
    warn = e.space_check(acts, {j(tmp, "u"): big})
    check(warn, "1000 one-byte files on a drive with huge clusters: warned")
    check(not e.space_check(acts, {j(tmp, "u"): 4096}), "same files, 4 KB clusters: fine")


@test
def probe_drive_works(tmp):
    info = e.probe_drive(tmp)
    check(info.writable is True, f"writable ({info.describe()})")
    check(info.case_sensitive is (not IS_WIN), "case sensitivity detected")
    check(os.listdir(tmp) == [], "probe file removed")


# ------------------------------------------------------- sync record tests
def full_sync(s, d, usb_deletions=False, meddle=None):
    """What the program does on Commit: load the record from the USB folder,
    compare with it, copy / recycle, rescan, save the new record."""
    doc, rec, problem = e.load_sync_record(s, d)
    ss, ds = scan_both(s, d)
    ent = e.compare(ss, ds, True, None, None, record=rec, usb_deletions=usb_deletions)
    acts = e.build_actions(ent, ss, ds)
    if meddle:
        meddle()
    res = e.run_actions(acts)
    ss, ds = scan_both(s, d)
    ent2 = e.compare(ss, ds)
    e.save_sync_record(s, d, doc, e.update_sync_record(rec, ss, ds, ent2))
    return ent, res, problem


@test
def deletion_on_source_reaches_usb(tmp):
    s, d = j(tmp, "src"), j(tmp, "usb")
    write(j(s, "keep.txt"), "k", 3)
    write(j(s, "A", "old_drawing.dwg"), "obsolete", 3)
    os.makedirs(d)
    full_sync(s, d)
    check(os.path.exists(j(d, e.SYNC_FILE)), "sync record written in the USB folder")
    os.remove(j(s, "A", "old_drawing.dwg"))
    ent, res, _ = full_sync(s, d)
    check(statuses(ent)[j("A", "old_drawing.dwg")] == e.DELETED_ON_SRC, "recognised as deleted on source")
    check(res.recycled == 1 and not os.path.exists(j(d, "A", "old_drawing.dwg")), "USB copy moved away")
    check(read(j(d, "A", "_Recycle", "old_drawing.dwg")) == "obsolete", "...into _Recycle, not erased")
    ent, res, _ = full_sync(s, d)
    check(res.copied == 0 and res.recycled == 0, "next run: nothing to do")
    check(not os.path.exists(j(s, "A", "old_drawing.dwg")), "not copied back to the source")


@test
def rotation_of_usb_drives(tmp):
    s, a, b = j(tmp, "src"), j(tmp, "usbA"), j(tmp, "usbB")
    for n in ("x.txt", "y.txt", "z.txt"):
        write(j(s, n), n, 10)
    os.makedirs(a)
    os.makedirs(b)
    full_sync(s, a)
    full_sync(s, b)                      # B goes on the shelf
    os.remove(j(s, "x.txt"))             # week 1: delete x, add new, edit y
    write(j(s, "new.txt"), "new", 5)
    write(j(s, "y.txt"), "y edited", 5)
    full_sync(s, a)
    os.remove(j(s, "z.txt"))             # week 2: delete z
    full_sync(s, a)
    write(j(b, "only_on_B.txt"), "made on B", 1)
    ent, res, _ = full_sync(s, b)        # B comes back off the shelf
    st = statuses(ent)
    check(st["x.txt"] == st["z.txt"] == e.DELETED_ON_SRC, "both deletions recognised on the old drive")
    check(st["new.txt"] == e.SRC_ONLY and st["y.txt"] == e.SRC_NEWER, "new and edited files copied")
    check(st["only_on_B.txt"] == e.DST_ONLY, "file made on the USB drive copied to the source")
    check(sorted(x for x in os.listdir(b) if not x.startswith(".") and x != e.RECYCLE_NAME) ==
          ["new.txt", "only_on_B.txt", "y.txt"], "drive B now matches the source")
    check(sorted(os.listdir(j(b, "_Recycle"))) == ["x.txt", "y.txt", "z.txt"],
          "old versions on B kept in _Recycle")


@test
def usb_deletion_needs_permission(tmp):
    s, d = j(tmp, "src"), j(tmp, "usb")
    write(j(s, "f.txt"), "original", 3)
    write(j(s, "other.txt"), "o", 3)
    os.makedirs(d)
    full_sync(s, d)
    os.remove(j(d, "f.txt"))             # vanished from the USB (deleted, or FAT damage)
    ent, res, _ = full_sync(s, d)
    check(statuses(ent)["f.txt"] == e.SRC_ONLY and "copied back" in ent["f.txt"].note,
          "default: copied back to the USB, original untouched")
    check(read(j(s, "f.txt")) == "original", "source file still there")
    os.remove(j(d, "f.txt"))
    ent, res, _ = full_sync(s, d, usb_deletions=True)
    check(statuses(ent)["f.txt"] == e.DELETED_ON_DST, "with the option on: passed on")
    check(read(j(s, "_Recycle", "f.txt")) == "original", "source copy moved to _Recycle, not erased")


@test
def empty_source_never_means_deleted(tmp):
    s, d = j(tmp, "src"), j(tmp, "usb")
    write(j(s, "a.txt"), "a", 3)
    write(j(s, "b.txt"), "b", 3)
    os.makedirs(d)
    full_sync(s, d)
    for n in ("a.txt", "b.txt"):
        os.remove(j(s, n))               # e.g. NAS not mounted: folder is there but empty
    doc, rec, _ = e.load_sync_record(s, d)
    ss, ds = scan_both(s, d)
    ent = e.compare(ss, ds, record=rec)
    check(set(statuses(ent).values()) == {e.DST_ONLY}, "nothing treated as deleted; would copy back")


@test
def deleted_but_changed_elsewhere_is_kept(tmp):
    s, d = j(tmp, "src"), j(tmp, "usb")
    write(j(s, "f.txt"), "v1", 3)
    os.makedirs(d)
    full_sync(s, d)
    os.remove(j(s, "f.txt"))
    write(j(d, "f.txt"), "v2 edited on the USB", 1)
    ent, res, _ = full_sync(s, d)
    check(statuses(ent)["f.txt"] == e.DST_ONLY, "edited copy wins over the deletion: copied back")
    check(read(j(s, "f.txt")) == "v2 edited on the USB", "edit preserved")


@test
def deletion_skipped_if_file_changes_after_scan(tmp):
    s, d = j(tmp, "src"), j(tmp, "usb")
    write(j(s, "f.txt"), "v1", 3)
    os.makedirs(d)
    full_sync(s, d)
    os.remove(j(s, "f.txt"))
    ent, res, _ = full_sync(s, d, meddle=lambda: write(j(d, "f.txt"), "edited just now", mtime=NOW + 9))
    check(res.recycled == 0 and len(res.skipped) == 1, "not moved, reported as skipped")
    check(read(j(d, "f.txt")) == "edited just now", "edit kept")


@test
def record_is_per_source_folder(tmp):
    s1, s2, d = j(tmp, "src1"), j(tmp, "src2"), j(tmp, "usb")
    write(j(s1, "a.txt"), "a", 3)
    os.makedirs(d)
    full_sync(s1, d)
    os.makedirs(s2)
    write(j(s2, "other.txt"), "o", 3)
    doc, rec, _ = e.load_sync_record(s2, d)
    check(rec == {}, "a different source folder does not use this record")
    full_sync(s2, d)
    doc, rec1, _ = e.load_sync_record(s1, d)
    check(rec1, "the first source's record is still there")


@test
def damaged_record_is_ignored(tmp):
    s, d = j(tmp, "src"), j(tmp, "usb")
    write(j(s, "a.txt"), "a", 3)
    os.makedirs(d)
    with open(j(d, e.SYNC_FILE), "w") as f:
        f.write("{ not json")
    ent, res, problem = full_sync(s, d)
    check(problem and res.copied == 1, f"reported ({problem}) and run carried on")
    doc, rec, problem2 = e.load_sync_record(s, d)
    check(rec and not problem2, "a good record was written afterwards")


# ------------------------------------------------------------ virus check
@test
def virus_check_clamav(tmp):
    import shutil as sh
    import hashlib
    import virus_scan as vs
    if IS_WIN or not sh.which("clamscan"):
        print("    (skipped: ClamAV not installed here)")
        return
    eicar = r"X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
    db = j(tmp, "test.hdb")
    with open(db, "w") as f:
        f.write(f"{hashlib.md5(eicar.encode()).hexdigest()}:{len(eicar)}:EICAR-Test\n")
    write(j(tmp, "usb", "sub dir", "bad: name.com"), eicar)
    write(j(tmp, "usb", "good.txt"), "fine")
    old = list(vs.CLAMSCAN_EXTRA)
    vs.CLAMSCAN_EXTRA[:] = ["-d", db]
    try:
        r = vs.scan_files(vs.find_scanner(), [j(tmp, "usb", "sub dir", "bad: name.com"),
                                              j(tmp, "usb", "good.txt"), j(tmp, "usb", "gone.txt")])
    finally:
        vs.CLAMSCAN_EXTRA[:] = old
    check(list(r.infected) == [j(tmp, "usb", "sub dir", "bad: name.com")], "test virus found")
    check(list(r.failed) == [j(tmp, "usb", "gone.txt")], "unreadable file reported as not checked")
    check(r.clean == 1, "clean file passed")


@test
def virus_check_defender_logic(tmp):
    import virus_scan as vs
    calls = []

    def fake(scanner, target):
        calls.append(target)
        if target.endswith("bad.exe"):
            return 2, "Virus:DOS/EICAR_Test_File"
        if target == "C:/dirty":
            return 2, ""
        if target.endswith("weird.bin"):
            return 1, ""
        return 0, ""

    with patched(vs, "_defender_scan_one", fake):
        r = vs.scan_files(vs.Scanner("defender", "MpCmdRun.exe"),
                          ["C:/clean/a.txt", "C:/clean/b.txt", "C:/dirty/bad.exe",
                           "C:/dirty/ok.txt", "C:/dirty/weird.bin"])
    check(r.clean == 3 and list(r.infected) == ["C:/dirty/bad.exe"], "only the infected file blocked")
    check(list(r.failed) == ["C:/dirty/weird.bin"], "scanner error = not checked")
    check(calls.count("C:/clean") == 1 and "C:/clean/a.txt" not in calls,
          "clean folder scanned once, not file by file")


# ------------------------------------------------------------------ runner
def main(selected=None):
    failed = []
    for fn in TESTS:
        if selected and fn.__name__ not in selected:
            continue
        print(f"{fn.__name__}:")
        tmp = tempfile.mkdtemp(prefix="bk_test_")
        if True:
            try:
                fn(tmp)
            except Exception:
                traceback.print_exc()
                failed.append(fn.__name__)
            finally:
                # make sure read-only files don't stop the clean-up
                for dp, dn, fns in os.walk(tmp):
                    for f in fns:
                        try:
                            os.chmod(j(dp, f), stat.S_IWRITE | stat.S_IREAD)
                        except OSError:
                            pass
                shutil.rmtree(e.long_path(tmp), ignore_errors=True)
    print()
    if failed:
        print(f"FAILED: {len(failed)} of {len(TESTS)} tests: {', '.join(failed)}")
        sys.exit(1)
    print(f"engine self-test passed ({len(TESTS)} tests, version {e.__version__})")


if __name__ == "__main__":
    main(set(sys.argv[1:]) or None)
