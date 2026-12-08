"""
backup_app.py  -  window for BackupWindow (Windows) and BackupMint (Linux Mint).

Pick a source folder (local disk or mapped NAS drive) and a destination
folder (USB drive), press Scan to see the two trees side by side, then
press Commit to copy.  Nothing is copied until you press Commit.
"""

import json
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from concurrent.futures import ThreadPoolExecutor

import backup_engine as eng

APP_TITLE = "Backup Checker"
SETTINGS = os.path.join(os.path.expanduser("~"), ".backup_checker.json")
LOG_DIR = os.path.join(os.path.expanduser("~"), "BackupChecker_logs")

# colour per status (tree row tags)
COLOURS = {
    eng.SAME: "#000000",
    eng.SRC_ONLY: "#C00000",      # red
    eng.DST_ONLY: "#C00000",
    eng.SRC_NEWER: "#0050C8",     # blue
    eng.DST_NEWER: "#8000A0",     # purple
    eng.CONFLICT: "#B06000",      # orange
}
ARROWS = {
    eng.SAME: "",
    eng.SRC_ONLY: "copy  →",
    eng.SRC_NEWER: "newer  →",
    eng.DST_ONLY: "←  copy",
    eng.DST_NEWER: "←  newer",
    eng.CONFLICT: "check by hand",
}


def fmt_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0


def fmt_time(t):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(t))


class App:
    def __init__(self, root):
        self.root = root
        root.title(APP_TITLE)
        root.geometry("1250x750")
        self.q = queue.Queue()
        self.busy = False
        self.cancel_flag = False
        self.src_files = {}
        self.dst_files = {}
        self.statuses = {}
        self.syncing = False

        self.src_var = tk.StringVar()
        self.dst_var = tk.StringVar()
        self.diff_only = tk.BooleanVar(value=True)
        self.allow_dst = tk.BooleanVar(value=True)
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
                        command=self.refresh_trees).pack(side="left", padx=12)
        ttk.Checkbutton(bar, text="Ignore 1-hour daylight-saving shift", variable=self.allow_dst).pack(side="left")
        ttk.Button(bar, text="Open log folder", command=self.open_logs).pack(side="right")

        panes = ttk.PanedWindow(self.root, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=6, pady=6)
        self.src_tree, self.src_head = self.make_tree(panes, "SOURCE")
        self.dst_tree, self.dst_head = self.make_tree(panes, "DESTINATION")

        # keep the two trees in step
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
        start = var.get() or None
        if not start and usb and sys.platform.startswith("linux"):
            media = os.path.join("/media", os.environ.get("USER", ""))
            start = media if os.path.isdir(media) else None
        path = filedialog.askdirectory(initialdir=start, mustexist=True)
        if path:
            var.set(os.path.normpath(path))

    def set_busy(self, busy):
        self.busy = busy
        self.btn_scan.config(state="disabled" if busy else "normal")
        self.btn_cancel.config(state="normal" if busy else "disabled")
        can_commit = (not busy) and bool(self.pending_actions())
        self.btn_commit.config(state="normal" if can_commit else "disabled")

    def cancel(self):
        self.cancel_flag = True
        self.status.config(text="Cancelling...")

    def pending_actions(self):
        if not self.statuses:
            return []
        return eng.build_actions(self.statuses, self.src_var.get(), self.dst_var.get())

    def check_folders(self):
        s, d = self.src_var.get().strip(), self.dst_var.get().strip()
        if not os.path.isdir(s):
            messagebox.showerror(APP_TITLE, f"Source folder not found:\n{s}")
            return False
        if not os.path.isdir(d):
            messagebox.showerror(APP_TITLE, f"Destination folder not found:\n{d}\n\nIs the USB drive plugged in?")
            return False
        rs, rd = os.path.realpath(s), os.path.realpath(d)
        if rs == rd or rd.startswith(rs + os.sep) or rs.startswith(rd + os.sep):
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
        self.progress.config(mode="indeterminate")
        self.progress.start(10)
        self.status.config(text="Scanning...")
        src, dst, allow = self.src_var.get(), self.dst_var.get(), self.allow_dst.get()
        threading.Thread(target=self.scan_worker, args=(src, dst, allow), daemon=True).start()

    def scan_worker(self, src, dst, allow):
        t0 = time.time()
        counts = {"src": 0, "dst": 0}

        def prog(side):
            def f(n):
                counts[side] = n
                self.q.put(("status", f"Scanning...  source {counts['src']:,} files,  "
                                      f"destination {counts['dst']:,} files"))
            return f

        cancel = lambda: self.cancel_flag
        # scan both drives at the same time (they are different devices)
        with ThreadPoolExecutor(max_workers=2) as pool:
            fs = pool.submit(eng.scan_tree, src, prog("src"), cancel)
            fd = pool.submit(eng.scan_tree, dst, prog("dst"), cancel)
            src_files, e1 = fs.result()
            dst_files, e2 = fd.result()
        if self.cancel_flag:
            self.q.put(("scan_cancelled", None))
            return
        statuses = eng.compare(src_files, dst_files, allow)
        self.q.put(("scan_done", (src_files, dst_files, statuses, e1 + e2, time.time() - t0)))

    def scan_finished(self, data):
        self.src_files, self.dst_files, self.statuses, errors, secs = data
        self.progress.stop()
        self.progress.config(mode="determinate", value=0)
        self.refresh_trees()
        self.set_busy(False)
        self.status.config(text=self.summary() + f"     (scan took {secs:.1f} s)")
        if errors:
            messagebox.showwarning(APP_TITLE, f"{len(errors)} items could not be read. First few:\n\n"
                                   + "\n".join(errors[:10]))

    def summary(self):
        c = {}
        for st in self.statuses.values():
            c[st] = c.get(st, 0) + 1
        to_dst = c.get(eng.SRC_ONLY, 0) + c.get(eng.SRC_NEWER, 0)
        to_src = c.get(eng.DST_ONLY, 0) + c.get(eng.DST_NEWER, 0)
        txt = (f"{len(self.statuses):,} files.  Same: {c.get(eng.SAME, 0):,}.  "
               f"To copy → USB: {to_dst:,}.  To copy ← source: {to_src:,}.")
        if c.get(eng.CONFLICT):
            txt += f"  Same date but different size (left alone): {c[eng.CONFLICT]:,}."
        return txt

    # -------------------------------------------------------------- trees
    def refresh_trees(self):
        for t in (self.src_tree, self.dst_tree):
            t.delete(*t.get_children())
        self.src_head.config(text=f"SOURCE:  {self.src_var.get()}")
        self.dst_head.config(text=f"DESTINATION:  {self.dst_var.get()}")
        if not self.statuses:
            return
        only = self.diff_only.get()
        rels = [r for r, st in self.statuses.items() if not (only and st == eng.SAME)]
        if only and len(rels) == 0:
            for t in (self.src_tree, self.dst_tree):
                t.insert("", "end", iid="none", text="(no differences - everything is up to date)")
            return
        # folders first, then files, alphabetical (case-insensitive)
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
        actions = self.pending_actions()
        if not actions:
            messagebox.showinfo(APP_TITLE, "Nothing to copy.")
            return
        st = self.statuses
        to_dst = [r for r, v in st.items() if v in (eng.SRC_ONLY, eng.SRC_NEWER)]
        to_src = [r for r, v in st.items() if v in (eng.DST_ONLY, eng.DST_NEWER)]
        size = (sum(self.src_files[r][0] for r in to_dst) +
                sum(self.dst_files[r][0] for r in to_src))
        over = sum(1 for a in actions if a[2])
        msg = (f"Copy {len(actions):,} files ({fmt_size(size)})?\n\n"
               f"  Source → USB:  {len(to_dst):,}\n"
               f"  USB → Source:  {len(to_src):,}\n\n"
               f"{over:,} older copies will be moved to a '{eng.RECYCLE_NAME}' folder\n"
               f"inside their own directory. Nothing is deleted.")
        if not messagebox.askokcancel(APP_TITLE, msg):
            return
        os.makedirs(LOG_DIR, exist_ok=True)
        log_path = os.path.join(LOG_DIR, time.strftime("backup_%Y%m%d_%H%M%S.txt"))
        self.cancel_flag = False
        self.set_busy(True)
        self.btn_commit.config(state="disabled")
        self.progress.config(mode="determinate", maximum=len(actions), value=0)
        threading.Thread(target=self.commit_worker, args=(actions, log_path, self.src_var.get(), self.dst_var.get()),
                         daemon=True).start()

    def commit_worker(self, actions, log_path, src, dst):
        t0 = time.time()
        with open(log_path, "w", encoding="utf-8") as lf:
            lf.write(f"{APP_TITLE} log  {time.ctime()}\n")
            lf.write(f"Source:      {src}\nDestination: {dst}\n\n")
            lock = threading.Lock()

            def log(line):
                with lock:
                    lf.write(line + "\n")

            def prog(done, total):
                self.q.put(("copy_progress", (done, total)))

            copied, nbytes, errors = eng.run_actions(actions, workers=4, progress=prog,
                                                     log=log, cancel=lambda: self.cancel_flag)
            secs = time.time() - t0
            lf.write(f"\nCopied {copied} files, {fmt_size(nbytes)}, in {secs:.1f} s. Errors: {len(errors)}\n")
        self.q.put(("copy_done", (copied, nbytes, errors, secs, log_path)))

    def commit_finished(self, data):
        copied, nbytes, errors, secs, log_path = data
        self.set_busy(False)
        rate = nbytes / secs / 1048576 if secs > 0 else 0
        msg = f"Copied {copied:,} files ({fmt_size(nbytes)}) in {secs:.1f} s  ({rate:.1f} MB/s)."
        if errors:
            msg += f"\n\n{len(errors)} files failed. First few:\n" + "\n".join(errors[:10])
        msg += f"\n\nLog: {log_path}"
        (messagebox.showwarning if errors else messagebox.showinfo)(APP_TITLE, msg)
        self.start_scan()      # rescan so the trees show the new state

    # ---------------------------------------------------------- the queue
    def poll_queue(self):
        try:
            while True:
                kind, data = self.q.get_nowait()
                if kind == "status":
                    self.status.config(text=data)
                elif kind == "scan_done":
                    self.scan_finished(data)
                elif kind == "scan_cancelled":
                    self.progress.stop()
                    self.set_busy(False)
                    self.status.config(text="Scan cancelled.")
                elif kind == "copy_progress":
                    done, total = data
                    self.progress.config(value=done)
                    self.status.config(text=f"Copying...  {done:,} of {total:,}")
                elif kind == "copy_done":
                    self.commit_finished(data)
        except queue.Empty:
            pass
        self.root.after(100, self.poll_queue)

    # ----------------------------------------------------------- settings
    def load_settings(self):
        try:
            with open(SETTINGS, encoding="utf-8") as f:
                s = json.load(f)
            self.src_var.set(s.get("source", ""))
            self.dst_var.set(s.get("destination", ""))
            self.allow_dst.set(s.get("allow_dst", True))
        except (OSError, ValueError):
            pass

    def save_settings(self):
        try:
            with open(SETTINGS, "w", encoding="utf-8") as f:
                json.dump({"source": self.src_var.get(), "destination": self.dst_var.get(),
                           "allow_dst": self.allow_dst.get()}, f, indent=2)
        except OSError:
            pass

    def open_logs(self):
        os.makedirs(LOG_DIR, exist_ok=True)
        if sys.platform.startswith("win"):
            os.startfile(LOG_DIR)
        else:
            import subprocess
            subprocess.Popen(["xdg-open", LOG_DIR])

    def on_close(self):
        if self.busy and not messagebox.askyesno(APP_TITLE, "A job is running. Stop and close?"):
            return
        self.cancel_flag = True
        self.save_settings()
        self.root.destroy()


def main():
    root = tk.Tk()
    try:
        ttk.Style().theme_use("vista" if sys.platform.startswith("win") else "clam")
    except tk.TclError:
        pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
