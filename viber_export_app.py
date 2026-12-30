#!/usr/bin/env python3
"""
Viber Export Tool - simple portable UI.

Double-click ViberExportTool.bat (or the built ViberExportTool.exe).
Pick chats, pick formats, click Export. Everything runs locally:
no network, original Viber profile untouched, decrypted copy deleted
after export. See viber_export.py for the engine and safety design.
"""
from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import viber_export as core

APP_NAME = "Viber Export Tool"


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(APP_NAME)
        self.geometry("860x620")
        self.minsize(720, 520)
        self.history = None
        self.decrypted = None
        self.tmp = None
        self.profile = None
        self.chats = []              # all chats, in display order
        self.checked = set()         # chat_ids ticked for export
        self.events = queue.Queue()  # worker -> UI messages
        self.busy = False
        self._build_ui()
        self.after(100, self._poll_events)
        self.after(200, self.load_chats)   # auto-load on start
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------- UI layout
    def _build_ui(self):
        pad = {"padx": 8, "pady": 4}
        top = ttk.Frame(self)
        top.pack(fill="x", **pad)
        ttk.Label(top, text=APP_NAME,
                  font=("Segoe UI", 16, "bold")).pack(side="left")
        self.status = ttk.Label(top, text="Loading chats...")
        self.status.pack(side="right")

        bar = ttk.Frame(self)
        bar.pack(fill="x", **pad)
        ttk.Button(bar, text="Reload chats",
                   command=self.load_chats).pack(side="left")
        ttk.Button(bar, text="Select all",
                   command=lambda: self._set_all(True)).pack(side="left", padx=4)
        ttk.Button(bar, text="Select none",
                   command=lambda: self._set_all(False)).pack(side="left")
        ttk.Label(bar, text="Search:").pack(side="left", padx=(16, 4))
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_: self._refresh_rows())
        ttk.Entry(bar, textvariable=self.search_var, width=28).pack(side="left")
        self.kind_var = tk.StringVar(value="All chats")
        kind_box = ttk.Combobox(
            bar, textvariable=self.kind_var, state="readonly", width=12,
            values=["All chats", "Personal", "Group", "Community"])
        kind_box.pack(side="left", padx=(8, 0))
        kind_box.bind("<<ComboboxSelected>>",
                      lambda *_: self._refresh_rows())

        columns = ("check", "name", "kind", "messages", "last")
        self.tree = ttk.Treeview(self, columns=columns, show="headings",
                                 selectmode="browse")
        for col, title, width in [
                ("check", "Export", 60), ("name", "Chat", 380),
                ("kind", "Kind", 100), ("messages", "Messages", 90),
                ("last", "Last activity", 140)]:
            self.tree.heading(col, text=title)
            self.tree.column(col, width=width,
                             anchor="center" if col != "name" else "w")
        self.tree.pack(fill="both", expand=True, **pad)
        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<space>", self._on_tree_space)

        opts = ttk.LabelFrame(self, text="Export options")
        opts.pack(fill="x", **pad)
        self.fmt_vars = {}
        for i, fmt in enumerate(("txt", "jsonl", "csv", "html")):
            var = tk.BooleanVar(value=fmt in ("txt", "jsonl"))
            self.fmt_vars[fmt] = var
            ttk.Checkbutton(opts, text=fmt.upper(), variable=var).grid(
                row=0, column=i, padx=6, pady=4, sticky="w")
        ttk.Label(opts, text="Since (YYYY-MM-DD):").grid(
            row=0, column=4, padx=(16, 4))
        self.since_var = tk.StringVar()
        ttk.Entry(opts, textvariable=self.since_var, width=12).grid(
            row=0, column=5)
        ttk.Label(opts, text="Until:").grid(row=0, column=6, padx=(8, 4))
        self.until_var = tk.StringVar()
        ttk.Entry(opts, textvariable=self.until_var, width=12).grid(
            row=0, column=7)
        self.copy_media_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text="Copy media files",
                        variable=self.copy_media_var).grid(
            row=1, column=0, columnspan=2, padx=6, pady=4, sticky="w")
        self.incremental_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text="Incremental (only new messages)",
                        variable=self.incremental_var).grid(
            row=1, column=2, columnspan=3, padx=6, pady=4, sticky="w")
        self.media_only_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text="Media only (photos/videos/files)",
                        variable=self.media_only_var).grid(
            row=1, column=5, columnspan=3, padx=6, pady=4, sticky="w")
        ttk.Label(opts, text="Keyword:").grid(row=2, column=0, padx=(6, 4))
        self.keyword_var = tk.StringVar()
        ttk.Entry(opts, textvariable=self.keyword_var, width=24).grid(
            row=2, column=1, columnspan=2, sticky="w")
        ttk.Label(opts, text="Date preset:").grid(
            row=2, column=3, padx=(16, 4))
        self.preset_var = tk.StringVar(value="All time")
        preset = ttk.Combobox(
            opts, textvariable=self.preset_var, state="readonly", width=14,
            values=["All time", "Last 30 days", "Last 90 days",
                    "This year"])
        preset.grid(row=2, column=4, sticky="w")
        preset.bind("<<ComboboxSelected>>",
                    lambda *_: self._apply_preset())

        out = ttk.Frame(self)
        out.pack(fill="x", **pad)
        ttk.Label(out, text="Output folder:").pack(side="left")
        default_out = Path.cwd() / (
            "Viber_Export_" + datetime.now(core.EXPORT_TZ).strftime("%Y%m%d_%H%M"))
        self.out_var = tk.StringVar(value=str(default_out))
        ttk.Entry(out, textvariable=self.out_var).pack(
            side="left", fill="x", expand=True, padx=6)
        ttk.Button(out, text="Browse...",
                   command=self._browse_out).pack(side="left")

        actions = ttk.Frame(self)
        actions.pack(fill="x", **pad)
        self.export_btn = ttk.Button(actions, text="Export selected chats",
                                     command=self.export_selected)
        self.export_btn.pack(side="left")
        ttk.Button(actions, text="Open output folder",
                   command=self._open_out).pack(side="left", padx=6)
        self.progress = ttk.Progressbar(actions, mode="determinate",
                                        length=260)
        self.progress.pack(side="right")

        self.log = tk.Text(self, height=7, state="disabled",
                           font=("Consolas", 9))
        self.log.pack(fill="x", **pad)
        self._log("Close Viber Desktop before exporting for a consistent copy.")
        self._log("Local only: no network, original profile untouched, "
                  "decrypted copy deleted after export.")

    # ------------------------------------------------------------- helpers
    def _log(self, text):
        self.log.configure(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _set_status(self, text):
        self.status.configure(text=text)

    def _browse_out(self):
        chosen = filedialog.askdirectory(initialdir=self.out_var.get())
        if chosen:
            self.out_var.set(chosen)

    def _open_out(self):
        folder = Path(self.out_var.get())
        folder.mkdir(parents=True, exist_ok=True)
        if sys.platform.startswith("win"):
            os.startfile(folder)  # noqa: S606 - user-chosen local folder
        elif sys.platform == "darwin":
            subprocess.run(["open", str(folder)], check=False)
        else:
            subprocess.run(["xdg-open", str(folder)], check=False)

    def _visible_chats(self):
        needle = self.search_var.get().strip().lower()
        kind = {"Personal": "direct", "Group": "group",
                "Community": "community"}.get(self.kind_var.get())
        return [c for c in self.chats
                if (kind is None or c.kind == kind)
                and (not needle or needle in c.name.lower())]

    def _refresh_rows(self):
        self.tree.delete(*self.tree.get_children())
        for chat in self._visible_chats():
            last = (core.fmt_dt(chat.last_ts).strftime("%Y-%m-%d %H:%M")
                    if chat.last_ts else "-")
            self.tree.insert("", "end", iid=str(chat.chat_id), values=(
                "☑" if chat.chat_id in self.checked else "☐",
                chat.name, chat.kind, chat.message_count, last))
        self._set_status(
            f"{len(self.checked)} of {len(self.chats)} chats selected")

    def _toggle(self, chat_id):
        if chat_id in self.checked:
            self.checked.discard(chat_id)
        else:
            self.checked.add(chat_id)
        self._refresh_rows()

    def _set_all(self, on):
        visible = {c.chat_id for c in self._visible_chats()}
        if on:
            self.checked |= visible
        else:
            self.checked -= visible
        self._refresh_rows()

    def _on_tree_click(self, event):
        row = self.tree.identify_row(event.y)
        col = self.tree.identify_column(event.x)
        if row and col == "#1":
            self._toggle(int(row))
            return "break"

    def _on_tree_space(self, _event):
        row = self.tree.focus()
        if row:
            self._toggle(int(row))
            return "break"

    # ------------------------------------------------------------- workers
    def _run_worker(self, fn):
        if self.busy:
            return
        self.busy = True
        self.export_btn.configure(state="disabled")
        threading.Thread(target=fn, daemon=True).start()

    def _poll_events(self):
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "log":
                    self._log(payload)
                elif kind == "status":
                    self._set_status(payload)
                elif kind == "progress":
                    done, total = payload
                    self.progress.configure(maximum=max(total, 1), value=done)
                elif kind == "loaded":
                    self.chats, info = payload
                    self.checked = set()
                    self._refresh_rows()
                    self._log(info)
                    self.busy = False
                    self.export_btn.configure(state="normal")
                elif kind == "exported":
                    self._log(payload)
                    self.busy = False
                    self.export_btn.configure(state="normal")
                    messagebox.showinfo(APP_NAME, payload)
                elif kind == "error":
                    self._log("ERROR: " + payload)
                    self._set_status("Error - see log")
                    self.busy = False
                    self.export_btn.configure(state="normal")
                    messagebox.showerror(APP_NAME, payload)
        except queue.Empty:
            pass
        self.after(100, self._poll_events)

    def _close_history(self):
        if self.history is not None:
            try:
                self.history.close()
            except Exception:
                pass
            self.history = None
        if self.tmp is not None:
            self.tmp.cleanup()
            self.tmp = None

    def load_chats(self):
        def work():
            try:
                self._close_history()
                history, decrypted, tmp, profile = core.open_history(
                    core.make_args())
                self.history, self.decrypted = history, decrypted
                self.tmp, self.profile = tmp, profile
                chats = history.chats()
                info = (f"Profile {profile.phone} | schema {history.schema} "
                        f"| key: {decrypted.scheme} | {len(chats)} chats, "
                        f"{sum(c.message_count for c in chats)} messages")
                self.events.put(("loaded", (chats, info)))
            except Exception as exc:  # shown to the user, never swallowed
                self.events.put(("error", str(exc)))
        self._set_status("Loading chats...")
        self._run_worker(work)

    def _apply_preset(self):
        from datetime import timedelta
        now = datetime.now(core.EXPORT_TZ)
        preset = self.preset_var.get()
        if preset == "Last 30 days":
            since = now - timedelta(days=30)
        elif preset == "Last 90 days":
            since = now - timedelta(days=90)
        elif preset == "This year":
            since = now.replace(month=1, day=1)
        else:
            self.since_var.set("")
            return
        self.since_var.set(since.strftime("%Y-%m-%d"))

    def export_selected(self):
        if self.history is None:
            messagebox.showwarning(APP_NAME, "Chats are not loaded yet.")
            return
        selected = [c for c in self.chats if c.chat_id in self.checked]
        if not selected:
            messagebox.showwarning(
                APP_NAME, "Tick at least one chat (Export column).")
            return
        formats = [f for f, v in self.fmt_vars.items() if v.get()]
        if not formats:
            messagebox.showwarning(APP_NAME, "Pick at least one format.")
            return
        try:
            since = (core._parse_date(self.since_var.get().strip())
                     if self.since_var.get().strip() else None)
            until = (core._parse_date(self.until_var.get().strip(), end=True)
                     if self.until_var.get().strip() else None)
        except ValueError:
            messagebox.showwarning(
                APP_NAME, "Dates must be YYYY-MM-DD, e.g. 2026-12-01.")
            return
        out_dir = Path(self.out_var.get().strip())
        overwrite = False
        if (out_dir / "manifest.json").is_file() \
                and not self.incremental_var.get():
            overwrite = messagebox.askyesno(
                APP_NAME,
                f"{out_dir} already contains an export. Overwrite it?")
            if not overwrite:
                return
        history, decrypted, profile = self.history, self.decrypted, self.profile

        def work():
            try:
                def progress(chat, count, index, total):
                    self.events.put(("progress", (index, total)))
                    self.events.put(
                        ("log", f"  {chat.name}: {count} messages"))
                manifest = core.export_chats(
                    history, decrypted, profile, selected, out_dir, formats,
                    since=since, until=until, progress=progress,
                    search=self.keyword_var.get().strip() or None,
                    media_only=self.media_only_var.get(),
                    copy_media=(self.copy_media_var.get()
                                or self.media_only_var.get()),
                    incremental=self.incremental_var.get(),
                    overwrite=overwrite)
                self.events.put(("exported",
                                 f"Exported {manifest['total_messages']} "
                                 f"messages from {len(manifest['chats'])} "
                                 f"chat(s) to:\n{out_dir.resolve()}"))
            except Exception as exc:
                self.events.put(("error", str(exc)))
        self._log(f"Exporting {len(selected)} chat(s) to {out_dir} ...")
        self._run_worker(work)

    def _on_close(self):
        self._close_history()
        self.destroy()


def main():
    App().mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
