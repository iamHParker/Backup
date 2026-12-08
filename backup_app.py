"""
backup_app.py - the window for Backup Checker
==============================================

Builds as BackupWindow.exe on Windows and BackupMint on Linux Mint.

How to use (also in README.md):
  1. Choose the Source folder (local disk or mapped NAS drive) and the
     Destination folder (on the USB drive).
  2. Press Scan.  Both folder trees appear side by side, showing what is
     missing or newer on each side.  Nothing is changed by a scan.
  3. Press Commit (copy) and confirm.  Newer files are copied in both
     directions; each older copy is moved to a _Recycle folder first.

Program structure
-----------------
All file work happens in backup_engine.py.  This file only draws the
window and runs the engine on background threads so the window stays
responsive.  Background threads never touch the window directly; they put
messages on a queue (self.q) and poll_queue() applies them on the main
thread ten times a second.  This is the safe way to use tkinter with threads.

Where things are stored
-----------------------
  ~/.backup_checker.json       last folders and options used
  ~/BackupChecker_logs/        one log file per scan problem list and per
                               commit, plus crash.log if something unexpected fails
  (~ is your home folder: C:\\Users\\<you> on Windows, /home/<you> on Mint)
"""

import json
import os
import platform
import queue
import sys
import threading
import time
import traceback
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from concurrent.futures import ThreadPoolExecutor

import backup_engine as eng
import virus_scan as vs
from version import __version__, FIELD_TESTED

APP_TITLE = "Backup Checker"
APP_VERSION = __version__
BANNER = ("UNDER CONSTRUCTION  -  version " + __version__ + " has not been field-tested yet.  "
          "Try it on COPIES of your files (or a spare USB stick) before trusting it with real data.")
SETTINGS = os.path.join(os.path.expanduser("~"), ".backup_checker.json")
LOG_DIR = os.path.join(os.path.expanduser("~"), "BackupChecker_logs")

ORANGE = "#B06000"
# Text colour per status (used as Treeview row tags)
COLOURS = {
    eng.SAME: "#000000",
    eng.SRC_ONLY: "#C00000",      # red    - missing on the other side
    eng.DST_ONLY: "#C00000",
    eng.SRC_NEWER: "#0050C8",     # blue   - source is newer
    eng.DST_NEWER: "#8000A0",     # purple - USB is newer
}
COLOURS.update({st: ORANGE for st in eng.ATTENTION})   # orange - check by hand
COLOURS[eng.DELETED_ON_SRC] = COLOURS[eng.DELETED_ON_DST] = "#7A0000"   # dark red - deleted
# Text shown in the Action column
ARROWS = {
    eng.SAME: "",
    eng.SRC_ONLY: "copy  \u2192",
    eng.SRC_NEWER: "newer  \u2192",
    eng.DST_ONLY: "\u2190  copy",
    eng.DST_NEWER: "\u2190  newer",
    eng.CONFLICT: "check: size",
    eng.TIME_SHIFT: "check: hours",
    eng.BAD_DATE: "check: date",
    eng.NAME_CLASH: "check: case",
    eng.TYPE_CLASH: "check: folder",
    eng.UNREADABLE: "unreadable",
    eng.BAD_NAME: "check: name",
    eng.TOO_BIG: "too big",
    eng.DELETED_ON_SRC: "recycle  \u2192",
    eng.DELETED_ON_DST: "\u2190  recycle",
}


def fmt_size(n):
    """1536 -> '1.5 KB'"""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0


def fmt_time(t):
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))
    except (OverflowError, OSError, ValueError):
        return "(bad date)"


def write_crash_log(text):
    """Record an unexpected error so it can be reported; never raises."""
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(os.path.join(LOG_DIR, "crash.log"), "a", encoding="utf-8",
                  errors="backslashreplace") as f:
            f.write(f"\n===== {time.ctime()}  version {APP_VERSION}  "
                    f"{platform.platform()}  Python {platform.python_version()} =====\n{text}\n")
    except OSError:
        pass


class App:
    def __init__(self, root):
        self.root = root
        root.title(f"{APP_TITLE} {APP_VERSION}")
        root.geometry("1250x750")
        root.minsize(800, 450)
        # Any error inside a button handler goes to on_ui_error, not a silent crash
        root.report_callback_exception = self.on_ui_error

        self.q = queue.Queue()          # messages from worker threads
        self.busy = False
        self.closing = False
        self.cancel_flag = False
        self.entries = {}               # {rel: engine Entry} from the last scan
        self.src_scan = None            # engine ScanResult objects
        self.dst_scan = None
        self.drives = (None, None)      # engine DriveInfo for source, destination
        self.syncing = False
        self.scanned_paths = ("", "")   # folders the current results belong to
        self.iids = {}                  # tree row id -> rel

        self.src_var = tk.StringVar()
        self.dst_var = tk.StringVar()
        self.diff_only = tk.BooleanVar(value=True)
        self.allow_dst = tk.BooleanVar(value=True)
        self.include_hidden = tk.BooleanVar(value=False)
        self.verify = tk.BooleanVar(value=False)
        self.pass_deletions = tk.BooleanVar(value=True)
        self.usb_deletions = tk.BooleanVar(value=False)
        self.virus_check = tk.BooleanVar(value=True)
        self.record = ({}, {}, "")      # sync record: (document, this pair's files, problem)
        self.load_settings()

        self.build_ui()
        self.root.after(100, self.poll_queue)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ------------------------------------------------------------- layout
    def build_ui(self):
        if not FIELD_TESTED:
            tk.Label(self.root, text=BANNER, bg="#FFD700", fg="#000000", font=("TkDefaultFont", 10, "bold"),
                     padx=6, pady=4, wraplength=1200).pack(fill="x")
        top = ttk.Frame(self.root, padding=6)
        top.pack(fill="x")

        ttk.Label(top, text="Source (PC or NAS):").grid(row=0, column=0, sticky="w")
        ttk.Entry(top, textvariable=self.src_var).grid(row=0, column=1, sticky="ew", padx=4)
        ttk.Button(top, text="Browse...", command=lambda: self.browse(self.src_var)).grid(row=0, column=2)

        ttk.Label(top, text="Destination (USB):").grid(row=1, column=0, sticky="w")
        ttk.Entry(top, textvariable=self.dst_var).grid(row=1, column=1, sticky="ew", padx=4)
        ttk.Button(top, text="Browse...", command=lambda: self.browse(self.dst_var, usb=True)).grid(row=1, column=2)
        top.columnconfigure(1, weight=1)

        bar = ttk.Frame(self.root, padding=(6, 0))
        bar.pack(fill="x")
        self.btn_scan = ttk.Button(bar, text="Scan", command=self.start_scan)
        self.btn_scan.pack(side="left")
        self.btn_commit = ttk.Button(bar, text="Commit (copy)", command=self.start_commit, state="disabled")
        self.btn_commit.pack(side="left", padx=4)
        self.btn_cancel = ttk.Button(bar, text="Cancel", command=self.cancel, state="disabled")
        self.btn_cancel.pack(side="left")
        ttk.Checkbutton(bar, text="Show differences only", variable=self.diff_only,
                        command=self.refresh_trees).pack(side="left", padx=(12, 6))
        ttk.Button(bar, text="About", command=self.about).pack(side="right")
        ttk.Button(bar, text="Open log folder", command=self.open_logs).pack(side="right", padx=4)

        opts = ttk.Frame(self.root, padding=(6, 4, 6, 0))
        opts.pack(fill="x")
        ttk.Checkbutton(opts, text="Include hidden and system files", variable=self.include_hidden,
                        command=self.options_changed).pack(side="left", padx=(0, 8))
        ttk.Checkbutton(opts, text="Ignore daylight-saving / time-zone shifts", variable=self.allow_dst,
                        command=self.options_changed).pack(side="left", padx=8)
        ttk.Checkbutton(opts, text="Pass on deletions from source", variable=self.pass_deletions,
                        command=self.options_changed).pack(side="left", padx=8)
        ttk.Checkbutton(opts, text="...and from USB", variable=self.usb_deletions,
                        command=self.options_changed).pack(side="left", padx=(0, 8))
        ttk.Checkbutton(opts, text="Virus-check files from USB", variable=self.virus_check).pack(side="left", padx=8)
        ttk.Checkbutton(opts, text="Verify copies (slower)", variable=self.verify).pack(side="left", padx=8)

        panes = ttk.PanedWindow(self.root, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=6, pady=6)
        self.src_tree, self.src_head = self.make_tree(panes, "SOURCE")
        self.dst_tree, self.dst_head = self.make_tree(panes, "DESTINATION")

        # Keep the two trees in step: selecting or opening a folder on one
        # side does the same on the other (both trees use the same row ids).
        for a, b in ((self.src_tree, self.dst_tree), (self.dst_tree, self.src_tree)):
            a.bind("<<TreeviewSelect>>", lambda e, a=a, b=b: self.sync_select(a, b))
            a.bind("<<TreeviewOpen>>", lambda e, a=a, b=b: self.sync_open(a, b, True))
            a.bind("<<TreeviewClose>>", lambda e, a=a, b=b: self.sync_open(a, b, False))

        bottom = ttk.Frame(self.root, padding=6)
        bottom.pack(fill="x")
        self.progress = ttk.Progressbar(bottom, mode="determinate")
        self.progress.pack(fill="x")
        self.status = ttk.Label(bottom, text="Choose the two folders and press Scan.")
        self.status.pack(fill="x", pady=(4, 0))
        self.detail = ttk.Label(bottom, text="", foreground=ORANGE, wraplength=1200, justify="left")
        self.detail.pack(fill="x")

    def make_tree(self, panes, title):
        frame = ttk.Frame(panes)
        head = ttk.Label(frame, text=title, font=("TkDefaultFont", 10, "bold"))
        head.pack(fill="x")
        cols = ("size", "modified", "status")
        tree = ttk.Treeview(frame, columns=cols, selectmode="browse")
        tree.heading("#0", text="Name")
        tree.heading("size", text="Size")
        tree.heading("modified", text="Modified")
        tree.heading("status", text="Action")
        tree.column("#0", width=280)
        tree.column("size", width=80, anchor="e")
        tree.column("modified", width=135)
        tree.column("status", width=100)
        for st, colour in COLOURS.items():
            tree.tag_configure(st, foreground=colour)
        tree.tag_configure("missing", foreground="#999999")
        tree.tag_configure("folderdiff", foreground="#C00000")
        ys = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=ys.set)
        ys.pack(side="right", fill="y")
        tree.pack(fill="both", expand=True)
        panes.add(frame, weight=1)
        return tree, head

    # ------------------------------------------------------------ helpers
    def browse(self, var, usb=False):
        start = var.get() if os.path.isdir(var.get()) else None
        if not start and usb and sys.platform.startswith("linux"):
            media = os.path.join("/media", os.environ.get("USER", ""))
            start = media if os.path.isdir(media) else None
        path = filedialog.askdirectory(initialdir=start, mustexist=True)
        if path:
            var.set(os.path.normpath(path))

    def set_busy(self, busy):
        """Enable/disable buttons to match whether a job is running."""
        self.busy = busy
        self.btn_scan.config(state="disabled" if busy else "normal")
        self.btn_cancel.config(state="normal" if busy else "disabled")
        can_commit = (not busy) and bool(self.pending_actions())
        self.btn_commit.config(state="normal" if can_commit else "disabled")

    def cancel(self):
        self.cancel_flag = True
        self.status.config(text="Cancelling... (files already being copied will finish)")

    def options_changed(self):
        """Hidden-file and time-shift options change what a scan finds,
        so old results are cleared and a new scan is required."""
        if self.entries and not self.busy:
            self.clear_results("Options changed. Press Scan to update the comparison.")

    def clear_results(self, message):
        self.entries, self.src_scan, self.dst_scan = {}, None, None
        self.refresh_trees()
        self.set_busy(False)
        self.status.config(text=message)

    def pending_actions(self):
        if not self.entries or not self.src_scan:
            return []
        return eng.build_actions(self.entries, self.src_scan, self.dst_scan)

    def check_folders(self):
        """Return True if both folders exist and are separate."""
        s, d = self.src_var.get().strip(), self.dst_var.get().strip()
        if not s or not d:
            messagebox.showerror(APP_TITLE, "Please choose both a source and a destination folder.")
            return False
        if not os.path.isdir(s):
            messagebox.showerror(APP_TITLE, f"Source folder not found:\n{s}\n\n"
                                 "If it is on the NAS, check the drive letter is connected.")
            return False
        if not os.path.isdir(d):
            messagebox.showerror(APP_TITLE, f"Destination folder not found:\n{d}\n\n"
                                 "Is the USB drive plugged in?")
            return False
        rs, rd = os.path.normcase(os.path.realpath(s)), os.path.normcase(os.path.realpath(d))
        if rs == rd or rd.startswith(rs.rstrip(os.sep) + os.sep) or rs.startswith(rd.rstrip(os.sep) + os.sep):
            messagebox.showerror(APP_TITLE, "Source and destination must be separate folders\n"
                                            "(one cannot be inside the other).")
            return False
        return True

    # --------------------------------------------------------------- scan
    def start_scan(self, update_record=False):
        if self.busy or not self.check_folders():
            return
        self.save_settings()
        self.cancel_flag = False
        self.set_busy(True)
        self.btn_commit.config(state="disabled")
        self.detail.config(text="")
        self.progress.config(mode="indeterminate")
        self.progress.start(10)
        self.status.config(text="Scanning...")
        args = (self.src_var.get().strip(), self.dst_var.get().strip(),
                self.allow_dst.get(), self.include_hidden.get(),
                self.pass_deletions.get(), self.usb_deletions.get(), update_record)
        threading.Thread(target=self.scan_worker, args=args, daemon=True).start()

    def scan_worker(self, src, dst, allow, hidden, deletions, usb_deletions, update_record):
        """Runs on a background thread.  Never touches the window."""
        try:
            t0 = time.time()
            counts = {"src": 0, "dst": 0}

            def prog(side):
                def f(n):
                    counts[side] = n
                    self.q.put(("status", f"Scanning...  source {counts['src']:,} files,  "
                                          f"destination {counts['dst']:,} files"))
                return f

            cancel = lambda: self.cancel_flag
            # Scan both drives at the same time (they are different devices)
            with ThreadPoolExecutor(max_workers=2) as pool:
                fsd = pool.submit(eng.probe_drive, src)
                fdd = pool.submit(eng.probe_drive, dst)
                fs = pool.submit(eng.scan_tree, src, prog("src"), cancel, hidden)
                fd = pool.submit(eng.scan_tree, dst, prog("dst"), cancel, hidden)
                sdrive, ddrive = fsd.result(), fdd.result()
                ss, ds = fs.result(), fd.result()
            if self.cancel_flag or ss.cancelled or ds.cancelled:
                self.q.put(("scan_cancelled", None))
                return
            doc, rec, problem = eng.load_sync_record(src, dst)
            if update_record and not (ss.top_unreadable or ds.top_unreadable):
                # Right after a commit: remember what is now identical on both sides
                plain = eng.compare(ss, ds, allow, sdrive, ddrive)
                rec = eng.update_sync_record(rec, ss, ds, plain)
                try:
                    eng.save_sync_record(src, dst, doc, rec)
                    doc, rec, problem = eng.load_sync_record(src, dst)
                except OSError as e:
                    problem = f"the sync record could not be saved on the USB drive ({eng.describe_error(e)})"
            entries = eng.compare(ss, ds, allow, sdrive, ddrive,
                                  record=rec if deletions else None, usb_deletions=usb_deletions)
            self.q.put(("scan_done", (src, dst, ss, ds, (sdrive, ddrive), entries,
                                      time.time() - t0, (doc, rec, problem))))
        except Exception:
            self.q.put(("worker_error", ("scanning", traceback.format_exc())))

    def scan_finished(self, data):
        src, dst, self.src_scan, self.dst_scan, self.drives, self.entries, secs, self.record = data
        self.scanned_paths = (src, dst)
        ss, ds = self.src_scan, self.dst_scan
        self.progress.stop()
        self.progress.config(mode="determinate", value=0)
        self.refresh_trees()
        self.set_busy(False)
        text = self.summary() + f"   (scan {secs:.1f} s)"
        hidden = ss.skipped_hidden + ds.skipped_hidden
        if hidden:
            text += f"   {hidden:,} hidden/system items skipped."
        if not self.record[1]:
            text += "   (First backup to this USB folder: no sync record yet, so deletions can't be recognised.)"
        self.status.config(text=text)
        if self.record[2]:
            messagebox.showwarning(APP_TITLE, f"Note: {self.record[2]}.\n\nDeletions will not be "
                                              "recognised this time; files missing on one side are "
                                              "copied back as before. A new record is written after "
                                              "the next Commit.")

        if ss.top_unreadable or ds.top_unreadable:
            which = src if ss.top_unreadable else dst
            messagebox.showerror(APP_TITLE, f"The folder could not be read:\n{which}\n\n"
                                 "Nothing will be copied. Check the drive or network connection "
                                 "and press Scan again.")
        problems = self.scan_problems()
        if problems:
            log_path = self.write_scan_log(problems)
            messagebox.showwarning(
                APP_TITLE,
                f"{len(problems):,} items need your attention (they will NOT be copied).\n\n"
                f"First few:\n" + "\n".join(problems[:8]) +
                (f"\n\nFull list: {log_path}" if log_path else ""))
        if eng.looks_like_time_shift(self.entries):
            messagebox.showwarning(
                APP_TITLE, "Many files have the same size but dates that differ by an exact number "
                           "of hours.\n\nThis usually means a computer's clock or time zone is set "
                           "differently, not that the files were edited. They are marked orange and "
                           "will not be copied. Check the clock and time-zone settings.")
        for drive, name in ((self.drives[0], "source"), (self.drives[1], "destination")):
            if drive and drive.writable is False:
                messagebox.showwarning(APP_TITLE, f"The {name} folder cannot be written to "
                                                  f"({drive.error}).\nCopies to it will fail.")

    def scan_problems(self):
        """Lines describing everything that needs a person: unreadable items,
        skipped links, and every file with an attention status."""
        ss, ds = self.src_scan, self.dst_scan
        lines = [f"[source] {x}" for x in ss.errors] + [f"[USB] {x}" for x in ds.errors]
        lines += [f"[source] {eng.safe_text(x)}: link/shortcut, not followed" for x in ss.links]
        lines += [f"[USB] {eng.safe_text(x)}: link/shortcut, not followed" for x in ds.links]
        for rel in sorted(self.entries):
            e = self.entries[rel]
            if e.status in eng.ATTENTION and e.status != eng.UNREADABLE:
                lines.append(f"{eng.safe_text(rel)}: {e.status}" + (f" ({e.note})" if e.note else ""))
        return lines

    def write_scan_log(self, lines):
        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            path = os.path.join(LOG_DIR, time.strftime("scan_problems_%Y%m%d_%H%M%S.txt"))
            with open(path, "w", encoding="utf-8", errors="backslashreplace") as f:
                f.write(f"{APP_TITLE} {APP_VERSION} - items that need attention\n")
                f.write(f"Source:      {self.scanned_paths[0]}\nDestination: {self.scanned_paths[1]}\n\n")
                f.write("\n".join(lines) + "\n\nWhat the reasons mean:\n")
                for st, text in eng.EXPLAIN.items():
                    f.write(f"  {st}: {text}\n")
            return path
        except OSError:
            return None

    def summary(self):
        c = eng.count_statuses(self.entries)
        to_dst = sum(c.get(s, 0) for s in eng.COPY_TO_DST)
        to_src = sum(c.get(s, 0) for s in eng.COPY_TO_SRC)
        att = sum(c.get(s, 0) for s in eng.ATTENTION)
        dels = c.get(eng.DELETED_ON_SRC, 0) + c.get(eng.DELETED_ON_DST, 0)
        txt = (f"{len(self.entries):,} files.  Same: {c.get(eng.SAME, 0):,}.  "
               f"To copy \u2192 USB: {to_dst:,}.  To copy \u2190 source: {to_src:,}.")
        if dels:
            txt += f"  Deleted on one side (other copy \u2192 _Recycle): {dels:,}."
        if att:
            txt += f"  Check by hand (orange, not copied): {att:,}."
        return txt

    # -------------------------------------------------------------- trees
    def refresh_trees(self):
        """Rebuild both trees from self.entries."""
        for t in (self.src_tree, self.dst_tree):
            t.delete(*t.get_children())
        self.iids = {}
        src, dst = self.scanned_paths if self.entries else (self.src_var.get(), self.dst_var.get())
        self.src_head.config(text=f"SOURCE:  {src}")
        self.dst_head.config(text=f"DESTINATION:  {dst}")
        if not self.entries:
            return
        only = self.diff_only.get()
        rels = [r for r, e in self.entries.items() if not (only and e.status == eng.SAME)]
        if not rels:
            for t in (self.src_tree, self.dst_tree):
                t.insert("", "end", iid="none", text="(no differences - everything is up to date)")
            return
        # Folders before files at each level, alphabetical, ignoring case
        rels.sort(key=lambda r: [p.lower() for p in r.split(os.sep)])
        folder_ids = {}
        diff_folders = {}
        for rel in rels:
            parts = rel.split(os.sep)
            parent = ""
            for i in range(len(parts) - 1):
                key = eng.path_key(os.sep.join(parts[: i + 1]))
                fid = folder_ids.get(key)
                if fid is None:
                    fid = folder_ids[key] = f"d{len(folder_ids)}"
                    for t in (self.src_tree, self.dst_tree):
                        t.insert(parent, "end", iid=fid, text=eng.safe_text(parts[i]))
                if self.entries[rel].status != eng.SAME:
                    diff_folders[fid] = diff_folders.get(fid, 0) + 1
                parent = fid
            self.add_file_row(parent, rel, parts[-1])
        for fid, n in diff_folders.items():
            for t in (self.src_tree, self.dst_tree):
                t.item(fid, tags=("folderdiff",), values=("", "", f"{n} differ"))

    def add_file_row(self, parent, rel, name):
        e = self.entries[rel]
        fid = f"f{len(self.iids)}"
        self.iids[fid] = rel
        name = eng.safe_text(name)
        for tree, scan, srel in ((self.src_tree, self.src_scan, e.src_rel),
                                 (self.dst_tree, self.dst_scan, e.dst_rel)):
            info = scan.files.get(srel) if srel else None
            if info:
                vals = (fmt_size(info[0]), fmt_time(info[1]), ARROWS[e.status])
                tree.insert(parent, "end", iid=fid, text=name, values=vals, tags=(e.status,))
            else:
                tree.insert(parent, "end", iid=fid, text=name + "   (missing)",
                            values=("", "", ARROWS[e.status]), tags=("missing",))

    def sync_select(self, a, b):
        sel = a.selection()
        if sel:
            self.show_detail(sel[0])
        if self.syncing:
            return
        if sel and b.exists(sel[0]):
            self.syncing = True
            b.selection_set(sel[0])
            b.see(sel[0])
            self.root.after_idle(lambda: setattr(self, "syncing", False))

    def show_detail(self, iid):
        """Explain an orange row in plain words under the status line."""
        e = self.entries.get(self.iids.get(iid, ""))
        if e and (e.status in eng.ATTENTION or e.status in eng.EXPLAIN):
            self.detail.config(text=f"{eng.safe_text(e.rel)}:  {eng.EXPLAIN[e.status]}"
                                    + (f"  ({e.note})" if e.note else ""))
        else:
            self.detail.config(text="")

    def sync_open(self, a, b, is_open):
        iid = a.focus()
        if iid and b.exists(iid):
            b.item(iid, open=is_open)

    # ------------------------------------------------------------- commit
    def start_commit(self):
        if self.busy:
            return
        src, dst = self.scanned_paths
        if (src, dst) != (self.src_var.get().strip(), self.dst_var.get().strip()):
            messagebox.showwarning(APP_TITLE, "The folders were changed after the scan.\n"
                                              "Please press Scan again before copying.")
            return
        for root, scan in ((src, self.src_scan), (dst, self.dst_scan)):
            why = eng.root_problem(root, scan.dev)
            if why:
                messagebox.showerror(APP_TITLE, f"{why}\n\nCheck the USB drive and NAS connection, "
                                                "then Scan again.")
                return
        actions = self.pending_actions()
        if not actions:
            messagebox.showinfo(APP_TITLE, "Nothing to copy.")
            return

        copies = [a for a in actions if a.kind == "copy"]
        to_dst = [a for a in copies if a.to_dst]
        to_src = [a for a in copies if not a.to_dst]
        del_usb = [a for a in actions if a.kind == "recycle" and a.to_dst]
        del_src = [a for a in actions if a.kind == "recycle" and not a.to_dst]
        total = sum(a.size for a in actions)

        # Sanity checks that catch "wrong folder" and "drive not connected"
        n_src, n_dst = len(self.src_scan.files), len(self.dst_scan.files)
        if n_src == 0 and n_dst > 0:
            if not messagebox.askyesno(APP_TITLE, "WARNING: the SOURCE folder is empty.\n\n"
                                       f"{n_dst:,} files would be copied from the USB drive INTO it.\n"
                                       "Is the NAS / drive connected and is this the right folder?\n\n"
                                       "Continue anyway?", icon="warning", default="no"):
                return
        elif len(to_src) > 20 and len(to_src) > 0.5 * max(1, n_src):
            if not messagebox.askyesno(APP_TITLE, f"WARNING: {len(to_src):,} files would be copied from "
                                       "the USB drive INTO the source folder. That is more than half "
                                       "of the source.\n\nDid you choose the matching folders on both "
                                       "sides?\n\nContinue anyway?", icon="warning", default="no"):
                return

        for dels, where, n in ((del_usb, "the USB drive", n_dst), (del_src, "the SOURCE", n_src)):
            if len(dels) > 20 and len(dels) > 0.1 * max(1, n):
                if not messagebox.askyesno(APP_TITLE, f"WARNING: {len(dels):,} files were deleted on the "
                                           f"other side since the last backup, so their copies on {where} "
                                           "would be moved to _Recycle.\n\nThat is a lot. Is the right "
                                           "folder chosen, and is the drive or NAS fully connected?\n\n"
                                           "Continue anyway?", icon="warning", default="no"):
                    return

        # Make sure each target drive has room before starting
        clusters = {d.root: d.cluster for d in self.drives if d}
        space = eng.space_check(actions, clusters)
        if space:
            if not messagebox.askyesno(APP_TITLE, "There may not be enough free space:\n\n"
                                       + "\n".join(space) +
                                       "\n\nCopy anyway?  (The copy stops by itself if a drive fills up.)",
                                       icon="warning", default="no"):
                return

        over = sum(1 for a in copies if a.overwrite)
        att = sum(1 for e in self.entries.values() if e.status in eng.ATTENTION)
        msg = (f"Copy {len(copies):,} files ({fmt_size(total)})?\n\n"
               f"  Source \u2192 USB:  {len(to_dst):,}\n"
               f"  USB \u2192 Source:  {len(to_src):,}\n")
        if del_usb or del_src:
            msg += (f"\nDeleted since the last backup:\n"
                    f"  {len(del_usb):,} USB copies of files deleted from the source\n"
                    f"  {len(del_src):,} source copies of files deleted from the USB\n"
                    f"will be moved to '{eng.RECYCLE_NAME}'.\n")
        msg += (f"\n{over:,} older copies will be moved to a '{eng.RECYCLE_NAME}' folder\n"
                f"inside their own directory. Nothing is erased.")
        if att:
            msg += f"\n\n{att:,} orange 'check by hand' files will be left alone."
        scanner = None
        if self.virus_check.get() and to_src:
            scanner = self.get_scanner(len(to_src))
            if scanner == "stop":
                return
            if scanner:
                msg += (f"\n\nThe {len(to_src):,} files coming from the USB drive will first be "
                        f"checked for viruses with {scanner.name}.")
            else:
                msg += "\n\nFiles from the USB drive will NOT be virus-checked."
        if not messagebox.askokcancel(APP_TITLE, msg):
            return
        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            log_path = os.path.join(LOG_DIR, time.strftime("backup_%Y%m%d_%H%M%S.txt"))
            open(log_path, "w").close()
        except OSError as e:
            if not messagebox.askyesno(APP_TITLE, f"Cannot create the log file ({eng.describe_error(e)}).\n"
                                                  "Copy without a log?"):
                return
            log_path = None
        self.cancel_flag = False
        self.set_busy(True)
        self.btn_commit.config(state="disabled")
        self.progress.config(mode="determinate", maximum=len(actions), value=0)
        threading.Thread(target=self.commit_worker,
                         args=(actions, log_path, src, dst, self.verify.get(),
                               self.include_hidden.get(), self.allow_dst.get(), scanner),
                         daemon=True).start()

    def get_scanner(self, n_files):
        """Find the virus scanner, offering to install ClamAV on Mint.
        Returns a Scanner, None (copy without a check, user agreed) or "stop"."""
        sc = vs.find_scanner()
        if sc and sc.ready:
            return sc
        if not vs.IS_WINDOWS:
            if sc is None:
                q = ("The ClamAV virus scanner is not installed on this computer.\n\n"
                     "Download and install it now? Your password will be asked for. "
                     "It takes a few minutes; press Commit again when it has finished.")
                cmd = vs.install_command()
            else:
                q = (f"{sc.problem}.\n\nDownload the virus list now? Your password will be asked "
                     "for. Press Commit again when it has finished.")
                cmd = vs.update_command()
            if cmd and messagebox.askyesno(APP_TITLE, q):
                self.start_install(cmd)
                return "stop"
            if not cmd:
                messagebox.showinfo(APP_TITLE, "To install ClamAV, open a terminal and type:\n\n"
                                               f"    {vs.MANUAL_INSTALL}")
        if messagebox.askyesno(APP_TITLE, f"No virus scanner is available, so the {n_files:,} files "
                                          "coming from the USB drive can't be checked.\n\n"
                                          "Copy them without a virus check?", icon="warning", default="no"):
            return None
        return "stop"

    def start_install(self, cmd):
        self.set_busy(True)
        self.btn_cancel.config(state="disabled")
        self.progress.config(mode="indeterminate")
        self.progress.start(10)
        self.status.config(text="Installing / updating the ClamAV virus scanner (this can take a few minutes)...")

        def work():
            ok, out = vs.run_command(cmd)
            self.q.put(("install_done", (ok, out)))
        threading.Thread(target=work, daemon=True).start()

    def install_finished(self, data):
        ok, out = data
        self.progress.stop()
        self.progress.config(mode="determinate", value=0)
        self.set_busy(False)
        sc = vs.find_scanner()
        if sc and sc.ready:
            self.status.config(text="ClamAV is ready. Press Commit to copy.")
            messagebox.showinfo(APP_TITLE, "ClamAV is installed and ready.\nPress Commit (copy) again.")
        else:
            write_crash_log("ClamAV install/update output:\n" + out)
            self.status.config(text="ClamAV could not be set up.")
            messagebox.showwarning(APP_TITLE, "ClamAV could not be set up"
                                   + (f" ({sc.problem})" if sc else "") + ".\n\n"
                                   f"You can install it in a terminal with:\n    {vs.MANUAL_INSTALL}\n\n"
                                   "Details are in crash.log in the log folder.")

    def commit_worker(self, actions, log_path, src, dst, verify, hidden, allow, scanner):
        """Runs on a background thread.  Never touches the window."""
        lf = None
        try:
            t0 = time.time()
            if log_path:
                lf = open(log_path, "w", encoding="utf-8", errors="backslashreplace")
            lock = threading.Lock()

            def log(line):
                if lf:
                    with lock:
                        lf.write(line + "\n")
                        lf.flush()

            sd, dd = self.drives
            log(f"{APP_TITLE} {APP_VERSION} log  {time.ctime()}")
            if not FIELD_TESTED:
                log("NOTE: this version has not been field-tested yet (under construction).")
            log(f"Computer:    {platform.platform()}  (Python {platform.python_version()})")
            log(f"Source:      {src}   [{sd.describe() if sd else '?'}]")
            log(f"Destination: {dst}   [{dd.describe() if dd else '?'}]")
            log(f"Options:     hidden files {'included' if hidden else 'skipped'}, "
                f"time-shift allowance {'on' if allow else 'off'}, "
                f"verify {'on' if verify else 'off'}")
            log(f"Files to copy: {len(actions)}\n")

            tidied = eng.tidy_leftovers(self.src_scan, log) + eng.tidy_leftovers(self.dst_scan, log)
            if tidied:
                log("")

            # Virus check of everything coming in from the USB drive
            blocked = []
            incoming = [a for a in actions if a.kind == "copy" and not a.to_dst]
            if scanner and incoming:
                self.q.put(("status", f"Checking {len(incoming):,} files from the USB drive for "
                                      f"viruses with {scanner.name}..."))
                log(f"Virus check of {len(incoming)} incoming files with {scanner.name} ({scanner.path})")
                rep = vs.scan_files(scanner, [a.from_path for a in incoming],
                                    cancel=lambda: self.cancel_flag)
                bad = {}
                for p, name in rep.infected.items():
                    bad[p] = f"VIRUS FOUND ({name}) - not copied, left on the USB drive"
                for p, why in rep.failed.items():
                    bad.setdefault(p, f"{why} - not copied")
                for p, why in bad.items():
                    log(("VIRUS   " if p in rep.infected else "NOT CHECKED ") + f"{eng.safe_text(p)}\n        {why}")
                blocked = [f"{eng.safe_text(a.rel)}: {bad[a.from_path]}" for a in incoming if a.from_path in bad]
                actions = [a for a in actions if a.from_path not in bad]
                log(f"Virus check: {rep.clean} clean, {len(rep.infected)} infected, "
                    f"{len(rep.failed)} could not be checked\n")
            elif incoming:
                log("Virus check: OFF or no scanner available - incoming files were not checked\n")

            def prog(done, total):
                self.q.put(("copy_progress", (done, total)))

            res = eng.run_actions(actions, workers=eng.COPY_WORKERS, progress=prog, log=log,
                                  cancel=lambda: self.cancel_flag, verify=verify)
            secs = time.time() - t0
            att = [e for e in self.entries.values() if e.status in eng.ATTENTION]
            if att:
                log(f"\nLeft alone - check by hand ({len(att)}):")
                for e in sorted(att, key=lambda x: x.rel):
                    log(f"  {eng.safe_text(e.rel)}: {e.status}" + (f" ({e.note})" if e.note else ""))
            log(f"\nCopied {res.copied} files, {fmt_size(res.nbytes)}, in {secs:.1f} s.  "
                f"Failed: {len(res.errors)}.  Skipped (changed since scan): {len(res.skipped)}.")
            if res.stopped:
                log(f"Run ended early: {res.stopped}")
            res.blocked = blocked
            self.q.put(("copy_done", (res, secs, log_path)))
        except Exception:
            self.q.put(("worker_error", ("copying", traceback.format_exc())))
        finally:
            if lf:
                try:
                    lf.close()
                except OSError:
                    pass

    def commit_finished(self, data):
        res, secs, log_path = data
        self.set_busy(False)
        if self.closing:
            self.root.destroy()
            return
        rate = res.nbytes / secs / 1048576 if secs > 0 else 0
        msg = f"Copied {res.copied:,} files ({fmt_size(res.nbytes)}) in {secs:.1f} s  ({rate:.1f} MB/s)."
        if res.recycled:
            msg += f"\nMoved {res.recycled:,} copies of deleted files to _Recycle."
        blocked = getattr(res, "blocked", [])
        if blocked:
            msg = (f"{len(blocked):,} files from the USB drive were NOT copied because of the virus "
                   f"check:\n" + "\n".join(blocked[:6]) + "\n\n" + msg)
        if res.stopped == "cancelled":
            msg = "Cancelled.\n\n" + msg
        elif res.stopped:
            msg = f"{res.stopped}\n\n" + msg
        if res.errors:
            msg += (f"\n\n{len(res.errors):,} files could not be copied "
                    f"(the originals are untouched). First few:\n" + "\n".join(res.errors[:6]))
        if res.skipped:
            msg += (f"\n\n{len(res.skipped):,} files were left alone because they changed after "
                    f"the scan. First few:\n" + "\n".join(res.skipped[:4]))
        if log_path:
            msg += f"\n\nFull details: {log_path}"
        bad = res.errors or res.stopped or res.skipped or blocked
        (messagebox.showwarning if bad else messagebox.showinfo)(APP_TITLE, msg)
        self.start_scan(update_record=True)   # rescan, and save the sync record on the USB drive

    # ---------------------------------------------------------- the queue
    def poll_queue(self):
        """Apply messages from the worker threads (runs on the main thread)."""
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "status":
                    self.status.config(text=data)
                elif kind == "scan_done":
                    if self.closing:
                        self.root.destroy()
                        return
                    self.scan_finished(data)
                elif kind == "scan_cancelled":
                    if self.closing:
                        self.root.destroy()
                        return
                    self.progress.stop()
                    self.progress.config(mode="determinate", value=0)
                    self.set_busy(False)
                    self.status.config(text="Scan cancelled.")
                elif kind == "copy_progress":
                    done, total = data
                    self.progress.config(value=done)
                    self.status.config(text=("Finishing the files being copied, then closing...  "
                                             if self.closing else "Copying...  ")
                                       + f"{done:,} of {total:,}")
                elif kind == "copy_done":
                    self.commit_finished(data)
                    if self.closing:
                        return
                elif kind == "install_done":
                    self.install_finished(data)
                elif kind == "worker_error":
                    self.worker_failed(*data)
                    if self.closing:
                        self.root.destroy()
                        return
        except queue.Empty:
            pass
        except Exception:
            self.on_ui_error(*sys.exc_info())
        self.root.after(100, self.poll_queue)

    def worker_failed(self, what, tb):
        write_crash_log(tb)
        self.progress.stop()
        self.progress.config(mode="determinate", value=0)
        self.set_busy(False)
        self.status.config(text=f"An unexpected error stopped the {what}.")
        if not self.closing:
            messagebox.showerror(APP_TITLE, f"An unexpected error stopped the {what}.\n\n"
                                            f"{tb.strip().splitlines()[-1]}\n\n"
                                            f"Details were saved to {os.path.join(LOG_DIR, 'crash.log')}")

    def on_ui_error(self, exc_type, exc, tb):
        """Called by tkinter for any error inside a button or event handler."""
        text = "".join(traceback.format_exception(exc_type, exc, tb))
        write_crash_log(text)
        try:
            messagebox.showerror(APP_TITLE, f"Unexpected error:\n{exc}\n\n"
                                            f"Details were saved to {os.path.join(LOG_DIR, 'crash.log')}")
        except Exception:
            pass

    # ----------------------------------------------------------- settings
    def load_settings(self):
        """Restore last folders and options; a missing or damaged file is ignored."""
        try:
            with open(SETTINGS, encoding="utf-8") as f:
                s = json.load(f)
            self.src_var.set(str(s.get("source", "")))
            self.dst_var.set(str(s.get("destination", "")))
            self.allow_dst.set(bool(s.get("allow_dst", True)))
            self.include_hidden.set(bool(s.get("include_hidden", False)))
            self.verify.set(bool(s.get("verify", False)))
            self.pass_deletions.set(bool(s.get("pass_deletions", True)))
            self.usb_deletions.set(bool(s.get("usb_deletions", False)))
            self.virus_check.set(bool(s.get("virus_check", True)))
        except (OSError, ValueError, AttributeError, tk.TclError):
            pass

    def save_settings(self):
        try:
            tmp = SETTINGS + ".new"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"source": self.src_var.get(), "destination": self.dst_var.get(),
                           "allow_dst": self.allow_dst.get(),
                           "include_hidden": self.include_hidden.get(),
                           "verify": self.verify.get(),
                           "pass_deletions": self.pass_deletions.get(),
                           "usb_deletions": self.usb_deletions.get(),
                           "virus_check": self.virus_check.get(),
                           "version": APP_VERSION}, f, indent=2)
            os.replace(tmp, SETTINGS)
        except OSError:
            pass

    def open_logs(self):
        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            if sys.platform.startswith("win"):
                os.startfile(LOG_DIR)
            else:
                import subprocess
                subprocess.Popen(["xdg-open", LOG_DIR])
        except Exception as e:
            messagebox.showinfo(APP_TITLE, f"Logs are in:\n{LOG_DIR}\n\n(Could not open the folder: {e})")

    def about(self):
        messagebox.showinfo(APP_TITLE, f"{APP_TITLE}\nVersion {APP_VERSION}\n\n"
                                       f"{platform.platform()}\nPython {platform.python_version()}\n\n"
                                       f"Logs: {LOG_DIR}\n\n"
                                       + ("" if FIELD_TESTED else "UNDER CONSTRUCTION: not yet field-tested.\n\n") +
                                       "Licensed under the GNU GPL v3.\n"
                                       "Please quote the version number when reporting a problem.")

    def on_close(self):
        if self.busy:
            if not messagebox.askyesno(
                    APP_TITLE, "A job is running. Stop and close?\n\n"
                               "The files being copied right now will be finished first "
                               "(a few seconds), then the window closes."):
                return
            # Let the copies in progress finish cleanly; poll_queue closes
            # the window when the worker reports back.
            self.closing = True
            self.cancel_flag = True
            self.save_settings()
            self.status.config(text="Finishing the files being copied, then closing...")
            return
        self.save_settings()
        self.root.destroy()


def main():
    try:
        root = tk.Tk()
    except tk.TclError as e:
        print(f"Cannot open the window: {e}", file=sys.stderr)
        sys.exit(1)
    try:
        ttk.Style().theme_use("vista" if sys.platform.startswith("win") else "clam")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    if "--version" in sys.argv:
        print(f"{APP_TITLE} {APP_VERSION}")
        sys.exit(0)
    try:
        main()
    except Exception:
        write_crash_log(traceback.format_exc())
        raise
