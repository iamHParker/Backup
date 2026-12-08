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
  ~/BackupChecker_logs/        one log file per scan and per commit,
                               plus crash.log if something unexpected fails
  (~ is your home folder: C:\\Users\\<you> on Windows, /home/<you> on Mint)
"""

import json
import os
import queue
import sys
import threading
import time
import traceback
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from concurrent.futures import ThreadPoolExecutor

import backup_engine as eng

APP_TITLE = "Backup Checker"
APP_VERSION = "1.1"
SETTINGS = os.path.join(os.path.expanduser("~"), ".backup_checker.json")
LOG_DIR = os.path.join(os.path.expanduser("~"), "BackupChecker_logs")

# Text colour per status (used as Treeview row tags)
COLOURS = {
    eng.SAME: "#000000",
    eng.SRC_ONLY: "#C00000",      # red    - missing on the other side
    eng.DST_ONLY: "#C00000",
    eng.SRC_NEWER: "#0050C8",     # blue   - source is newer
    eng.DST_NEWER: "#8000A0",     # purple - USB is newer
    eng.CONFLICT: "#B06000",      # orange - same date, different size
}
# Text shown in the Action column
ARROWS = {
    eng.SAME: "",
    eng.SRC_ONLY: "copy  \u2192",
    eng.SRC_NEWER: "newer  \u2192",
    eng.DST_ONLY: "\u2190  copy",
    eng.DST_NEWER: "\u2190  newer",
    eng.CONFLICT: "check by hand",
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
        with open(os.path.join(LOG_DIR, "crash.log"), "a", encoding="utf-8") as f:
            f.write(f"\n===== {time.ctime()}  version {APP_VERSION} =====\n{text}\n")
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
        self.cancel_flag = False
        self.src_files = {}
        self.dst_files = {}
        self.statuses = {}
        self.scan_errors = []
        self.syncing = False
        self.scanned_paths = ("", "")   # folders the current results belong to

        self.src_var = tk.StringVar()
        self.dst_var = tk.StringVar()
        self.diff_only = tk.BooleanVar(value=True)
        self.allow_dst = tk.BooleanVar(value=True)
        self.include_hidden = tk.BooleanVar(value=False)
        self.load_settings()

        self.build_ui()
        self.root.after(100, self.poll_queue)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ------------------------------------------------------------- layout
    def build_ui(self):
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
        ttk.Checkbutton(bar, text="Include hidden and system files", variable=self.include_hidden,
                        command=self.options_changed).pack(side="left", padx=6)
        ttk.Checkbutton(bar, text="Ignore 1-hour daylight-saving shift", variable=self.allow_dst,
                        command=self.options_changed).pack(side="left", padx=6)
        ttk.Button(bar, text="Open log folder", command=self.open_logs).pack(side="right")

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
        """Hidden-file and daylight-saving options change what a scan finds,
        so old results are cleared and a new scan is required."""
        if self.statuses and not self.busy:
            self.clear_results("Options changed. Press Scan to update the comparison.")

    def clear_results(self, message):
        self.statuses, self.src_files, self.dst_files = {}, {}, {}
        self.refresh_trees()
        self.set_busy(False)
        self.status.config(text=message)

    def pending_actions(self):
        if not self.statuses:
            return []
        src, dst = self.scanned_paths
        return eng.build_actions(self.statuses, src, dst)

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
    def start_scan(self):
        if self.busy or not self.check_folders():
            return
        self.save_settings()
        self.cancel_flag = False
        self.set_busy(True)
        self.btn_commit.config(state="disabled")
        self.progress.config(mode="indeterminate")
        self.progress.start(10)
        self.status.config(text="Scanning...")
        args = (self.src_var.get().strip(), self.dst_var.get().strip(),
                self.allow_dst.get(), self.include_hidden.get())
        threading.Thread(target=self.scan_worker, args=args, daemon=True).start()

    def scan_worker(self, src, dst, allow, hidden):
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
                fs = pool.submit(eng.scan_tree, src, prog("src"), cancel, hidden)
                fd = pool.submit(eng.scan_tree, dst, prog("dst"), cancel, hidden)
                src_files, e1, h1 = fs.result()
                dst_files, e2, h2 = fd.result()
            if self.cancel_flag:
                self.q.put(("scan_cancelled", None))
                return
            statuses = eng.compare(src_files, dst_files, allow)
            errors = [f"[source] {e}" for e in e1] + [f"[USB] {e}" for e in e2]
            self.q.put(("scan_done", (src, dst, src_files, dst_files, statuses,
                                      errors, h1 + h2, time.time() - t0)))
        except Exception:
            self.q.put(("worker_error", ("scanning", traceback.format_exc())))

    def scan_finished(self, data):
        src, dst, self.src_files, self.dst_files, self.statuses, errors, hidden, secs = data
        self.scanned_paths = (src, dst)
        self.scan_errors = errors
        self.progress.stop()
        self.progress.config(mode="determinate", value=0)
        self.refresh_trees()
        self.set_busy(False)
        text = self.summary() + f"   (scan {secs:.1f} s)"
        if hidden:
            text += f"   {hidden:,} hidden/system items skipped."
        self.status.config(text=text)
        if errors:
            log_path = self.write_scan_log(errors)
            messagebox.showwarning(
                APP_TITLE,
                f"{len(errors):,} files or folders could not be read and were left out.\n"
                f"These are usually locked system files or folders you have no permission for.\n\n"
                f"First few:\n" + "\n".join(errors[:8]) +
                (f"\n\nFull list: {log_path}" if log_path else ""))

    def write_scan_log(self, errors):
        try:
            os.makedirs(LOG_DIR, exist_ok=True)
            path = os.path.join(LOG_DIR, time.strftime("scan_problems_%Y%m%d_%H%M%S.txt"))
            with open(path, "w", encoding="utf-8") as f:
                f.write(f"{APP_TITLE} {APP_VERSION} - items that could not be read\n")
                f.write(f"Source:      {self.scanned_paths[0]}\nDestination: {self.scanned_paths[1]}\n\n")
                f.write("\n".join(errors) + "\n")
            return path
        except OSError:
            return None

    def summary(self):
        c = {}
        for st in self.statuses.values():
            c[st] = c.get(st, 0) + 1
        to_dst = c.get(eng.SRC_ONLY, 0) + c.get(eng.SRC_NEWER, 0)
        to_src = c.get(eng.DST_ONLY, 0) + c.get(eng.DST_NEWER, 0)
        txt = (f"{len(self.statuses):,} files.  Same: {c.get(eng.SAME, 0):,}.  "
               f"To copy \u2192 USB: {to_dst:,}.  To copy \u2190 source: {to_src:,}.")
        if c.get(eng.CONFLICT):
            txt += f"  Same date, different size (left alone): {c[eng.CONFLICT]:,}."
        return txt

    # -------------------------------------------------------------- trees
    def refresh_trees(self):
        """Rebuild both trees from self.statuses."""
        for t in (self.src_tree, self.dst_tree):
            t.delete(*t.get_children())
        src, dst = self.scanned_paths if self.statuses else (self.src_var.get(), self.dst_var.get())
        self.src_head.config(text=f"SOURCE:  {src}")
        self.dst_head.config(text=f"DESTINATION:  {dst}")
        if not self.statuses:
            return
        only = self.diff_only.get()
        rels = [r for r, st in self.statuses.items() if not (only and st == eng.SAME)]
        if not rels:
            for t in (self.src_tree, self.dst_tree):
                t.insert("", "end", iid="none", text="(no differences - everything is up to date)")
            return
        # Folders before files at each level, alphabetical, ignoring case
        rels.sort(key=lambda r: [p.lower() for p in r.split(os.sep)])
        folders_made = set()
        diff_folders = {}
        for rel in rels:
            parts = rel.split(os.sep)
            parent = ""
            for i in range(len(parts) - 1):
                fid = "D:" + os.sep.join(parts[: i + 1])
                if fid not in folders_made:
                    for t in (self.src_tree, self.dst_tree):
                        t.insert(parent, "end", iid=fid, text=parts[i])
                    folders_made.add(fid)
                if self.statuses[rel] != eng.SAME:
                    diff_folders[fid] = diff_folders.get(fid, 0) + 1
                parent = fid
            self.add_file_row(parent, rel, parts[-1])
        for fid, n in diff_folders.items():
            for t in (self.src_tree, self.dst_tree):
                t.item(fid, tags=("folderdiff",), values=("", "", f"{n} to copy"))

    def add_file_row(self, parent, rel, name):
        st = self.statuses[rel]
        fid = "F:" + rel
        for tree, files in ((self.src_tree, self.src_files), (self.dst_tree, self.dst_files)):
            info = files.get(rel)
            if info:
                vals = (fmt_size(info[0]), fmt_time(info[1]), ARROWS[st])
                tree.insert(parent, "end", iid=fid, text=name, values=vals, tags=(st,))
            else:
                tree.insert(parent, "end", iid=fid, text=name + "   (missing)",
                            values=("", "", ARROWS[st]), tags=("missing",))

    def sync_select(self, a, b):
        if self.syncing:
            return
        sel = a.selection()
        if sel and b.exists(sel[0]):
            self.syncing = True
            b.selection_set(sel[0])
            b.see(sel[0])
            self.root.after_idle(lambda: setattr(self, "syncing", False))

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
        if not (os.path.isdir(src) and os.path.isdir(dst)):
            messagebox.showerror(APP_TITLE, "One of the folders is no longer available.\n"
                                            "Check the USB drive and NAS connection, then Scan again.")
            return
        actions = self.pending_actions()
        if not actions:
            messagebox.showinfo(APP_TITLE, "Nothing to copy.")
            return

        st = self.statuses
        to_dst = [r for r, v in st.items() if v in (eng.SRC_ONLY, eng.SRC_NEWER)]
        to_src = [r for r, v in st.items() if v in (eng.DST_ONLY, eng.DST_NEWER)]
        sizes = {os.path.join(src, r): self.src_files[r][0] for r in to_dst}
        sizes.update({os.path.join(dst, r): self.dst_files[r][0] for r in to_src})
        total = sum(sizes.values())

        # Make sure each target drive has room before starting
        space = eng.space_check(actions, sizes)
        if space:
            if not messagebox.askyesno(APP_TITLE, "There may not be enough free space:\n\n"
                                       + "\n".join(space) +
                                       "\n\nCopy anyway?  (The copy stops by itself if a drive fills up.)"):
                return

        over = sum(1 for a in actions if a[2])
        msg = (f"Copy {len(actions):,} files ({fmt_size(total)})?\n\n"
               f"  Source \u2192 USB:  {len(to_dst):,}\n"
               f"  USB \u2192 Source:  {len(to_src):,}\n\n"
               f"{over:,} older copies will be moved to a '{eng.RECYCLE_NAME}' folder\n"
               f"inside their own directory. Nothing is deleted.")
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
        threading.Thread(target=self.commit_worker, args=(actions, log_path, src, dst),
                         daemon=True).start()

    def commit_worker(self, actions, log_path, src, dst):
        """Runs on a background thread.  Never touches the window."""
        lf = None
        try:
            t0 = time.time()
            if log_path:
                lf = open(log_path, "w", encoding="utf-8")
                lf.write(f"{APP_TITLE} {APP_VERSION} log  {time.ctime()}\n")
                lf.write(f"Source:      {src}\nDestination: {dst}\n")
                lf.write(f"Files to copy: {len(actions)}\n\n")
            lock = threading.Lock()

            def log(line):
                if lf:
                    with lock:
                        lf.write(line + "\n")
                        lf.flush()

            def prog(done, total):
                self.q.put(("copy_progress", (done, total)))

            copied, nbytes, errors, stopped = eng.run_actions(
                actions, workers=4, progress=prog, log=log, cancel=lambda: self.cancel_flag)
            secs = time.time() - t0
            log(f"\nCopied {copied} files, {fmt_size(nbytes)}, in {secs:.1f} s.  Failed: {len(errors)}.")
            if stopped:
                log(f"Run ended early: {stopped}")
            self.q.put(("copy_done", (copied, nbytes, errors, stopped, secs, log_path)))
        except Exception:
            self.q.put(("worker_error", ("copying", traceback.format_exc())))
        finally:
            if lf:
                try:
                    lf.close()
                except OSError:
                    pass

    def commit_finished(self, data):
        copied, nbytes, errors, stopped, secs, log_path = data
        self.set_busy(False)
        rate = nbytes / secs / 1048576 if secs > 0 else 0
        msg = f"Copied {copied:,} files ({fmt_size(nbytes)}) in {secs:.1f} s  ({rate:.1f} MB/s)."
        if stopped == "cancelled":
            msg = "Cancelled.\n\n" + msg
        elif stopped:
            msg = f"{stopped}\n\n" + msg
        if errors:
            msg += (f"\n\n{len(errors):,} files could not be copied and were skipped "
                    f"(the originals are untouched). First few:\n" + "\n".join(errors[:8]))
        if log_path:
            msg += f"\n\nFull details: {log_path}"
        (messagebox.showwarning if (errors or stopped) else messagebox.showinfo)(APP_TITLE, msg)
        self.start_scan()      # rescan so the trees show the new state

    # ---------------------------------------------------------- the queue
    def poll_queue(self):
        """Apply messages from the worker threads (runs on the main thread)."""
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "status":
                    self.status.config(text=data)
                elif kind == "scan_done":
                    self.scan_finished(data)
                elif kind == "scan_cancelled":
                    self.progress.stop()
                    self.progress.config(mode="determinate", value=0)
                    self.set_busy(False)
                    self.status.config(text="Scan cancelled.")
                elif kind == "copy_progress":
                    done, total = data
                    self.progress.config(value=done)
                    self.status.config(text=f"Copying...  {done:,} of {total:,}")
                elif kind == "copy_done":
                    self.commit_finished(data)
                elif kind == "worker_error":
                    self.worker_failed(*data)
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
        except (OSError, ValueError, AttributeError, tk.TclError):
            pass

    def save_settings(self):
        try:
            with open(SETTINGS, "w", encoding="utf-8") as f:
                json.dump({"source": self.src_var.get(), "destination": self.dst_var.get(),
                           "allow_dst": self.allow_dst.get(),
                           "include_hidden": self.include_hidden.get()}, f, indent=2)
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

    def on_close(self):
        if self.busy and not messagebox.askyesno(
                APP_TITLE, "A job is running. Stop and close?\n"
                           "Files already being copied will be left as they were before."):
            return
        self.cancel_flag = True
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
    try:
        main()
    except Exception:
        write_crash_log(traceback.format_exc())
        raise
