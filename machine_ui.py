"""Machine Settings dialog -- edits a ``MachineProfile`` and nothing else.

Deliberately separate from the artwork UI. Opening this window cannot change
the loaded drawing, and loading a drawing cannot change what is in here. That
is the whole reason machine config was split out of ``config.py``.

The dialog edits a *working copy*. Nothing is written until Save, so
cancelling genuinely cancels -- including after a profile switch.
"""

from __future__ import annotations

import logging
import math
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from scrollable_ui import ScrollableFrame
from tooltips import add_tooltip, apply_tooltips, machine_field_help
from help_center import open_help

from machine import (
    AXIS_NAMES, AxisPose, CodeTarget, ControllerConfig, MachineProfile,
    MotionLimits, ProfileStore, Severity, ToolDefinition, ToolLibrary,
    ToolOffset, ToolType, ValidationIssue, Workspace)

log = logging.getLogger(__name__)

PAD: Any = dict(padx=6, pady=3)
SEV_COLOR = {Severity.OK: "#3ecf8e", Severity.WARN: "#ffb454",
             Severity.ERROR: "#ff6b6b"}


# ===================================================================== #
# Small helpers                                                         #
# ===================================================================== #
class FieldInputError(ValueError):
    """A field cannot be converted without losing the user's input."""


class FieldRow:
    """One labelled entry bound to a float/int/str/bool value."""

    def __init__(self, parent, row: int, label: str, value,
                 kind: str = "float", unit: str = "", help_text: str = "",
                 choices: Optional[List[str]] = None, width: int = 12):
        self.kind = kind
        self.label = label
        self.widgets = []
        caption = ttk.Label(parent, text=label)
        caption.grid(row=row, column=0, sticky="w", **PAD)
        self.widgets.append(caption)

        if kind == "bool":
            self.var = tk.BooleanVar(value=bool(value))
            control = ttk.Checkbutton(parent, variable=self.var)
        elif kind == "choice":
            self.var = tk.StringVar(value=str(value))
            control = ttk.Combobox(parent, textvariable=self.var, values=choices or [],
                                   state="readonly", width=width + 8)
        else:
            self.var = tk.StringVar(value=str(value))
            control = ttk.Entry(parent, textvariable=self.var, width=width)
        control.grid(row=row, column=1, sticky="w", **PAD)
        self.control = control
        self.widgets.append(control)

        if unit:
            unit_label = ttk.Label(parent, text=unit, foreground="#aab3c2")
            unit_label.grid(row=row, column=2, sticky="w")
            self.widgets.append(unit_label)
        try:
            group = parent.cget("text")
        except tk.TclError:
            group = ""
        description = machine_field_help(label, group, help_text)
        for widget in self.widgets:
            add_tooltip(widget, description)

    def set_visible(self, visible: bool) -> None:
        for widget in self.widgets:
            widget.grid() if visible else widget.grid_remove()

    def get(self) -> Any:
        v = self.var.get()
        if self.kind == "bool":
            return bool(v)
        if self.kind in ("int", "float"):
            try:
                number = float(v)
            except (TypeError, ValueError):
                raise FieldInputError(f"{self.label}: enter a valid number") from None
            if not math.isfinite(number):
                raise FieldInputError(f"{self.label}: enter a finite number")
            if self.kind == "int":
                if not number.is_integer():
                    raise FieldInputError(f"{self.label}: enter a whole number")
                return int(number)
            return number
        return str(v)

    def set(self, value: Any) -> None:
        var: Any = self.var
        var.set(bool(value) if self.kind == "bool" else str(value))


# ===================================================================== #
# Tool editor                                                           #
# ===================================================================== #
class ToolEditor(ttk.Frame):
    """Edits one ``ToolDefinition`` in place."""

    def __init__(self, parent, on_change: Callable[[], None],
                 on_pending_change: Optional[Callable[[], None]] = None):
        super().__init__(parent)
        self.on_change = on_change
        self.on_pending_change = on_pending_change
        self.tool: Optional[ToolDefinition] = None
        self.rows: Dict[str, FieldRow] = {}
        self.change_rows: Dict[str, FieldRow] = {}
        self.mode = "advanced"
        self.pending = False
        self._loading = False
        self._build()
        for row in (*self.rows.values(), *self.change_rows.values()):
            row.var.trace_add("write", self._field_changed)
        self.rows["requires_tool_change"].var.trace_add("write", self._sync_change_fields)
        self._sync_change_fields()

    def _field_changed(self, *_args) -> None:
        if not self._loading and self.tool is not None:
            self.pending = True
            if self.on_pending_change:
                self.on_pending_change()

    def _sync_change_fields(self, *_args) -> None:
        enabled = bool(self.rows["requires_tool_change"].var.get())
        for row in self.change_rows.values():
            row.control.state(["!disabled"] if enabled else ["disabled"])

    def _build(self) -> None:
        ident = self.identity_group = ttk.LabelFrame(self, text="Identity")
        ident.pack(fill=tk.X, padx=6, pady=4)
        self.rows["name"] = FieldRow(ident, 0, "Name", "", "str", width=22)
        self.rows["tool_type"] = FieldRow(
            ident, 1, "Type", "marker", "choice",
            choices=[t.value for t in ToolType])
        self.rows["tool_number"] = FieldRow(
            ident, 2, "TOOL_DATA index", 3, "int",
            help_text="Emitted via BAS(#TOOL,n) so the pad display matches.")
        self.rows["base_number"] = FieldRow(
            ident, 3, "BASE_DATA index", 3, "int")
        self.rows["color_name"] = FieldRow(ident, 4, "Colour name", "black", "str")
        self.rows["color_hex"] = FieldRow(ident, 5, "Colour hex", "#000000", "str")
        self.rows["tip_diameter_mm"] = FieldRow(
            ident, 6, "Tip diameter", 2.0, "float", "mm",
            "Used for marker-width compensation.")

        off = self.offset_group = ttk.LabelFrame(self, text="TCP offset from flange")
        off.pack(fill=tk.X, padx=6, pady=4)
        for i, (k, lab, unit) in enumerate([
                ("off_x", "X", "mm"), ("off_y", "Y", "mm"), ("off_z", "Z", "mm"),
                ("off_a", "A", "deg"), ("off_b", "B", "deg"), ("off_c", "C", "deg")]):
            self.rows[k] = FieldRow(off, i, lab, 0.0, "float", unit,
                                    "B=180 points tool Z at the surface."
                                    if k == "off_b" else "")

        feeds = self.feeds_group = ttk.LabelFrame(self, text="Feeds and speeds")
        feeds.pack(fill=tk.X, padx=6, pady=4)
        self.rows["draw_speed_ms"] = FieldRow(
            feeds, 0, "Draw speed", 0.08, "float", "m/s", "$VEL.CP, pen down.")
        self.rows["draw_accel_ms2"] = FieldRow(
            feeds, 1, "Draw accel", 2.5, "float", "m/s^2",
            "$ACC.CP. Ramp distance is v^2/2a -- segments shorter than that "
            "never reach speed. Raise this before lowering speed.")
        self.rows["plunge_speed_ms"] = FieldRow(
            feeds, 2, "Plunge speed", 0.03, "float", "m/s")
        self.rows["retract_speed_ms"] = FieldRow(
            feeds, 3, "Retract speed", 0.05, "float", "m/s")
        self.ramp_lbl = ttk.Label(feeds, text="", foreground="#8dbbff")
        self.ramp_lbl.grid(row=4, column=0, columnspan=4, sticky="w", **PAD)

        contact = self.contact_group = ttk.LabelFrame(self, text="Contact and tool change")
        contact.pack(fill=tk.X, padx=6, pady=4)
        self.rows["contact_z_offset_mm"] = FieldRow(
            contact, 0, "Contact Z offset", 0.0, "float", "mm",
            "Positive stops the tip higher -- nib wear compensation.")
        self.rows["overtravel_mm"] = FieldRow(
            contact, 1, "Overtravel", 0.0, "float", "mm",
            "Spring-loaded holders: push in this far past contact.")
        self.rows["requires_tool_change"] = FieldRow(
            contact, 2, "Use tool-change pose", False, "bool")
        self.rows["change_dwell_s"] = FieldRow(
            contact, 3, "Change dwell", 0.0, "float", "s")
        self.rows["enabled"] = FieldRow(contact, 4, "Enabled", True, "bool")

        pose = self.change_group = ttk.LabelFrame(self, text="Tool-change position (axis space)")
        pose.pack(fill=tk.X, padx=6, pady=4)
        ttk.Label(pose, text=("Enter the taught A1-A6 position. Output moves to this pose and "
                              "selects a tool; it does not operate changer I/O."),
                  foreground="#aab3c2", wraplength=420, justify="left").grid(
                      row=0, column=0, columnspan=4, sticky="w", **PAD)
        for i, axis in enumerate(AXIS_NAMES, 1):
            self.change_rows[axis] = FieldRow(pose, i, axis, "", "float", "deg")

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        simple_keys = {"name", "tool_number", "base_number", "tip_diameter_mm",
                       "draw_speed_ms", "plunge_speed_ms", "retract_speed_ms"}
        for key, row in self.rows.items():
            row.set_visible(mode == "advanced" or key in simple_keys)
        if mode == "simple":
            self.offset_group.pack_forget()
            self.contact_group.pack_forget()
            self.change_group.pack_forget()
            self.ramp_lbl.grid_remove()
        else:
            self.offset_group.pack(fill=tk.X, padx=6, pady=4, before=self.feeds_group)
            self.contact_group.pack(fill=tk.X, padx=6, pady=4, after=self.feeds_group)
            self.change_group.pack(fill=tk.X, padx=6, pady=4, after=self.contact_group)
            self.ramp_lbl.grid()

    # ------------------------------------------------------------------ #
    def load(self, tool: Optional[ToolDefinition]) -> None:
        self._loading = True
        try:
            self._load_tool(tool)
            self.pending = False
        finally:
            self._loading = False

    def _load_tool(self, tool: Optional[ToolDefinition]) -> None:
        self.tool = tool
        if tool is None:
            return
        r = self.rows
        r["name"].set(tool.name)
        r["tool_type"].set(tool.tool_type.value)
        r["tool_number"].set(tool.tool_number)
        r["base_number"].set(tool.base_number)
        r["color_name"].set(tool.color_name)
        r["color_hex"].set(tool.color_hex)
        r["tip_diameter_mm"].set(tool.tip_diameter_mm)
        for k, v in (("off_x", tool.offset.x), ("off_y", tool.offset.y),
                     ("off_z", tool.offset.z), ("off_a", tool.offset.a),
                     ("off_b", tool.offset.b), ("off_c", tool.offset.c)):
            r[k].set(v)
        r["draw_speed_ms"].set(tool.draw_speed_ms)
        r["draw_accel_ms2"].set(tool.draw_accel_ms2)
        r["plunge_speed_ms"].set(tool.plunge_speed_ms)
        r["retract_speed_ms"].set(tool.retract_speed_ms)
        r["contact_z_offset_mm"].set(tool.contact_z_offset_mm)
        r["overtravel_mm"].set(tool.overtravel_mm)
        r["requires_tool_change"].set(tool.requires_tool_change)
        r["change_dwell_s"].set(tool.change_dwell_s)
        r["enabled"].set(tool.enabled)
        for axis, row in self.change_rows.items():
            row.set(tool.change_pose.values.get(axis, "") if tool.change_pose else "")
        self._update_ramp()

    def apply(self) -> bool:
        if self.tool is None:
            return False
        try:
            # Read every field first so a later invalid value cannot leave a
            # half-updated tool in the machine profile.
            r = {key: row.get() for key, row in self.rows.items()}
            change_values = ({axis: row.get() for axis, row in self.change_rows.items()}
                             if self.mode == "advanced" and r["requires_tool_change"] else None)
        except FieldInputError as exc:
            messagebox.showerror("Invalid tool setting", str(exc), parent=self)
            return False
        t = self.tool
        t.name = r["name"]
        try:
            t.tool_type = ToolType(r["tool_type"])
        except ValueError:
            pass
        t.tool_number = r["tool_number"]
        t.base_number = r["base_number"]
        t.color_name = r["color_name"]
        t.color_hex = r["color_hex"]
        t.tip_diameter_mm = r["tip_diameter_mm"]
        t.offset = ToolOffset(r["off_x"], r["off_y"], r["off_z"],
                              r["off_a"], r["off_b"], r["off_c"])
        t.draw_speed_ms = r["draw_speed_ms"]
        t.draw_accel_ms2 = r["draw_accel_ms2"]
        t.plunge_speed_ms = r["plunge_speed_ms"]
        t.retract_speed_ms = r["retract_speed_ms"]
        t.contact_z_offset_mm = r["contact_z_offset_mm"]
        t.overtravel_mm = r["overtravel_mm"]
        t.requires_tool_change = r["requires_tool_change"]
        t.change_dwell_s = r["change_dwell_s"]
        t.enabled = r["enabled"]
        if change_values is not None:
            label = t.change_pose.label if t.change_pose else "tool rack"
            t.change_pose = AxisPose(values=change_values, label=label)
        self._update_ramp()
        self.pending = False
        self.on_change()
        return True

    def _update_ramp(self) -> None:
        if self.tool is None:
            return
        try:
            v = float(self.rows["draw_speed_ms"].get())
            a = float(self.rows["draw_accel_ms2"].get())
            ramp = (v * v) / (2.0 * a) * 1000.0 if a > 0 else float("inf")
            self.ramp_lbl.config(
                text=f"Accel ramp = v\u00b2/2a = {ramp:.2f} mm. Draw segments "
                     f"shorter than this never reach commanded speed.")
        except Exception:
            self.ramp_lbl.config(text="")


# ===================================================================== #
# Tool library tab                                                      #
# ===================================================================== #
class ToolLibraryTab(ttk.Frame):
    def __init__(self, parent, on_change: Callable[[], None]):
        super().__init__(parent)
        self.on_change = on_change
        self.library: Optional[ToolLibrary] = None
        self.mode_var = tk.StringVar(value="advanced")
        mode_bar = ttk.Frame(self)
        mode_bar.pack(fill=tk.X, padx=8, pady=(6, 2))
        ttk.Label(mode_bar, text="Tool setup:").pack(side=tk.LEFT, padx=(0, 8))
        ttk.Radiobutton(mode_bar, text="Simple — one tool", variable=self.mode_var,
                        value="simple", command=self._change_mode).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Radiobutton(mode_bar, text="Advanced — multiple tools", variable=self.mode_var,
                        value="advanced", command=self._change_mode).pack(side=tk.LEFT)
        self.mode_description = ttk.Label(self, wraplength=900, justify="left", foreground="#aab3c2")
        self.mode_description.pack(fill=tk.X, padx=8, pady=(0, 3))
        self.bind("<Configure>", self._wrap_description, add="+")

        self.simple_selector = ttk.Frame(self)
        ttk.Label(self.simple_selector, text="Tool for all artwork").pack(side=tk.LEFT, padx=(0, 8))
        self.simple_tool_var = tk.StringVar(value="")
        self.simple_tool_combo = ttk.Combobox(self.simple_selector, textvariable=self.simple_tool_var,
                                              state="readonly", width=32)
        self.simple_tool_combo.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.simple_tool_combo.bind("<<ComboboxSelected>>", self._change_simple_tool)
        self._simple_tool_map: Dict[str, str] = {}

        self.body = ttk.Frame(self)
        self.body.pack(fill=tk.BOTH, expand=True)
        left = self.left = ttk.Frame(self.body)
        left.pack(side=tk.LEFT, fill=tk.Y, padx=6, pady=6)

        tree_area = ttk.Frame(left)
        tree_area.pack(fill=tk.BOTH, expand=True)
        self.tree = ttk.Treeview(tree_area, columns=("num", "colour", "on"),
                                 show="tree headings", height=16)
        self.tree.heading("#0", text="Tool")
        self.tree.heading("num", text="T/B")
        self.tree.heading("colour", text="Colour")
        self.tree.heading("on", text="On")
        self.tree.column("#0", width=150)
        self.tree.column("num", width=60, anchor="center")
        self.tree.column("colour", width=80)
        self.tree.column("on", width=40, anchor="center")
        tree_scroll = ttk.Scrollbar(tree_area, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scroll.set)
        tree_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._on_select())

        btns = ttk.Frame(left)
        btns.pack(fill=tk.X, pady=4)
        for txt, cmd in (("Add", self.add_tool), ("Duplicate", self.dup_tool),
                         ("Remove", self.del_tool), ("Set active", self.set_active)):
            ttk.Button(btns, text=txt, command=cmd, width=10).pack(
                side=tk.LEFT, padx=1)

        editor_area = self.editor_area = ttk.Frame(self.body)
        editor_area.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        editor_footer = ttk.Frame(editor_area)
        editor_footer.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=6)
        self.editor_scroll = ScrollableFrame(editor_area, horizontal=True)
        self.editor_scroll.pack(fill=tk.BOTH, expand=True)
        self.editor = ToolEditor(self.editor_scroll.content, self._after_edit,
                                 on_pending_change=self.on_change)
        self.editor.pack(fill=tk.X)
        self.editor_footer_label = ttk.Label(editor_footer, text="Tool edits apply when switching tools or saving.")
        self.editor_footer_label.pack(side=tk.LEFT)
        ttk.Button(editor_footer, text="Apply to tool", command=self.editor.apply).pack(side=tk.RIGHT)

    # ------------------------------------------------------------------ #
    def _wrap_description(self, event) -> None:
        width = max(160, event.width - 20)
        if int(self.mode_description.cget("wraplength")) != width:
            self.mode_description.configure(wraplength=width)

    def load(self, library: ToolLibrary) -> None:
        self.library = library
        self.mode_var.set(library.mode)
        self._apply_mode_layout()

    def _apply_mode_layout(self) -> None:
        if self.library is None:
            return
        simple = self.library.mode == "simple"
        self.editor.set_mode("simple" if simple else "advanced")
        if simple:
            self.left.pack_forget()
            self.simple_selector.pack(fill=tk.X, padx=8, pady=(2, 6), before=self.body)
            self.mode_description.configure(
                text="Every artwork color uses the selected tool. Other tools and their advanced settings are kept.")
            self.editor_footer_label.configure(text="Edits apply when selecting another tool or saving.")
            self._refresh_simple()
        else:
            self.simple_selector.pack_forget()
            if not self.left.winfo_manager():
                self.left.pack(side=tk.LEFT, fill=tk.Y, padx=6, pady=6, before=self.editor_area)
            self.mode_description.configure(
                text=("Match artwork colors to tools. Tool-change output can move to a taught pose, "
                      "but does not operate changer I/O or pause for a manual swap."))
            self.editor_footer_label.configure(text="Tool edits apply when switching tools or saving.")
            self.refresh(self.library.active_tool_id)

    def _change_mode(self) -> None:
        if self.library is None:
            return
        requested = self.mode_var.get()
        previous = self.library.mode
        if requested == previous:
            return
        if requested not in ("simple", "advanced") or not self.apply_pending():
            self.mode_var.set(previous)
            return
        self.library.mode = requested
        self._apply_mode_layout()
        self.on_change()

    def _refresh_simple(self) -> None:
        if self.library is None:
            return
        self._simple_tool_map = {
            f"{tool.name} [{tool.tool_id}]{' (disabled)' if not tool.enabled else ''}": tool.tool_id
            for tool in self.library.tools.values()
        }
        self.simple_tool_combo.configure(values=list(self._simple_tool_map))
        selected = next((label for label, tool_id in self._simple_tool_map.items()
                         if tool_id == self.library.active_tool_id), "")
        self.simple_tool_var.set(selected)
        self.editor.load(self.library.get(self.library.active_tool_id))

    def _change_simple_tool(self, _event=None) -> None:
        if self.library is None:
            return
        selected = self._simple_tool_map.get(self.simple_tool_var.get(), "")
        previous = self.library.active_tool_id
        if not selected or selected == previous:
            return
        tool = self.library.get(selected)
        if tool is None or not tool.enabled:
            messagebox.showerror("Tool unavailable", "Choose an enabled tool, or enable it in Advanced mode.", parent=self)
        elif self.apply_pending():
            self.library.active_tool_id = selected
            self._refresh_simple()
            self.on_change()
            return
        self.simple_tool_var.set(next((label for label, tool_id in self._simple_tool_map.items()
                                       if tool_id == previous), ""))

    def refresh(self, selected_id: Optional[str] = None) -> None:
        selected_id = selected_id or self._selected_id()
        self.tree.delete(*self.tree.get_children())
        if not self.library:
            return
        for tid, t in self.library.tools.items():
            mark = " \u2605" if tid == self.library.active_tool_id else ""
            self.tree.insert("", "end", iid=tid, text=f"{t.name}{mark}",
                             values=(f"{t.tool_number}/{t.base_number}",
                                     t.color_name, "yes" if t.enabled else "no"))
        if selected_id not in self.library.tools:
            selected_id = self.library.active_tool_id or next(iter(self.library.tools), "")
        if selected_id:
            self.tree.selection_set(selected_id)
            self.editor.load(self.library.get(selected_id))

    def _selected_id(self) -> str:
        sel = self.tree.selection()
        return sel[0] if sel else ""

    def _on_select(self) -> None:
        if self.library:
            selected = self._selected_id()
            current = self.editor.tool.tool_id if self.editor.tool else ""
            if not selected or selected == current:
                return
            if not self.apply_pending():
                if current:
                    self.tree.selection_set(current)
                return
            self.editor.load(self.library.get(selected))

    def apply_pending(self) -> bool:
        return not self.editor.pending or self.editor.apply()

    def _after_edit(self) -> None:
        if self.library is not None and self.library.mode == "simple":
            self._refresh_simple()
        else:
            self.refresh()
        self.on_change()

    # ------------------------------------------------------------------ #
    def add_tool(self) -> None:
        if self.library is None or not self.apply_pending():
            return
        n = 1
        while f"tool{n}" in self.library:
            n += 1
        tid = f"tool{n}"
        self.library.add(ToolDefinition(tool_id=tid, name=f"TOOL {n}",
                                        tool_number=min(16, 2 + n),
                                        base_number=3))
        self.refresh(tid)
        self.on_change()

    def dup_tool(self) -> None:
        if not self.apply_pending():
            return
        tid = self._selected_id()
        if not tid or self.library is None:
            return
        n = 1
        while f"{tid}_{n}" in self.library:
            n += 1
        new = self.library.duplicate(tid, f"{tid}_{n}")
        self.refresh(new.tool_id)
        self.on_change()

    def del_tool(self) -> None:
        if not self.apply_pending():
            return
        tid = self._selected_id()
        if not tid or self.library is None:
            return
        if len(self.library) <= 1:
            messagebox.showwarning(
                "Tool library", "A machine profile needs at least one tool.")
            return
        if messagebox.askyesno("Remove tool", f"Remove '{tid}'?"):
            self.library.remove(tid)
            self.refresh()
            self.on_change()

    def set_active(self) -> None:
        if not self.apply_pending():
            return
        tid = self._selected_id()
        if tid and self.library:
            self.library.active_tool_id = tid
            self.refresh()
            self.on_change()


# ===================================================================== #
# Main dialog                                                           #
# ===================================================================== #
class MachineSettingsDialog(tk.Toplevel):
    """Modal editor for machine profiles.

    ``on_applied(profile)`` fires when the user saves, so the host app can
    re-plan the toolpath against the new cell definition.
    """

    def __init__(self, parent, store: ProfileStore, profile: MachineProfile,
                 on_applied: Optional[Callable[[MachineProfile], None]] = None):
        super().__init__(parent)
        self.title("Machine Settings")
        self.geometry("1040x720")
        self.transient(parent)
        self.store = store
        self.on_applied = on_applied
        self.profile = MachineProfile.from_dict(profile.to_dict())  # working copy
        self._loaded_profile_name = profile.name
        self.dirty = False

        self._build_toolbar()
        self._build_footer()
        self._build_tabs()
        self._load_profile_into_widgets()
        for row in self.rows.values():
            row.var.trace_add("write", self._profile_field_changed)
        apply_tooltips(self)
        self.bind("<F1>", self._show_help)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.grab_set()

    def _show_help(self, _event=None):
        topic = "tools" if self.notebook.select() == str(self.tool_tab) else "machine"
        open_help(self, topic)

    # ------------------------------------------------------------------ #
    def _build_toolbar(self) -> None:
        bar = ttk.Frame(self)
        bar.pack(fill=tk.X, padx=8, pady=6)

        ttk.Label(bar, text="Profile").pack(side=tk.LEFT)
        self.profile_var = tk.StringVar(value=self.profile.name)
        self.profile_combo = ttk.Combobox(
            bar, textvariable=self.profile_var, width=28, state="readonly",
            values=self.store.list_profiles())
        self.profile_combo.pack(side=tk.LEFT, padx=6)
        self.profile_combo.bind("<<ComboboxSelected>>",
                                lambda e: self._switch_profile())

        for txt, cmd in (("Save", self.save), ("Duplicate", self.duplicate),
                         ("Delete", self.delete), ("Set default", self.set_default),
                         ("Import\u2026", self.import_profile),
                         ("Export\u2026", self.export_profile)):
            ttk.Button(bar, text=txt, command=cmd).pack(side=tk.LEFT, padx=2)

        self.default_lbl = ttk.Label(bar, text="", foreground="#8dbbff")
        self.default_lbl.pack(side=tk.RIGHT, padx=8)

    # ------------------------------------------------------------------ #
    def _build_tabs(self) -> None:
        nb = self.notebook = ttk.Notebook(self)
        nb.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)
        self.rows: Dict[str, FieldRow] = {}
        self.scrollable_tabs = {}

        def form_tab(title):
            pane = ScrollableFrame(nb, horizontal=True)
            nb.add(pane, text=title)
            self.scrollable_tabs[title] = pane
            return pane.content

        # ---- General ------------------------------------------------- #
        gen = form_tab("General")
        self.rows["name"] = FieldRow(gen, 0, "Profile name", "", "str", width=30)
        self.rows["robot_model"] = FieldRow(gen, 1, "Robot model", "", "str", width=30)
        self.rows["description"] = FieldRow(gen, 2, "Description", "", "str", width=44)

        # ---- Workspace ------------------------------------------------ #
        ws = form_tab("Workspace")
        env = ttk.LabelFrame(ws, text="Reachable envelope (BASE coordinates)")
        env.pack(fill=tk.X, padx=6, pady=6)
        for i, (k, lab) in enumerate([("x_min", "X min"), ("x_max", "X max"),
                                      ("y_min", "Y min"), ("y_max", "Y max"),
                                      ("z_min", "Z min"), ("z_max", "Z max")]):
            self.rows[k] = FieldRow(env, i, lab, 0.0, "float", "mm")
        self.rows["margin_mm"] = FieldRow(
            env, 6, "Edge margin", 5.0, "float", "mm",
            "Artwork is kept this far inside the envelope.")

        planes = ttk.LabelFrame(ws, text="Drawing Z planes")
        planes.pack(fill=tk.X, padx=6, pady=6)
        self.rows["draw_z"] = FieldRow(
            planes, 0, "Draw (contact)", 0.0, "float", "mm",
            "Surface contact plane.")
        self.rows["standoff_z"] = FieldRow(
            planes, 1, "Standoff", 5.0, "float", "mm",
            "LIN/PTP handover height. Moves below this stay LIN for a "
            "straight, predictable touchdown.")
        self.rows["clearance_z"] = FieldRow(
            planes, 2, "Clearance (pen up)", 25.0, "float", "mm",
            "PTP hop height between strokes. PTP is joint-interpolated, so "
            "keep this generous if anything sits near the path.")

        # ---- Home ------------------------------------------------------ #
        hm = form_tab("Home")
        pose = ttk.LabelFrame(hm, text="HOME pose (axis space)")
        pose.pack(fill=tk.X, padx=6, pady=6)
        ttk.Label(pose, text="Axis-space avoids the Status/Turn guess a "
                             "Cartesian HOME would need.",
                  foreground="#aab3c2", wraplength=560).grid(
            row=0, column=0, columnspan=4, sticky="w", **PAD)
        for i, ax in enumerate(AXIS_NAMES):
            self.rows[f"home_{ax}"] = FieldRow(pose, i + 1, ax, 0.0, "float", "deg")

        # ---- Motion limits --------------------------------------------- #
        ml = form_tab("Motion limits")
        caps = ttk.LabelFrame(ml, text="Ceilings (the planner clamps to these)")
        caps.pack(fill=tk.X, padx=6, pady=6)
        self.rows["max_cp_velocity_ms"] = FieldRow(
            caps, 0, "Max CP velocity", 2.0, "float", "m/s")
        self.rows["max_cp_accel_ms2"] = FieldRow(
            caps, 1, "Max CP accel", 10.0, "float", "m/s^2")
        self.rows["max_axis_velocity_pct"] = FieldRow(
            caps, 2, "Max axis velocity", 100, "int", "%",
            "$VEL_AXIS[] is INT percent 1..100 -- not a 0..1 fraction. "
            "Writing 0.4 means 0.4 %, which is a crawl.")
        self.rows["max_axis_accel_pct"] = FieldRow(
            caps, 3, "Max axis accel", 100, "int", "%", "$ACC_AXIS[], same units.")
        self.rows["payload_kg"] = FieldRow(
            caps, 4, "Payload", 0.5, "float", "kg",
            "Marker + holder mass. Honest payload means honest accel planning.")

        bl = ttk.LabelFrame(ml, text="Blending and look-ahead")
        bl.pack(fill=tk.X, padx=6, pady=6)
        self.rows["apo_cdis_mm"] = FieldRow(
            bl, 0, "$APO.CDIS / C_DIS blend", 0.5, "float", "mm",
            "Legacy C_DIS blend setting for conventional KRL moves. CP spline blocks use spline motion parameters; confirm any legacy blend behavior in the target controller.")
        self.rows["apo_cvel_pct"] = FieldRow(
            bl, 1, "$APO.CVEL", 100, "int", "%",
            "Legacy conventional KRL blend setting. CP spline blocks use the programmed spline path and block velocity.")
        self.rows["apo_cptp_pct"] = FieldRow(
            bl, 2, "$APO.CPTP", 50, "int", "%",
            "Joint blend chaining the three PTP travel legs into one motion.")
        self.rows["advance_run"] = FieldRow(
            bl, 3, "$ADVANCE", 5, "int", "",
            "Look-ahead. Below 3 breaks blending on dense point clouds.")
        self.rows["continuous_link_tolerance_mm"] = FieldRow(
            bl, 4, "Continuous-link tolerance", 0.01, "float", "mm",
            "Keep the tool down when one contour end is this close to the next contour start.")
        self.rows["disable_cdis_below_contour_length_mm"] = FieldRow(bl,5,"Exact stop for contours shorter than",5.0,"float","mm","Drawing contours at or below this total physical length do not use C_DIS approximation. Use for small lettering and compact details. Set to 0 to disable this contour rule.")
        self.rows["minimum_cdis_move_length_mm"] = FieldRow(bl,6,"Minimum move length for C_DIS",0.0,"float","mm","Conventional LIN or CIRC moves shorter than this use an exact stop. Set to 0 to derive the limit as 2 x $APO.CDIS.")

        # ---- Controller ------------------------------------------------- #
        ct = form_tab("Controller")
        out = ttk.LabelFrame(ct, text="Output")
        out.pack(fill=tk.X, padx=6, pady=6)
        self.rows["target"] = FieldRow(
            out, 0, "Code target", "kuka_krl", "choice",
            choices=[t.value for t in CodeTarget])
        self.rows["program_name"] = FieldRow(
            out, 1, "Program name", "LOGO", "str", "",
            "Letter first, <=24 alphanumeric/underscore characters.")
        self.rows["inline_literals"] = FieldRow(
            out, 2, "Inline literals (no .dat)", True, "bool",
            help_text="Self-contained .src. Loses pendant touch-up on points.")
        self.rows["emit_folds"] = FieldRow(out, 3, "Emit FOLD blocks", True, "bool")
        self.rows["decimals"] = FieldRow(out, 4, "Coordinate decimals", 3, "int")
        self.rows["curve_mode"] = FieldRow(
            out, 5, "Path output", "spline_blocks", "choice",
            choices=["spline_blocks", "auto", "linear_only"],
            help_text="Spline blocks use SLIN for straight spans, SCIRC for arcs, and SPL for fitted freeform spans. Auto keeps separate LIN/CIRC moves. Linear only emits LIN.")
        self.rows["curve_tolerance_mm"] = FieldRow(out, 6, "Primitive fit tolerance", 0.05, "float", "mm")
        self.rows["kss_version"] = FieldRow(
            out, 7, "Target KSS version", "8.7.7n", "str", "",
            "Written to the program header. Confirm output in the matching KSS offline simulator.")

        cfg = ttk.LabelFrame(ct, text="Configuration handling")
        cfg.pack(fill=tk.X, padx=6, pady=6)
        self.rows["use_bas_tool_base"] = FieldRow(
            cfg, 0, "Use BAS(#TOOL/#BASE)", True, "bool",
            help_text="Sets $TOOL/$BASE and $ACT_TOOL/$ACT_BASE. Assigning "
                      "$TOOL directly leaves the pad showing the old numbers.")
        self.rows["emit_status_turn"] = FieldRow(
            cfg, 1, "Write S/T on first point", False, "bool",
            help_text="Pins the arm configuration. Only enable once the real "
                      "value is verified on the pendant.")
        self.rows["status"] = FieldRow(cfg, 2, "Status (S)", 2, "int")
        self.rows["turn"] = FieldRow(cfg, 3, "Turn (T)", 2, "int")
        self.rows["header_comment"] = FieldRow(
            cfg, 4, "Header note", "", "str", width=40)
        ttk.Label(cfg, text="Verify Status and Turn on the pendant before enabling S/T output.",
                  foreground="#ffb454", wraplength=560, justify="left").grid(
                      row=5, column=0, columnspan=3, sticky="w", **PAD)

        # ---- Tool library ------------------------------------------------ #
        self.tool_tab = ToolLibraryTab(nb, self._mark_dirty)
        nb.add(self.tool_tab, text="Tool library")

        # ---- Validation --------------------------------------------------- #
        val = ttk.Frame(nb)
        nb.add(val, text="Validation")
        ttk.Button(val, text="Re-check profile", command=self._validate).pack(
            anchor="w", padx=8, pady=6)
        self.val_list = tk.Listbox(val, font=("Consolas", 9))
        self.val_list.pack(fill=tk.BOTH, expand=True, padx=8, pady=4)

    # ------------------------------------------------------------------ #
    def _build_footer(self) -> None:
        f = ttk.Frame(self)
        f.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=8)
        self.status = ttk.Label(f, text="")
        self.status.pack(side=tk.LEFT)
        ttk.Button(f, text="Cancel", command=self._on_close).pack(side=tk.RIGHT, padx=3)
        ttk.Button(f, text="Save and close",
                   command=self._save_close).pack(side=tk.RIGHT, padx=3)

    # ------------------------------------------------------------------ #
    def _load_profile_into_widgets(self) -> None:
        self._loading_profile = True
        try:
            self._populate_profile_widgets()
        finally:
            self._loading_profile = False
        self._validate()

    def _populate_profile_widgets(self) -> None:
        p, r = self.profile, self.rows
        r["name"].set(p.name)
        r["robot_model"].set(p.robot_model)
        r["description"].set(p.description)

        w = p.workspace
        for k in ("x_min", "x_max", "y_min", "y_max", "z_min", "z_max",
                  "draw_z", "standoff_z", "clearance_z", "margin_mm"):
            r[k].set(getattr(w, k))

        for ax in AXIS_NAMES:
            r[f"home_{ax}"].set(p.home.values.get(ax, 0.0))

        m = p.motion_limits
        for k in ("max_cp_velocity_ms", "max_cp_accel_ms2",
                  "max_axis_velocity_pct", "max_axis_accel_pct", "payload_kg",
                  "apo_cdis_mm", "apo_cvel_pct", "apo_cptp_pct", "advance_run", "continuous_link_tolerance_mm",
                  "disable_cdis_below_contour_length_mm", "minimum_cdis_move_length_mm"):
            r[k].set(getattr(m, k))

        c = p.controller
        r["target"].set(c.target.value)
        for k in ("program_name", "inline_literals", "emit_folds", "decimals",
                  "curve_mode", "curve_tolerance_mm", "kss_version", "use_bas_tool_base", "emit_status_turn", "status", "turn",
                  "header_comment"):
            r[k].set(getattr(c, k))

        self.tool_tab.load(p.tool_library)
        self.profile_combo.config(values=self.store.list_profiles())
        self.default_lbl.config(
            text=f"default: {self.store.get_default_name() or '(none)'}")

    # ------------------------------------------------------------------ #
    def _collect(self) -> None:
        # Convert the complete form before mutating the working copy. Invalid
        # text stays in its field and cannot silently become a zero setting.
        r = {key: row.get() for key, row in self.rows.items()}
        p = self.profile
        p.name = r["name"].strip() or p.name
        p.robot_model = r["robot_model"]
        p.description = r["description"]

        p.workspace = Workspace(
            r["x_min"], r["x_max"], r["y_min"], r["y_max"],
            r["z_min"], r["z_max"], r["draw_z"],
            r["standoff_z"], r["clearance_z"], r["margin_mm"])

        p.home = AxisPose({ax: r[f"home_{ax}"] for ax in AXIS_NAMES})

        p.motion_limits = MotionLimits(
            max_cp_velocity_ms=r["max_cp_velocity_ms"],max_cp_accel_ms2=r["max_cp_accel_ms2"],max_axis_velocity_pct=r["max_axis_velocity_pct"],max_axis_accel_pct=r["max_axis_accel_pct"],apo_cdis_mm=r["apo_cdis_mm"],apo_cvel_pct=r["apo_cvel_pct"],apo_cptp_pct=r["apo_cptp_pct"],advance_run=r["advance_run"],payload_kg=r["payload_kg"],continuous_link_tolerance_mm=r["continuous_link_tolerance_mm"],disable_cdis_below_contour_length_mm=r["disable_cdis_below_contour_length_mm"],minimum_cdis_move_length_mm=r["minimum_cdis_move_length_mm"])

        try:
            tgt = CodeTarget(r["target"])
        except ValueError:
            tgt = CodeTarget.KUKA_KRL
        p.controller = ControllerConfig(
            tgt, r["program_name"], r["inline_literals"],
            r["emit_folds"], r["emit_status_turn"],
            r["status"], r["turn"], r["use_bas_tool_base"],
            p.controller.line_ending, p.controller.encoding,
            r["decimals"], r["header_comment"], r["curve_mode"], r["curve_tolerance_mm"], r["kss_version"])

    def _profile_field_changed(self, *_args) -> None:
        if not getattr(self, "_loading_profile", False):
            self._mark_dirty()

    def _mark_dirty(self) -> None:
        self.dirty = True
        self.status.config(text="Unsaved changes. Save or re-check to validate.",
                           foreground=SEV_COLOR[Severity.WARN])

    # ------------------------------------------------------------------ #
    def _validate(self) -> List[ValidationIssue]:
        try:
            if not self.tool_tab.apply_pending():
                raise FieldInputError("Correct the tool setting before validating the profile")
            self._collect()
            issues = self.profile.validate()
        except Exception as exc:
            # A conversion or validation failure must block saving, not be
            # mistaken for an empty list of issues.
            issues = [ValidationIssue(Severity.ERROR, "input", str(exc))]
        self.val_list.delete(0, tk.END)
        errors = 0
        for i in issues:
            self.val_list.insert(tk.END, str(i))
            self.val_list.itemconfig(tk.END, foreground=SEV_COLOR[i.severity])
            if i.severity is Severity.ERROR:
                errors += 1
        if not issues:
            self.val_list.insert(tk.END, "\u2713 profile is valid")
            self.val_list.itemconfig(tk.END, foreground=SEV_COLOR[Severity.OK])

        warns = len(issues) - errors
        if errors:
            self.status.config(text=f"{errors} error(s), {warns} warning(s) "
                                    f"-- cannot save",
                               foreground=SEV_COLOR[Severity.ERROR])
        elif warns:
            self.status.config(text=f"{warns} warning(s)",
                               foreground=SEV_COLOR[Severity.WARN])
        else:
            self.status.config(text="\u2713 valid",
                               foreground=SEV_COLOR[Severity.OK])
        return issues

    # ------------------------------------------------------------------ #
    def save(self) -> bool:
        if not self.tool_tab.apply_pending():
            return False
        issues = self._validate()
        if any(i.severity is Severity.ERROR for i in issues):
            messagebox.showerror(
                "Cannot save",
                "Fix the errors on the Validation tab first:\n\n"
                + "\n".join(str(i) for i in issues
                            if i.severity is Severity.ERROR)[:800])
            return False
        if (self.profile.name != self._loaded_profile_name and
                self.store.exists(self.profile.name) and
                (self._loaded_profile_name is None or
                 self.store.path_for(self.profile.name) !=
                 self.store.path_for(self._loaded_profile_name))):
            messagebox.showerror(
                "Profile name already used",
                "Another machine profile uses this name. Choose a different name.",
                parent=self)
            return False
        try:
            self.store.save(self.profile)
        except Exception as exc:
            messagebox.showerror("Save failed", str(exc))
            return False
        self.dirty = False
        self._loaded_profile_name = self.profile.name
        self.profile_combo.config(values=self.store.list_profiles())
        self.profile_var.set(self.profile.name)
        self.status.config(text=f"saved '{self.profile.name}'",
                           foreground=SEV_COLOR[Severity.OK])
        if self.on_applied:
            # Keep subsequent edits in the dialog's working copy until saved.
            self.on_applied(MachineProfile.from_dict(self.profile.to_dict()))
        return True

    def _save_close(self) -> None:
        if self.save():
            self.destroy()

    def _switch_profile(self) -> None:
        name = self.profile_var.get()
        if name == self._loaded_profile_name:
            return
        if self.dirty and not messagebox.askyesno(
                "Unsaved changes",
                f"Discard changes to '{self.profile.name}' and load '{name}'?"):
            self.profile_var.set(self._loaded_profile_name or self.profile.name)
            return
        try:
            self.profile = self.store.load(name)
            self._loaded_profile_name = self.profile.name
            self.dirty = False
            self._load_profile_into_widgets()
        except Exception as exc:
            self.profile_var.set(self._loaded_profile_name or self.profile.name)
            messagebox.showerror("Load failed", str(exc))

    def duplicate(self) -> None:
        if not self.tool_tab.apply_pending():
            return
        issues = self._validate()
        if any(i.severity is Severity.ERROR for i in issues):
            messagebox.showerror("Cannot duplicate", "Fix invalid profile settings first.", parent=self)
            return
        base = f"{self.profile.name} copy"
        n, name = 2, base
        while self.store.exists(name):
            name = f"{base} {n}"
            n += 1
        self.profile = self.profile.copy(name)
        self._loaded_profile_name = None
        self.dirty = True
        self._load_profile_into_widgets()
        self.profile_var.set(name)
        self.status.config(text=f"duplicated as '{name}' -- not yet saved",
                           foreground=SEV_COLOR[Severity.WARN])

    def delete(self) -> None:
        name = self._loaded_profile_name
        if name is None:
            messagebox.showinfo("Unsaved profile", "This copy has not been saved. Switch profiles or close the dialog to discard it.", parent=self)
            return
        if len(self.store.list_profiles()) <= 1:
            messagebox.showwarning("Delete", "At least one profile must remain.")
            return
        warning = " Unsaved changes will be lost." if self.dirty else ""
        if not messagebox.askyesno("Delete profile", f"Delete '{name}'?{warning}"):
            return
        self.store.delete(name)
        remaining = self.store.list_profiles()
        self.profile = self.store.load(remaining[0])
        self._loaded_profile_name = self.profile.name
        self.dirty = False
        self._load_profile_into_widgets()
        self.profile_var.set(self.profile.name)

    def set_default(self) -> None:
        if self.dirty and not self.save():
            return
        self.store.set_default_name(self.profile.name)
        self.default_lbl.config(text=f"default: {self.profile.name}")
        self.status.config(text=f"'{self.profile.name}' loads at startup",
                           foreground=SEV_COLOR[Severity.OK])

    def import_profile(self) -> None:
        path = filedialog.askopenfilename(
            title="Import machine profile",
            filetypes=[("Machine profile", "*.json"), ("All files", "*.*")])
        if not path:
            return
        if self.dirty and not messagebox.askyesno(
                "Unsaved changes", "Discard current changes and import another profile?",
                parent=self):
            return
        try:
            prof = self.store.import_profile(Path(path))
        except Exception as exc:
            messagebox.showerror("Import failed", str(exc))
            return
        self.profile = prof
        self._loaded_profile_name = prof.name
        self.dirty = False
        self._load_profile_into_widgets()
        self.profile_var.set(prof.name)
        self.status.config(text=f"imported '{prof.name}'",
                           foreground=SEV_COLOR[Severity.OK])

    def export_profile(self) -> None:
        if self.dirty and not self.save():
            return
        path = filedialog.asksaveasfilename(
            title="Export machine profile", defaultextension=".json",
            initialfile=f"{self.profile.name}.json",
            filetypes=[("Machine profile", "*.json")])
        if not path:
            return
        try:
            self.store.export_profile(self.profile.name, Path(path))
            self.status.config(text=f"exported to {Path(path).name}",
                               foreground=SEV_COLOR[Severity.OK])
        except Exception as exc:
            messagebox.showerror("Export failed", str(exc))

    def _on_close(self) -> None:
        if self.dirty and not messagebox.askyesno(
                "Unsaved changes", "Close without saving?"):
            return
        self.destroy()


def open_machine_settings(parent, store: ProfileStore, profile: MachineProfile,
                          on_applied: Optional[Callable] = None
                          ) -> MachineSettingsDialog:
    return MachineSettingsDialog(parent, store, profile, on_applied)


__all__ = ["MachineSettingsDialog", "ToolLibraryTab", "ToolEditor", "FieldRow",
           "open_machine_settings"]
