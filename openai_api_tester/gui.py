"""Tkinter GUI for testing OpenAI-compatible model sources."""
from __future__ import annotations

import queue
import subprocess
import threading
import uuid
from datetime import datetime

import tkinter as tk
from tkinter import messagebox, ttk

from . import api, storage
from .storage import SavedSource

CONFIG_DIR = storage.CONFIG_DIR
LOG_FILE = CONFIG_DIR / "history.log"
LOG_LIMIT_BYTES = 512 * 1024

STATUS_COLORS = {
    "idle": "#9aa0a6",
    "testing": "#f4a000",
    "ok": "#1e8e3e",
    "warn": "#fbbc04",
    "error": "#d93025",
}


def _ts() -> str:
    return datetime.now().strftime("%H:%M:%S")


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("OpenAI API Tester")
        self.geometry("1140x800")
        self.minsize(980, 680)
        # ttk main widget stays themed; we add our own styles below
        self._style()

        self._sources: list[SavedSource] = []
        self._editing_id: str | None = None
        self._worker_active = False
        self._job_seq = 0
        self._queue: queue.Queue = queue.Queue()

        self._load_sources()
        self._build_ui()
        self._refresh_list()
        self._log("Ready. Add or select a source, then press Test.", "info")
        self.after(120, self._poll_queue)

    # ------------------------------------------------------------------ UI
    def _style(self):
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("App.TFrame", background="#fafafa")
        style.configure("TFrame", background="#fafafa")
        style.configure("Header.TFrame", background="#1f2733")
        style.configure("HeaderTitle.TLabel", background="#1f2733", foreground="#f5f7fa",
                        font=("TkDefaultFont", 14, "bold"))
        style.configure("HeaderSub.TLabel", background="#1f2733", foreground="#b8c0cc",
                        font=("TkDefaultFont", 9))
        style.configure("TLabel", background="#fafafa", foreground="#20242b")
        style.configure("Muted.TLabel", background="#fafafa", foreground="#5f6b7a",
                        font=("TkDefaultFont", 9))
        style.configure("TLabelframe", background="#fafafa", bordercolor="#d7dce2")
        style.configure("TLabelframe.Label", background="#fafafa", foreground="#20242b",
                        font=("TkDefaultFont", 9, "bold"))
        style.configure("TButton", padding=(10, 6), font=("TkDefaultFont", 10))
        style.configure("Primary.TButton", background="#1f6feb", foreground="#ffffff",
                        padding=(14, 8), font=("TkDefaultFont", 10, "bold"))
        style.map("Primary.TButton", background=[("active", "#1857c4"), ("pressed", "#114a9d")],
                  foreground=[("disabled", "#d6deef")])
        style.configure("Danger.TButton", background="#e8e8ec", foreground="#c62828",
                        padding=(10, 6))
        style.map("Danger.TButton", background=[("active", "#f0d6d6")])
        style.configure("Treeview", rowheight=24, borderwidth=0, fieldbackground="#ffffff",
                        background="#ffffff", foreground="#20242b")
        style.configure("Treeview.Heading", font=("TkDefaultFont", 9, "bold"),
                        background="#eef1f5", foreground="#3c4654", padding=4)
        style.map("Treeview.Heading", background=[("active", "#e2e7ed")])
        style.map("Treeview", background=[("selected", "#dbeafe")],
                  foreground=[("selected", "#114a9d")],
                  fieldbackground=[("selected", "#dbeafe")])
        style.configure("TNotebook.Tab", font=("TkDefaultFont", 9))
        self._log_text_font = "monospace"

    # -------------------------------------------------------------- layout
    def _build_ui(self):
        self.columnconfigure(0, weight=0)
        self.columnconfigure(1, weight=1)
        self.rowconfigure(0, weight=0)
        self.rowconfigure(1, weight=1)

        # Header
        header = ttk.Frame(self, style="Header.TFrame")
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        header.columnconfigure(1, weight=1)
        title_col = ttk.Frame(header, style="Header.TFrame")
        title_col.grid(row=0, column=0, sticky="w", padx=16, pady=10)
        ttk.Label(title_col, text="OpenAI API Tester", style="HeaderTitle.TLabel").pack(anchor="w")
        ttk.Label(title_col, text="Test OpenAI-compatible model sources and see what they offer",
                  style="HeaderSub.TLabel").pack(anchor="w")
        status_box = ttk.Frame(header, style="Header.TFrame")
        status_box.grid(row=0, column=1, sticky="e", padx=16)
        self.status_dot = tk.Canvas(status_box, width=16, height=16, bg="#1f2733",
                                    highlightthickness=0)
        self.status_dot.pack(side="left", padx=(0, 8))
        self._dot_item = self.status_dot.create_oval(2, 2, 14, 14, fill=STATUS_COLORS["idle"],
                                                     outline="")
        self.status_label = ttk.Label(status_box, text="Idle", style="HeaderSub.TLabel",
                                      foreground="#e6ebf2")
        self.status_label.pack(side="left")

        # Saved-sources sidebar
        side = ttk.Frame(self, style="App.TFrame", width=336)
        side.grid(row=1, column=0, sticky="ns", padx=(12, 6), pady=12)
        side.grid_propagate(False)
        side.rowconfigure(1, weight=1)
        side.columnconfigure(0, weight=1)
        ttk.Label(side, text="SAVED SOURCES", style="Muted.TLabel").grid(row=0, column=0,
                                                                          sticky="w", pady=(0, 4))
        self.src_list = ttk.Treeview(side, columns=("name", "url", "status"),
                                     show="tree headings", selectmode="browse",
                                     height=12)
        self.src_list.heading("name", text="Name")
        self.src_list.heading("url", text="URL")
        self.src_list.heading("status", text="Last test")
        self.src_list.column("name", width=148, minwidth=120, stretch=False, anchor="w")
        self.src_list.column("url", width=170, minwidth=90, stretch=True, anchor="w")
        self.src_list.column("status", width=72, minwidth=60, anchor="center")
        self.src_list.grid(row=1, column=0, sticky="nsew")
        self.src_list.bind("<ButtonRelease-1>", self._on_list_select)
        self.src_list.bind("<Return>", self._on_list_select)
        self.src_list.tag_configure("ok", foreground="#1e8e3e")
        self.src_list.tag_configure("error", foreground="#d93025")
        self.src_list.tag_configure("idle", foreground="#5f6b7a")
        side_btns = ttk.Frame(side, style="App.TFrame")
        side_btns.grid(row=2, column=0, sticky="ew", pady=(8, 0))
        ttk.Button(side_btns, text="New", command=self._on_new).pack(fill="x", pady=2)
        self.delete_btn = ttk.Button(side_btns, text="Delete", style="Danger.TButton",
                                     command=self._on_delete)
        self.delete_btn.pack(fill="x", pady=2)

        # Main content area
        main = ttk.Frame(self, style="App.TFrame")
        main.grid(row=1, column=1, sticky="nsew", padx=(6, 12), pady=12)
        main.rowconfigure(1, weight=1)
        main.columnconfigure(0, weight=1)

        # Form card
        form_lf = ttk.LabelFrame(main, text="Source", style="TLabelframe")
        form_lf.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        form_lf.columnconfigure(1, weight=1)

        ttk.Label(form_lf, text="Name").grid(row=0, column=0, sticky="nw", padx=10, pady=(8, 0))
        self.name_var = tk.StringVar()
        self.name_entry = ttk.Entry(form_lf, textvariable=self.name_var, width=40)
        self.name_entry.grid(row=0, column=1, sticky="ew", padx=10, pady=(8, 0))

        ttk.Label(form_lf, text="Base URL").grid(row=1, column=0, sticky="nw", padx=10, pady=(8, 0))
        self.url_var = tk.StringVar()
        self.url_entry = ttk.Entry(form_lf, textvariable=self.url_var, width=40)
        self.url_entry.grid(row=1, column=1, sticky="ew", padx=10, pady=(8, 0))
        self.url_hint = ttk.Label(form_lf,
                                 text="e.g. https://api.example.com/v1  (endpoints with /v1 are auto-detected)",
                                 style="Muted.TLabel")
        self.url_hint.grid(row=2, column=1, sticky="w", padx=10, pady=(2, 0))

        # Key source radios
        ttk.Label(form_lf, text="API key").grid(row=3, column=0, sticky="nw", padx=10, pady=(10, 0))
        key_frame = ttk.Frame(form_lf, style="TLabelframe")
        key_frame.grid(row=3, column=1, sticky="ew", padx=10, pady=(10, 0))
        key_frame.columnconfigure(1, weight=1)
        self.key_mode = tk.StringVar(value="direct")
        self.mode_direct = ttk.Radiobutton(key_frame, text="Use key directly",
                                           variable=self.key_mode, value="direct",
                                           command=self._on_mode_change)
        self.mode_direct.grid(row=0, column=0, sticky="w")
        self.mode_env = ttk.Radiobutton(key_frame, text="Read from env var",
                                        variable=self.key_mode, value="env",
                                        command=self._on_mode_change)
        self.mode_env.grid(row=0, column=1, sticky="w", padx=(8, 0))

        self.key_var = tk.StringVar()
        self.key_entry = ttk.Entry(key_frame, textvariable=self.key_var, show="●", width=42)
        self.key_entry.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.env_var = tk.StringVar()
        self.env_entry = ttk.Entry(key_frame, textvariable=self.env_var, width=42)
        self.env_entry.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        self.env_entry.grid_remove()
        self.key_hint = ttk.Label(form_lf,
                                 text="Direct keys are stored in ~/.config/openai-api-tester/sources.json (chmod 600). Prefer the env var option to keep keys off disk.",
                                 style="Muted.TLabel", wraplength=640, justify="left")
        self.key_hint.grid(row=4, column=0, columnspan=2, sticky="w", padx=10, pady=(8, 0))

        ttk.Label(form_lf, text="Notes (optional)").grid(row=5, column=0, sticky="nw", padx=10, pady=(8, 0))
        self.notes_var = tk.StringVar()
        self.notes_entry = ttk.Entry(form_lf, textvariable=self.notes_var)
        self.notes_entry.grid(row=5, column=1, sticky="ew", padx=10, pady=(8, 0))

        # Action buttons row
        self.form_actions = ttk.Frame(main, style="App.TFrame")
        self.form_actions.grid(row=2, column=0, sticky="ew")
        self.save_btn = ttk.Button(self.form_actions, text="Save",
                                   command=self._on_save)
        self.save_btn.pack(side="left")
        self.test_btn = ttk.Button(self.form_actions, text="Test connection",
                                   style="Primary.TButton", command=lambda: self._on_test(chat=False))
        self.test_btn.pack(side="left", padx=(10, 0))
        self.test_chat_btn = ttk.Button(self.form_actions, text="Test chat (optional)",
                                        command=lambda: self._on_test(chat=True))
        self.test_chat_btn.pack(side="left", padx=(10, 0))
        self.open_folder_btn = ttk.Button(self.form_actions, text="Open config folder",
                                          command=self._on_open_folder)
        self.open_folder_btn.pack(side="right")

        # Split pane: models | log
        pane = ttk.Panedwindow(main, orient="horizontal")
        pane.grid(row=3, column=0, sticky="nsew")

        models_lf = ttk.LabelFrame(pane, text="Models", style="TLabelframe")
        pane.add(models_lf, weight=3)
        models_lf.rowconfigure(0, weight=1)
        models_lf.columnconfigure(0, weight=1)
        self.models_tree = ttk.Treeview(models_lf, columns=("id", "owned_by", "created"),
                                        show="headings", height=10)
        self.models_tree.heading("id", text="Model id")
        self.models_tree.heading("owned_by", text="Owned by")
        self.models_tree.heading("created", text="Created")
        self.models_tree.column("id", width=250, minwidth=140, anchor="w")
        self.models_tree.column("owned_by", width=110, minwidth=70, anchor="w")
        self.models_tree.column("created", width=110, minwidth=80, anchor="w")
        self.models_tree.grid(row=0, column=0, sticky="nsew", padx=4, pady=4)
        self.models_count = ttk.Label(models_lf, text="No models loaded", style="Muted.TLabel")
        self.models_count.grid(row=1, column=0, sticky="w", padx=10, pady=(0, 6))

        log_lf = ttk.LabelFrame(pane, text="Activity log", style="TLabelframe")
        pane.add(log_lf, weight=2)
        log_lf.rowconfigure(0, weight=1)
        log_lf.columnconfigure(0, weight=1)
        self.log_text = tk.Text(log_lf, wrap="word", state="disabled", height=10,
                                background="#181d24", foreground="#d7dde5",
                                insertbackground="#d7dde5", borderwidth=0,
                                highlightthickness=0,
                                font=(self._log_text_font, 9))
        self.log_text.grid(row=0, column=0, sticky="nsew", padx=4, pady=(4, 0))
        self.log_scroll = ttk.Scrollbar(log_lf, orient="vertical", command=self.log_text.yview)
        self.log_scroll.grid(row=0, column=1, sticky="ns", padx=(0, 4), pady=(4, 0))
        self.log_text.configure(yscrollcommand=self.log_scroll.set)
        log_btns = ttk.Frame(log_lf, style="TLabelframe")
        log_btns.grid(row=1, column=0, columnspan=2, sticky="ew", padx=6, pady=4)
        ttk.Button(log_btns, text="Clear", command=self._on_clear_log).pack(side="right")
        ttk.Label(log_btns, text="log file: ~/.config/openai-api-tester/history.log",
                  style="Muted.TLabel").pack(side="left")

        main.rowconfigure(3, weight=1)

        # Keyboard shortcuts
        self.bind("<Control-l>", lambda e: self._on_clear_log())
        self.form_actions.bind("<Return>", lambda e: self._on_test(chat=False))
        self.name_entry.bind("<Return>", lambda e: self._on_test(chat=False))
        self.url_entry.bind("<Return>", lambda e: self._on_test(chat=False))
        self.key_entry.bind("<Return>", lambda e: self._on_test(chat=False))
        self.env_entry.bind("<Return>", lambda e: self._on_test(chat=False))
        self.notes_entry.bind("<Return>", lambda e: self._on_test(chat=False))

        self._on_mode_change()
        self.delete_btn.configure(state="disabled")
        self._update_save_label()

    def _update_save_label(self):
        existing = next((s for s in self._sources if s.id == self._editing_id), None)
        self.save_btn.configure(text="Update" if existing else "Save new")

    # ----------------------------------------------------------- state fns
    def _load_sources(self):
        sources, errors = storage.load_sources_safe()
        self._sources = sources
        if errors:
            self._log("Error loading saved sources: " + " | ".join(errors), "error")

    def _refresh_list(self):
        for row in self.src_list.get_children():
            self.src_list.delete(row)
        for s in self._sources:
            if s.last_status == "ok":
                status, tag = "ok", "ok"
            elif s.last_status == "error":
                status, tag = "err", "error"
            else:
                status, tag = "—", "idle"
            self.src_list.insert("", "end", iid=s.id, values=(s.name, s.base_url, status))
            self.src_list.cell_configure(s.id, "status", tags=(tag,))

    def _save_file(self):
        try:
            storage.save_sources(self._sources)
        except storage.StorageError as e:
            messagebox.showerror("Save failed", str(e))
            self._log(f"Could not save sources: {e}", "error")

    # ---------------------------------------------------------- actions
    def _on_open_folder(self):
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.Popen(["xdg-open", str(CONFIG_DIR)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception as e:
            messagebox.showinfo("Config folder",
                                f"Could not open the folder automatically.\n\n{CONFIG_DIR}\n\n({e})")

    def _set_busy(self, busy: bool):
        self._worker_active = busy
        self._set_form_enabled(not busy)
        if busy:
            self._set_status("testing", "Testing…")

    def _set_form_enabled(self, enabled: bool):
        state = "normal" if enabled else "disabled"
        for widget in (self.name_entry, self.url_entry, self.mode_direct,
                       self.mode_env, self.key_entry, self.env_entry,
                       self.notes_entry, self.save_btn, self.test_btn,
                       self.test_chat_btn):
            try:
                widget.configure(state=state)
            except tk.TclError:
                pass
        # delete stays sensitive to selection only when form is free
        try:
            self.delete_btn.configure(state=state if self.src_list.selection() else "disabled")
        except tk.TclError:
            pass

    def _set_status(self, kind: str, text: str):
        self.status_dot.itemconfigure(
            self._dot_item, fill=STATUS_COLORS.get(kind, STATUS_COLORS["idle"]))
        # keep reference alive: recreate item
        self.status_label.configure(text=text)

    def _set_status_details(self, detail: str):
        self.status_label_sub = getattr(self, "status_label_sub", None)
        if self.status_label_sub is None:
            self.status_label_sub = ttk.Label(
                self.status_label.master, text="", style="HeaderSub.TLabel",
                foreground="#b8c0cc")
            self.status_label_sub.pack(side="left", padx=(10, 0))
        self.status_label_sub.configure(text=detail)

    def _on_mode_change(self):
        direct = self.key_mode.get() == "direct"
        if direct:
            self.env_entry.grid_remove()
            self.key_entry.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 0))
            self.key_hint.configure(text="Direct keys are stored in ~/.config/openai-api-tester/sources.json (chmod 600). Prefer the env var option to keep keys off disk.")
        else:
            self.key_entry.grid_remove()
            self.env_entry.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 0))
            self.key_hint.configure(text="The key is read from the environment at test time and never written to disk or log files.")

    def _on_new(self):
        self._editing_id = None
        self.name_var.set("")
        self.url_var.set("")
        self.key_var.set("")
        self.env_var.set("")
        self.notes_var.set("")
        self.key_mode.set("direct")
        self._on_mode_change()
        self._clear_models()
        self._update_save_label()
        self._refresh_list()
        self.src_list.selection_remove(self.src_list.selection())
        self.delete_btn.configure(state="disabled")
        self._set_form_enabled(not self._worker_active)
        self.name_entry.focus()
        self._log("Started a new source.", "info")

    def _on_list_select(self, event=None):
        sel = self.src_list.selection()
        if not sel:
            return
        source_id = sel[0]
        source = next((s for s in self._sources if s.id == source_id), None)
        if source is None:
            self.delete_btn.configure(state="disabled")
            return
        self._editing_id = source.id
        self.name_var.set(source.name)
        self.url_var.set(source.base_url)
        self.key_mode.set(source.key_mode)
        self.key_var.set(source.key or "")
        self.env_var.set(source.env_var or "")
        self.notes_var.set(source.notes or "")
        self._on_mode_change()
        self._update_save_label()
        self._set_form_enabled(not self._worker_active)
        self.delete_btn.configure(state="normal" if not self._worker_active else "disabled")
        self._log(f"Loaded saved source '{source.name}'.", "info")

    def _on_delete(self):
        sel = self.src_list.selection()
        if not sel:
            return
        source_id = sel[0]
        source = next((s for s in self._sources if s.id == source_id), None)
        if source is None:
            return
        if not messagebox.askyesno("Delete source",
                                   f"Delete saved source '{source.name}'?"):
            return
        self._sources = storage.delete(self._sources, source_id)
        self._save_file()
        if self._editing_id == source_id:
            self._editing_id = None
            self.name_var.set("")
            self.url_var.set("")
            self.key_var.set("")
            self.env_var.set("")
            self.notes_var.set("")
            self._clear_models()
        self._refresh_list()
        self.delete_btn.configure(state="disabled")
        self._update_save_label()
        self._log(f"Deleted saved source '{source.name}'.", "warn")

    # ------------------------------------------------------- save / test
    def _read_form(self) -> SavedSource:
        return SavedSource(
            id=self._editing_id or uuid.uuid4().hex[:8],
            name=self.name_var.get().strip(),
            base_url=self.url_var.get().strip(),
            key_mode=self.key_mode.get(),
            key=self.key_var.get() or None,
            env_var=self.env_var.get().strip() or None,
            notes=self.notes_var.get().strip(),
            created_at=self._existing_created_at(),
        )

    def _existing_created_at(self) -> str:
        if self._editing_id:
            s = next((x for x in self._sources if x.id == self._editing_id), None)
            if s:
                return s.created_at
        return datetime.now().isoformat(timespec="seconds")

    def _on_save(self):
        source = self._read_form()
        errors = storage.validate(source)
        if errors:
            messagebox.showwarning("Cannot save", "\n".join(errors))
            return
        existing = next((s for s in self._sources if s.id == source.id), None)
        source.created_at = existing.created_at if existing else datetime.now().isoformat(timespec="seconds")
        source.last_tested_at = existing.last_tested_at if existing else None
        source.last_status = existing.last_status if existing else None
        self._sources = storage.upsert(self._sources, source)
        self._save_file()
        self._editing_id = source.id
        self._refresh_list()
        self._update_save_label()
        # reselect the row
        self.src_list.selection_set(source.id)
        self.delete_btn.configure(state="normal")
        self._log(f"Saved source '{source.name}' ({source.key_mode} key).", "ok")

    def _on_test(self, chat: bool = False):
        if self._worker_active:
            return
        source = self._read_form()

        errors = storage.validate(source)
        if errors:
            messagebox.showwarning("Cannot test", "\n".join(errors))
            return
        errors = storage.connect_validation(source)
        if errors:
            messagebox.showwarning("Cannot test", "\n".join(errors))
            return

        self._log(f"Starting test for '{source.name}' — {source.base_url} ({source.key_mode} key)", "info")
        self._set_busy(True)
        self._job_seq += 1
        job_id = self._job_seq
        self._current_job = job_id
        self._current_form_name = source.name
        self._current_form_id = source.id
        threading.Thread(target=self._worker,
                         args=(job_id, self._current_form_name, source, chat),
                         daemon=True).start()

    def _worker(self, job_id: int, form_name: str, source: SavedSource, chat: bool):
        try:
            key = api.resolve_api_key(source.key_mode, source.key, source.env_var)
        except ValueError as e:
            self._queue.put({"type": "error", "job_id": job_id, "name": form_name,
                             "message": str(e)})
            return
        try:
            result = api.fetch_models(source.base_url, key)
            chat_result = None
            if chat and result.ok and result.models:
                chat_result = api.test_chat(source.base_url, key, result.models[0].id)
            elif chat:
                chat_result = None
            self._queue.put({"type": "result", "job_id": job_id, "name": form_name,
                             "result": result, "chat_result": chat_result,
                             "chat_requested": chat})
        except Exception as e:
            self._queue.put({"type": "error", "job_id": job_id, "name": form_name,
                             "message": f"Unexpected failure: {e}"})

    # ------------------------------------------------------- queue polling
    def _poll_queue(self):
        try:
            while True:
                msg = self._queue.get_nowait()
                if msg.get("job_id") != self._current_job:
                    continue
                self._handle_job_result(msg)
        except queue.Empty:
            pass
        self.after(120, self._poll_queue)

    def _handle_job_result(self, msg: dict):
        name = msg.get("name", "")
        self._set_busy(False)
        if msg["type"] == "error":
            self._set_status("error", "Error")
            self._set_status_details(msg["message"])
            self._log(f"[{name}] FAILED: {msg['message']}", "error")
            self._finish_save(self._current_form_id, "error", msg["message"])
            return

        result: api.TestResult = msg["result"]
        chat_result: api.TestResult | None = msg.get("chat_result")
        chat_requested = msg.get("chat_requested")

        self._clear_models()
        if result.ok:
            for m in result.models:
                self.models_tree.insert("", "end", values=(m.id, m.owned_by, m.created))
            self.models_count.configure(
                text=f"{len(result.models)} model(s) found" if result.models else "0 models returned")
            self._set_status("ok", "Healthy")
            self._set_status_details(
                f"{len(result.models)} model(s) · HTTP 200 · {result.latency_ms:.0f} ms")
            self._log(f"[{name}] OK: {len(result.models)} model(s) in {result.latency_ms:.0f} ms ({result.url_used})", "ok")
            for m in result.models:
                self._log(f"  · {m.id}", "info")
            self._finish_save(self._current_form_id, "ok", None)
            if chat_requested:
                if chat_result is None:
                    self._log("Chat probe skipped: model list was empty", "warn")
                elif chat_result.ok:
                    self._log(f"Chat probe OK ({chat_result.latency_ms:.0f} ms) via {chat_result.url_used}", "ok")
                else:
                    self._log(f"Chat probe FAILED: {chat_result.error}", "warn")
        else:
            self.models_count.configure(text="0 models (test failed)")
            self._set_status("error", "Error")
            self._set_status_details(result.error or "unknown")
            detail = f"[{name}] FAILED: {result.error} ({result.latency_ms:.0f} ms)"
            self._log(detail, "error")
            if result.raw_sample:
                self._log(f"  response (first 300 chars): {result.raw_sample}", "info")
            self._finish_save(self._current_form_id, "error", result.error)
            if chat_requested:
                self._log("Chat probe skipped: model test did not succeed", "warn")

    def _finish_save(self, source_id: str | None, status: str, error: str | None):
        existing = next((s for s in self._sources if s.id == source_id), None)
        if existing is None:
            return
        existing.last_tested_at = datetime.now().isoformat(timespec="seconds")
        existing.last_status = status
        self._save_file()
        self._refresh_list()

    def _on_clear_log(self):
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        try:
            LOG_FILE.unlink(missing_ok=True)
        except Exception:
            pass
        self._log("Log cleared.", "info")

    def _clear_models(self):
        for row in self.models_tree.get_children():
            self.models_tree.delete(row)
        self.models_count.configure(text="No models loaded")

    def _log(self, msg: str, kind: str = "info"):
        line = f"[{_ts()}] {msg}"
        try:
            self.log_text.configure(state="normal")
            self.log_text.insert("end", line + "\n")
            self.log_text.configure(state="disabled")
            self.log_text.see("end")
        except tk.TclError:
            pass
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            with LOG_FILE.open("a") as f:
                f.write(line + "\n")
            self._cap_log()
        except OSError:
            pass

    def _cap_log(self):
        try:
            if LOG_FILE.exists() and LOG_FILE.stat().st_size > LOG_LIMIT_BYTES:
                data = LOG_FILE.read_bytes()
                LOG_FILE.write_bytes(data[-LOG_LIMIT_BYTES // 2:])
        except OSError:
            pass


def main():
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
