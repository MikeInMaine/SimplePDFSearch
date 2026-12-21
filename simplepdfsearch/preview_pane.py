"""
The preview pane shown on the right side of the window: one PDF page, with the
search words highlighted, page-by-page navigation, and fit-to-width rendering.
Pages are rendered on a background thread so the window never freezes.
"""

from __future__ import annotations

import base64
import os
import queue
import threading
import tkinter as tk
from tkinter import ttk
from typing import Callable, Optional

from simplepdfsearch import preview


class PreviewPane(ttk.Frame):
    POLL_MS = 50
    RESIZE_DELAY_MS = 200

    def __init__(self, master, on_close: Callable[[], None], on_open_at_page: Callable[[str, int], None]):
        super().__init__(master, padding=(4, 8, 8, 8))
        self.on_close = on_close
        self.on_open_at_page = on_open_at_page

        self.path: Optional[str] = None
        self.page_index = 0
        self.page_count = 0
        self.terms: list[str] = []
        self.image: Optional[tk.PhotoImage] = None
        self.results: "queue.Queue[tuple[int, object]]" = queue.Queue()
        self.request_token = 0
        self.last_render_width = 0
        self.resize_job: Optional[str] = None
        self.polling = False

        self.title_var = tk.StringVar(value="Preview")
        self.page_var = tk.StringVar(value="")
        self.info_var = tk.StringVar(value="")
        self._build()

    # ------------------------------------------------------------------ UI --

    def _build(self):
        header = ttk.Frame(self)
        header.pack(fill="x")
        ttk.Label(header, textvariable=self.title_var, anchor="w",
                  font=("Segoe UI", 10, "bold")).pack(side="left", fill="x", expand=True)
        ttk.Button(header, text="Close preview", command=self.on_close).pack(side="right")

        nav = ttk.Frame(self)
        nav.pack(fill="x", pady=(6, 4))
        self.prev_button = ttk.Button(nav, text="< Prev", width=8, command=lambda: self._step(delta=-1))
        self.prev_button.pack(side="left")
        ttk.Label(nav, textvariable=self.page_var, width=14, anchor="center").pack(side="left", padx=4)
        self.next_button = ttk.Button(nav, text="Next >", width=8, command=lambda: self._step(delta=1))
        self.next_button.pack(side="left")
        self.open_button = ttk.Button(nav, text="Open at page", command=self._open)
        self.open_button.pack(side="right")
        ttk.Label(self, textvariable=self.info_var, anchor="w", foreground="#555555").pack(fill="x")

        body = ttk.Frame(self)
        body.pack(fill="both", expand=True, pady=(4, 0))
        self.canvas = tk.Canvas(body, background="#808080", highlightthickness=0)
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scroll.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        body.rowconfigure(0, weight=1)
        body.columnconfigure(0, weight=1)

        self.canvas.bind("<Configure>", self._on_resize)
        for widget in (self.canvas, self):
            widget.bind("<MouseWheel>", self._on_wheel)            # Windows
            widget.bind("<Button-4>", lambda _e: self.canvas.yview_scroll(-3, "units"))  # Linux
            widget.bind("<Button-5>", lambda _e: self.canvas.yview_scroll(3, "units"))
        self._update_buttons()

    def _update_buttons(self):
        has_file = self.path is not None
        self.prev_button.configure(state="normal" if has_file and self.page_index > 0 else "disabled")
        self.next_button.configure(state="normal" if has_file and self.page_index < self.page_count - 1
                                   else "disabled")
        self.open_button.configure(state="normal" if has_file else "disabled")

    # --------------------------------------------------------------- API --

    def show_page(self, path: str, page_number: int, title: str, terms: list[str]):
        """page_number is 1-based, as shown in the results."""
        if path == self.path and page_number - 1 == self.page_index and terms == self.terms and self.image:
            return
        self.path = path
        self.page_index = max(page_number - 1, 0)
        self.terms = list(terms)
        self.title_var.set(title)
        self._request_render()

    def show_message(self, text: str):
        self.path = None
        self.page_count = 0
        self.title_var.set("Preview")
        self.page_var.set("")
        self.info_var.set("")
        self.image = None
        self.canvas.delete("all")
        self.canvas.create_text(20, 20, text=text, anchor="nw", fill="white",
                                width=max(self.canvas.winfo_width() - 40, 150))
        self.canvas.configure(scrollregion=(0, 0, 0, 0))
        self._update_buttons()

    def current_file(self) -> Optional[str]:
        return self.path

    # ---------------------------------------------------------- actions --

    def _step(self, delta: int):
        if self.path is None:
            return
        target = self.page_index + delta
        if 0 <= target < self.page_count:
            self.page_index = target
            self._request_render()

    def _open(self):
        if self.path:
            self.on_open_at_page(self.path, self.page_index + 1)

    def _on_wheel(self, event):
        self.canvas.yview_scroll(int(-event.delta / 120) * 3, "units")

    def _on_resize(self, _event):
        if self.resize_job:
            self.after_cancel(self.resize_job)
        self.resize_job = self.after(self.RESIZE_DELAY_MS, self._rerender_if_width_changed)

    def _rerender_if_width_changed(self):
        self.resize_job = None
        if self.path and abs(self._target_width() - self.last_render_width) > 8:
            self._request_render()

    def _target_width(self) -> int:
        return max(self.canvas.winfo_width() - 16, 100)

    # --------------------------------------------------------- rendering --

    def _request_render(self):
        self.request_token += 1
        token = self.request_token
        path, page_index, terms = self.path, self.page_index, list(self.terms)
        width = self._target_width()
        self.info_var.set("Rendering...")

        def work():
            try:
                rendered = preview.render_page(path=path, page_index=page_index, width=width, terms=terms)
                self.results.put((token, (rendered, width)))
            except Exception as exc:
                self.results.put((token, exc))

        threading.Thread(target=work, daemon=True).start()
        if not self.polling:
            self.polling = True
            self.after(self.POLL_MS, self._poll)

    def _poll(self):
        current = None
        try:
            while True:
                token, payload = self.results.get_nowait()
                if token == self.request_token:    # results of older requests are dropped
                    current = payload
        except queue.Empty:
            pass
        if current is not None:
            self.polling = False
            self._show_result(payload=current)
            return
        self.after(self.POLL_MS, self._poll)

    def _show_result(self, payload):
        if isinstance(payload, Exception):
            name = os.path.basename(self.path or "")
            self.show_message(f"Can't preview {name}:\n{payload}")
            return
        rendered, width = payload
        self.page_index = rendered.page_index
        self.page_count = rendered.page_count
        self.last_render_width = width
        self.image = tk.PhotoImage(data=base64.b64encode(rendered.png).decode("ascii"), format="png")
        self.canvas.delete("all")
        x = max((self.canvas.winfo_width() - self.image.width()) // 2, 0)
        self.canvas.create_image(x, 8, image=self.image, anchor="nw")
        self.canvas.configure(scrollregion=(0, 0, self.image.width() + x, self.image.height() + 16))
        self.canvas.yview_moveto(0)
        self.page_var.set(f"Page {self.page_index + 1} of {self.page_count}")
        if self.terms:
            self.info_var.set(f"{rendered.highlights} match(es) highlighted on this page")
        else:
            self.info_var.set("")
        self._update_buttons()
