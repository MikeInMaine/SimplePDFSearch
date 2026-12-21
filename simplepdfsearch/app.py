"""
SimplePDFSearch window (tkinter, ships with Python).
"""

from __future__ import annotations

import json
import os
import pathlib
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import filedialog, messagebox, ttk

from simplepdfsearch import core, fileops, preview, query, search, winfolders
from simplepdfsearch.preview_pane import PreviewPane


def open_with_default_app(path: str) -> None:
    if sys.platform == "win32":
        os.startfile(path)  # noqa: S606
    else:
        subprocess.Popen(["xdg-open", path])


def open_at_page(path: str, page_number: int) -> None:
    """Browsers (Edge, Chrome, Firefox) honor #page=N in a file URL."""
    url = pathlib.Path(path).resolve().as_uri() + f"#page={page_number}"
    webbrowser.open(url=url)


SETTINGS_PATH = os.path.join(core.DATA_DIR, "settings.json")
RUN_LOG_PATH = os.path.join(core.DATA_DIR, "last_run_log.txt")


def load_settings() -> dict:
    try:
        with open(SETTINGS_PATH, mode="r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_settings(data: dict) -> None:
    try:
        os.makedirs(os.path.dirname(SETTINGS_PATH), exist_ok=True)
        with open(SETTINGS_PATH, mode="w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
    except Exception:
        pass  # settings are a convenience; never let them break the app


def show_in_folder(path: str) -> None:
    if sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    else:
        subprocess.Popen(["xdg-open", os.path.dirname(path)])


class HelpTip:
    """
    Help text that pops up while the mouse is over `anchor`. Clicking the anchor pins it
    open (click again, or press Escape, to close it) so it can be read while typing.
    """
    DELAY_MS = 350

    def __init__(self, anchor: tk.Widget, text: str):
        self.anchor = anchor
        self.text = text
        self.window: tk.Toplevel | None = None
        self.pinned = False
        self.job: str | None = None
        anchor.bind("<Enter>", self._schedule)
        anchor.bind("<Leave>", self._leave)
        anchor.bind("<Button-1>", self._toggle_pin)
        anchor.winfo_toplevel().bind("<Escape>", lambda _e: self._close_pinned(), add="+")

    def _schedule(self, _event=None):
        self._cancel()
        self.job = self.anchor.after(self.DELAY_MS, self.show)

    def _cancel(self):
        if self.job:
            self.anchor.after_cancel(self.job)
            self.job = None

    def _leave(self, _event=None):
        self._cancel()
        if not self.pinned:
            self.hide()

    def _toggle_pin(self, _event=None):
        if self.pinned:
            self.pinned = False
            self.hide()
        else:
            self.pinned = True
            self.show()

    def show(self):
        if self.window:
            return
        self.window = tk.Toplevel(self.anchor)
        self.window.wm_overrideredirect(True)
        self.window.attributes("-topmost", True)
        frame = tk.Frame(self.window, background="#fffbe6", borderwidth=1, relief="solid")
        frame.pack()
        tk.Label(frame, text=self.text, justify="left", background="#fffbe6", foreground="#222222",
                 font=("Consolas", 9), padx=10, pady=8).pack()
        footer = "Click ? again or press Esc to close" if self.pinned else "Click ? to keep this open"
        tk.Label(frame, text=footer, background="#fffbe6", foreground="#777777",
                 font=("Segoe UI", 8), padx=10).pack(anchor="w", pady=(0, 6))
        self.window.update_idletasks()
        x = self.anchor.winfo_rootx() + self.anchor.winfo_width() - self.window.winfo_width()
        y = self.anchor.winfo_rooty() + self.anchor.winfo_height() + 4
        x = max(min(x, self.anchor.winfo_screenwidth() - self.window.winfo_width() - 8), 0)
        self.window.geometry(f"+{x}+{y}")

    def _close_pinned(self):
        self.pinned = False
        self.hide()

    def hide(self):
        if self.window:
            self.window.destroy()
            self.window = None


def make_checkbox_image(master, checked: bool, size: int = 15) -> tk.PhotoImage:
    """A small checkbox drawn pixel by pixel, so it looks the same on every system."""
    image = tk.PhotoImage(master=master, width=size, height=size)
    border, fill, tick = "#555555", "#ffffff", "#1a5fb4"
    image.put(fill, to=(0, 0, size, size))
    image.put(border, to=(0, 0, size, 1))
    image.put(border, to=(0, size - 1, size, size))
    image.put(border, to=(0, 0, 1, size))
    image.put(border, to=(size - 1, 0, size, size))
    if checked:
        image.put(tick, to=(2, 2, size - 2, size - 2))
        # white check mark on the blue square
        points = [(3, 7), (4, 8), (5, 9), (6, 10), (7, 9), (8, 8), (9, 7), (10, 6), (11, 5)]
        for x, y in points:
            image.put("#ffffff", to=(x, y, x + 1, y + 2))
    return image


class App(tk.Tk):
    POLL_MS = 100

    def __init__(self):
        super().__init__()
        self.title(f"{core.APP_NAME} - search PDFs, including scanned ones")
        self._fit_to_screen(width=1000, height=720)

        self.messages: "queue.Queue[tuple[str, object]]" = queue.Queue()
        self.cancel_event = threading.Event()
        self.worker: threading.Thread | None = None
        # Results are grouped one row per file. A file with matches on several pages gets
        # an expandable row with one child row per page.
        self.hits: dict[str, search.Hit] = {}            # page row id -> hit
        self.file_groups: dict[str, list] = {}          # file row id -> its hits, in page order
        self.file_rows: dict[str, str] = {}             # normalized file path -> file row id
        self.checked: set[str] = set()                  # checked file row ids (for copy/move/delete)
        self.running = False
        self.last_destination = ""
        self.preview_terms: list[str] = []
        self.preview_open = False
        self.preview_width = 520
        self.preview_widened_by = 0

        self.query_var = tk.StringVar()
        self.whole_words_var = tk.BooleanVar(value=True)
        self.match_case_var = tk.BooleanVar(value=False)
        self.subfolders_var = tk.BooleanVar(value=True)
        self.ocr_var = tk.BooleanVar(value=True)
        self.output_var = tk.StringVar(value="copy")
        self.backup_var = tk.BooleanVar(value=True)
        self.mixed_var = tk.BooleanVar(value=False)
        self.metadata_var = tk.BooleanVar(value=False)
        self.reocr_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value="Add one or more folders, type what to look for, then press Search.")

        self._build_ui()
        self._apply_settings(settings=load_settings())
        self._update_option_states()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(self.POLL_MS, self._poll_messages)

    # ------------------------------------------------------------------ UI --

    def _fit_to_screen(self, width: int, height: int):
        """Open at the preferred size, but never taller or wider than the usable screen."""
        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        width = min(width, screen_w - 40)
        height = min(height, screen_h - 120)      # leave room for the taskbar and title bar
        x = max((screen_w - width) // 2, 0)
        y = max((screen_h - height - 80) // 2, 0)
        self.geometry(f"{width}x{height}+{x}+{y}")
        self.minsize(width=min(720, width), height=min(520, height))

    def _build_ui(self):
        pad = {"padx": 10, "pady": 4}
        # Left: everything else.  Right: the preview, added when a result is clicked.
        self.main_pane = ttk.PanedWindow(self, orient="horizontal")
        self.main_pane.pack(fill="both", expand=True)
        root = ttk.Frame(self.main_pane, padding=8)
        self.main_pane.add(root, weight=3)
        self.left_frame = root
        self.preview_pane = PreviewPane(self.main_pane, on_close=self._close_preview,
                                        on_open_at_page=lambda path, page: open_at_page(path=path,
                                                                                        page_number=page))

        self.pad = pad
        # Folders (several allowed)
        row = ttk.Frame(root)
        row.pack(fill="x", **pad)
        self.folders_row = row
        ttk.Label(row, text="Folders:", width=9, anchor="nw").pack(side="left", anchor="n")
        list_frame = ttk.Frame(row)
        list_frame.pack(side="left", fill="x", expand=True, padx=6)
        self.folder_list = tk.Listbox(list_frame, height=4, selectmode="extended", activestyle="none",
                                      exportselection=False)
        folder_scroll = ttk.Scrollbar(list_frame, orient="vertical", command=self.folder_list.yview)
        self.folder_list.configure(yscrollcommand=folder_scroll.set)
        self.folder_list.pack(side="left", fill="x", expand=True)
        folder_scroll.pack(side="left", fill="y")
        self.folder_list.bind("<Delete>", lambda _e: self._remove_folders())
        folder_buttons = ttk.Frame(row)
        folder_buttons.pack(side="left", anchor="n")
        self.add_folder_button = ttk.Button(folder_buttons, text="Add folder...", command=self._add_folder)
        self.add_folder_button.pack(fill="x")
        self.remove_folder_button = ttk.Button(folder_buttons, text="Remove", command=self._remove_folders)
        self.remove_folder_button.pack(fill="x", pady=(4, 0))

        # Search words
        row = ttk.Frame(root)
        row.pack(fill="x", **pad)
        self.find_row = row
        ttk.Label(row, text="Find:", width=9).pack(side="left")
        self.query_entry = ttk.Entry(row, textvariable=self.query_var)
        self.query_entry.pack(side="left", fill="x", expand=True, padx=6)
        self.query_entry.bind("<Return>", lambda _e: self._start_search())
        help_label = ttk.Label(row, text=" ? ", relief="raised", cursor="question_arrow",
                               font=("Segoe UI", 10, "bold"))
        help_label.pack(side="left")
        ttk.Label(row, text="Search syntax", foreground="#555555").pack(side="left", padx=(4, 0))
        self.help_tip = HelpTip(anchor=help_label, text=query.HELP_TEXT)

        row = ttk.Frame(root)
        row.pack(fill="x", padx=10)
        ttk.Label(row, text="", width=9).pack(side="left")
        ttk.Checkbutton(row, text="Whole words only", variable=self.whole_words_var).pack(side="left", padx=6)
        ttk.Checkbutton(row, text="Match case", variable=self.match_case_var).pack(side="left", padx=6)
        ttk.Checkbutton(row, text="Include subfolders", variable=self.subfolders_var).pack(side="left", padx=6)

        # Scanned-PDF options
        options = ttk.LabelFrame(root, text="Scanned PDFs", padding=8)
        options.pack(fill="x", **pad)
        self.options_frame = options
        ttk.Checkbutton(options, text="Add a text layer (OCR) so they can be searched  - slow the first time, "
                                      "instant after that",
                        variable=self.ocr_var, command=self._update_option_states
                        ).grid(row=0, column=0, columnspan=3, sticky="w")
        self.copy_radio = ttk.Radiobutton(options, text='Save OCR\'d copies in an "OCR" subfolder',
                                          variable=self.output_var, value="copy",
                                          command=self._update_option_states)
        self.copy_radio.grid(row=1, column=0, sticky="w", padx=(20, 0))
        self.replace_radio = ttk.Radiobutton(options, text="Replace the original files",
                                             variable=self.output_var, value="replace",
                                             command=self._update_option_states)
        self.replace_radio.grid(row=1, column=1, sticky="w", padx=(16, 0))
        self.backup_check = ttk.Checkbutton(options, text="keep a .bak copy", variable=self.backup_var)
        self.backup_check.grid(row=1, column=2, sticky="w", padx=(8, 0))
        self.mixed_check = ttk.Checkbutton(options, text="Also OCR scanned pages inside PDFs that already have "
                                                         "some text", variable=self.mixed_var)
        self.mixed_check.grid(row=2, column=0, columnspan=3, sticky="w", padx=(20, 0))
        self.metadata_check = ttk.Checkbutton(options, text="Also copy recognized text into the PDF's metadata "
                                                            "(OCRText field)", variable=self.metadata_var)
        self.metadata_check.grid(row=3, column=0, columnspan=3, sticky="w", padx=(20, 0))
        self.reocr_check = ttk.Checkbutton(
            options,
            text="Re-OCR scanned pages that have an old text layer (typed text untouched; always keeps a .bak)",
            variable=self.reocr_var)
        self.reocr_check.grid(row=4, column=0, columnspan=3, sticky="w", padx=(20, 0))

        # Buttons
        buttons = ttk.Frame(root)
        buttons.pack(fill="x", **pad)
        self.buttons_row = buttons
        self.search_button = ttk.Button(buttons, text="Search", command=self._start_search)
        self.search_button.pack(side="left")
        self.ocr_button = ttk.Button(buttons, text="OCR only (no search)", command=self._start_ocr_only)
        self.ocr_button.pack(side="left", padx=6)
        self.cancel_button = ttk.Button(buttons, text="Cancel", command=self._cancel, state="disabled")
        self.cancel_button.pack(side="left")
        # Screen-space toggles
        self.log_toggle = ttk.Button(buttons, text="Hide log", width=12, command=self._toggle_log)
        self.log_toggle.pack(side="right")
        self.settings_toggle = ttk.Button(buttons, text="Hide settings", width=14, command=self._toggle_settings)
        self.settings_toggle.pack(side="right", padx=6)
        self.summary_var = tk.StringVar()
        self.summary_label = ttk.Label(buttons, textvariable=self.summary_var, foreground="#555555")
        self.settings_hidden = False
        self.log_hidden = False

        self.progress = ttk.Progressbar(root, mode="determinate")
        self.progress.pack(fill="x", **pad)
        status_row = ttk.Frame(root)
        status_row.pack(fill="x", **pad)
        self.selection_var = tk.StringVar(value="No files checked")
        ttk.Label(status_row, textvariable=self.selection_var, anchor="e").pack(side="right")
        ttk.Label(status_row, textvariable=self.status_var, anchor="w").pack(side="left", fill="x", expand=True)

        # Actions on the selected results
        actions = ttk.Frame(root)
        actions.pack(fill="x", **pad)
        self.open_page_button = ttk.Button(actions, text="Open at page", state="disabled",
                                           command=lambda: self._with_selected(self._open_selected_page))
        self.open_page_button.pack(side="left")
        self.open_app_button = ttk.Button(actions, text="Open in PDF app", state="disabled",
                                          command=lambda: self._with_selected(self._open_selected_app))
        self.open_app_button.pack(side="left", padx=6)
        self.folder_button = ttk.Button(actions, text="Show in folder", state="disabled",
                                        command=lambda: self._with_selected(self._show_selected))
        self.folder_button.pack(side="left")
        self.delete_button = ttk.Button(actions, text="Delete checked...", state="disabled",
                                        command=self._start_delete)
        self.delete_button.pack(side="right")
        self.move_button = ttk.Button(actions, text="Move checked to...", state="disabled",
                                      command=lambda: self._start_transfer(move=True))
        self.move_button.pack(side="right", padx=6)
        self.copy_button = ttk.Button(actions, text="Copy checked to...", state="disabled",
                                      command=lambda: self._start_transfer(move=False))
        self.copy_button.pack(side="right")

        # Results (top) and log (bottom), resizable split
        split = ttk.PanedWindow(root, orient="vertical")
        split.pack(fill="both", expand=True, **pad)
        self.split = split

        results_frame = ttk.Frame(split)
        columns = ("page", "matches", "context")
        self.results = ttk.Treeview(results_frame, columns=columns, show="tree headings", selectmode="browse")
        self.box_off = make_checkbox_image(master=self, checked=False)
        self.box_on = make_checkbox_image(master=self, checked=True)
        self.results.heading("#0", text=" File", image=self.box_off, anchor="w", command=self._toggle_all_checks)
        self.results.column("#0", width=280, stretch=False, anchor="w")
        for column, heading, width, stretch in (("page", "Page", 70, False),
                                                ("matches", "Hits", 45, False),
                                                ("context", "Context", 500, True)):
            self.results.heading(column, text=heading)
            self.results.column(column, width=width, stretch=stretch,
                                anchor="center" if column in ("page", "matches") else "w")
        y_scroll = ttk.Scrollbar(results_frame, orient="vertical", command=self.results.yview)
        self.results.configure(yscrollcommand=y_scroll.set)
        self.results.grid(row=0, column=0, sticky="nsew")
        y_scroll.grid(row=0, column=1, sticky="ns")
        results_frame.rowconfigure(0, weight=1)
        results_frame.columnconfigure(0, weight=1)
        # Double-click opens the page; the arrow at the left expands a file's page list.
        self.results.bind("<Double-1>", lambda _e: (self._with_selected(self._open_selected_page), "break")[1])
        self.results.bind("<Return>", lambda _e: self._with_selected(self._open_selected_page))
        self.results.bind("<<TreeviewSelect>>", lambda _e: self._on_results_selected())
        self.results.bind("<Button-3>", self._show_context_menu)
        self.results.bind("<Delete>", lambda _e: self._start_delete())
        self.results.bind("<Button-1>", self._on_results_click)
        self.results.bind("<space>", self._toggle_selected_check)
        self.results.bind("<Control-a>", self._select_all_results)
        self.results.bind("<Control-A>", self._select_all_results)
        split.add(results_frame, weight=3)

        self.menu = tk.Menu(self, tearoff=False)
        self.menu.add_command(label="Open at this page",
                              command=lambda: self._with_selected(self._open_selected_page))
        self.menu.add_command(label="Open in PDF app",
                              command=lambda: self._with_selected(self._open_selected_app))
        self.menu.add_command(label="Show in folder",
                              command=lambda: self._with_selected(self._show_selected))
        self.menu.add_separator()
        self.menu.add_command(label="Check / uncheck this file", command=self._toggle_selected_check)
        self.menu.add_command(label="Check all", command=lambda: self._set_all_checks(checked=True))
        self.menu.add_command(label="Uncheck all", command=lambda: self._set_all_checks(checked=False))
        self.menu.add_separator()
        self.menu.add_command(label="Copy checked files to...", command=lambda: self._start_transfer(move=False))
        self.menu.add_command(label="Move checked files to...", command=lambda: self._start_transfer(move=True))
        self.menu.add_command(label="Delete checked files...", command=self._start_delete)

        log_frame = ttk.Frame(split)
        self.log_frame = log_frame
        self.log = tk.Text(log_frame, height=6, wrap="none", state="disabled", font=("Consolas", 9))
        log_scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=log_scroll.set)
        self.log.grid(row=0, column=0, sticky="nsew")
        log_scroll.grid(row=0, column=1, sticky="ns")
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)
        split.add(log_frame, weight=1)

        self.query_entry.focus_set()

    # ---------------------------------------------------- screen space --

    def _settings_summary(self) -> str:
        folders = len(self._folders())
        parts = [f"{folders} folder{'s' if folders != 1 else ''}"]
        if not self.ocr_var.get():
            parts.append("OCR off")
        else:
            parts.append("replace originals" if self.output_var.get() == "replace" else "OCR copies")
            if self.mixed_var.get():
                parts.append("mixed files")
            if self.reocr_var.get():
                parts.append("re-OCR")
        return "Settings hidden:  " + ",  ".join(parts)

    def _set_settings_hidden(self, hidden: bool):
        self.settings_hidden = hidden
        if hidden:
            self.folders_row.pack_forget()
            self.options_frame.pack_forget()
            self.summary_var.set(self._settings_summary())
            self.summary_label.pack(side="left", padx=12)
            self.settings_toggle.configure(text="Show settings")
        else:
            self.folders_row.pack(fill="x", before=self.find_row, **self.pad)
            self.options_frame.pack(fill="x", before=self.buttons_row, **self.pad)
            self.summary_label.pack_forget()
            self.settings_toggle.configure(text="Hide settings")

    def _toggle_settings(self):
        self._set_settings_hidden(hidden=not self.settings_hidden)
        self._save_settings()

    def _set_log_hidden(self, hidden: bool):
        self.log_hidden = hidden
        if hidden:
            self.split.forget(self.log_frame)
            self.log_toggle.configure(text="Show log")
        else:
            self.split.add(self.log_frame, weight=1)
            self.log_toggle.configure(text="Hide log")

    def _toggle_log(self):
        self._set_log_hidden(hidden=not self.log_hidden)
        self._save_settings()

    def _restore_window(self, ui: dict):
        """Reopen at the last size and position, if that still fits on this screen."""
        geometry = ui.get("geometry")
        if isinstance(geometry, str):
            try:
                size, x, y = geometry.split("+")[0], int(geometry.split("+")[1]), int(geometry.split("+")[2])
                width, height = (int(v) for v in size.split("x"))
                fits = (width <= self.winfo_screenwidth() and height <= self.winfo_screenheight() - 40
                        and 0 <= x <= self.winfo_screenwidth() - 100 and 0 <= y <= self.winfo_screenheight() - 100)
                if fits:
                    self.geometry(geometry)
            except (ValueError, IndexError):
                pass
        if ui.get("zoomed"):
            try:
                self.state("zoomed")
            except tk.TclError:
                pass

    def _window_state(self) -> dict:
        try:
            zoomed = self.state() == "zoomed"
        except tk.TclError:
            zoomed = False
        self._remember_preview_width()
        state = {"settings_hidden": self.settings_hidden, "log_hidden": self.log_hidden, "zoomed": zoomed,
                 "preview_width": self.preview_width}
        if not zoomed and self.state() == "normal":
            width = self.winfo_width() - (self.preview_widened_by if self.preview_open else 0)
            state["geometry"] = f"{width}x{self.winfo_height()}+{self.winfo_x()}+{self.winfo_y()}"
        elif isinstance(getattr(self, "_saved_geometry", None), str):
            state["geometry"] = self._saved_geometry
        return state

    # ----------------------------------------------------------- preview --

    def _on_results_selected(self):
        """The preview always shows the selected row: a file row's first page, or the page row's page."""
        self._update_result_buttons()
        selection = self.results.selection()
        hit = self._row_hit(selection[0]) if selection else None
        if hit:
            self._open_preview()
            self.preview_pane.show_page(path=hit.searched_path, page_number=hit.page_number,
                                        title=hit.display_name, terms=self.preview_terms)
        elif self.preview_open:
            self.preview_pane.show_message("Click a result to preview it.")

    def _open_preview(self):
        if self.preview_open:
            return
        self.update_idletasks()
        left_width = self.left_frame.winfo_width()
        width = self.preview_width
        self.preview_widened_by = 0
        try:
            normal = self.state() == "normal"
        except tk.TclError:
            normal = False
        if normal:
            # Grow the window to the right if the screen has room, so the results keep their space.
            room = self.winfo_screenwidth() - (self.winfo_x() + self.winfo_width()) - 8
            if room < width:   # not enough room on the right: slide the window left first
                new_x = max(self.winfo_x() - (width - max(room, 0)), 0)
                room = self.winfo_screenwidth() - (new_x + self.winfo_width()) - 8
            else:
                new_x = self.winfo_x()
            grow = max(min(width, room), 0)
            if grow > 0:
                self.geometry(f"{self.winfo_width() + grow}x{self.winfo_height()}+{new_x}+{self.winfo_y()}")
                self.preview_widened_by = grow
        self.main_pane.add(self.preview_pane, weight=2)
        self.preview_open = True
        self.update_idletasks()
        # Give the preview its remembered width, but never squeeze the main area below 560 px.
        keep_left = max(self.main_pane.winfo_width() - width, min(left_width, 640))
        try:
            self.main_pane.sashpos(0, keep_left)
        except tk.TclError:
            pass

    def _close_preview(self):
        if not self.preview_open:
            return
        self._remember_preview_width()
        self.main_pane.forget(self.preview_pane)
        self.preview_open = False
        try:
            normal = self.state() == "normal"
        except tk.TclError:
            normal = False
        if normal and self.preview_widened_by:
            self.geometry(f"{max(self.winfo_width() - self.preview_widened_by, 600)}x{self.winfo_height()}"
                          f"+{self.winfo_x()}+{self.winfo_y()}")
        self.preview_widened_by = 0

    def _remember_preview_width(self):
        if self.preview_open:
            try:
                width = self.main_pane.winfo_width() - self.main_pane.sashpos(0)
                if width > 200:
                    self.preview_width = width
            except tk.TclError:
                pass

    def _update_option_states(self):
        ocr_on = self.ocr_var.get()
        for widget in (self.copy_radio, self.replace_radio, self.mixed_check, self.metadata_check,
                       self.reocr_check):
            widget.configure(state="normal" if ocr_on else "disabled")
        replace = ocr_on and self.output_var.get() == "replace"
        self.backup_check.configure(state="normal" if replace else "disabled")

    def _row_hit(self, row_id: str):
        """The page a row stands for: a page row's own hit, or a file row's first page."""
        if row_id in self.file_groups:
            return self.file_groups[row_id][0]
        return self.hits.get(row_id)

    def _file_row_of(self, row_id: str) -> str:
        """The file row for a row (a page row's parent, or the row itself)."""
        parent = self.results.parent(row_id)
        return parent if parent else row_id

    def _checked_hits(self) -> list:
        """All page hits of the checked files, in list order."""
        hits = []
        for file_row in self.results.get_children(""):
            if file_row in self.checked:
                hits.extend(self.file_groups.get(file_row, []))
        return hits

    # ---------------------------------------------------------- checkboxes --

    def _set_check(self, file_row: str, checked: bool):
        if file_row not in self.file_groups:
            return
        if checked:
            self.checked.add(file_row)
        else:
            self.checked.discard(file_row)
        self.results.item(file_row, image=self.box_on if checked else self.box_off)

    def _set_all_checks(self, checked: bool):
        for file_row in self.results.get_children(""):
            self._set_check(file_row=file_row, checked=checked)
        self._update_result_buttons()

    def _toggle_all_checks(self):
        rows = self.results.get_children("")
        all_checked = bool(rows) and all(r in self.checked for r in rows)
        self._set_all_checks(checked=not all_checked)

    def _toggle_selected_check(self, _event=None):
        selection = self.results.selection()
        if selection:
            file_row = self._file_row_of(row_id=selection[0])
            self._set_check(file_row=file_row, checked=file_row not in self.checked)
            self._update_result_buttons()
        return "break"

    def _on_results_click(self, event):
        """A click on a file row's checkbox toggles it without changing the selection."""
        row = self.results.identify_row(event.y)
        if not row or row not in self.file_groups:
            return None
        if "image" in self.results.identify_element(event.x, event.y):
            self._set_check(file_row=row, checked=row not in self.checked)
            self._update_result_buttons()
            return "break"
        return None

    def _add_hit(self, hit):
        key = os.path.normcase(hit.original_path)
        file_row = self.file_rows.get(key)
        if file_row is None:
            file_row = self.results.insert("", "end", text=" " + hit.display_name, image=self.box_off,
                                           values=(hit.page_number, hit.match_count, hit.snippet))
            self.file_rows[key] = file_row
            self.file_groups[file_row] = [hit]
            return
        group = self.file_groups[file_row]
        group.append(hit)
        if len(group) == 2:   # second matching page: turn the row into an expandable list
            first = group[0]
            row = self.results.insert(file_row, "end", text="",
                                      values=(first.page_number, first.match_count, first.snippet))
            self.hits[row] = first
        row = self.results.insert(file_row, "end", text="", values=(hit.page_number, hit.match_count, hit.snippet))
        self.hits[row] = hit
        self.results.item(file_row, values=(f"{len(group)} pages", sum(h.match_count for h in group),
                                            group[0].snippet))

    def _update_result_buttons(self):
        rows = self.results.get_children("")
        self.checked &= set(rows)
        count = len(self.checked)
        self.selection_var.set(f"{count} file(s) checked" if count else "No files checked")
        selected = "normal" if self.results.selection() else "disabled"
        for button in (self.open_page_button, self.open_app_button, self.folder_button):
            button.configure(state=selected)
        transfer_state = "normal" if count and not self.running else "disabled"
        for button in (self.copy_button, self.move_button, self.delete_button):
            button.configure(state=transfer_state)
        all_checked = bool(rows) and count == len(rows)
        self.results.heading("#0", image=self.box_on if all_checked else self.box_off)

    def _select_all_results(self, _event=None):
        """Ctrl+A checks every file."""
        self._set_all_checks(checked=True)
        return "break"

    def _set_running(self, running: bool):
        self.running = running
        self._update_result_buttons()
        idle = "disabled" if running else "normal"
        for widget in (self.search_button, self.ocr_button, self.add_folder_button,
                       self.remove_folder_button, self.query_entry):
            widget.configure(state=idle)
        self.folder_list.configure(state=idle)
        self.cancel_button.configure(state="normal" if running else "disabled")

    def _append_log(self, line: str):
        try:
            with open(RUN_LOG_PATH, mode="a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            pass
        self.log.configure(state="normal")
        self.log.insert("end", line + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _clear(self):
        try:   # the saved log holds just the latest run
            os.makedirs(core.DATA_DIR, exist_ok=True)
            with open(RUN_LOG_PATH, mode="w", encoding="utf-8") as handle:
                handle.write(f"{core.APP_NAME} run log  {time.strftime('%Y-%m-%d %H:%M:%S')}\n")
        except OSError:
            pass
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")
        self.results.delete(*self.results.get_children())
        self.hits.clear()
        self.file_groups.clear()
        self.file_rows.clear()
        self.checked.clear()
        self._update_result_buttons()
        if self.preview_open:
            self.preview_pane.show_message("Click a result to preview it.")
        self.progress.configure(value=0, maximum=1)

    # ------------------------------------------------------------- actions --

    def _folders(self) -> list[str]:
        return list(self.folder_list.get(0, "end"))

    def _add_folder(self):
        existing = self._folders()
        start_in = existing[-1] if existing else os.path.expanduser("~")
        title = "Add folders (Ctrl+click or Shift+click to pick several)"
        try:
            owner = int(self.wm_frame(), 16)
        except Exception:
            owner = 0
        chosen = winfolders.pick_folders(title=title, owner_hwnd=owner, start_folder=start_in)
        if chosen is None:   # multi-select dialog not available: one folder at a time
            single = filedialog.askdirectory(title="Add a folder that holds PDF files", initialdir=start_in)
            chosen = [single] if single else []

        known = {os.path.normcase(f) for f in existing}
        for folder in chosen:
            folder = os.path.normpath(folder)
            if os.path.normcase(folder) not in known:
                known.add(os.path.normcase(folder))
                self.folder_list.insert("end", folder)
        if chosen:
            self._save_settings()

    def _remove_folders(self):
        for index in reversed(self.folder_list.curselection()):
            self.folder_list.delete(index)
        self._save_settings()

    def _apply_settings(self, settings: dict):
        ui = settings.get("ui", {}) if isinstance(settings.get("ui"), dict) else {}
        if isinstance(ui.get("geometry"), str):
            self._saved_geometry = ui["geometry"]
        if isinstance(ui.get("preview_width"), int) and 250 <= ui["preview_width"] <= 2000:
            self.preview_width = ui["preview_width"]
        if isinstance(settings.get("last_destination"), str):
            self.last_destination = settings["last_destination"]
        for folder in settings.get("folders", []):
            if isinstance(folder, str):
                self.folder_list.insert("end", folder)
        variables = self._setting_variables()
        for key, value in settings.get("options", {}).items():
            variable = variables.get(key)
            if variable is not None:
                try:
                    variable.set(value)
                except Exception:
                    pass
        self._update_option_states()
        if ui.get("settings_hidden"):
            self._set_settings_hidden(hidden=True)
        if ui.get("log_hidden"):
            self._set_log_hidden(hidden=True)
        self._restore_window(ui=ui)

    def _setting_variables(self) -> dict:
        return {
            "whole_words": self.whole_words_var,
            "match_case": self.match_case_var, "subfolders": self.subfolders_var,
            "ocr": self.ocr_var, "output": self.output_var, "backup": self.backup_var,
            "mixed": self.mixed_var, "metadata": self.metadata_var, "reocr": self.reocr_var,
        }

    def _save_settings(self):
        save_settings(data={
            "folders": self._folders(),
            "last_destination": self.last_destination,
            "ui": self._window_state(),
            "options": {key: variable.get() for key, variable in self._setting_variables().items()},
        })

    def _collect_options(self) -> tuple[list[str], core.Options] | None:
        folders = self._folders()
        if not folders:
            messagebox.showwarning(title=core.APP_NAME, message="Add at least one folder first.")
            return None
        missing = [f for f in folders if not os.path.isdir(f)]
        if missing:
            if not messagebox.askyesno(
                    title=core.APP_NAME,
                    message="These folders can't be found and will be skipped:\n\n" + "\n".join(missing)
                            + "\n\nContinue with the others?"):
                return None
            folders = [f for f in folders if f not in missing]
            if not folders:
                return None
        replace_files = self.output_var.get() == "replace"
        if self.ocr_var.get() and replace_files and not self.backup_var.get():
            if not messagebox.askyesno(
                    title=core.APP_NAME,
                    message="Scanned PDFs will be overwritten with no backup kept"
                            + (" (re-OCR'd files still get a .bak)" if self.reocr_var.get() else "")
                            + ".\n\nContinue?"):
                return None
        self._save_settings()
        return folders, core.Options(
            include_subfolders=self.subfolders_var.get(),
            replace_originals=replace_files,
            keep_backup=self.backup_var.get(),
            include_mixed=self.mixed_var.get(),
            text_in_metadata=self.metadata_var.get(),
            reocr=self.reocr_var.get(),
        )

    def _start_search(self):
        if self.worker and self.worker.is_alive():
            return
        try:
            query.parse(text=self.query_var.get())
        except query.QueryError as exc:
            messagebox.showinfo(title=core.APP_NAME, message=str(exc))
            self.query_entry.focus_set()
            return
        collected = self._collect_options()
        if not collected:
            return
        folders, options = collected
        search_options = search.SearchOptions(
            query=self.query_var.get(),
            whole_words=self.whole_words_var.get(),
            match_case=self.match_case_var.get(),
            ocr_missing=self.ocr_var.get(),
        )
        self.preview_terms = preview.search_terms(text=search_options.query)
        self._launch(target=self._search_work,
                     kwargs={"folders": folders, "options": options, "search_options": search_options})

    def _start_ocr_only(self):
        if self.worker and self.worker.is_alive():
            return
        collected = self._collect_options()
        if collected:
            folders, options = collected
            self._launch(target=self._ocr_work, kwargs={"folders": folders, "options": options})

    def _launch(self, target, kwargs):
        self._clear()
        self.cancel_event.clear()
        self._set_running(running=True)
        self.status_var.set("Working...")
        self.worker = threading.Thread(target=target, kwargs=kwargs, daemon=True)
        self.worker.start()

    def _search_work(self, folders: list[str], options: core.Options, search_options: search.SearchOptions):
        try:
            count = search.run_search(
                folders=folders,
                options=options,
                search=search_options,
                cancel_event=self.cancel_event,
                on_hit=lambda hit: self.messages.put(("hit", hit)),
                on_log=lambda line: self.messages.put(("log", line)),
                on_progress=lambda i, n, name: self.messages.put(("progress", (i, n, name))),
            )
            self.messages.put(("done", f"{count} matching page(s)."))
        except Exception as exc:
            self.messages.put(("log", f"Unexpected problem: {exc}"))
            self.messages.put(("done", "Stopped because of an error - see the log."))

    def _ocr_work(self, folders: list[str], options: core.Options):
        try:
            summary = core.run(
                folders=folders,
                options=options,
                cancel_event=self.cancel_event,
                on_log=lambda line: self.messages.put(("log", line)),
                on_progress=lambda i, n, name: self.messages.put(("progress", (i, n, name))),
            )
            self.messages.put(("done", f"{summary.count('done')} OCR'd, {summary.count('skipped')} skipped, "
                                       f"{summary.count('error')} error(s)."))
        except Exception as exc:
            self.messages.put(("log", f"Unexpected problem: {exc}"))
            self.messages.put(("done", "Stopped because of an error - see the log."))

    def _start_transfer(self, move: bool):
        if self.running:
            return
        hits = self._checked_hits()
        if not hits:
            messagebox.showinfo(title=core.APP_NAME, message="Check the box next to each file you want to "
                                                             f"{'move' if move else 'copy'} first.")
            return
        items = fileops.items_from_hits(hits=hits)
        verb = "Move" if move else "Copy"
        destination = filedialog.askdirectory(
            title=f"{verb} {len(items)} file(s) to which folder?",
            initialdir=self.last_destination or os.path.dirname(items[0].original_path))
        if not destination:
            return
        destination = os.path.normpath(destination)
        if move and not messagebox.askyesno(
                title=core.APP_NAME,
                message=f"Move {len(items)} file(s) to\n{destination}?"
                        + "\n\nThey will be removed from their current folders. Files with the same name "
                          "already there are kept; the moved file gets a number added instead."):
            return
        self.last_destination = destination
        self._save_settings()

        self.cancel_event.clear()
        self._set_running(running=True)
        self.status_var.set(f"{'Moving' if move else 'Copying'} {len(items)} file(s)...")
        self.progress.configure(value=0, maximum=max(len(items), 1))
        self.worker = threading.Thread(target=self._transfer_work,
                                       kwargs={"items": items, "destination": destination, "move": move},
                                       daemon=True)
        self.worker.start()

    def _transfer_work(self, items: list, destination: str, move: bool):
        try:
            results = fileops.transfer(
                items=items,
                destination=destination,
                move=move,
                cancel_event=self.cancel_event,
                on_log=lambda line: self.messages.put(("log", line)),
                on_progress=lambda i, n, name: self.messages.put(("progress", (i, n, name))),
            )
            if move:
                self.messages.put(("files_gone", results))
            done = sum(1 for r in results if r.new_path)
            self.messages.put(("done", f"{'Moved' if move else 'Copied'} {done} of {len(items)} file(s)."))
        except Exception as exc:
            self.messages.put(("log", f"Unexpected problem: {exc}"))
            self.messages.put(("done", "Stopped because of an error - see the log."))

    def _remove_results_for(self, results: list):
        """Moved or deleted files are no longer where the results point, so take them off the list."""
        moved = {os.path.normcase(r.original_path) for r in results if r.new_path is not None}
        removed = 0
        for key in [k for k in self.file_rows if k in moved]:
            file_row = self.file_rows.pop(key)
            for child in self.results.get_children(file_row):
                self.hits.pop(child, None)
            self.file_groups.pop(file_row, None)
            self.checked.discard(file_row)
            self.results.delete(file_row)
            removed += 1
        if removed:
            self.messages.put(("log", f"Removed {removed} file(s) from the results list."))
        shown = self.preview_pane.current_file()
        if self.preview_open and shown and not os.path.exists(shown):
            self.preview_pane.show_message("That file was moved or deleted.")
        self._update_result_buttons()

    def _start_delete(self):
        if self.running:
            return
        hits = self._checked_hits()
        if not hits:
            messagebox.showinfo(title=core.APP_NAME, message="Check the box next to each file you want to "
                                                             "delete first.")
            return
        items = fileops.items_from_hits(hits=hits)
        names = [os.path.join(os.path.basename(os.path.dirname(i.original_path)),
                              os.path.basename(i.original_path)) for i in items]
        listing = "\n".join(names[:10]) + (f"\n... and {len(names) - 10} more" if len(names) > 10 else "")
        permanent = [i for i in items if not fileops.goes_to_recycle_bin(path=i.original_path)]
        message = (f"Delete {len(items)} file(s)?"
                   + f"\n\n{listing}\n\n"
                   "Each file's OCR copy and .bak backup, if any, are deleted with it.")
        if permanent:
            message += (f"\n\nWARNING: {len(permanent)} of these are on a network or removable drive, which "
                        "has no Recycle Bin. Those will be deleted PERMANENTLY.")
        else:
            message += "\n\nThey go to the Recycle Bin, so you can restore them from there."
        if not messagebox.askyesno(title=f"{core.APP_NAME} - delete files", message=message,
                                   icon="warning", default="no"):
            return

        self.cancel_event.clear()
        self._set_running(running=True)
        self.status_var.set(f"Deleting {len(items)} file(s)...")
        self.progress.configure(value=0, maximum=max(len(items), 1))
        self.worker = threading.Thread(target=self._delete_work, kwargs={"items": items}, daemon=True)
        self.worker.start()

    def _delete_work(self, items: list):
        try:
            results = fileops.delete_files(
                items=items,
                cancel_event=self.cancel_event,
                on_log=lambda line: self.messages.put(("log", line)),
                on_progress=lambda i, n, name: self.messages.put(("progress", (i, n, name))),
            )
            self.messages.put(("files_gone", results))
            done = sum(1 for r in results if r.new_path is not None)
            self.messages.put(("done", f"Deleted {done} of {len(items)} file(s)."))
        except Exception as exc:
            self.messages.put(("log", f"Unexpected problem: {exc}"))
            self.messages.put(("done", "Stopped because of an error - see the log."))

    def _cancel(self):
        self.cancel_event.set()
        self.status_var.set("Cancelling after the current page...")
        self.cancel_button.configure(state="disabled")

    # ---------------------------------------------------- result actions --

    def _with_selected(self, action):
        selection = self.results.selection()
        hit = self._row_hit(selection[0]) if selection else None
        if hit:
            try:
                action(hit)
            except Exception as exc:
                messagebox.showerror(title=core.APP_NAME, message=f"Couldn't open it:\n{exc}")

    def _open_selected_page(self, hit: search.Hit):
        open_at_page(path=hit.searched_path, page_number=hit.page_number)

    def _open_selected_app(self, hit: search.Hit):
        open_with_default_app(path=hit.searched_path)

    def _show_selected(self, hit: search.Hit):
        show_in_folder(path=hit.searched_path)

    def _show_context_menu(self, event):
        row = self.results.identify_row(event.y)
        if row:
            self.results.selection_set(row)
            self.menu.tk_popup(event.x_root, event.y_root)

    def _on_close(self):
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno(title=core.APP_NAME, message="Still working. Stop and quit?"):
                return
            self.cancel_event.set()
        self._save_settings()
        self.destroy()

    # ------------------------------------------------- worker -> UI bridge --

    def _poll_messages(self):
        try:
            while True:
                kind, payload = self.messages.get_nowait()
                if kind == "log":
                    self._append_log(line=str(payload))
                elif kind == "hit":
                    self._add_hit(hit=payload)
                elif kind == "progress":
                    index, total, name = payload
                    self.progress.configure(maximum=max(total, 1), value=index)
                    if name:
                        self.status_var.set(f"File {index + 1} of {total}:  {name}")
                elif kind == "files_gone":
                    self._remove_results_for(results=payload)
                elif kind == "done":
                    self._set_running(running=False)
                    self.status_var.set(f"Done.  {payload}")
        except queue.Empty:
            pass
        self.after(self.POLL_MS, self._poll_messages)


def main():
    App().mainloop()


if __name__ == "__main__":
    main()
