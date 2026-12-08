"""
Intensive stress tests for the Backup Checker engine.

    python tests/stress_test.py              # fuzz + crash + scale (several minutes)
    python tests/stress_test.py fuzz         # just one part: fuzz, crash, scale
    python tests/stress_test.py quick        # 2-minute version (run by the GitHub build)
    python tests/stress_test.py usb PATH     # run the USB-drive test on a real
                                             # (empty, scratch) folder on a USB stick

Everything happens on made-up files in temporary folders.  No real files are
touched (the "usb" test only writes inside the folder you name, which must be
empty).

What is tested
--------------
fuzz   Hundreds of rounds of random changes to both sides (new files, edits,
       older edits, deletions, upper/lower-case renames, same-date conflicts,
       time-zone shifts, file/folder clashes, edits after the scan) while
       random failures are injected into the copy (read errors, failed
       renames, cancel).  After every round it checks the safety rules:
         1. no version of any file is ever lost from either side
            (it is still in place or in a _Recycle folder on that side)
         2. no temporary file is left behind
         3. every file the program says is the same really has the same content
         4. files flagged "check by hand" are never changed
         5. after a clean run there is nothing left to copy
crash  Starts real copy runs in a separate process and kills it (like pulling
       the power) at random moments, 40 times.  Checks that no half-written
       file ever appears under a real name, nothing is lost, and the next run
       finishes the job.
scale  150 folders x 500 files (75,000 files) plus a few large files: times
       the scan, compare and copy, and checks a second run has nothing to do.
usb    Runs a realistic sync onto a real USB file system (FAT32/exFAT) and
       checks names, dates and case handling on that drive.
"""
import hashlib
import os
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
sys.path.insert(0, ROOT)
import backup_engine as e  # noqa: E402

j = os.path.join
IS_WIN = e.IS_WINDOWS


# ------------------------------------------------------------------ helpers
class Versions:
    """Hands out unique file contents so every version can be traced."""

    def __init__(self):
        self.n = 0

    def make(self, size=None):
        self.n += 1
        head = f"version-{self.n}\n".encode()
        size = size if size is not None else random.choice([0, 10, 100, 3000, 70000])
        return head + b"x" * max(0, size - len(head))


def put(path, data, mtime):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    os.utime(path, (mtime, mtime))


def digest(path):
    with open(path, "rb") as f:
        return hashlib.sha1(f.read()).hexdigest()


def contents(root, recycle=True):
    """{rel: digest} of every file under root (optionally incl. _Recycle)."""
    out = {}
    for dp, dn, fn in os.walk(root):
        if not recycle and e.RECYCLE_NAME in dp.split(os.sep):
            continue
        for f in fn:
            p = j(dp, f)
            if os.path.islink(p):
                continue
            out[os.path.relpath(p, root)] = digest(p)
    return out


def temp_files(root):
    return [j(dp, f) for dp, dn, fn in os.walk(root) for f in fn if e.is_temp_name(f)]


def live_files(root):
    out = []
    for dp, dn, fn in os.walk(root):
        dn[:] = [x for x in dn if x != e.RECYCLE_NAME]
        out += [os.path.relpath(j(dp, f), root) for f in fn]
    return out


def plan(s, d, sd=None, dd=None, record=None, usb_deletions=False):
    ss, ds = e.scan_tree(s), e.scan_tree(d)
    ent = e.compare(ss, ds, True, sd, dd, record=record, usb_deletions=usb_deletions)
    return ss, ds, ent, e.build_actions(ent, ss, ds)


class patched:
    def __init__(self, obj, name, value):
        self.obj, self.name, self.value = obj, name, value

    def __enter__(self):
        self.old = getattr(self.obj, self.name)
        setattr(self.obj, self.name, self.value)

    def __exit__(self, *a):
        setattr(self.obj, self.name, self.old)


def banner(t):
    print("\n" + "=" * 70 + f"\n{t}\n" + "=" * 70, flush=True)


# --------------------------------------------------------------------- fuzz
def fuzz(rounds=600, seed=12345):
    banner(f"FUZZ: {rounds} rounds of random changes with injected failures (seed {seed})")
    rnd = random.Random(seed)
    random.seed(seed)
    V = Versions()
    tmp = tempfile.mkdtemp(prefix="bk_fuzz_")
    s, d = j(tmp, "src"), j(tmp, "dst")
    os.makedirs(s)
    os.makedirs(d)
    sd, dd = e.probe_drive(s), e.probe_drive(d)
    folders = ["", "A", j("A", "B"), "C", j("C", "Deep", "Er"), "Ünï cødé", "spaces here"]
    names = ["calc.xlsx", "report.pdf", "Drawing.dwg", "notes.txt", "photo 1.jpg",
             "résumé.docx", "data.csv", "x"]
    clock = [time.time() - 400 * 86400]
    stats = {"copied": 0, "failed": 0, "skipped": 0, "attention": 0, "clean_runs": 0}

    def now():
        clock[0] += rnd.uniform(5, 5000)
        return clock[0]

    def rand_rel():
        return j(rnd.choice(folders), rnd.choice(names)) if True else None

    def mutate(side_root, other_root):
        try:
            _mutate(side_root, other_root)
        except OSError:
            pass            # a random change that makes no sense here (e.g. folder in the way)

    def _mutate(side_root, other_root):
        op = rnd.random()
        rel = rand_rel()
        p = j(side_root, rel)
        if op < 0.35:                                   # new file or edit
            if os.path.isdir(p):
                return
            put(p, V.make(), now())
        elif op < 0.45 and os.path.isfile(p):           # edit with an OLDER date
            put(p, V.make(), os.stat(p).st_mtime - rnd.uniform(10, 1e6))
        elif op < 0.55 and os.path.isfile(p):           # delete (nothing deleted by us)
            os.remove(p)
        elif op < 0.62 and os.path.isfile(p) and not IS_WIN:   # case-only rename
            base = os.path.basename(p)
            new = j(os.path.dirname(p), base.swapcase())
            if not os.path.exists(new):
                os.rename(p, new)
        elif op < 0.68:                                 # same date, different size
            q = j(other_root, rel)
            if os.path.isfile(q) and not os.path.isdir(p):
                put(p, V.make(os.path.getsize(q) + 7), os.stat(q).st_mtime)
        elif op < 0.73:                                 # whole-hour time shift
            q = j(other_root, rel)
            if os.path.isfile(q) and os.path.isfile(p):
                shutil.copyfile(q, p)
                t = os.stat(q).st_mtime + 3600 * rnd.choice([2, 3, 5, -4])
                os.utime(p, (t, t))
        elif op < 0.76:                                 # file vs folder clash
            if not os.path.exists(p):
                put(j(p + "_d"), V.make(), now())
                if not os.path.exists(j(other_root, rel + "_d")):
                    put(j(other_root, rel + "_d", "inner.txt"), V.make(), now())
        elif op < 0.78 and not IS_WIN:                  # two names differing in case
            q = j(os.path.dirname(p), os.path.basename(p).upper())
            if q != p and not os.path.exists(q) and not os.path.isdir(p):
                put(q, V.make(), now())

    def resolve(ent):
        """Act like a person sorting out a few of the orange "check by hand" files."""
        att = [v for v in ent.values() if v.status in e.ATTENTION]
        for v in rnd.sample(att, min(len(att), rnd.randint(0, 4))):
            try:
                if v.status == e.NAME_CLASH:
                    for root, rel in ((s, v.src_rel), (d, v.dst_rel)):
                        if rel and os.path.isfile(j(root, rel)):
                            os.remove(j(root, rel))
                            break
                elif v.status == e.TYPE_CLASH:
                    for root in (s, d):
                        p = j(root, v.rel)
                        if os.path.isdir(p):
                            shutil.rmtree(p)
                        parent = os.path.dirname(p)
                        while parent != root and os.path.isfile(parent) is False and parent:
                            parent = os.path.dirname(parent)
                        if os.path.isfile(parent):
                            os.remove(parent)
                elif v.src_rel and os.path.isfile(j(s, v.src_rel)):
                    put(j(s, v.src_rel), V.make(), now())
            except OSError:
                pass

    ent = {}
    for rnd_no in range(1, rounds + 1):
        resolve(ent)
        for _ in range(rnd.randint(1, 8)):
            mutate(s, d)
        for _ in range(rnd.randint(0, 5)):
            mutate(d, s)

        before = {"s": set(contents(s).values()), "d": set(contents(d).values())}
        doc, rec, _ = e.load_sync_record(s, d)
        usb_del = rnd.random() < 0.5
        ss, ds, ent, acts = plan(s, d, sd, dd, rec, usb_del)
        attention = {k: v for k, v in ent.items() if v.status in e.ATTENTION}

        # sometimes something changes between the scan and the copy
        meddled = acts and rnd.random() < 0.15
        if meddled:
            mutate(s, d)
            before = {"s": set(contents(s).values()), "d": set(contents(d).values())}

        def h(root, rel):
            return digest(j(root, rel)) if rel and os.path.isfile(j(root, rel)) else None

        att_before = {k: (h(s, v.src_rel), h(d, v.dst_rel)) for k, v in attention.items()}

        # inject failures
        fail_rate = rnd.choice([0, 0, 0.1, 0.3])
        real_copy, real_replace = shutil.copyfile, os.replace

        def flaky_copy(a, b, *k, **kw):
            if rnd.random() < fail_rate:
                with open(b, "wb") as f:
                    f.write(b"partial")
                raise OSError(5, "Input/output error (injected)")
            return real_copy(a, b, *k, **kw)

        def flaky_replace(a, b):
            if os.path.basename(str(a)).startswith(e.TMP_PREFIX) and rnd.random() < fail_rate:
                raise PermissionError(13, "Permission denied (injected)")
            return real_replace(a, b)

        cancel_at = rnd.randint(1, max(1, len(acts))) if rnd.random() < 0.1 else None
        counter = {"n": 0}

        def cancel():
            counter["n"] += 1
            return cancel_at is not None and counter["n"] > cancel_at

        with patched(shutil, "copyfile", flaky_copy), patched(os, "replace", flaky_replace):
            res = e.run_actions(acts, workers=4, cancel=cancel)
        stats["copied"] += res.copied
        stats["recycled"] = stats.get("recycled", 0) + res.recycled
        stats["failed"] += len(res.errors)
        stats["skipped"] += len(res.skipped)
        stats["attention"] += len(attention)

        # ---- safety rules
        after = {"s": set(contents(s).values()), "d": set(contents(d).values())}
        for side in ("s", "d"):
            lost = before[side] - after[side]
            assert not lost, f"round {rnd_no}: {len(lost)} version(s) LOST on side {side}"
        assert not temp_files(s) and not temp_files(d), f"round {rnd_no}: temp files left"
        for k, (hs, hd) in att_before.items():
            v = attention[k]
            assert h(s, v.src_rel) == hs, f"round {rnd_no}: flagged file changed: {k}"
            assert h(d, v.dst_rel) == hd, f"round {rnd_no}: flagged file changed: {k}"

        ss2, ds2, ent2, _ = plan(s, d, sd, dd)
        e.save_sync_record(s, d, doc, e.update_sync_record(rec, ss2, ds2, ent2))
        doc2, rec2, prob = e.load_sync_record(s, d)
        assert not prob, prob
        ss2, ds2, ent2, acts2 = plan(s, d, sd, dd, rec2, usb_del)
        for k, v in ent2.items():
            if v.status == e.SAME:
                a, b = digest(j(s, v.src_rel)), digest(j(d, v.dst_rel))
                assert a == b, f"round {rnd_no}: '{k}' reported same but contents differ"
        clean = fail_rate == 0 and cancel_at is None and not meddled
        if clean:
            stats["clean_runs"] += 1
            if acts2:
                k = acts2[0].rel
                old = ent.get(k)
                raise AssertionError(
                    f"round {rnd_no}: clean run left {len(acts2)} copies to do: {acts2[:3]}\n"
                    f"   before: {old and (old.status, old.src_rel, old.dst_rel, old.note)}\n"
                    f"   after:  {(ent2[k].status, ent2[k].src_rel, ent2[k].dst_rel)}\n"
                    f"   scan1 s={ss.files.get(k)} d={ds.files.get(k)}  scan2 s={ss2.files.get(k)} d={ds2.files.get(k)}\n"
                    f"   errors={res.errors[:3]} skipped={res.skipped[:3]}")
        if rnd_no % 50 == 0:
            print(f"  round {rnd_no}: {len(live_files(s))} files on source, "
                  f"{len(live_files(d))} on USB, totals {stats}", flush=True)
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"FUZZ PASSED: {rounds} rounds, {stats}")


# -------------------------------------------------------------------- crash
CHILD = r"""
import sys
sys.path.insert(0, sys.argv[1])
import backup_engine as e
s, d = sys.argv[2], sys.argv[3]
ss, ds = e.scan_tree(s), e.scan_tree(d)
ent = e.compare(ss, ds)
acts = e.build_actions(ent, ss, ds)
e.tidy_leftovers(ss); e.tidy_leftovers(ds)
print("start", len(acts), flush=True)
r = e.run_actions(acts, workers=4)
print("done", r.copied, len(r.errors), flush=True)
"""


def crash(iterations=40, seed=777):
    banner(f"CRASH: kill the copy process at random moments, {iterations} times")
    rnd = random.Random(seed)
    random.seed(seed)
    V = Versions()
    tmp = tempfile.mkdtemp(prefix="bk_crash_")
    s, d = j(tmp, "src"), j(tmp, "dst")
    known = set()                      # every version ever written
    t0 = time.time() - 100 * 86400
    kills = 0
    leftovers = 0
    for it in range(1, iterations + 1):
        # change ~40 files on each side, some large so copies take a while
        for side in (s, d):
            for _ in range(40):
                rel = j(f"F{rnd.randint(0, 9)}", f"file{rnd.randint(0, 60)}.bin")
                data = V.make(rnd.choice([1000, 50000, 400000, 3_000_000]))
                t0 += rnd.uniform(1, 100)
                p = j(side, rel)
                if not os.path.isdir(p):
                    put(p, data, t0)
                    known.add(hashlib.sha1(data).hexdigest())
        before = {"s": set(contents(s).values()), "d": set(contents(d).values())}
        p = subprocess.Popen([sys.executable, "-c", CHILD, ROOT, s, d],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        p.stdout.readline()                                      # wait for "start"
        time.sleep(rnd.uniform(0.0, 0.25))
        if p.poll() is None:
            if IS_WIN:
                p.kill()
            else:
                os.kill(p.pid, signal.SIGKILL)
            kills += 1
        p.wait()
        # nothing half-written under a real name, nothing lost
        leftovers += len(temp_files(s)) + len(temp_files(d))
        for root, side in ((s, "s"), (d, "d")):
            for rel in live_files(root):
                if e.is_temp_name(os.path.basename(rel)):
                    continue
                h = digest(j(root, rel))
                assert h in known, f"iteration {it}: corrupt/partial file under real name: {rel}"
            now = set(contents(root).values())
            lost = before[side] - now
            assert not lost, f"iteration {it}: {len(lost)} version(s) lost on side {side}"
        # the next full run must finish the job and tidy up
        r = subprocess.run([sys.executable, "-c", CHILD, ROOT, s, d], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr
        assert not temp_files(s) and not temp_files(d), f"iteration {it}: temp files not tidied"
        ss, ds, ent, acts = plan(s, d)
        assert not acts, f"iteration {it}: {len(acts)} copies still to do after recovery run"
        if it % 10 == 0:
            print(f"  iteration {it}: {kills} kills so far, {len(live_files(s))} files per side", flush=True)
    shutil.rmtree(tmp, ignore_errors=True)
    print(f"CRASH PASSED: {iterations} iterations, {kills} processes killed mid-copy, "
          f"{leftovers} unfinished temporary files tidied, no half-written or lost files")


# -------------------------------------------------------------------- scale
def scale(folders=150, per_folder=500):
    n = folders * per_folder
    banner(f"SCALE: {folders} folders x {per_folder} files = {n:,} files")
    rnd = random.Random(1)
    tmp = tempfile.mkdtemp(prefix="bk_scale_")
    s, d = j(tmp, "src"), j(tmp, "dst")
    t = time.time() - 30 * 86400
    t0 = time.time()
    for fi in range(folders):
        fd = j(s, f"Project {fi:03d}", "Calcs" if fi % 2 else "Drawings")
        os.makedirs(fd)
        for k in range(per_folder):
            p = j(fd, f"sheet_{k:04d}.dat")
            with open(p, "wb") as f:
                f.write(os.urandom(rnd.randint(200, 6000)))
            os.utime(p, (t, t))
    for k in range(3):
        p = j(s, f"big_model_{k}.bin")
        with open(p, "wb") as f:
            for _ in range(150):
                f.write(os.urandom(1024 * 1024))
        os.utime(p, (t, t))
    os.makedirs(d)
    print(f"  made test files in {time.time() - t0:.1f} s")

    t1 = time.time()
    ss, ds = e.scan_tree(s), e.scan_tree(d)
    t2 = time.time()
    ent = e.compare(ss, ds, True, e.probe_drive(s), e.probe_drive(d))
    acts = e.build_actions(ent, ss, ds)
    t3 = time.time()
    res = e.run_actions(acts)
    t4 = time.time()
    mb = res.nbytes / 1e6
    print(f"  scan {len(ss.files):,} files: {t2 - t1:.2f} s")
    print(f"  compare + plan: {t3 - t2:.2f} s")
    print(f"  copy {res.copied:,} files ({mb:,.0f} MB): {t4 - t3:.1f} s ({mb / (t4 - t3):.0f} MB/s, "
          f"{res.copied / (t4 - t3):,.0f} files/s)")
    assert res.copied == n + 3 and not res.errors, (res.copied, res.errors[:3])

    # change 1% on each side and resync
    for i, rel in enumerate(sorted(ss.files)[::100]):
        side = s if i % 2 else d
        with open(j(side, rel), "ab") as f:
            f.write(b"edit")
        os.utime(j(side, rel), (t + 86400, t + 86400))
    t5 = time.time()
    ss, ds, ent, acts = plan(s, d)
    res2 = e.run_actions(acts)
    t6 = time.time()
    print(f"  re-sync after editing 1% of files: {len(acts)} copies, total {t6 - t5:.1f} s")
    assert res2.copied == len(acts) and not res2.errors
    t7 = time.time()
    ss, ds, ent, acts = plan(s, d)
    print(f"  final check scan of both sides: {time.time() - t7:.2f} s, {len(acts)} copies left")
    assert not acts
    a, b = contents(s, recycle=False), contents(d, recycle=False)
    assert a == b, "contents differ after sync"
    print(f"  all {len(a):,} files byte-for-byte identical on both sides")
    shutil.rmtree(tmp, ignore_errors=True)
    print("SCALE PASSED")


# ---------------------------------------------------------------------- usb
def usb(target):
    banner(f"USB DRIVE TEST in {target}")
    if not os.path.isdir(target) or os.listdir(target):
        sys.exit(f"{target} must be an existing EMPTY folder on the USB drive")
    info = e.probe_drive(target)
    print(f"  drive: {info.describe()}")
    V = Versions()
    tmp = tempfile.mkdtemp(prefix="bk_usb_")
    s = j(tmp, "src")
    t = time.time() - 10 * 86400 + 0.37          # odd fraction of a second on purpose
    names = ["plain.txt", "résumé café.txt", "日本語.txt", "emoji 😀.txt", "a" * 180 + ".txt",
             j("Sub Folder", "inner.txt"), j("Sub Folder", "Deeper", "x.dwg")]
    bad = ["colon:name.txt", "question?.txt", "trailing dot.", "CON.txt"]
    for n in names:
        put(j(s, n), V.make(5000), t)
    if not IS_WIN:
        for n in bad:
            put(j(s, n), V.make(10), t)
        put(j(s, "Case.txt"), V.make(10), t)
        put(j(s, "case.txt"), V.make(11), t)
    put(j(s, "old_1975.txt"), V.make(10), 170000000.0)
    sd = e.probe_drive(s)
    ss, ds, ent, acts = plan(s, target, sd, info)
    st = {k: v.status for k, v in ent.items()}
    for k in sorted(st):
        print(f"    {e.safe_text(k)[:60]:62s} {st[k]}")
    res = e.run_actions(acts)
    print(f"  copied {res.copied}, failed {len(res.errors)}, warnings {len(res.warnings)}")
    for x in res.errors + res.warnings:
        print("    ", x)
    assert not res.errors, "copy errors on USB"
    if info.windows_names and not IS_WIN:
        assert all(st[b] == e.BAD_NAME for b in bad), "bad names not flagged"
        assert st["Case.txt"] == st["case.txt"] == e.NAME_CLASH, "case clash not flagged"
    ss, ds, ent, acts = plan(s, target, sd, info)
    left = [a for a in acts]
    print(f"  second run: {len(left)} copies to do (should be 0)")
    assert not left, left
    for n in names:
        assert digest(j(s, n)) == digest(j(target, n)), n
    shutil.rmtree(tmp, ignore_errors=True)
    print("USB PASSED (test files left in the folder; delete them when done)")


if __name__ == "__main__":
    what = sys.argv[1:] or ["fuzz", "crash", "scale"]
    t0 = time.time()
    if what[0] == "usb":
        usb(what[1])
    elif what[0] == "quick":            # shorter run used by the automatic GitHub build
        fuzz(rounds=200, seed=int(time.time()) % 100000)
        crash(iterations=8)
    else:
        if "fuzz" in what:
            for seed in (1, 2, 3, 12345):
                fuzz(seed=seed)
        if "crash" in what:
            crash()
        if "scale" in what:
            scale()
    print(f"\nALL STRESS TESTS PASSED in {time.time() - t0:.0f} s  (engine version {e.__version__})")
