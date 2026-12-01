"""Searchable offline help for the application and its modal dialogs."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from help_content import TOPICS


class HelpWindow(tk.Toplevel):
    def __init__(self, parent, topic="start"):
        super().__init__(parent)
        self.owner = parent
        self.title("Vector2KRL Help")
        self.geometry("980x640")
        self.minsize(660, 420)
        self.transient(parent.winfo_toplevel())
        self._previous_grab = self.grab_current()
        self._visible_topics = []
        self._selected_key = topic

        header = ttk.Frame(self, padding=(12, 10))
        header.pack(fill="x")
        ttk.Label(header, text="User guide", font=("Segoe UI", 15, "bold")).pack(side="left")
        ttk.Button(header, text="Close", command=self.close).pack(side="right")

        search = ttk.Frame(self, padding=(12, 0, 12, 8))
        search.pack(fill="x")
        ttk.Label(search, text="Search help").pack(side="left", padx=(0, 8))
        self.search_var = tk.StringVar()
        self.search_entry = ttk.Entry(search, textvariable=self.search_var)
        self.search_entry.pack(side="left", fill="x", expand=True)
        ttk.Button(search, text="Clear", command=lambda: self.search_var.set("")).pack(side="left", padx=(8, 0))

        panes = ttk.Panedwindow(self, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        left = ttk.Frame(panes)
        right = ttk.Frame(panes)
        panes.add(left, weight=1)
        panes.add(right, weight=3)
        self.topic_list = tk.Listbox(left, exportselection=False, activestyle="dotbox",
                                     font=("Segoe UI", 10), width=32)
        topic_scroll = ttk.Scrollbar(left, orient="vertical", command=self.topic_list.yview)
        self.topic_list.configure(yscrollcommand=topic_scroll.set)
        self.topic_list.pack(side="left", fill="both", expand=True)
        topic_scroll.pack(side="right", fill="y")
        self.topic_list.bind("<<ListboxSelect>>", self._selection_changed)

        self.body = tk.Text(right, wrap="word", font=("Segoe UI", 11), padx=16, pady=12,
                            relief="flat", cursor="arrow")
        body_scroll = ttk.Scrollbar(right, orient="vertical", command=self.body.yview)
        self.body.configure(yscrollcommand=body_scroll.set)
        self.body.tag_configure("heading", font=("Segoe UI", 16, "bold"), spacing3=12)
        self.body.pack(side="left", fill="both", expand=True)
        body_scroll.pack(side="right", fill="y")
        self.search_var.trace_add("write", self._filter_topics)
        self._filter_topics()
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.bind("<Escape>", lambda _e: self.close())
        if self._previous_grab is not None:
            self.grab_set()

    def _filter_topics(self, *_args):
        query = self.search_var.get().strip().casefold()
        self._visible_topics = [t for t in TOPICS if query in (t[1] + "\n" + t[2]).casefold()]
        self.topic_list.delete(0, "end")
        for _key, title, _body in self._visible_topics:
            self.topic_list.insert("end", title)
        if self._visible_topics:
            index = next((i for i, t in enumerate(self._visible_topics)
                          if t[0] == self._selected_key), 0)
            self.topic_list.selection_set(index)
            self.topic_list.activate(index)
            self.topic_list.see(index)
            self._display_topic(self._visible_topics[index])
        else:
            self._show_text("No matching topics", "Try a different search term.")

    def _show_text(self, title, body):
        self.body.configure(state="normal")
        self.body.delete("1.0", "end")
        self.body.insert("end", title + "\n", "heading")
        self.body.insert("end", body)
        self.body.configure(state="disabled")
        self.body.yview_moveto(0)

    def _display_topic(self, topic):
        self._selected_key, title, body = topic
        self._show_text(title, body)

    def _selection_changed(self, _event=None):
        selection = self.topic_list.curselection()
        if selection and selection[0] < len(self._visible_topics):
            self._display_topic(self._visible_topics[selection[0]])

    def show_topic(self, topic):
        self._selected_key = topic
        self.search_var.set("")
        self._filter_topics()
        self.deiconify()
        self.lift()

    def close(self):
        previous = self._previous_grab
        try:
            if self.grab_current() == self:
                self.grab_release()
            self.destroy()
            if previous is not None and previous.winfo_exists():
                previous.grab_set()
        except tk.TclError:
            pass


def open_help(parent, topic="start"):
    """Open one help window per parent, preserving an existing modal grab."""
    current = getattr(parent, "_help_window", None)
    try:
        if current is not None and current.winfo_exists():
            current.show_topic(topic)
            return current
    except tk.TclError:
        pass
    window = HelpWindow(parent, topic)
    parent._help_window = window
    return window
