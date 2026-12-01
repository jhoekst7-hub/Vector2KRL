"""Reusable, keyboard-aware scrolling for the application's long forms."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk


class ScrollableFrame(ttk.Frame):
    """A form viewport that scrolls only when the pointer is over this panel.

    Child text and list widgets retain their own wheel behavior.  Focused
    controls are brought into view when navigating the form with the keyboard.
    """

    _OWN_SCROLL_CLASSES = {"Text", "Listbox", "Treeview", "TTreeview"}

    def __init__(self, parent, *, background="#262a33", padding=0,
                 horizontal=False, style="Card.TFrame"):
        super().__init__(parent, style=style)
        self.horizontal = horizontal
        self._restore_view_job = None
        self._view_generation = 0
        self._focus_after_job = None
        self.canvas = tk.Canvas(self, background=background, highlightthickness=1,
                                highlightbackground=background,
                                highlightcolor="#8dbbff", borderwidth=0,
                                takefocus=True)
        self.vbar = ttk.Scrollbar(self, orient="vertical", command=self._user_yview)
        self.canvas.configure(yscrollcommand=self.vbar.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.vbar.grid(row=0, column=1, sticky="ns")
        if horizontal:
            self.hbar = ttk.Scrollbar(self, orient="horizontal", command=self._user_xview)
            self.canvas.configure(xscrollcommand=self.hbar.set)
            self.hbar.grid(row=1, column=0, sticky="ew")
        self.rowconfigure(0, weight=1)
        self.columnconfigure(0, weight=1)

        self.content = ttk.Frame(self.canvas, style=style, padding=padding)
        self._window = self.canvas.create_window((0, 0), window=self.content, anchor="nw")
        self.content.bind("<Configure>", self._content_changed)
        self.canvas.bind("<Configure>", self._canvas_changed)
        self.canvas.bind("<Prior>", lambda _event: self._scroll_page(-1))
        self.canvas.bind("<Next>", lambda _event: self._scroll_page(1))
        self.canvas.bind("<Home>", lambda _event: self._scroll_to(0))
        self.canvas.bind("<End>", lambda _event: self._scroll_to(1))

        # The toplevel bindtag receives events from descendants without a
        # global bind_all, so artwork canvas zoom and other windows still work.
        top = self.winfo_toplevel()
        self._top_bindings=[(event,top.bind(event,callback,add="+"))
                            for event,callback in (("<MouseWheel>",self._on_wheel),
                                                   ("<Button-4>",self._on_wheel),
                                                   ("<Button-5>",self._on_wheel),
                                                   ("<FocusIn>",self._on_focus))]

    def destroy(self):
        self._cancel_restore_view()
        if self._focus_after_job is not None:
            self.after_cancel(self._focus_after_job)
            self._focus_after_job = None
        top=self.winfo_toplevel()
        for event,callback_id in self._top_bindings:
            top.unbind(event,callback_id)
        super().destroy()

    def _content_changed(self, _event=None):
        self._resize_window()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _canvas_changed(self, _event=None):
        self._resize_window()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _resize_window(self):
        width = self.canvas.winfo_width()
        if self.horizontal:
            width = max(width, self.content.winfo_reqwidth())
        self.canvas.itemconfigure(self._window, width=max(1, width))

    def _owns_event(self, widget, *, respect_inner_scroll=False):
        while widget is not None and widget is not self:
            if isinstance(widget, ScrollableFrame):
                return False
            if respect_inner_scroll and widget.winfo_class() in self._OWN_SCROLL_CLASSES:
                return False
            widget = getattr(widget, "master", None)
        return widget is self

    def _on_wheel(self, event):
        if not self._owns_event(event.widget, respect_inner_scroll=True):
            return None
        first, last = self.canvas.yview()
        if first <= 0 and last >= 1:
            return None
        if event.num == 4:
            amount = -3
        elif event.num == 5:
            amount = 3
        else:
            delta = event.delta
            if not delta:
                return None
            amount = -3 * (max(1, abs(delta) // 120)) * (1 if delta > 0 else -1)
        self._cancel_restore_view()
        self.canvas.yview_scroll(amount, "units")
        return "break"

    def _cancel_restore_view(self):
        self._view_generation += 1
        if self._restore_view_job is not None:
            self.after_cancel(self._restore_view_job)
            self._restore_view_job = None

    def _user_yview(self, *args):
        self._cancel_restore_view()
        self.canvas.yview(*args)

    def _user_xview(self, *args):
        self._cancel_restore_view()
        self.canvas.xview(*args)

    def _on_focus(self, event):
        if self._owns_event(event.widget):
            if self._focus_after_job is not None:
                self.after_cancel(self._focus_after_job)
            self._focus_after_job = self.after_idle(self._show_current_focus, event.widget)

    def _show_current_focus(self, widget):
        # A selection can rebuild or change focus before the idle callback
        # runs. Do not scroll back to a control that no longer owns focus.
        self._focus_after_job = None
        try:
            if self.focus_get() is widget:
                self._show_focused(widget)
        except tk.TclError:
            pass

    def view_position(self):
        """Capture the viewport in content pixels, independent of form height."""
        return self.canvas.canvasx(0), self.canvas.canvasy(0)

    def restore_view(self, position, *, anchor=None, on_restored=None):
        """Restore a viewport after layout, optionally keeping a control in place.

        ``anchor`` is a pair of the replacement widget and its former offset
        from the viewport's top. Tk clamps the position if content is shorter.
        """
        if self._restore_view_job is not None:
            self.after_cancel(self._restore_view_job)
        self._view_generation += 1
        generation = self._view_generation

        def restore():
            self._restore_view_job = None
            try:
                if not self.winfo_exists() or not self.canvas.winfo_ismapped():
                    return
                # Rebuilt frames can report a short intermediate scrollregion
                # until their nested geometry managers have completed layout.
                self.canvas.update_idletasks()
                if (generation != self._view_generation or not self.winfo_exists()
                        or not self.canvas.winfo_ismapped()):
                    return
                bounds = self.canvas.bbox("all")
                if not bounds:
                    return
                self.canvas.configure(scrollregion=bounds)
                x, y = position
                if anchor is not None:
                    widget, former_offset = anchor
                    if widget.winfo_exists() and widget.winfo_ismapped():
                        current_offset = widget.winfo_rooty() - self.canvas.winfo_rooty()
                        y = self.canvas.canvasy(0) + current_offset - former_offset
                width = bounds[2] - bounds[0]
                height = bounds[3] - bounds[1]
                if self.horizontal and width > 0:
                    self.canvas.xview_moveto(max(0.0, (x - bounds[0]) / width))
                if height > 0:
                    self.canvas.yview_moveto(max(0.0, (y - bounds[1]) / height))
                if on_restored is not None:
                    on_restored()
            except tk.TclError:
                pass

        self._restore_view_job = self.after_idle(restore)

    def _show_focused(self, widget):
        if not self.winfo_exists() or not widget.winfo_exists() or not self.canvas.winfo_ismapped():
            return
        bounds = self.canvas.bbox("all")
        if not bounds or bounds[3] <= bounds[1]:
            return
        top = widget.winfo_rooty() - self.canvas.winfo_rooty() + self.canvas.canvasy(0)
        bottom = top + widget.winfo_height()
        visible_top = self.canvas.canvasy(0)
        visible_bottom = visible_top + self.canvas.winfo_height()
        height = bounds[3] - bounds[1]
        if top < visible_top:
            self.canvas.yview_moveto(max(0, (top - bounds[1]) / height))
        elif bottom > visible_bottom:
            self.canvas.yview_moveto(max(0, (bottom - self.canvas.winfo_height() - bounds[1]) / height))
        if self.horizontal and bounds[2] > bounds[0]:
            left = widget.winfo_rootx() - self.canvas.winfo_rootx() + self.canvas.canvasx(0)
            right = left + widget.winfo_width()
            visible_left = self.canvas.canvasx(0)
            visible_right = visible_left + self.canvas.winfo_width()
            width = bounds[2] - bounds[0]
            if left < visible_left:
                self.canvas.xview_moveto(max(0, (left - bounds[0]) / width))
            elif right > visible_right:
                self.canvas.xview_moveto(max(0, (right - self.canvas.winfo_width() - bounds[0]) / width))

    def _scroll_page(self, amount):
        self._cancel_restore_view()
        self.canvas.yview_scroll(amount, "pages")
        return "break"

    def _scroll_to(self, position):
        self._cancel_restore_view()
        self.canvas.yview_moveto(position)
        return "break"
