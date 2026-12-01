"""Interactive KRL path preview; parsing is independent in krl_parser.py."""

from pathlib import Path
import math
from time import perf_counter
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from krl_parser import KrlSimulation, parse_krl
from tooltips import ACTION_HELP, add_tooltip, apply_tooltips


class KrlSimulatorFrame(ttk.Frame):
    COLORS = {
        "PTP": "#9aa9bb", "LIN": "#70a7ff", "SLIN": "#70a7ff",
        "CIRC": "#ffbd6b", "SCIRC": "#ffbd6b", "SPL": "#d59bea",
    }
    PENDING_COLORS = {
        "PTP": "#66788b", "LIN": "#5077aa", "SLIN": "#5077aa",
        "CIRC": "#a77b4d", "SCIRC": "#a77b4d", "SPL": "#846694",
    }
    LIGHT_COLORS = {
        "PTP": "#547181", "LIN": "#245f9d", "SLIN": "#245f9d",
        "CIRC": "#9a5c17", "SCIRC": "#9a5c17", "SPL": "#764695",
    }
    LIGHT_PENDING_COLORS = {
        "PTP": "#a2b7c2", "LIN": "#b0c4d3", "SLIN": "#b0c4d3",
        "CIRC": "#cbbca7", "SCIRC": "#cbbca7", "SPL": "#c6b7d0",
    }

    def __init__(self, parent, background="#1e2128", foreground="#e6e9ef",
                 on_generated=None):
        super().__init__(parent)
        self.bg = background
        self.fg = foreground
        self.on_generated = on_generated
        self.text = ""
        self.source_name = ""
        self.source_kind = ""
        self.sim = KrlSimulation()
        self.after_id = None
        self.frame = 0
        self.zoom = 1.0
        self.pan_x = 0.0
        self.pan_y = 0.0
        self._drag_origin = None
        self._show_code = True
        self._scene_key = None
        self._scene_runs = []
        self._last_render_frame = None
        self._last_highlighted_line = None
        self._last_source_update_time = 0.0
        self.trace_metadata = None
        self._sample_metadata = []
        self._instruction_starts = []
        self._simulation_bounds = (0, 0, 0, 0, 0, 0)
        self._raster_scene = None
        self._theme_background = background
        self._dark_theme = True
        self._trace_available = False
        self._multiple_trace_bases = False
        self._play_last_tick = None
        self._play_credit = 0.0
        self.show_grid = tk.BooleanVar(value=True)
        self.show_motion = tk.BooleanVar(value=True)
        self.show_trace = tk.BooleanVar(value=False)

        header = ttk.Frame(self)
        header.pack(fill="x", pady=(0, 4))
        ttk.Label(header, text="KRL playback", style="Head.TLabel").pack(side="left")
        self.source_name_label = ttk.Label(header, text="No program loaded", style="Muted.TLabel", width=1)
        self.source_name_label.pack(side="left", padx=(12, 0), fill="x", expand=True)
        self.code_button = ttk.Button(header, text="Hide code", command=self.toggle_code)
        self.code_button.pack(side="right")
        ttk.Button(header, text="Open KRL...", command=self.open_file).pack(side="right", padx=(0, 6))
        if self.on_generated is not None:
            ttk.Button(header, text="Generated program", command=self.on_generated).pack(side="right", padx=(0, 6))
        actions = ttk.Menubutton(header, text="More")
        action_menu = tk.Menu(actions, tearoff=0)
        action_menu.add_command(label="Reparse loaded KRL", command=self.parse_current)
        actions.configure(menu=action_menu)
        actions.pack(side="right", padx=(0, 6))

        self.notice = ttk.Label(
            self, text=("Path and time are estimates; playback rate is illustrative. This preview does not validate "
                        "controller behavior, reachability or collisions. Verify in a matching KUKA simulator."),
            foreground="#ffb454", wraplength=1000, justify="left")
        self.notice.pack(fill="x", pady=(0, 5))
        self.bind("<Configure>", self._wrap_notice, add="+")

        summary = ttk.Frame(self)
        summary.pack(fill="x", pady=(0, 5))
        self.stats = ttk.Label(summary, text="No motion loaded", style="Muted.TLabel")
        self.stats.pack(side="left", fill="x", expand=True)
        self.warning_button = ttk.Button(summary, text="Preview warnings (0)", command=self.show_warnings)
        self.warning_button.pack(side="right")
        self.warning_button.state(["disabled"])

        self.pane = ttk.Panedwindow(self, orient="horizontal")
        self.pane.pack(fill="both", expand=True)
        preview = ttk.Frame(self.pane)
        self.pane.add(preview, weight=3)
        preview_head = ttk.Frame(preview)
        preview_head.pack(fill="x", pady=(0, 4))
        ttk.Label(preview_head, text="Path", style="Head.TLabel").pack(side="left")
        ttk.Label(preview_head, text="View", style="Muted.TLabel").pack(side="left", padx=(12, 4))
        self.view = tk.StringVar(value="XY")
        view_combo=ttk.Combobox(preview_head, textvariable=self.view, values=("XY", "XZ", "YZ"),
                                width=4, state="readonly")
        view_combo.pack(side="left")
        add_tooltip(view_combo,"Choose the coordinate plane used to display the path.")
        self.view.trace_add("write", self._view_changed)
        self.filters = {kind: tk.BooleanVar(value=True)
                        for kind in ("PTP", "LIN", "CIRC", "SLIN", "SCIRC", "SPL")}
        filter_button = ttk.Menubutton(preview_head, text="Motion types")
        filter_menu = tk.Menu(filter_button, tearoff=0)
        for kind, variable in self.filters.items():
            filter_menu.add_checkbutton(label=kind, variable=variable, command=self.draw)
        filter_button.configure(menu=filter_menu)
        filter_button.pack(side="right", padx=(6, 0))
        self.filter_menu = filter_menu
        ttk.Button(preview_head, text="Origin", width=7, command=self.center_origin).pack(side="right", padx=(4, 0))
        ttk.Button(preview_head, text="Fit", command=self.fit_view).pack(side="right")
        ttk.Button(preview_head, text="+", width=2, command=lambda: self._zoom_by(1.25)).pack(side="right", padx=(0, 4))
        ttk.Button(preview_head, text="-", width=2, command=lambda: self._zoom_by(0.8)).pack(side="right", padx=(0, 4))

        self.canvas = tk.Canvas(preview, bg=background, highlightthickness=1,
                                highlightbackground="#46505f", highlightcolor="#8dbbff", takefocus=True,
                                width=620, height=320)
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _event: self.draw())
        self.canvas.bind("<MouseWheel>", self._mouse_zoom)
        self.canvas.bind("<Button-4>", self._mouse_zoom)
        self.canvas.bind("<Button-5>", self._mouse_zoom)
        self.canvas.bind("<ButtonPress-1>", self._start_pan)
        self.canvas.bind("<B1-Motion>", self._pan)
        self.canvas.bind("<ButtonRelease-1>", self._end_pan)
        for key, factor in (("plus", 1.25), ("equal", 1.25), ("minus", 0.8)):
            self.canvas.bind(f"<KeyPress-{key}>", lambda _event, value=factor: self._zoom_by(value))
        self.canvas.bind("<KeyPress-Home>", lambda _event: self.fit_view())
        for key, dx, dy in (("Left", -40, 0), ("Right", 40, 0),
                            ("Up", 0, -40), ("Down", 0, 40)):
            self.canvas.bind(f"<KeyPress-{key}>", lambda _event, x=dx, y=dy: self._pan_by(x, y))
        layers = ttk.Frame(preview)
        layers.pack(fill="x", pady=(3, 0))
        self.trace_control = ttk.Checkbutton(layers, text="Marker trace", variable=self.show_trace,
                                             command=self._preview_layers_changed)
        self.trace_control.pack(side="left", padx=(0, 9))
        self.trace_control.state(["disabled"])
        ttk.Checkbutton(layers, text="Motion", variable=self.show_motion,
                        command=self._preview_layers_changed).pack(side="left", padx=(0, 9))
        ttk.Checkbutton(layers, text="Grid", variable=self.show_grid,
                        command=self._preview_layers_changed).pack(side="left")
        self.trace_status = ttk.Label(preview, text="Program coordinates (mm); marker details unavailable.",
                                      style="Muted.TLabel", wraplength=620, justify="left")
        self.trace_status.pack(anchor="w", pady=(2, 0))
        preview.bind("<Configure>", lambda event: self.trace_status.configure(
            wraplength=max(140, event.width - 8)), add="+")

        self.source_pane = ttk.Frame(self.pane)
        self.pane.add(self.source_pane, weight=2)
        source_head = ttk.Frame(self.source_pane)
        source_head.pack(fill="x", padx=(8, 0), pady=(0, 4))
        ttk.Label(source_head, text="KRL source", style="Head.TLabel").pack(side="left")
        ttk.Label(source_head, text="Active line follows playback", style="Muted.TLabel").pack(side="right")
        source_frame = ttk.Frame(self.source_pane)
        source_frame.pack(fill="both", expand=True, padx=(8, 0))
        self.source = tk.Text(source_frame, bg="#171a20", fg=self.fg,
                              font=("Consolas", 9), wrap="none", relief="flat",
                              width=52, padx=6, pady=6)
        sy = ttk.Scrollbar(source_frame, orient="vertical", command=self.source.yview)
        sx = ttk.Scrollbar(source_frame, orient="horizontal", command=self.source.xview)
        self.source.configure(yscrollcommand=sy.set, xscrollcommand=sx.set)
        self.source.grid(row=0, column=0, sticky="nsew")
        sy.grid(row=0, column=1, sticky="ns")
        sx.grid(row=1, column=0, sticky="ew")
        source_frame.rowconfigure(0, weight=1)
        source_frame.columnconfigure(0, weight=1)
        self.source.tag_configure("active", background="#40536d", foreground="white")
        self.source.configure(state="disabled")

        controls = ttk.Frame(self)
        controls.pack(fill="x", pady=(7, 0))
        self.previous_button = ttk.Button(controls, text="Previous move", command=lambda: self.step_instruction(-1))
        self.previous_button.pack(side="left")
        self.btn = ttk.Button(controls, text="Play", command=self.toggle, style="Accent.TButton")
        self.btn.pack(side="left", padx=4)
        self.next_button = ttk.Button(controls, text="Next move", command=lambda: self.step_instruction(1))
        self.next_button.pack(side="left")
        self.reset_button = ttk.Button(controls, text="Reset", command=self.reset)
        self.reset_button.pack(side="left", padx=(4, 0))
        self.rate_label = ttk.Label(controls, text="Preview rate 1.0x", style="Muted.TLabel")
        self.rate_label.pack(side="right", padx=(6, 0))
        self.speed = tk.DoubleVar(value=1.0)
        self.speed.trace_add("write", self._rate_changed)
        rate=ttk.Scale(controls, from_=0.25, to=4.0, variable=self.speed, length=110)
        rate.pack(side="right", padx=(10, 0))
        add_tooltip(rate,"Change the illustrative playback rate; it does not change robot speed or exported KRL.")

        timeline = ttk.Frame(self)
        timeline.pack(fill="x", pady=(5, 0))
        ttk.Label(timeline, text="Position", style="Muted.TLabel").pack(side="left", padx=(0, 8))
        self.position_label = ttk.Label(timeline, text="No motion", style="Muted.TLabel", width=30, anchor="e")
        self.position_label.pack(side="right", padx=(8, 0))
        self.scrub = tk.DoubleVar(value=0)
        self.scale = ttk.Scale(timeline, from_=0, to=1, variable=self.scrub, command=self._scrub)
        self.scale.pack(side="left", fill="x", expand=True)
        self.scale.bind("<ButtonPress-1>", lambda _event: self.pause(), add="+")
        self.scale.bind("<KeyPress>", self._pause_for_scrub_key, add="+")
        apply_tooltips(self)
        add_tooltip(self.code_button,lambda: ACTION_HELP.get(self.code_button.cget("text"),""),replace=True)
        add_tooltip(self.btn,lambda: ACTION_HELP.get(self.btn.cget("text"),""),replace=True)
        add_tooltip(self.warning_button,"Show parsing warnings that may affect the displayed path.")
        add_tooltip(self.scale,"Pause and move to a position along the parsed path.")
        add_tooltip(self.trace_control,"Show the estimated marker footprint for generated artwork when available.")
        self._sync_controls()
        self.bind("<Destroy>", self._cancel_pending_tick, add="+")
        self.bind("<<ThemeChanged>>", self._theme_changed, add="+")

    def _cancel_pending_tick(self, event):
        if event.widget is self and self.after_id:
            try:
                self.after_cancel(self.after_id)
            except tk.TclError:
                pass
            self.after_id = None

    def _theme_changed(self, _event=None):
        self._scene_key = None
        self.draw()

    def _preview_theme(self):
        """Use the active application surface rather than a fixed paper color."""
        color = ttk.Style(self).lookup("TFrame", "background") or self.bg
        try:
            red, green, blue = self.winfo_rgb(color)
        except tk.TclError:
            color = self.bg
            red, green, blue = self.winfo_rgb(color)
        rgb = tuple(round(channel / 257) for channel in (red, green, blue))
        background = "#" + "".join(f"{channel:02x}" for channel in rgb)
        luminance = (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) / 255
        return background, luminance < 0.5

    def _wrap_notice(self, event):
        width = max(160, event.width - 20)
        if int(self.notice.cget("wraplength")) != width:
            self.notice.configure(wraplength=width)

    def _rate_changed(self, *_args):
        samples = max(0, len(self.sim.samples) - 1)
        stride = max(1, math.ceil(samples / 1000))
        seconds = samples * 0.03 / (stride * max(self.speed.get(), 0.1))
        self.rate_label.configure(text=f"Preview {self.speed.get():.1f}x (~{seconds:.0f}s)")

    def _view_changed(self, *_args):
        self.fit_view()

    def _preview_layers_changed(self):
        self._scene_key = None
        self.draw()

    def toggle_code(self):
        if self._show_code:
            self.pane.forget(self.source_pane)
            self.code_button.configure(text="Show code")
        else:
            self.pane.add(self.source_pane, weight=2)
            self.code_button.configure(text="Hide code")
        self._show_code = not self._show_code
        if self._show_code and self.sim.samples:
            self._last_highlighted_line = None
            self._highlight_source(self.sim.samples[self.frame].source_line, force=True)

    def set_krl(self, text: str, name: str = "Generated program", source_kind: str = "generated",
                trace_metadata=None):
        self.text = text
        self.source_name = name
        self.source_kind = source_kind
        self.trace_metadata = trace_metadata if source_kind == "generated" else None
        self.show_trace.set(bool(self.trace_metadata))
        self.show_motion.set(True)
        self.source_name_label.configure(text=name)
        self.parse_current()

    def show_warnings(self):
        if not self.sim.warnings:
            return
        window = tk.Toplevel(self)
        window.title("KRL playback warnings")
        window.geometry("680x360")
        window.minsize(420, 220)
        window.transient(self.winfo_toplevel())
        ttk.Label(window, text="These issues affect the parsed preview:").pack(anchor="w", padx=10, pady=(10, 4))
        body = ttk.Frame(window)
        body.pack(fill="both", expand=True, padx=10)
        details = tk.Text(body, wrap="word", height=10)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=details.yview)
        details.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        details.pack(side="left", fill="both", expand=True)
        details.insert("1.0", "\n".join(self.sim.warnings))
        details.configure(state="disabled")
        ttk.Button(window, text="Close", command=window.destroy).pack(anchor="e", padx=10, pady=10)
        window.bind("<Escape>", lambda _event: window.destroy())

    def open_file(self):
        path = filedialog.askopenfilename(filetypes=[("KUKA source", "*.src"), ("Text", "*.txt"), ("All files", "*.*")])
        if path:
            try:
                content = Path(path).read_text(encoding="cp1252", errors="replace")
                self.set_krl(content, name=Path(path).name, source_kind="external")
            except OSError as error:
                messagebox.showerror("KRL load failed", str(error))

    def parse_current(self):
        if not self.text:
            messagebox.showinfo("No KRL", "Generate code or open a .src file first.")
            return
        self.pause()
        self.sim = parse_krl(self.text)
        self._simulation_bounds = self.sim.bounds
        self._sample_metadata = [self.trace_metadata.get(sample.source_line)
                                 if self.trace_metadata else None for sample in self.sim.samples]
        self._instruction_starts = []
        last_instruction = None
        start = 0
        for index, sample in enumerate(self.sim.samples):
            if sample.instruction_index != last_instruction:
                start, last_instruction = index, sample.instruction_index
            self._instruction_starts.append(start)
        from krl_preview import referenced_base_numbers
        bases = {meta["base_number"] for meta in self._sample_metadata if meta}
        bases.update(referenced_base_numbers(self.text))
        self._multiple_trace_bases = len(bases) > 1
        has_trace = (not self._multiple_trace_bases and
                     any(meta and meta["purpose"] == "DRAW" for meta in self._sample_metadata))
        try:
            import PIL.ImageTk  # noqa: F401
        except ImportError:
            has_trace = False
        self._trace_available = has_trace
        if not has_trace:
            self.show_trace.set(False)
            self.show_motion.set(True)
        self.trace_control.state(["!disabled"] if has_trace else ["disabled"])
        self.frame = 0
        self.scale.configure(to=max(1, len(self.sim.samples) - 1))
        self.scrub.set(0)
        self.source.configure(state="normal")
        self.source.delete("1.0", "end")
        self.source.insert("1.0", self.text)
        self.source.configure(state="disabled")
        self._last_highlighted_line = None
        self._scene_key = None
        bounds = self._simulation_bounds
        preview_note = "  |  SPL approximate" if any("Catmull-Rom" in w for w in self.sim.warnings) else ""
        self.stats.configure(
            text=(f"{self.sim.instructions:,} moves  |  {self.sim.distance_mm:,.1f} mm  |  "
                  f"motion est. {self.sim.duration_s:.2f} s  |  Z {bounds[2]:.1f} to {bounds[5]:.1f} mm{preview_note}"))
        self.warning_button.configure(text=f"Preview warnings ({len(self.sim.warnings)})")
        self.warning_button.state(["!disabled"] if self.sim.warnings else ["disabled"])
        self._sync_controls()
        self._rate_changed()
        self.fit_view()
        if self.sim.warnings and not self.sim.samples:
            messagebox.showwarning("KRL Playback", "\n".join(self.sim.warnings[:5]))

    def _sync_controls(self):
        state = ["!disabled"] if self.sim.samples else ["disabled"]
        for control in (self.btn, self.previous_button, self.next_button, self.reset_button, self.scale):
            control.state(state)

    def _xy(self, point):
        view = self.view.get()
        return ((point[0], point[1]) if view == "XY" else
                (point[0], point[2]) if view == "XZ" else (point[1], point[2]))

    def _transform(self):
        width = max(20, self.canvas.winfo_width())
        height = max(20, self.canvas.winfo_height())
        if not self.sim.samples:
            self._world_scale = 1.0
            return lambda _point: (width / 2, height / 2)
        first, second = {"XY": (0, 1), "XZ": (0, 2), "YZ": (1, 2)}[self.view.get()]
        bounds = self._simulation_bounds
        xmin, xmax = bounds[first], bounds[first + 3]
        ymin, ymax = bounds[second], bounds[second + 3]
        dx = max(xmax - xmin, 1.0)
        dy = max(ymax - ymin, 1.0)
        scale = min(max(1, width - 80) / dx, max(1, height - 80) / dy) * self.zoom
        self._world_scale = scale
        mid_x = (xmin + xmax) / 2
        mid_y = (ymin + ymax) / 2
        return lambda point: (width / 2 + self.pan_x + (point[0] - mid_x) * scale,
                              height / 2 + self.pan_y - (point[1] - mid_y) * scale)

    def fit_view(self):
        self.zoom = 1.0
        self.pan_x = self.pan_y = 0.0
        self.draw()

    def center_origin(self):
        if not self.sim.samples:
            return
        x, y = self._transform()((0.0, 0.0))
        self.pan_x += self.canvas.winfo_width() / 2 - x
        self.pan_y += self.canvas.winfo_height() / 2 - y
        self.draw()

    def _zoom_by(self, multiplier, x=None, y=None):
        old = self.zoom
        self.zoom = max(0.1, min(20.0, old * multiplier))
        if x is not None and y is not None:
            ratio = self.zoom / old
            cx, cy = self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2
            self.pan_x = x - cx - (x - cx - self.pan_x) * ratio
            self.pan_y = y - cy - (y - cy - self.pan_y) * ratio
        self.draw()

    def _mouse_zoom(self, event):
        direction = 1 if getattr(event, "num", None) == 4 else -1 if getattr(event, "num", None) == 5 else (1 if event.delta > 0 else -1)
        self._zoom_by(1.25 if direction > 0 else 0.8, event.x, event.y)
        return "break"

    def _start_pan(self, event):
        self.canvas.focus_set()
        self.pause()
        self._drag_origin = (event.x, event.y, self.pan_x, self.pan_y, event.x, event.y)

    def _pan_by(self, dx, dy):
        self.pan_x += dx
        self.pan_y += dy
        self.draw()

    def _pan(self, event):
        if self._drag_origin:
            x, y, pan_x, pan_y, last_x, last_y = self._drag_origin
            self.pan_x = pan_x + event.x - x
            self.pan_y = pan_y + event.y - y
            self.canvas.move("scene", event.x - last_x, event.y - last_y)
            self._drag_origin = (x, y, pan_x, pan_y, event.x, event.y)

    def _end_pan(self, _event):
        if self._drag_origin:
            self._drag_origin = None
            self.draw()

    def _highlight_source(self, line, force=False):
        if not self._show_code:
            return
        if line == self._last_highlighted_line:
            return
        now = perf_counter()
        if (not force and self.btn.cget("text") == "Pause"
                and now - self._last_source_update_time < 0.12):
            return
        self.source.configure(state="normal")
        self.source.tag_remove("active", "1.0", "end")
        self.source.tag_add("active", f"{line}.0", f"{line}.end")
        self.source.see(f"{line}.0")
        self.source.configure(state="disabled")
        self._last_highlighted_line = line
        self._last_source_update_time = now

    def _draw_reference(self, canvas, transform):
        """Draw a physical millimeter grid and the projected program origin."""
        width, height = canvas.winfo_width(), canvas.winfo_height()
        ox, oy = transform((0.0, 0.0))
        scale = max(self._world_scale, 1e-12)
        grid_color = "#394653" if self._dark_theme else "#d9dfdd"
        axis_color = "#829db2" if self._dark_theme else "#758d9c"
        text_color = "#bac4d1" if self._dark_theme else "#60717c"
        target = 65.0 / scale
        decade = 10.0 ** math.floor(math.log10(target))
        step = min((decade, 2 * decade, 5 * decade, 10 * decade),
                   key=lambda value: abs(math.log(value / target)))
        self._reference_step = step
        if self.show_grid.get():
            xmin, xmax = -ox / scale, (width - ox) / scale
            ymin, ymax = (oy - height) / scale, oy / scale
            x = math.floor(xmin / step) * step
            while x <= xmax:
                sx, _ = transform((x, 0))
                if abs(x) > step * 1e-8:
                    canvas.create_line(sx, 0, sx, height, fill=grid_color,
                                       tags=("reference_grid", "scene"))
                canvas.create_text(sx + 3, height - 4, text=f"{x:g}", anchor="sw",
                                   fill=text_color, font=("Segoe UI", 8),
                                   tags=("reference_grid", "reference_label", "scene"))
                x += step
            y = math.floor(ymin / step) * step
            while y <= ymax:
                _, sy = transform((0, y))
                if abs(y) > step * 1e-8:
                    canvas.create_line(0, sy, width, sy, fill=grid_color,
                                       tags=("reference_grid", "scene"))
                canvas.create_text(5, sy - 3, text=f"{y:g}", anchor="sw",
                                   fill=text_color, font=("Segoe UI", 8),
                                   tags=("reference_grid", "reference_label", "scene"))
                y += step
        horizontal, vertical = self.view.get()
        if 0 <= oy <= height:
            canvas.create_line(0, oy, width, oy, fill=axis_color, width=2,
                               tags=("reference_axis", "scene"))
            canvas.create_text(width - 8, max(10, oy - 4), text=horizontal,
                               anchor="se", fill=axis_color, font=("Segoe UI", 9, "bold"),
                               tags=("reference_axis", "reference_label", "scene"))
        if 0 <= ox <= width:
            canvas.create_line(ox, 0, ox, height, fill=axis_color, width=2,
                               tags=("reference_axis", "scene"))
            canvas.create_text(min(width - 12, ox + 5), 8, text=vertical,
                               anchor="nw", fill=axis_color, font=("Segoe UI", 9, "bold"),
                               tags=("reference_axis", "reference_label", "scene"))
        self._origin_screen = (ox, oy)

    def _draw_origin_marker(self, canvas):
        x, y = self._origin_screen
        if 0 <= x <= canvas.winfo_width() and 0 <= y <= canvas.winfo_height():
            color = "#8dbbff" if self._dark_theme else "#285c82"
            canvas.create_oval(x-4, y-4, x+4, y+4, outline=color, width=2,
                               tags=("reference_origin", "scene"))
            canvas.create_text(x+7, y-7, text="0", anchor="sw", fill=color,
                               font=("Segoe UI", 8, "bold"),
                               tags=("reference_origin", "scene"))

    def _build_scene(self, key):
        """Build stable polylines once per view, rather than one item per sample."""
        canvas = self.canvas
        samples = self.sim.samples
        canvas.delete("all")
        self._paper_view = bool(self.show_trace.get() and self._trace_available
                                and self.view.get() == "XY")
        canvas.configure(bg=self._theme_background)
        transform = self._transform()
        first, second = {"XY": (0, 1), "XZ": (0, 2), "YZ": (1, 2)}[self.view.get()]
        self._screen_points = [transform((sample.xyz[first], sample.xyz[second]))
                               for sample in samples]
        self._draw_reference(canvas, transform)
        self._scene_runs = []
        self._raster_scene = None
        use_raster = (self._paper_view or len(samples) > 3000 or self.sim.instructions > 1200)
        if use_raster:
            try:
                self._build_raster_scene(canvas, samples)
            except ImportError:
                self._raster_scene = None
        if self._raster_scene is None:
            self._build_vector_scene(canvas, samples)
        self._draw_origin_marker(canvas)
        self._tip_outline = canvas.create_oval(0, 0, 0, 0,
                                               outline="#82c9df" if self._dark_theme else "#186985", width=1,
                                               state="hidden", tags=("scene", "tip_footprint"))
        self._marker = canvas.create_oval(0, 0, 0, 0, fill="#3ecf8e", outline="white", width=2,
                                          tags=("scene",))
        label_color = "#e6e9ef" if self._dark_theme else "#243746"
        coordinate_color = "#c2cad5" if self._dark_theme else "#344957"
        self._motion_label = canvas.create_text(12, 10, anchor="nw", fill=label_color)
        self._coordinate_label = canvas.create_text(canvas.winfo_width() - 12, 10,
                                                    anchor="ne", fill=coordinate_color)
        self._scene_key = key
        self._last_render_frame = None

    def _build_raster_scene(self, canvas, samples):
        from PIL import ImageTk
        from krl_preview import RasterPlayback
        visible = {kind: variable.get() for kind, variable in self.filters.items()}
        if self._dark_theme and self._paper_view:
            pending = {kind: ("#6a8393" if kind == "PTP" else "#4c5b6a")
                       for kind in self.COLORS}
            completed = {kind: ("#8eaebf" if kind == "PTP" else "#6b7d8e")
                         for kind in self.COLORS}
        elif not self._dark_theme and self._paper_view:
            pending = {kind: ("#a2b7c2" if kind == "PTP" else "#d1d8dc")
                       for kind in self.COLORS}
            completed = {kind: ("#65889b" if kind == "PTP" else "#a8b6c0")
                         for kind in self.COLORS}
        elif self._dark_theme:
            pending, completed = self.PENDING_COLORS, self.COLORS
        else:
            pending, completed = self.LIGHT_PENDING_COLORS, self.LIGHT_COLORS
        reference_lines = []
        for item in (*canvas.find_withtag("reference_grid"), *canvas.find_withtag("reference_axis")):
            if canvas.type(item) == "line":
                reference_lines.append((canvas.coords(item), canvas.itemcget(item, "fill"),
                                        float(canvas.itemcget(item, "width"))))
        self._raster_scene = RasterPlayback(
            samples, self._screen_points, self._sample_metadata, visible,
            canvas.winfo_width(), canvas.winfo_height(), self._world_scale,
            pending, completed, show_motion=self.show_motion.get(),
            show_trace=self._paper_view,
            background_color=self._theme_background,
            reference_lines=reference_lines, invert_ink=self._dark_theme)
        renderer = self._raster_scene
        self._composite_photo = ImageTk.PhotoImage(renderer.composite)
        position = -renderer.margin
        self._composite_image = canvas.create_image(
            position, position, anchor="nw", image=self._composite_photo,
            tags=("scene", "motion_path", "pending", "completed", "marker_trace"))
        canvas.tag_raise("reference_label")
        self._active_path = canvas.create_line(0, 0, 0, 0, state="hidden", width=3,
                                                fill=("#73b7ff" if self._dark_theme and self._paper_view
                                                      else "white" if self._dark_theme else "#1765a2"),
                                                tags=("scene", "motion_path", "active_motion"))

    def _build_vector_scene(self, canvas, samples):
        current = None

        def finish_run():
            if current is None:
                return
            palette = self.PENDING_COLORS if self._dark_theme else self.LIGHT_PENDING_COLORS
            color = palette.get(current["kind"], "#687384")
            current["pending"] = canvas.create_line(
                *current["coordinates"], fill=color, width=2, tags=("scene", "motion_path", "pending"))
            current["completed"] = None
            current["display_state"] = None
            self._scene_runs.append(current)

        for index, sample in enumerate(samples[1:], 1):
            visible = self.filters.get(sample.kind)
            if not self.show_motion.get() or visible is None or not visible.get():
                finish_run()
                current = None
                continue
            identity = (sample.kind, sample.instruction_index)
            if (current is None or current["identity"] != identity or
                    len(current["coordinates"]) >= 8192):
                finish_run()
                current = {"identity": identity, "kind": sample.kind,
                           "instruction": sample.instruction_index, "start": index,
                           "end": index, "coordinates": list(self._screen_points[index - 1])}
            current["coordinates"].extend(self._screen_points[index])
            current["end"] = index
        finish_run()

    def _update_scene_progress(self, active):
        canvas = self.canvas
        old_frame = self._last_render_frame
        old_active = (self.sim.samples[old_frame].instruction_index
                      if old_frame is not None else None)
        low = min(old_frame, self.frame) if old_frame is not None else 0
        high = max(old_frame, self.frame) if old_frame is not None else self.frame
        for run in self._scene_runs:
            if (old_frame is not None and
                    (run["end"] < low or run["start"] > high) and
                    run["instruction"] not in (old_active, active)):
                continue
            count = max(0, min(self.frame, run["end"]) - run["start"] + 1)
            is_active = count > 0 and run["instruction"] == active
            state = (count, is_active)
            if state == run["display_state"]:
                continue
            run["display_state"] = state
            if count == 0:
                if run["completed"] is not None:
                    canvas.itemconfigure(run["completed"], state="hidden")
                continue
            coordinates = run["coordinates"][:2 * (count + 1)]
            palette = self.COLORS if self._dark_theme else self.LIGHT_COLORS
            color = (("#ffffff" if self._dark_theme else "#1765a2")
                     if is_active else palette.get(run["kind"], self.fg))
            if run["completed"] is None:
                run["completed"] = canvas.create_line(
                    *coordinates, fill=color, width=3 if is_active else 2,
                    tags=("scene", "motion_path", "completed"))
            else:
                canvas.coords(run["completed"], *coordinates)
                canvas.itemconfigure(run["completed"], state="normal", fill=color,
                                     width=3 if is_active else 2)
        self._last_render_frame = self.frame

    def _update_raster_progress(self, sample):
        from PIL import ImageTk
        canvas = self.canvas
        motion, trace = self._raster_scene.advance(self.frame)
        if motion is not None or trace is not None:
            self._composite_photo = ImageTk.PhotoImage(self._raster_scene.composite)
            canvas.itemconfigure(self._composite_image, image=self._composite_photo)
        visible = self.filters.get(sample.kind)
        if self.show_motion.get() and visible is not None and visible.get() and self.frame > 0:
            start = max(0, self._instruction_starts[self.frame] - 1)
            # Very long spline blocks need only their most recent visible tail
            # highlighted; all completed points remain in the raster image.
            start = max(start, self.frame - 4096)
            coords = [value for point in self._screen_points[start:self.frame + 1] for value in point]
            if len(coords) >= 4:
                canvas.coords(self._active_path, *coords)
                canvas.itemconfigure(self._active_path, state="normal")
            else:
                canvas.itemconfigure(self._active_path, state="hidden")
        else:
            canvas.itemconfigure(self._active_path, state="hidden")
        self._last_render_frame = self.frame

    def draw(self):
        canvas = self.canvas
        samples = self.sim.samples
        self._theme_background, self._dark_theme = self._preview_theme()
        if not samples:
            canvas.delete("all")
            self._scene_key = None
            canvas.configure(bg=self._theme_background)
            canvas.create_text(canvas.winfo_width() / 2, canvas.winfo_height() / 2,
                               text="Generate or open KRL to preview motion",
                               fill="#bac4d1" if self._dark_theme else "#60717c",
                               width=max(120, canvas.winfo_width() - 40))
            self.position_label.configure(text="No motion")
            return
        self.frame = max(0, min(self.frame, len(samples) - 1))
        key = (id(self.sim), canvas.winfo_width(), canvas.winfo_height(), self.view.get(),
               self.zoom, self.pan_x, self.pan_y,
               self._theme_background, self._dark_theme,
               self.show_grid.get(), self.show_motion.get(), self.show_trace.get(),
               tuple((kind, variable.get()) for kind, variable in self.filters.items()))
        if key != self._scene_key:
            self._build_scene(key)
        sample = samples[self.frame]
        if self._raster_scene is not None:
            self._update_raster_progress(sample)
        else:
            self._update_scene_progress(sample.instruction_index)
        x, y = self._screen_points[self.frame]
        canvas.coords(self._marker, x - 5, y - 5, x + 5, y + 5)
        meta = self._sample_metadata[self.frame] if self._sample_metadata else None
        purpose = meta["purpose"] if meta else sample.purpose
        if self._paper_view and meta:
            radius = min(max(canvas.winfo_width(), canvas.winfo_height()) * 4,
                         meta["width_mm"] * self._world_scale / 2)
            canvas.coords(self._tip_outline, x-radius, y-radius, x+radius, y+radius)
            canvas.itemconfigure(self._tip_outline, state="normal")
        else:
            canvas.itemconfigure(self._tip_outline, state="hidden")
        canvas.itemconfigure(self._motion_label,
                             text=f"Line {sample.source_line}  |  {sample.kind}  |  {purpose}")
        canvas.itemconfigure(
            self._coordinate_label,
            text=(f"{self.view.get()} view  |  X {sample.xyz[0]:.2f}  "
                  f"Y {sample.xyz[1]:.2f}  Z {sample.xyz[2]:.2f} mm"))
        percent = 100 * self.frame / max(1, len(samples) - 1)
        self.position_label.configure(text=f"{percent:.0f}%  |  sample {self.frame + 1:,} / {len(samples):,}")
        if self._multiple_trace_bases:
            self.trace_status.configure(text="Multiple BASE frames are not transformed together; marker trace is unavailable.")
        elif not self._trace_available:
            self.trace_status.configure(text="Program BASE coordinates (mm); marker trace needs verified tool and pen-down data.")
        elif self.view.get() != "XY":
            self.trace_status.configure(text="Program coordinates in mm. Marker trace is shown in the XY view.")
        elif self.show_trace.get():
            tool = f"{meta['tool_name']} · {meta['width_mm']:g} mm" if meta else "assigned tool"
            color_note = " · color unknown" if meta and not meta.get("color_known", True) else ""
            display = "colors inverted" if self._dark_theme else "tool colors"
            self.trace_status.configure(text=f"BASE XY mm · {tool}{color_note} · {display} · dim: planned · blue-gray: travel")
        else:
            self.trace_status.configure(text="Program coordinates in mm · Enable Marker trace to show configured tip width.")
        self._highlight_source(sample.source_line)
        canvas.tag_raise("reference_origin")
        for item in (self._tip_outline, self._marker, self._motion_label, self._coordinate_label):
            canvas.tag_raise(item)

    def step_instruction(self, direction):
        if not self.sim.samples:
            return
        self.pause()
        current = self.sim.samples[self.frame].instruction_index
        index = self.frame
        if direction > 0:
            while index < len(self.sim.samples) - 1 and self.sim.samples[index].instruction_index == current:
                index += 1
        else:
            while index > 0 and self.sim.samples[index].instruction_index == current:
                index -= 1
            target = self.sim.samples[index].instruction_index
            while index > 0 and self.sim.samples[index - 1].instruction_index == target:
                index -= 1
        self.frame = index
        self.scrub.set(index)
        self.draw()

    def _scrub(self, _value=None):
        frame = int(float(self.scrub.get()))
        if frame != self.frame:
            self.frame = frame
            self.draw()

    def _pause_for_scrub_key(self, event):
        if event.keysym in ("Left", "Right", "Up", "Down", "Home", "End"):
            self.pause()

    def toggle(self):
        if self.after_id:
            self.pause()
        elif len(self.sim.samples) > 1:
            if self.frame >= len(self.sim.samples) - 1:
                self.frame = 0
                self.scrub.set(0)
            self.btn.configure(text="Pause")
            self._play_last_tick = None
            self._play_credit = 0.0
            self._tick()

    def pause(self):
        if self.after_id:
            self.after_cancel(self.after_id)
            self.after_id = None
        self._play_last_tick = None
        self._play_credit = 0.0
        self.btn.configure(text="Play")
        if self.sim.samples:
            self._highlight_source(self.sim.samples[self.frame].source_line, force=True)

    def reset(self):
        self.pause()
        self.frame = 0
        self.scrub.set(0)
        self.draw()

    def _tick(self):
        self.after_id = None
        if self.frame >= len(self.sim.samples) - 1:
            self.btn.configure(text="Play")
            if self.sim.samples:
                self._highlight_source(self.sim.samples[self.frame].source_line, force=True)
            return
        now = perf_counter()
        elapsed = 0.03 if self._play_last_tick is None else max(0.0, now - self._play_last_tick)
        self._play_last_tick = now
        # Adapt sample advancement to program size. At 1x, large programs
        # take about 30 seconds to review instead of one frame per sample.
        stride = max(1, math.ceil((len(self.sim.samples) - 1) / 1000))
        self._play_credit += elapsed / 0.03 * stride * max(self.speed.get(), 0.1)
        advance = int(self._play_credit)
        self._play_credit -= advance
        if advance:
            self.frame = min(len(self.sim.samples) - 1, self.frame + advance)
            self.scrub.set(self.frame)
            self.draw()
        if self.frame >= len(self.sim.samples) - 1:
            self.btn.configure(text="Play")
            self._play_last_tick = None
            self._highlight_source(self.sim.samples[self.frame].source_line, force=True)
            return
        delay = max(1, int(30 - (perf_counter() - now) * 1000))
        self.after_id = self.after(delay, self._tick)
