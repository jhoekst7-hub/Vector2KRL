"""Vector2KRL -- Artwork Setup -> Toolpath -> Robot & KRL -> KRL Playback.

Step 1  Artwork Setup      define size, placement, orientation, and import
                            settings, choose a source, then run the workflow.
Step 2  Toolpath           generate the plan, review/reorder/toggle strokes,
                            tune ordering and outline-only, see the real
                            draw/travel preview.
Step 3  Robot & KRL        pick or edit the machine profile (workspace,
                            tools, speeds, controller), then export.
Step 4  KRL Playback       inspect an approximate path preview parsed from KRL.

Each step's output is the next step's input. Going back and changing
something invalidates everything downstream -- that's enforced by
``_invalidate_from()`` rather than left implicit, so stale results are never
silently exported.

Adapter functions
------------------
``export_engine.ExportResult``, ``toolpath_engine.ToolpathEngine`` and
``machine.ProfileStore`` were only partially visible while this file was
written. Every call into those three is isolated in the ``_run_*`` /
``_profile_*`` functions below so a signature mismatch is a one-function fix
instead of a UI-wide hunt.
"""

from __future__ import annotations

import math
import json
import sys
import tkinter as tk
import traceback
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import Dict, Iterable, List, Optional, Tuple, cast
from vector2krl_samples import SAMPLES, sample_path

import vector_io
from workflow_options import HIGH_VECTOR, LOW_VECTOR, IMAGE, WORKFLOWS, direct_vector_geometry, image_geometry_with_text, import_settings as workflow_import_settings, geometry_options as workflow_geometry_options
from config import SCHEMA_BY_KEY, Config, ProfileManager
from geometry_engine import GeometryEngine, UnitResolution
from primitive_fitting import PrimitiveKind, detect_corner_indices, fit_primitives
from toolpath_engine import ToolpathEngine, ToolpathOptions, OrderStrategy
from export_engine import export as export_engine_export
from machine import ProfileStore, MachineProfile
from machine_ui import open_machine_settings
from krl_simulator import KrlSimulatorFrame
from fill_engine import hatch_fill
from calibration_ui import open_calibration_dialog
from project_file import PROJECT_EXTENSION, load_project as read_project_file, save_project as write_project_file
from scrollable_ui import ScrollableFrame
from help_center import open_help
from tooltips import add_tooltip, apply_tooltips, setting_help

# ------------------------------------------------------------------ theme
BG = "#1e2128"
PANEL = "#262a33"
FIELD = "#2f3440"
FG = "#e6e9ef"
MUTED = "#9aa3b2"
ACCENT = "#4c8dff"
OK = "#3ecf8e"
WARN = "#ffb454"
ERR = "#ff6b6b"
GRID = "#46505f"
PREVIEW_GRID = "#303945"
PREVIEW_AXIS = "#607b9a"

COL_DRAW = "#4c8dff"
COL_IMPORTED = "#d6a85f"
COL_TRAVEL = "#77869a"
COL_LIFT = "#6b7385"
COL_PLUNGE = "#3ecf8e"
COL_RETRACT = "#ffb454"
COL_SEL = "#ff4dd2"

STEP_NAMES = ("1. Artwork setup", "2. Toolpath", "3. Robot & Export")
WORKFLOW_LABELS = {
    HIGH_VECTOR: "Direct vector (preserve paths)",
    LOW_VECTOR: "Vector cleanup & fitting",
    IMAGE: "Trace raster image",
}
WORKFLOW_HELP = {
    HIGH_VECTOR: "Preserve the supplied paths. Set stroke order in Toolpath.",
    LOW_VECTOR: "Use configurable cleanup and fitting options for vector contours.",
    IMAGE: "Trace selected image colors, fit and review their contours, then fit robot motion. Boundary mode follows both edges of thick strokes; Centerline traces one path through them.",
}
CIRC_FITTING_GROUP = ("geo.generate_arcs", "geo.arc_tolerance_mm", "geo.minimum_arc_length_mm", "geo.arc_min_sweep_deg", "geo.minimum_radius_mm", "geo.maximum_radius_mm")
SPL_FITTING_GROUP = ("geo.spline_policy", "geo.spline_tolerance_mm", "geo.minimum_spline_length_mm", "geo.maximum_spline_spacing_mm", "geo.maximum_spline_points")
CORNER_GROUP = ("geo.preserve_corners", "geo.corner_angle_deg", "geo.corner_neighborhood_mm")
ADVANCED_GROUPS = (("Geometry cleanup", ("geo.min_spacing_mm", "geo.min_length_mm", "geo.force_corner_lines")), ("Edge reconstruction", ("geo.edge_noise_enabled", "geo.edge_noise_mm", "geo.edge_window_mm")), ("Resampling", ("geo.enable_resample", "geo.resample_step_mm")), ("Smoothing", ("geo.enable_smoothing", "geo.smoothing_passes", "geo.smoothing_strength")), ("Expert line controls", ("geo.minimum_line_length_mm", "geo.line_merge_angle_deg")))
CONDITIONAL_KEYS = {"geo.generate_arcs", "geo.generate_splines", "geo.preserve_corners", "geo.enable_resample", "geo.enable_smoothing", "geo.workflow", "geo.auto_fit", "geo.edge_noise_enabled", "import.fit_enabled", "image.mode", "image.contour_fit_enabled"}



# ===================================================================== #
# Adapters -- isolate calls into modules whose exact API wasn't visible #
# ===================================================================== #
def _run_geometry(contours, geo_options, output_profile=None):
    engine = GeometryEngine() if isinstance(GeometryEngine, type) else GeometryEngine
    unit_res = UnitResolution()
    if hasattr(engine, "process"):
        return engine.process(contours, geo_options, unit_res, output_profile)
    raise AttributeError("GeometryEngine has no .process(contours, options, "
                         "unit_resolution) -- check geometry_engine.py")


def _run_toolpath(contour_infos, profile: MachineProfile, options: ToolpathOptions):
    tp_engine = ToolpathEngine() if isinstance(ToolpathEngine, type) else ToolpathEngine
    if hasattr(tp_engine, "plan"):
        return tp_engine.plan(contour_infos, profile, options)
    raise AttributeError("ToolpathEngine has no .plan(contours, profile, "
                         "options) -- check toolpath_engine.py")


def _run_export(toolpath, profile: MachineProfile):
    return export_engine_export(toolpath, profile)


def _export_files(result) -> Dict[str, str]:
    for attr in ("files", "outputs", "documents"):
        v = getattr(result, attr, None)
        if isinstance(v, dict) and v:
            return v
    for attr in ("text", "code", "content", "src"):
        v = getattr(result, attr, None)
        if isinstance(v, str) and v:
            name = getattr(result, "filename", None) or (
                getattr(result, "program_name", "PROGRAM") + ".src")
            return {name: v}
    if isinstance(result, dict):
        return {k: v for k, v in result.items() if isinstance(v, str)}
    raise AttributeError(
        f"Cannot find output text on ExportResult (type={type(result).__name__}). "
        "Fix _export_files() to match the real field name.")


def _export_warnings(result) -> List[str]:
    for attr in ("warnings", "issues", "messages"):
        v = getattr(result, attr, None)
        if isinstance(v, (list, tuple)):
            return [str(x) for x in v]
    return []


def _profile_names(store: ProfileStore) -> List[str]:
    for m in ("list", "names", "list_profiles"):
        fn = getattr(store, m, None)
        if callable(fn):
            result = fn()
            if not result:
                return []
            return [str(x) for x in cast(Iterable[object], result)]
    return []


def _profile_load(store: ProfileStore, name: str) -> MachineProfile:
    result = store.load(name)
    assert isinstance(result, MachineProfile)
    return result


def _profile_save(store: ProfileStore, profile: MachineProfile, name: str) -> None:
    fn = getattr(store, "save", None)
    if callable(fn):
        profile.name=name
        fn(profile)
    else:
        raise AttributeError("ProfileStore has no .save(profile, name)")


def _profile_default_name(store: ProfileStore) -> Optional[str]:
    for m in ("get_default_name", "default_name", "default"):
        fn = getattr(store, m, None)
        if callable(fn):
            try:
                result = fn()
                return str(result) if result is not None else None
            except TypeError:
                continue
    return None


def _profile_set_default(store: ProfileStore, name: str) -> None:
    for m in ("set_default", "set_default_name", "make_default"):
        fn = getattr(store, m, None)
        if callable(fn):
            fn(name)
            return
    raise AttributeError("ProfileStore has no set_default(name)")


def _profile_delete(store: ProfileStore, name: str) -> None:
    fn = getattr(store, "delete", None)
    if callable(fn):
        fn(name)
    else:
        raise AttributeError("ProfileStore has no .delete(name)")


def _profile_duplicate(store: ProfileStore, name: str, new_name: str) -> None:
    fn = getattr(store, "duplicate", None)
    if callable(fn):
        fn(name, new_name)
        return
    _profile_save(store, _profile_load(store, name), new_name)


def _profile_import(store: ProfileStore, path: Path) -> str:
    for m in ("import_profile", "import_file"):
        fn = getattr(store, m, None)
        if callable(fn):
            result = fn(path)
            return result.name if isinstance(result,MachineProfile) else str(result) if result else path.stem
    raise AttributeError("ProfileStore has no import_profile(path)")


def _profile_export(store: ProfileStore, name: str, path: Path) -> None:
    for m in ("export_profile", "export_file"):
        fn = getattr(store, m, None)
        if callable(fn):
            fn(name, path)
            return
    raise AttributeError("ProfileStore has no export_profile(name, path)")


def _profile_load_startup(store: ProfileStore) -> MachineProfile:
    load_default = getattr(store, "load_default", None)
    if callable(load_default):
        result = load_default()
        assert isinstance(result, MachineProfile)
        return result
    fn = getattr(store, "load_startup", None)
    if callable(fn):
        result = fn()
        assert isinstance(result, MachineProfile)
        return result
    name = _profile_default_name(store)
    names = _profile_names(store)
    if name and name in names:
        return _profile_load(store, name)
    if names:
        return _profile_load(store, names[0])
    ctor = getattr(store, "new_default_profile", None)
    if callable(ctor):
        result = ctor()
        assert isinstance(result, MachineProfile)
        return result
    return MachineProfile()  # type: ignore[call-arg]


def _fmt_warnings(w) -> str:
    if not w:
        return ""
    if isinstance(w, str):
        return w
    try:
        return " ".join(str(x) for x in w)
    except TypeError:
        return str(w)


# ===================================================================== #
# App                                                                    #
# ===================================================================== #
from functools import lru_cache
from time import perf_counter


@lru_cache(maxsize=16384)
def _preview_arc(start, auxiliary, end, center):
    from reconstruction import primitive_points
    from primitive_fitting import FittedPrimitive
    arc = FittedPrimitive(PrimitiveKind.ARC, [start, auxiliary, end], center=center)
    return primitive_points([arc], 0.005)


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Vector2KRL")
        width = min(1560, self.winfo_screenwidth() - 32)
        height = min(970, self.winfo_screenheight() - 96)
        self.geometry(f"{width}x{height}")
        self.minsize(min(1100, width), min(640, height))
        self.configure(bg=BG)

        # job settings (artwork side)
        self.job_profiles = ProfileManager()
        self.cfg: Config = self.job_profiles.load_startup()

        # machine settings (robot/cell side) -- independent
        self.machine_store = ProfileStore()
        self.machine: MachineProfile = _profile_load_startup(self.machine_store)

        # pipeline state
        self.shared_error_mm = tk.DoubleVar(value=self.cfg["geo.total_error_mm"])
        self.image_trace_settings = {}
        self.workflow = tk.StringVar(value=HIGH_VECTOR)
        self.last_vector_workflow = HIGH_VECTOR
        self.keep_approved_ocr=tk.BooleanVar(value=True)
        self.text_overrides=[]
        self._text_source=None
        self.result: Optional[vector_io.ImportResult] = None
        self.selected_source_path: Optional[Path] = None
        self.processing_pending = False
        self.project_path: Optional[Path] = None
        self._project_tempdir = None
        self._saved_project_fingerprint = None
        self.raw_contours: List[List[Tuple[float, float]]] = []
        self.contour_fit_contours: List[List[Tuple[float, float]]] = []
        self.contour_fit_report = {}
        self.contour_fit_ready = False
        self.geometry_fit_ready = False
        self.artwork_approved = False
        self._pending_contour_refresh = False
        self.source_stage_index = 0
        self.reversed_contour_ids=set()
        self.contour_order_ids=[]
        self.contour_enabled_by_id={}
        self._advanced_settings_open = {}
        self.contour_infos: List = []
        self.enabled: List[bool] = []
        self.geo_report = None
        self.toolpath = None
        self.toolpath_report = None
        self.export_files: Dict[str, str] = {}
        self._generated_trace_source = ""
        self._generated_trace_metadata = None
        self.selected: Optional[int] = None
        self.preview_mode = tk.StringVar(value="fitted")

        # step state: how far the pipeline has actually been run,
        # vs. which step the user is looking at
        self.max_step_reached = 0     # 0 = nothing imported yet
        self.current_step = 0

        # view transform (shared by both preview canvases)
        self.zoom = 4.0
        self.ox = 60.0
        self.oy = 60.0
        self._pan: Optional[Tuple[int, int]] = None
        self._pan_origin = None
        self._pan_redraw_origin = None
        self._pan_moved = False
        self._view_redraw_jobs = {}
        self._view_readouts = {}
        self.view_show_grid = tk.BooleanVar(value=True)
        self._geometry_summary_cache = None
        self._preview_bitmap_draw = None
        self._preview_pick_runs = []

        self.vars: Dict[str, tk.Variable] = {}
        self._field_variables = {}
        self._field_commit_callbacks = {}
        self._settings_anchors = {}
        self._source_color_options=[]
        self._source_color_options_key=None
        self._source_color_options_error=""
        self._color_choice_vars={}
        self._layer_trace_mode_vars={}
        self._geometry_after_id = None
        self._rebuilding_settings = False
        self.auto_refresh = tk.BooleanVar(value=True)
        self._pending_refresh_stage = None  # 0 import, 1 geometry, 2 toolpath
        self._refresh_rebuild_toolpath = False
        self._refresh_rebuild_export = False
        self._style()
        self._build()
        self._update_toolpath_mode_ui()
        self._goto_step(0)
        self._status("Choose artwork to begin (Ctrl+O).", MUTED)

    # ============================================================ style
    def _style(self) -> None:
        s = ttk.Style(self)
        try:
            s.theme_use("clam")
        except tk.TclError:
            pass
        s.configure(".", background=PANEL, foreground=FG,
                    fieldbackground=FIELD, bordercolor=GRID)
        s.configure("TFrame", background=PANEL)
        s.configure("Card.TFrame", background=PANEL, relief="flat")
        s.configure("TLabel", background=PANEL, foreground=FG)
        s.configure("Muted.TLabel", background=PANEL, foreground=MUTED)
        s.configure("Head.TLabel", background=PANEL, foreground=FG,
                    font=("Segoe UI", 10, "bold"))
        s.configure("TButton", background=FIELD, foreground=FG,
                    borderwidth=0, padding=(10, 6))
        s.map("TButton", background=[("active", "#3b4250")])
        s.configure("Accent.TButton", background=ACCENT, foreground="#ffffff",
                    padding=(14, 7), font=("Segoe UI", 9, "bold"))
        s.map("Accent.TButton", background=[("active", "#3f7ae0")])
        s.configure("TNotebook", background=PANEL, borderwidth=0)
        s.configure("TNotebook.Tab", background=FIELD, foreground=MUTED,
                    padding=(14, 8), borderwidth=0)
        s.map("TNotebook.Tab", background=[("selected", PANEL)],
              foreground=[("selected", FG)])
        s.configure("TEntry", fieldbackground=FIELD, foreground=FG,
                    insertcolor=FG, borderwidth=0)
        s.configure("TCombobox", fieldbackground=FIELD, foreground=FG,
                    arrowcolor=FG, borderwidth=0)
        s.map("TCombobox",fieldbackground=[("readonly",FIELD)],foreground=[("readonly",FG)],selectbackground=[("readonly",FIELD)],selectforeground=[("readonly",FG)])
        s.configure("TCheckbutton", background=PANEL, foreground=FG)
        s.configure("Treeview", background=FIELD, fieldbackground=FIELD,
                    foreground=FG, borderwidth=0, rowheight=23)
        s.configure("Treeview.Heading", background=PANEL, foreground=MUTED,
                    borderwidth=0)
        s.map("Treeview", background=[("selected", ACCENT)])
        # Clam supplies light interaction colors even when the resting surface
        # is dark. Override state maps as well as the base widget colors.
        hover = "#394352"
        selected = "#345d91"
        focus = "#8dbbff"
        s.configure(".", lightcolor=PANEL, darkcolor=PANEL, troughcolor=BG,
                    focuscolor=focus, selectbackground=selected, selectforeground="white")
        s.map(".", background=[("disabled", PANEL), ("active", hover)],
              foreground=[("disabled", MUTED)],
              selectbackground=[("!focus", selected)], selectforeground=[("!focus", "white")])
        for name in ("TCheckbutton", "TRadiobutton"):
            s.configure(name, indicatorbackground=FIELD, indicatorforeground=FG,
                        bordercolor=MUTED)
            s.map(name, indicatorbackground=[("disabled", FIELD), ("selected", selected),
                                             ("alternate", selected), ("pressed", hover)],
                  background=[("disabled", PANEL), ("active", hover)])
        for name in ("TEntry", "TCombobox", "TSpinbox"):
            s.configure(name, fieldbackground=FIELD, foreground=FG, arrowcolor=FG,
                        insertcolor=FG, borderwidth=1, lightcolor=FIELD, darkcolor=FIELD)
            s.map(name, bordercolor=[("focus", focus)], lightcolor=[("focus", FIELD)],
                  background=[("disabled", PANEL), ("pressed", selected),
                              ("active", hover), ("readonly", FIELD)],
                  fieldbackground=[("disabled", PANEL), ("readonly", FIELD)],
                  foreground=[("disabled", MUTED), ("readonly", FG)],
                  selectbackground=[("focus", selected), ("!focus", FIELD)],
                  selectforeground=[("focus", "white"), ("!focus", FG)])
        s.map("TNotebook.Tab", lightcolor=[("selected", PANEL), ("!selected", FIELD)],
              background=[("disabled", PANEL), ("selected", PANEL), ("active", hover)],
              foreground=[("disabled", MUTED), ("selected", FG)],
              padding=[("selected", (14, 8))])
        s.map("Treeview", background=[("selected", selected)], foreground=[("selected", "white")])
        s.configure("Accent.TButton", background=selected)
        s.map("Accent.TButton", background=[("disabled", FIELD), ("pressed", selected),
                                            ("active", "#396aa5")],
              foreground=[("disabled", MUTED)])
        for widget in ("Listbox", "Text", "Menu"):
            for option, color in (("background", FIELD), ("foreground", FG),
                                  ("selectBackground", selected), ("selectForeground", "white"),
                                  ("highlightBackground", GRID), ("highlightColor", focus),
                                  ("activeBackground", selected), ("activeForeground", "white"),
                                  ("insertBackground", FG), ("inactiveselectBackground", selected)):
                self.option_add(f"*{widget}.{option}", color)
        # The ttk combobox popup creates its listbox lazily with its own defaults.
        for option, color in (("background", FIELD), ("foreground", FG),
                              ("selectBackground", selected), ("selectForeground", "white")):
            self.option_add(f"*TCombobox*Listbox.{option}", color)
        s.configure("TSeparator", background=GRID)
        s.configure("Step.TLabel", background=PANEL, foreground=MUTED,
                    font=("Segoe UI", 10, "bold"), padding=(14, 8))
        s.configure("StepActive.TLabel", background=ACCENT, foreground="#ffffff",
                    font=("Segoe UI", 10, "bold"), padding=(14, 8))
        s.configure("StepDone.TLabel", background=PANEL, foreground=OK,
                    font=("Segoe UI", 10, "bold"), padding=(14, 8))

    # ============================================================ layout
    def _build(self) -> None:
        self._menubar()
        self.workspace=ttk.Notebook(self); self.workspace.pack(fill="both",expand=True,padx=10,pady=4)
        self.step_host=self.workspace
        self._build_step1(); self.workspace.add(self.f_step1,text="1  Artwork setup")
        self._build_step2(); self.workspace.add(self.f_step2,text="2  Toolpath")
        self._build_step3(); self.workspace.add(self.f_step3,text="3  Robot & KRL")
        self._build_step4(); self.workspace.add(self.f_step4,text="4  KRL playback")
        self._sync_workspace_steps()
        self.workspace.bind("<<NotebookTabChanged>>",self._on_workspace_tab)
        self._statusbar(); self._sync_job_profiles()
        self.bind("<Control-o>",lambda e:self.open_file()); self.bind("<Control-g>",lambda e:self.generate_toolpath())
        self.bind("<Control-s>",lambda e:self.export()); self.bind("<Control-r>",lambda e:self.fit_view())
        self.bind("<Control-Shift-o>",lambda e:self.open_project())
        self.bind("<Control-Shift-s>",lambda e:self.save_project())
        self.bind("<Control-m>",lambda e:self.open_machine_dialog()); self.bind("<Control-p>",lambda e:self._goto_step(3))
        self.bind("<F1>", lambda e: self._show_help())
        apply_tooltips(self)
        self.protocol("WM_DELETE_WINDOW",self._close_app)

    def _on_workspace_tab(self,_evt=None) -> None:
        idx=self.workspace.index(self.workspace.select())
        if not self._workspace_step_available(idx):
            self.workspace.select(self.current_step)
            self._status(self._workspace_step_reason(idx),WARN)
            return
        self.current_step=idx
        if idx==0:self.redraw_step1()
        elif idx==1:self.redraw_step2()
        elif idx==2 and self.toolpath is not None:self._refresh_step3()
        elif idx==3:self._refresh_step4()

    def _workspace_step_available(self,idx:int) -> bool:
        if idx==0:
            return True
        if idx==1:
            return (self.result is not None and not self.processing_pending
                    and self.geometry_fit_ready and self.artwork_approved)
        if idx==2:
            return self.toolpath is not None
        if idx==3:
            return bool(self.export_files)
        return False

    def _workspace_step_reason(self,idx:int) -> str:
        if idx==1:
            if (self.result is None or self.processing_pending or
                    not self.geometry_fit_ready):
                return "Complete the current artwork import and geometry step before opening Toolpath."
            if not self.artwork_approved:
                return "Review the fitted artwork, then use Continue to Toolpath in Artwork setup."
            return "Complete artwork import and geometry fitting before opening Toolpath."
        if idx==2:
            return "Generate and review the toolpath before opening Robot & KRL."
        if idx==3:
            return "Generate KRL from Robot & KRL before opening Playback."
        return "Complete the current workflow step first."

    def _sync_workspace_steps(self) -> None:
        if not hasattr(self,"workspace") or len(self.workspace.tabs())<4:
            return
        export_ready = self.toolpath is not None or bool(self.export_files)
        self.export_button.state(["!disabled"] if export_ready else ["disabled"])
        self.file_menu.entryconfigure(self.file_export_index,
                                      state="normal" if export_ready else "disabled")
        for idx in range(4):
            self.workspace.tab(
                idx,state=("normal" if self._workspace_step_available(idx)
                           else "disabled"))

    def _menubar(self) -> None:
        mb = tk.Menu(self)
        self.configure(menu=mb)

        m_file = tk.Menu(mb, tearoff=0)
        m_file.add_command(label="Choose artwork...  Ctrl+O", command=self.open_file)
        sample_menu = tk.Menu(m_file, tearoff=0)
        for sample_name in SAMPLES:
            sample_menu.add_command(label=sample_name,
                                    command=lambda name=sample_name: self.open_sample(name))
        m_file.add_cascade(label="Built-in artwork", menu=sample_menu)
        m_file.add_command(label="Open project...  Ctrl+Shift+O",command=self.open_project)
        m_file.add_command(label="Save project  Ctrl+Shift+S",command=self.save_project)
        m_file.add_command(label="Save project as...",command=self.save_project_as)
        m_file.add_separator()
        m_file.add_command(label="Export KRL...  Ctrl+S", command=self.export)
        self.file_menu = m_file
        self.file_export_index = m_file.index("end")
        m_file.add_separator()
        m_file.add_command(label="Exit", command=self._close_app)
        mb.add_cascade(label="File", menu=m_file)

        self.job_profile_var = tk.StringVar(value="")
        self.job_profile_menu = tk.Menu(mb, tearoff=0)
        self.job_profile_menu.add_command(label="Save current job settings as preset...",
                                          command=self.save_job_profile)
        self.job_profile_menu.add_separator()
        mb.add_cascade(label="Job presets", menu=self.job_profile_menu)

        m_workflow = tk.Menu(mb, tearoff=0)
        m_workflow.add_command(label="Generate toolpath...  Ctrl+G",
                               command=self.generate_toolpath)
        m_workflow.add_command(label="Open KRL Playback  Ctrl+P",
                               command=lambda: self._goto_step(3))
        mb.add_cascade(label="Workflow", menu=m_workflow)

        m_mach = tk.Menu(mb, tearoff=0)
        m_mach.add_command(label="Machine settings...  Ctrl+M",
                           command=self.open_machine_dialog)
        m_mach.add_separator()
        m_mach.add_command(label="Import machine profile...", command=self.import_machine_profile)
        m_mach.add_command(label="Export machine profile...", command=self.export_machine_profile)
        mb.add_cascade(label="Machine", menu=m_mach)

        m_tools = tk.Menu(mb, tearoff=0)
        m_tools.add_command(label="OCR / Replace text...", command=self.open_ocr_tool)
        m_tools.add_command(label="Tool setup...", command=lambda: self.open_machine_dialog(focus_tools=True))
        m_tools.add_command(label="Tool calibration...",
                            command=lambda: open_calibration_dialog(self, self.machine))
        mb.add_cascade(label="Tools", menu=m_tools)

        m_help = tk.Menu(mb, tearoff=0)
        m_help.add_command(label="User guide...  F1", command=self._show_help)
        m_help.add_command(label="Keyboard shortcuts...", command=lambda: self._show_help("shortcuts"))
        m_help.add_command(label="Troubleshooting...", command=lambda: self._show_help("troubleshooting"))
        m_help.add_separator()
        m_help.add_command(label="About", command=lambda: messagebox.showinfo(
            "Vector2KRL", "Vector2KRL -- convert artwork to robot motion and review the generated KRL."))
        mb.add_cascade(label="Help", menu=m_help)

    def _show_help(self, topic=None) -> None:
        if topic is None:
            ocr = getattr(self, "ocr_window", None)
            if self.current_step == 0 and ocr is not None and ocr.winfo_exists():
                topic = "ocr"
            else:
                topic = ("artwork", "toolpath", "export", "playback")[self.current_step]
        open_help(self, topic)

    def _show_workflow_guide(self) -> None:
        self._show_help("start")

    def _stepbar(self) -> None:
        bar = ttk.Frame(self, style="Card.TFrame")
        bar.pack(fill="x", padx=10, pady=8)
        self.step_labels: List[ttk.Label] = []
        for i, name in enumerate(STEP_NAMES):
            lbl = ttk.Label(bar, text=name, style="Step.TLabel", cursor="hand2")
            lbl.pack(side="left", padx=(0, 2))
            lbl.bind("<Button-1>", lambda e, idx=i: self._try_goto_step(idx))
            self.step_labels.append(lbl)
            if i < len(STEP_NAMES) - 1:
                ttk.Label(bar, text="\u2192", style="Muted.TLabel").pack(side="left")

        ttk.Label(bar, text="Job profile", style="Muted.TLabel").pack(side="right", padx=(0, 4))
        self.cb_job_profile = ttk.Combobox(bar, width=16, state="readonly")
        self.cb_job_profile.pack(side="right", padx=(0, 12))
        self.cb_job_profile.bind("<<ComboboxSelected>>", self._on_job_profile_pick)
        self._sync_job_profiles()

    def _refresh_stepbar(self) -> None:
        # The unified Notebook UI no longer creates the legacy step bar.
        # Keep this method as a compatibility no-op because invalidation and
        # older profile callbacks may still call it.
        labels = getattr(self, "step_labels", None)
        if not labels:
            return
        for i, lbl in enumerate(labels):
            if i == self.current_step:
                lbl.configure(style="StepActive.TLabel")
            elif i <= self.max_step_reached:
                lbl.configure(style="StepDone.TLabel")
            else:
                lbl.configure(style="Step.TLabel")

    def _navbar(self) -> None:
        bar = ttk.Frame(self, style="Card.TFrame")
        bar.pack(fill="x", padx=10, pady=(0, 6))
        self.btn_back = ttk.Button(bar, text="\u2190 Back", command=self.prev_step)
        self.btn_back.pack(side="left")
        self.btn_next = ttk.Button(bar, text="Next \u2192", style="Accent.TButton",
                                   command=self.next_step)
        self.btn_next.pack(side="right")

    def _statusbar(self) -> None:
        bar = ttk.Frame(self, style="Card.TFrame")
        bar.pack(fill="x", padx=10, pady=(0, 8))
        self.lbl_status = ttk.Label(bar, text="", style="Muted.TLabel",
                                    wraplength=1400, justify="left")
        self.lbl_status.pack(side="left")

    def _status(self, msg: str, colour: str = MUTED) -> None:
        self.lbl_status.configure(text=msg, foreground=colour)

    # ============================================================ step navigation
    def _try_goto_step(self, idx: int) -> None:
        self._goto_step(idx)

    def _goto_step(self, idx: int) -> None:
        idx=max(0,min(3,idx))
        if not self._workspace_step_available(idx):
            self._status(self._workspace_step_reason(idx),WARN)
            return
        self.current_step=idx
        self.workspace.select(idx)
        self._on_workspace_tab()

    def next_step(self) -> None:
        self._goto_step(min(3,self.current_step+1))

    def prev_step(self) -> None:
        self._goto_step(max(0,self.current_step-1))

    def _invalidate_from(self, step: int) -> None:
        """Something upstream changed; drop everything computed after it."""
        if step <= 0:
            self.deviation_overlay = None
            self.contour_infos = []
            self.geo_report = None
            self.contour_fit_contours=[]
            self.contour_fit_report={}
            self.contour_fit_ready=False
            self.geometry_fit_ready=False
            self.artwork_approved=False
        if step <= 1:
            self.toolpath = None
            self.toolpath_report = None
        if step <= 2:
            self.export_files = {}
        self._sync_workspace_steps()
        self.max_step_reached = min(self.max_step_reached, step)
        self._refresh_stepbar()

    # ============================================================ STEP 1: import & design
    def _preview_menu(self, parent, label):
        button = ttk.Menubutton(parent, text=label)
        menu = tk.Menu(button, tearoff=False)
        button.configure(menu=menu)
        button.pack(side="right", padx=4)
        return menu

    def _build_step1(self) -> None:
        f = ttk.Frame(self.step_host, style="Card.TFrame")
        self.f_step1 = f

        left = ttk.Frame(f, style="Card.TFrame")
        left.pack(side="left", fill="both", expand=True)
        head = ttk.Frame(left, style="Card.TFrame")
        head.pack(fill="x", pady=(0, 4))
        ttk.Label(head, text="Artwork preview", style="Head.TLabel").pack(side="left")
        self.geometry_preview_mode=tk.StringVar(value="fitted")
        self.geo_show_source=tk.BooleanVar(value=False); self.geo_show_boundaries=tk.BooleanVar(value=False); self.geo_show_corners=tk.BooleanVar(value=False)
        self.geo_show_types={k:tk.BooleanVar(value=True) for k in ("LIN","CIRC","SPL")}
        self.btn_refresh_fit=ttk.Button(head,text="Refresh geometry",
                                        command=self._run_pending_refresh)
        self.btn_refresh_fit.pack(side="right",padx=6)
        self.btn_refresh_fit.state(["disabled"])
        ttk.Checkbutton(head, text="Auto refresh", variable=self.auto_refresh,
                        command=self._on_auto_refresh_changed).pack(side="right", padx=6)

        views = ttk.Frame(left, style="Card.TFrame")
        views.pack(fill="x", pady=(0, 4))
        ttk.Label(views, text="Compare", style="Muted.TLabel").pack(side="left", padx=(0, 8))
        self.geometry_preview_buttons={}
        for value,label in (("raw","Raw source"),("processed","Cleaned"),
                            ("contour_fit","Contour fit"),("fitted","Fitted primitives")):
            button=ttk.Radiobutton(views,text=label,value=value,
                                   variable=self.geometry_preview_mode,
                                   command=self.redraw_step1)
            self.geometry_preview_buttons[value]=button
            button.pack(side="left",padx=5)
        layers = self._preview_menu(views, "Layers")
        self.deviation_overlay = None
        self.preview_timings = {}
        layers.add_command(label="Inspect deviation…", command=self._inspect_deviation)
        layers.add_command(label="Clear deviation overlay", command=self._clear_deviation)
        layers.add_separator()
        for label, variable in [("Raw paths", self.geo_show_source),
                                ("Linear moves (LIN)", self.geo_show_types["LIN"]),
                                ("Circular moves (CIRC)", self.geo_show_types["CIRC"]),
                                ("Spline moves (SPL)", self.geo_show_types["SPL"]),
                                ("Fit points", self.geo_show_boundaries),
                                ("Corners", self.geo_show_corners)]:
            layers.add_checkbutton(label=label, variable=variable, command=self.redraw_step1)
        overlay_bar=ttk.Frame(left);overlay_bar.pack(fill="x",pady=3)
        self.overlay_bar=overlay_bar
        self.overlay_enabled=tk.BooleanVar(value=True)
        self.overlay_opacity=tk.DoubleVar(value=.20)
        self.overlay_opacity_text=tk.StringVar(value="20%")
        self.original_image=None;self.original_photo=None;self._overlay_cache=None
        self._source_display_cache_key=None;self._source_display_image=None
        self.source_preview_contours=[]
        self.source_preview_message=""
        self.source_preview_photo=None
        self._source_preview_cache=None
        self.source_preview_unit_scale=1.0
        self._staged_preview_world_contours=[]
        self._staged_preview_bounds=None
        self._staged_preview_pixel_transform=None
        self._staged_preview_settings_signature=None
        ttk.Checkbutton(overlay_bar,text="Photo overlay",variable=self.overlay_enabled,command=self.redraw_step1).pack(side="left")
        ttk.Label(overlay_bar,text="Opacity").pack(side="left",padx=8)
        ttk.Scale(overlay_bar,from_=0,to=1,variable=self.overlay_opacity,
                  command=self._on_overlay_opacity_changed,length=150).pack(side="left")
        ttk.Label(overlay_bar,textvariable=self.overlay_opacity_text,
                  style="Muted.TLabel",width=4).pack(side="left",padx=(4,0))
        self.canvas1 = tk.Canvas(left, bg="#171a20", highlightthickness=1,
                                 highlightbackground=GRID, highlightcolor=ACCENT,
                                 takefocus=True)
        self.canvas1.pack(fill="both", expand=True)
        self.empty_artwork_button = ttk.Button(self.canvas1, text="Choose artwork…",
                                               style="Accent.TButton", command=self.open_file)
        self._bind_canvas(self.canvas1, self.redraw_step1)
        self.canvas1.bind("<Shift-ButtonPress-1>",self._text_region_start)
        self.canvas1.bind("<Shift-B1-Motion>",self._text_region_drag)
        self.canvas1.bind("<Shift-ButtonRelease-1>",self._text_region_end)
        self._build_view_toolbar(left, self.canvas1, self.redraw_step1)

        self.lbl_geo1 = ttk.Label(left, text="No artwork loaded.", style="Head.TLabel",
                                  wraplength=900, justify="left")
        self.lbl_geo1.pack(anchor="w", pady=(6, 0))
        self.lbl_geo_detail = ttk.Label(
            left,text="Define geometry and import settings, select artwork, then run the workflow.",
            style="Muted.TLabel",wraplength=900,justify="left")
        self.lbl_geo_detail.pack(anchor="w",pady=(2,0))

        def wrap_artwork_summary(event):
            width=max(160,event.width-12)
            for label in (self.lbl_geo1,self.lbl_geo_detail):
                if int(label.cget("wraplength"))!=width:
                    label.configure(wraplength=width)
        left.bind("<Configure>",wrap_artwork_summary,add="+")

        side = ttk.Frame(f, style="Card.TFrame", width=420)
        self.artwork_sidebar=side
        side.pack(side="right", fill="y", padx=(10, 0), before=left)
        side.pack_propagate(False)

        top=ttk.Frame(side,style="Card.TFrame"); top.pack(fill="x",pady=(0,6))
        ttk.Label(top,text="Artwork setup",style="Head.TLabel").pack(side="left")
        self.lbl_preview_state=ttk.Label(top,text="No artwork selected",foreground=MUTED); self.lbl_preview_state.pack(side="right")
        self.source_stage_nav=ttk.Frame(side,style="Card.TFrame")
        self.lbl_source_stage=ttk.Label(self.source_stage_nav,text="",style="Head.TLabel")
        self.lbl_source_stage.pack(side="left",fill="x",expand=True)
        self.btn_source_stage_back=ttk.Button(
            self.source_stage_nav,text="← Previous",command=self._source_stage_back)
        self.btn_source_stage_back.pack(side="right")
        self.source_stage_nav.pack(fill="x",pady=(0,5))
        # The artwork workflow is a wizard page stack, not a nested tab set.
        # Only the current required stage is shown; the stage header and action
        # footer provide the navigation and completion cues.
        self.settings1_stage_host=ttk.Frame(side,style="Card.TFrame")
        self.settings1_tabs={}
        self.settings1_pages={}
        self.settings1_scrolls={}
        for name in ("Setup","Contour","Fitting"):
            outer=ScrollableFrame(self.settings1_stage_host,background=PANEL,padding=8)
            self.settings1_pages[name]=outer
            self.settings1_scrolls[name]=outer
            self.settings1_tabs[name]=outer.content
        import_footer=ttk.Frame(side,style="Card.TFrame")
        import_footer.pack(side="bottom",fill="x",pady=(6,0))
        self.lbl_import_help=ttk.Label(
            import_footer,text="Select a file, finish all import settings, then run the workflow.",
            style="Muted.TLabel",wraplength=390,justify="left")
        self.lbl_source_selection=ttk.Label(import_footer,text="No artwork selected.",
                                            style="Muted.TLabel",wraplength=390)
        self.lbl_source_selection.pack(anchor="w",pady=(0,4))
        self.btn_choose_artwork=ttk.Button(import_footer,command=self.open_file)
        self.btn_choose_artwork.pack(fill="x",pady=(0,4))
        self.btn_run_import=ttk.Button(import_footer,style="Accent.TButton",
                                       command=self.run_selected_import)
        self.btn_run_import.pack(fill="x",pady=(0,4))
        add_tooltip(self.btn_run_import, lambda: self.lbl_import_help.cget("text"))
        self.btn_fit_contours=ttk.Button(import_footer,command=self.fit_selected_contours)
        self.btn_fit_contours.pack(fill="x",pady=(0,4))
        self.btn_fit_geometry=ttk.Button(import_footer,style="Accent.TButton",
                                         command=self.fit_selected_geometry)
        self.btn_fit_geometry.pack(fill="x")
        self.btn_continue_toolpath=ttk.Button(
            import_footer,style="Accent.TButton",text="Continue to toolpath",
            command=self.continue_to_toolpath)
        self.btn_continue_toolpath.pack(fill="x")
        self.settings1_stage_host.pack(fill="both",expand=True)
        self._rebuild_settings1()
        self._sync_source_actions()
        self._sync_overlay_controls()

    def _source_matches_workflow(self,path: Optional[Path]) -> bool:
        if path is None:
            return False
        from image_trace import RASTER_EXTENSIONS
        is_image=path.suffix.lower() in RASTER_EXTENSIONS
        return is_image == (self.workflow.get()==IMAGE)

    def _source_workflow_stages(self):
        """Return the pages required after the shared artwork import page."""
        if self.workflow.get()==IMAGE:
            return (("Setup","Common import"),
                    ("Contour","Fit contours"),
                    ("Fitting","Fit robot geometry"))
        if self.workflow.get()==LOW_VECTOR:
            return (("Setup","Common import"),
                    ("Fitting","Fit robot geometry"))
        return (("Setup","Common import"),
                ("Fitting","Review direct paths"))

    def _show_source_stage(self,index:int) -> None:
        if not hasattr(self,"settings1_stage_host"):
            return
        stages=self._source_workflow_stages()
        if index>0 and (self.result is None or self.processing_pending):
            index=0
        if self.workflow.get()==IMAGE and index>=2 and not self.contour_fit_ready:
            index=1
        index=max(0,min(len(stages)-1,int(index)))
        self.source_stage_index=index
        name,title=stages[index]
        target=self.settings1_pages[name]
        # Keep only the current page mounted. This avoids a second tab strip
        # competing with the outer pipeline navigation.
        if target.winfo_manager() != "pack":
            for page in self.settings1_pages.values():
                if page is not target:
                    page.pack_forget()
            target.pack(fill="both",expand=True)
        self._sync_source_stage_nav()

    def _sync_source_stage_nav(self) -> None:
        if not hasattr(self,"source_stage_nav"):
            return
        stages=self._source_workflow_stages()
        _,title=stages[self.source_stage_index]
        self.lbl_source_stage.configure(
            text=f"Step {self.source_stage_index+1} of {len(stages)}  ·  {title}")
        self.btn_source_stage_back.state(
            ["!disabled"] if self.source_stage_index>0 else ["disabled"])
        if not self.source_stage_nav.winfo_manager():
            self.source_stage_nav.pack(fill="x",pady=(0,5),before=self.settings1_stage_host)

    def _source_stage_back(self) -> None:
        if self.source_stage_index<=0:
            return
        self._show_source_stage(self.source_stage_index-1)
        self._sync_source_actions()

    def _sync_source_actions(self) -> None:
        if not hasattr(self,"btn_choose_artwork"):
            return
        workflow=self.workflow.get()
        path=self.selected_source_path
        if path is None:
            help_text=("Choose an image or vector file. Images open the image workflow; "
                       "vectors let you choose direct paths or cleanup and fitting.")
        elif workflow==IMAGE:
            help_text=("Image selected. Set its geometry, interpretation, and colors "
                       "before tracing. The image workflow then moves through contour "
                       "fitting and robot geometry fitting.")
        elif workflow==LOW_VECTOR:
            help_text=("Vector selected · cleanup and fitting. Set geometry and import "
                       "options, import its paths, then fit robot geometry.")
        else:
            help_text=("Vector selected · direct paths. Set geometry and import options, "
                       "then import and review the supplied paths.")
        if self.source_stage_index>0:
            help_text="Run again restarts artwork processing and clears later results."
        self.lbl_import_help.configure(text=help_text)
        self.btn_choose_artwork.configure(
            text=("Change artwork..." if path is not None else
                  "Choose image or vector artwork..."))
        action=("Trace image" if workflow == IMAGE else
                "Import vector" if workflow==LOW_VECTOR else
                "Import direct vector paths")
        if path is None:
            detail="No artwork selected."
        elif not self._source_matches_workflow(path):
            detail=f"Selected: {path.name}. Choose a compatible processing method."
        elif self.processing_pending:
            detail=f"Selected: {path.name}. Review the settings, then run this workflow."
        elif self.result is not None and workflow==IMAGE and not self.contour_fit_ready:
            detail=(f"Traced: {path.name}. Review raw paths, "
                    "then fit contours before robot geometry.")
        elif self.result is not None and workflow==IMAGE and not self.geometry_fit_ready:
            detail=(f"Contours fitted: {path.name}. "
                    "Review the fitted boundary, then fit robot geometry.")
        elif self.result is not None and workflow==IMAGE:
            detail=(f"Geometry fitted: {path.name}. "
                    "Review robot motion before generating the toolpath.")
        elif self.result is not None and workflow==LOW_VECTOR and not self.geometry_fit_ready:
            detail=(f"Imported: {path.name}. Fit robot geometry "
                    "when the import settings are ready.")
        elif self.result is not None and workflow==LOW_VECTOR:
            detail=(f"Geometry fitted: {path.name}. Review the "
                    "result before setting up the toolpath.")
        elif self.result is not None and workflow==HIGH_VECTOR:
            detail=(f"Direct paths imported: {path.name}. "
                    "Review them before setting up the toolpath.")
        elif self.result is not None:
            detail=f"Imported: {path.name}. Run again after changing import settings."
        else:
            detail=f"Selected: {path.name}. Review the settings, then run this workflow."
        self.lbl_source_selection.configure(text=detail)
        self.btn_run_import.configure(
            style="Accent.TButton" if self.source_stage_index==0 else "TButton",
            text=("Choose artwork first" if path is None else
                  ("Run again: " if self.result is not None and not self.processing_pending
                   else "Run: ")+action))
        self.btn_fit_contours.configure(
            text=("Refit contours" if self.contour_fit_ready else "Fit contours"))
        self.btn_fit_geometry.configure(
            text=("Refit robot geometry" if self.geometry_fit_ready
                  else "Fit robot geometry"))
        for button in (self.btn_run_import,self.btn_fit_contours,
                       self.btn_fit_geometry,self.btn_continue_toolpath):
            button.pack_forget()
        stage=self.source_stage_index
        if stage==0:
            self.btn_run_import.pack(fill="x")
        elif workflow==IMAGE and stage==1:
            self.btn_fit_contours.pack(fill="x")
        elif (workflow==HIGH_VECTOR or
              (stage==len(self._source_workflow_stages())-1
               and self.geometry_fit_ready)):
            self.btn_continue_toolpath.pack(fill="x")
        else:
            self.btn_fit_geometry.pack(fill="x")
        if stage>0:
            self.btn_run_import.pack(fill="x",pady=(4,0))
        self.btn_run_import.state(
            ["!disabled"] if path is not None and self._source_matches_workflow(path)
            else ["disabled"])
        contour_ready=(workflow==IMAGE and self.result is not None
                       and not self.processing_pending)
        geometry_ready=(
            self.result is not None and not self.processing_pending and
            (workflow==IMAGE and self.contour_fit_ready or workflow==LOW_VECTOR))
        self.btn_fit_contours.state(["!disabled"] if contour_ready else ["disabled"])
        self.btn_fit_geometry.state(["!disabled"] if geometry_ready else ["disabled"])
        self.btn_continue_toolpath.state(
            ["!disabled"] if self.result is not None and
            not self.processing_pending and self.geometry_fit_ready
            else ["disabled"])
        if hasattr(self,"btn_refresh_fit"):
            if self.workflow.get()==IMAGE:
                self.btn_refresh_fit.configure(
                    text=("Refresh contours" if self._pending_contour_refresh
                          else "Refresh geometry"))
            if workflow==IMAGE:
                refresh_ready=(
                    self.result is not None and not self.processing_pending and
                    (self._pending_contour_refresh or
                     self._pending_refresh_stage is not None or self.geometry_fit_ready))
            else:
                refresh_ready=(
                    self.result is not None and not self.processing_pending and
                    (self.geometry_fit_ready or self._pending_refresh_stage is not None))
            self.btn_refresh_fit.state(["!disabled"] if refresh_ready else ["disabled"])
        self._sync_source_stage_nav()
        self._sync_workspace_steps()

    def continue_to_toolpath(self) -> None:
        if (self.result is None or self.processing_pending or
                not self.geometry_fit_ready):
            self._status(self._workspace_step_reason(1),WARN)
            return
        self.artwork_approved=True
        self._sync_workspace_steps()
        self._goto_step(1)

    def _load_staged_preview(self) -> None:
        self._close_ocr_tool()
        self.original_image=None
        self._source_display_cache_key=None;self._source_display_image=None
        self.source_preview_contours=[]
        self.source_preview_message=""
        self.source_preview_photo=None
        self._source_preview_cache=None
        self.source_preview_unit_scale=1.0
        self._staged_preview_world_contours=[]
        self._staged_preview_bounds=None
        self._staged_preview_pixel_transform=None
        self._staged_preview_settings_signature=None
        if self.selected_source_path is None or not self._source_matches_workflow(
                self.selected_source_path):
            self._refresh_color_layer_selector(force_detect=True)
            return
        from image_trace import RASTER_EXTENSIONS
        suffix=self.selected_source_path.suffix.lower()
        if suffix in RASTER_EXTENSIONS:
            from PIL import Image,ImageOps
            with Image.open(self.selected_source_path) as source:
                self.original_image=ImageOps.exif_transpose(source).convert("RGBA")
            if hasattr(self,"text_panel") and not self.text_overrides:
                iw,ih=self.original_image.size
                self.text_panel.region.set(f"0,0,{iw},{ih}")
            self._refresh_color_layer_selector(force_detect=True)
            self._update_staged_preview_geometry()
            return
        self._refresh_color_layer_selector(force_detect=True)
        self._refresh_staged_vector_preview_source()
        self._update_staged_preview_geometry()

    def _refresh_staged_vector_preview_source(self) -> None:
        """Read vector source paths only; do not run import or geometry stages."""
        if self.selected_source_path is None:
            return
        from image_trace import RASTER_EXTENSIONS
        suffix=self.selected_source_path.suffix.lower()
        if (suffix in RASTER_EXTENSIONS or
                not self._source_matches_workflow(self.selected_source_path)):
            return
        self.source_preview_contours=[]
        self.source_preview_unit_scale=1.0
        self.source_preview_message=""
        self._staged_preview_world_contours=[]
        self._staged_preview_bounds=None
        self._staged_preview_pixel_transform=None
        self._staged_preview_settings_signature=None
        try:
            settings=workflow_import_settings(self.cfg,self.workflow.get())
            reader=vector_io.READERS.get(suffix)
            if reader is None:
                self.source_preview_message="Preview is unavailable for this file type."
                return
            contours,warnings=reader(self.selected_source_path,settings)
            self.source_preview_contours=[list(contour) for contour in contours
                                          if len(contour)>=2]
            self.source_preview_unit_scale=float(
                getattr(settings,"_dxf_unit_scale",1.0))
            self._staged_preview_settings_signature=None
            if self.source_preview_contours:
                self.source_preview_message=(
                    f"{len(self.source_preview_contours)} source paths · preview only")
            else:
                detail=(warnings[0] if warnings else "No drawable vector paths found.")
                self.source_preview_message=f"Source preview unavailable: {detail}"
        except Exception as exc:
            self.source_preview_message=(
                f"Source preview unavailable: {type(exc).__name__}: {exc}")

    def _update_staged_preview_geometry(self) -> None:
        """Refresh source placement using import transforms, without tracing/fitting."""
        if self.selected_source_path is None or not self._source_matches_workflow(
                self.selected_source_path):
            self._staged_preview_world_contours=[]
            self._staged_preview_bounds=None
            self._staged_preview_pixel_transform=None
            return
        settings=workflow_import_settings(self.cfg,self.workflow.get())
        signature=(settings.unit_scale,settings.flip_y,settings.rotation_deg,
                   settings.mirror_x,settings.mirror_y,settings.fit_to,
                   settings.margin,settings.fit_reference,settings.origin_anchor,settings.origin_reference,settings.origin_point,settings.origin_offset,
                   settings.close_tolerance,settings.min_contour_length,
                   settings.image_width_mm)
        if signature==self._staged_preview_settings_signature:
            return
        from image_trace import RASTER_EXTENSIONS
        suffix=self.selected_source_path.suffix.lower()
        self._staged_preview_world_contours=[]
        self._staged_preview_bounds=None
        self._staged_preview_pixel_transform=None
        if self.original_image is not None and suffix in RASTER_EXTENSIONS:
            image_width,image_height=self.original_image.size
            width=float(settings.image_width_mm)
            if not math.isfinite(width) or width<=0 or image_width<=0 or image_height<=0:
                self.source_preview_message="Photo preview needs a positive image width."
                self._staged_preview_settings_signature=signature
                return
            height=width*image_height/image_width
            frame=[(-width/2,-height/2),(width/2,-height/2),
                   (width/2,height/2),(-width/2,height/2)]
            try:
                transformed=vector_io.transform_preview_contours(
                    [frame],settings,apply_import_filters=False)
            except Exception as exc:
                self.source_preview_message=(
                    f"Photo preview unavailable: {type(exc).__name__}: {exc}")
                self._staged_preview_settings_signature=signature
                return
            if transformed:
                self._staged_preview_world_contours=transformed
                # The source bitmap's pixel-to-world map uses the transformed
                # frame corners, so flips, rotation, fit and placement match
                # the vector import preview exactly.
                top_left,top_right,_,bottom_left=transformed[0]
                a=(top_right[0]-top_left[0])/image_width
                b=(top_right[1]-top_left[1])/image_width
                c=(bottom_left[0]-top_left[0])/image_height
                d=(bottom_left[1]-top_left[1])/image_height
                self._staged_preview_pixel_transform=(a,b,c,d,*top_left)
                self._staged_preview_world_contours[0]=(
                    self._staged_preview_world_contours[0]+
                    [self._staged_preview_world_contours[0][0]])
                self._staged_preview_bounds=vector_io.bounds_of(
                    self._staged_preview_world_contours)
            self.source_preview_message=(
                "Photo frame follows the current size, placement and orientation. "
                "Tracing settings apply on Run, and traced artwork bounds can differ "
                "from the full photo frame.")
        elif self.source_preview_contours:
            try:
                self._staged_preview_world_contours=vector_io.transform_preview_contours(
                    self.source_preview_contours,settings,
                    source_scale=self.source_preview_unit_scale,
                    apply_import_filters=True)
                if self._staged_preview_world_contours:
                    self._staged_preview_bounds=vector_io.bounds_of(
                        self._staged_preview_world_contours)
                    x0,y0,x1,y1=self._staged_preview_bounds
                    self.source_preview_message=(
                        f"{len(self._staged_preview_world_contours)} source paths · "
                        f"{x1-x0:.2f} × {y1-y0:.2f} mm · import preview only")
                else:
                    self.source_preview_message=(
                        "No source paths remain after the current import length filter.")
            except Exception as exc:
                self.source_preview_message=(
                    f"Source preview unavailable: {type(exc).__name__}: {exc}")
        self._staged_preview_settings_signature=signature

    def _discard_processed_artwork(self) -> None:
        if self._geometry_after_id is not None:
            self.after_cancel(self._geometry_after_id)
            self._geometry_after_id=None
        self._pending_refresh_stage=None
        self._refresh_rebuild_toolpath=False
        self._refresh_rebuild_export=False
        self.result=None
        self.raw_contours=[]
        self.contour_fit_contours=[]
        self.contour_fit_report={}
        self.contour_fit_ready=False
        self.geometry_fit_ready=False
        self._pending_contour_refresh=False
        self.source_stage_index=0
        self.reversed_contour_ids=set()
        self.contour_order_ids=[]
        self.contour_enabled_by_id={}
        self.contour_infos=[]
        self.geo_report=None
        self.enabled=[]
        self.original_image=None
        self._source_display_cache_key=None;self._source_display_image=None
        self.source_preview_contours=[]
        self.source_preview_message=""
        self.source_preview_photo=None
        self._source_preview_cache=None
        self.source_preview_unit_scale=1.0
        self._staged_preview_world_contours=[]
        self._staged_preview_bounds=None
        self._staged_preview_pixel_transform=None
        self._staged_preview_settings_signature=None
        self._overlay_cache=None
        if hasattr(self,"text_panel"):
            self.text_panel.preview_loops=[]
        self._invalidate_from(0)
        self._show_source_stage(0)
        self._sync_overlay_controls()
        self._sync_source_actions()
        self.redraw_step1()
        self.redraw_step2()

    def _mark_workflow_pending(self,reason: str,setting_key: Optional[str]=None) -> None:
        if self.result is not None and self.selected_source_path is None:
            self.selected_source_path=Path(self.result.source)
        if self.selected_source_path is None:
            self._status(f"{reason}. Choose artwork when the setup is ready.",MUTED)
            return
        if self._geometry_after_id is not None:
            self.after_cancel(self._geometry_after_id)
            self._geometry_after_id=None
        self._pending_refresh_stage=None
        self._refresh_rebuild_toolpath=False
        self._refresh_rebuild_export=False
        self.processing_pending=True
        self._pending_contour_refresh=False
        self.source_stage_index=0
        if setting_key in (None,"import.curve_tolerance_mm"):
            self._refresh_staged_vector_preview_source()
        if str(setting_key or "").startswith("image."):
            self._refresh_color_layer_selector(
                force_detect=setting_key in (
                    "image.mode","image.background","image.palette_colors",
                    "image.min_color_percent"))
            self._source_display_cache_key=None
        self._update_staged_preview_geometry()
        self._invalidate_from(0)
        self._show_source_stage(0)
        if hasattr(self,"lbl_preview_state"):
            self.lbl_preview_state.configure(text="Workflow run required",foreground=WARN)
        if hasattr(self,"btn_refresh_fit"):
            self.btn_refresh_fit.state(["disabled"])
        if hasattr(self,"lbl_geo1"):
            self.lbl_geo1.configure(text="Settings changed; previous geometry is stale.",foreground=WARN)
            self.lbl_geo_detail.configure(text="Run the selected workflow to apply the staged import and geometry settings.")
        self._sync_source_actions()
        self.redraw_step1()
        self._status(f"{reason}. Finish import settings, then run the selected workflow.",WARN)

    def _sync_overlay_controls(self) -> None:
        if not hasattr(self,"overlay_bar"):
            return
        result=getattr(self,"result",None)
        has_image=(self.workflow.get()==IMAGE and self.original_image is not None
                   and result is not None and not self.processing_pending
                   and bool(result.pixel_transform))
        if has_image:
            if not self.overlay_bar.winfo_manager():
                self.overlay_bar.pack(fill="x",pady=3,before=self.canvas1)
        else:
            self.overlay_bar.pack_forget()

    def _on_overlay_opacity_changed(self,value) -> None:
        opacity=max(0.0,min(1.0,float(value)))
        self.overlay_opacity_text.set(f"{round(opacity*100):d}%")
        self.redraw_step1()

    def _section(self,parent,title,keys):
        box=ttk.LabelFrame(parent,text=title,padding=6); box.pack(fill="x",pady=(0,8))
        for key in keys:
            setting=SCHEMA_BY_KEY.get(key)
            if setting is None: continue
            if key=="import.origin_anchor": self._origin_picker(box,setting)
            else: self._field(box,setting,on_change=self._on_design_setting_changed)
        return box

    def _register_settings_anchor(self, token, widget) -> None:
        widget._settings_anchor = token
        self._settings_anchors[token] = widget

    def _capture_settings_view(self, key=None):
        """Remember the current artwork viewport and any focused control."""
        if not hasattr(self, "settings1_pages"):
            return None
        active = next((name for name, page in self.settings1_pages.items()
                       if page.winfo_manager() == "pack"), None)
        if active is None:
            return None
        panel = self.settings1_scrolls[active]
        focused = self.focus_get()
        focus_token = getattr(focused, "_settings_anchor", None)
        if focused is None or not panel._owns_event(focused):
            focus_token = None
        def visible_offset(token):
            anchor = self._settings_anchors.get(token)
            if (anchor is not None and panel._owns_event(anchor)
                    and anchor.winfo_exists() and anchor.winfo_ismapped()):
                relative = anchor.winfo_rooty() - panel.canvas.winfo_rooty()
                if -anchor.winfo_height() < relative < panel.canvas.winfo_height():
                    return relative
            return None
        offset = visible_offset(focus_token) if focus_token is not None else None
        if offset is not None:
            token = focus_token
        else:
            focus_token = None
            token = ("setting", key) if key is not None else None
            offset = visible_offset(token)
        return (active, panel.view_position(), token, offset, focus_token)

    def _restore_settings_view(self, snapshot) -> None:
        if snapshot is None:
            return
        active, position, token, offset, focus_token = snapshot
        panel = self.settings1_scrolls[active]
        if panel.winfo_manager() != "pack":
            return
        widget = self._settings_anchors.get(token)
        anchor = ((widget, offset) if widget is not None and offset is not None
                  and panel._owns_event(widget) else None)
        restore_focus = None
        if focus_token is not None:
            replacement = self._settings_anchors.get(focus_token)
            if replacement is not None and panel._owns_event(replacement):
                def restore_focus():
                    try:
                        if (replacement.winfo_exists() and replacement.winfo_ismapped()
                                and self.focus_get() in (None, self)):
                            replacement.focus_set()
                    except tk.TclError:
                        pass
        panel.restore_view(position, anchor=anchor, on_restored=restore_focus)

    def _rebuild_settings1(self) -> None:
        if self._rebuilding_settings: return
        view=self._capture_settings_view()
        self._rebuilding_settings=True
        try:
            # These widgets are rebuilt when the source workflow changes. Drop
            # references to the old children so later stages cannot update
            # destroyed Tk widgets from the previous workflow.
            self._close_ocr_tool()
            if hasattr(self,"lbl_corner_count"):
                del self.lbl_corner_count
            self._field_variables.clear()
            self._field_commit_callbacks.clear()
            self._settings_anchors.clear()
            for host in self.settings1_tabs.values():
                for w in host.winfo_children(): w.destroy()
            setup=self.settings1_tabs["Setup"]
            workflow=self.workflow.get()
            from image_trace import RASTER_EXTENSIONS
            source_selected=self.selected_source_path is not None
            source_is_image=(source_selected and
                             self.selected_source_path.suffix.lower() in RASTER_EXTENSIONS)
            if hasattr(self,"btn_choose_artwork"):
                self.btn_choose_artwork.configure(text=(
                    "Change artwork..." if source_selected else
                    "Choose image or vector artwork..."))
            if hasattr(self,"btn_run_import"):
                action=("Trace image" if source_is_image else
                        "Import vector" if workflow==LOW_VECTOR else
                        "Import direct paths")
                self.btn_run_import.configure(text=action)
            for value,button in self.geometry_preview_buttons.items():
                button.pack_forget()
            if workflow==IMAGE:
                preview_items=(("raw","Raw trace"),("contour_fit","Contour fit"),
                               ("fitted","Geometry fit"))
                if self.geometry_preview_mode.get()=="processed":
                    self.geometry_preview_mode.set("contour_fit")
            else:
                preview_items=(("raw","Raw source"),("processed","Cleaned"),
                               ("fitted","Fitted primitives"))
                if self.geometry_preview_mode.get()=="contour_fit":
                    self.geometry_preview_mode.set("fitted")
            for value,label in preview_items:
                self.geometry_preview_buttons[value].configure(text=label)
                self.geometry_preview_buttons[value].pack(side="left",padx=5)

            ttk.Label(setup,text="Import artwork and define geometry",style="Head.TLabel").pack(anchor="w",pady=(4,2))

            workflow_bar=ttk.LabelFrame(setup,text="Processing method",padding=6)
            workflow_bar.pack(fill="x",pady=(0,8))
            if not source_selected:
                ttk.Label(
                    workflow_bar,
                    text="Choose artwork to select the image workflow or a vector method.",
                    style="Muted.TLabel",wraplength=340,justify="left").pack(anchor="w")
            elif source_is_image:
                ttk.Label(
                    workflow_bar,text="Image detected  ·  Trace raster image",
                    style="Head.TLabel").pack(anchor="w")
            else:
                ttk.Label(
                    workflow_bar,text="Vector detected. Choose a vector method:",
                    style="Muted.TLabel").pack(anchor="w",pady=(0,3))
                for value in (HIGH_VECTOR,LOW_VECTOR):
                    button=ttk.Radiobutton(
                        workflow_bar,text=WORKFLOW_LABELS[value],value=value,
                        variable=self.workflow,command=self._on_workflow_changed
                    )
                    button.pack(anchor="w")
                    add_tooltip(button,WORKFLOW_HELP[value])
                    self._register_settings_anchor(("workflow",value),button)

            size_keys=["import.fit_enabled"]
            if self.cfg["import.fit_enabled"]:
                size_keys.extend(("import.fit_reference","import.fit_width_mm","import.fit_height_mm"))
            elif source_is_image:
                size_keys.append("image.width_mm")
            self._section(setup,"Size",size_keys)
            self._section(setup,"Orientation",("import.rotation_deg","import.mirror_x","import.mirror_y"))

            ttk.Label(setup,text="Import parameters",style="Head.TLabel").pack(anchor="w",pady=(6,2))
            import_keys=["import.unit_scale","import.flip_y"]
            if not source_is_image:
                import_keys.append("import.close_tolerance_mm")
            if source_selected and workflow == LOW_VECTOR:
                import_keys.insert(2,"import.curve_tolerance_mm")
                import_keys.append("import.min_contour_length_mm")
            if self.cfg["import.fit_enabled"]:
                import_keys.append("import.margin_mm")
            self._section(setup,"Source interpretation",import_keys)

            if source_is_image:
                ttk.Label(setup,text="Image tracing parameters",style="Head.TLabel").pack(anchor="w",pady=(2,4))
                mode=self.cfg["image.mode"]
                if mode=="Color layers":
                    help_text="Choose the colors to process before tracing. Boundary follows filled regions; set a color to Centerline for one path through a thick stroke."
                elif mode=="Color centerlines":
                    help_text="Color centerlines thin each selected color region to one path. Filled regions can form branches or loops; review the preview before running."
                elif mode=="Centerline":
                    help_text="Centerline thins dark image regions to single paths. Use it for monochrome line art; filled regions can form branches or loops."
                else:
                    help_text="Monochrome traces visible boundaries. Thick strokes produce a path on each edge; choose Centerline for one path through dark strokes."
                color_modes=("Color layers","Color centerlines")
                color_keys=("image.background","image.palette_colors","image.min_color_percent","image.include_colors") if mode in color_modes else ()
                interpretation=self._section(setup,"Image interpretation",("image.mode",*color_keys))
                mode_row=interpretation.winfo_children()[0]
                for widget in mode_row.winfo_children():
                    add_tooltip(widget,help_text,replace=True)
                self._add_color_layer_selector(setup)
                detail_keys=("image.blur_px","import.min_contour_length_mm")
                if mode in ("Monochrome","Centerline"):
                    detail_keys=("image.threshold",*detail_keys)
                if mode in ("Centerline","Color centerlines","Color layers"):
                    detail_keys+= ("image.centerline_min_spur_mm",)
                self._section(setup,"Trace detail",detail_keys)
                self._advanced_settings(
                    setup,"Advanced import settings",
                    [("Import handling",("import.close_tolerance_mm",))])
                contour=self.settings1_tabs["Contour"]
                ttk.Label(contour,text="2. Fit traced contours",style="Head.TLabel").pack(anchor="w",pady=(4,6))
                add_tooltip(self.btn_fit_contours,"Clean the traced boundary within the contour-shift limit. Compare Raw trace and Contour fit before fitting robot geometry.",replace=True)
                self._section(contour,"Contour cleanup",("image.contour_fit_enabled",))
                contour_fit_keys=()
                if self.cfg["image.contour_fit_enabled"]:
                    contour_fit_keys+=("image.contour_fit_shift_mm",
                                       "image.contour_fit_window_mm")
                self._advanced_settings(
                    contour,"Advanced contour-fit settings",
                    [("Contour accuracy",contour_fit_keys)] if contour_fit_keys else [])
            elif source_selected and not source_is_image and workflow == HIGH_VECTOR:
                ttk.Label(setup,text="SVG color layers",style="Head.TLabel").pack(anchor="w",pady=(2,4))
                self._section(setup,"SVG color layers",("import.svg_color_merge_delta_e",))

            if workflow != HIGH_VECTOR:
                fit=self.settings1_tabs["Fitting"]
                ttk.Label(fit,text=("3. Fit robot geometry" if workflow==IMAGE else "2. Fit robot geometry"),style="Head.TLabel").pack(anchor="w",pady=(4,6))
                fit_help=("This step converts the reviewed contour into robot-ready LINE, CIRC, and SPL motion within the motion-fit error limit. The contour shape was handled in the previous step." if workflow==IMAGE else "This step cleans the imported vector paths and converts them into robot-ready motion within the geometry-fit error limit.")
                add_tooltip(self.btn_fit_geometry,fit_help,replace=True)
                self._shared_error_field(
                    fit,
                    label=("Robot geometry fit limit (mm)" if workflow==IMAGE
                           else "Total sampled shape error (mm)"),
                    helper=("This limit applies after contour fitting; the contour shift is reported separately." if workflow==IMAGE
                            else "Over-budget contours retain original LIN segments. This is a sampled check."))
                self._section(fit,"Automatic analysis",("geo.auto_fit","geo.prefer_smooth_fit"))
                self._section(fit,"Robot motion",(
                    "geo.generate_arcs","geo.generate_splines")
                    if workflow==IMAGE else ("geo.generate_arcs",))
                self._section(fit,"Motion accuracy",("geo.line_tolerance_mm","geo.reduction_tol_mm"))
                if workflow==IMAGE:
                    self.lbl_corner_count=ttk.Label(
                        fit,text="Protected corners: waiting for geometry fit",
                        style="Muted.TLabel")
                    self.lbl_corner_count.pack(anchor="w",pady=(0,6))
                    geometry_advanced=[
                        ("Corner handling",CORNER_GROUP),
                        ("Geometry cleanup policy",("geo.workflow",)),
                    ]
                    for title,keys in ADVANCED_GROUPS:
                        if title in ("Resampling","Smoothing") and self.cfg["geo.workflow"]!="Repair noisy boundaries":
                            continue
                        visible=[k for k in keys if not
                            (k=="geo.resample_step_mm" and not self.cfg["geo.enable_resample"])
                            and not (k in ("geo.smoothing_passes","geo.smoothing_strength")
                                     and not self.cfg["geo.enable_smoothing"])
                            and k not in ("geo.edge_noise_mm","geo.edge_window_mm")]
                        if title=="Geometry cleanup" and self.cfg["geo.workflow"]!="Repair noisy boundaries":
                            visible=[k for k in visible if k!="geo.min_spacing_mm"]
                        if visible:geometry_advanced.append((title,tuple(visible)))
                    if self.cfg["geo.generate_arcs"]:
                        geometry_advanced.append(("Circular motion fitting",CIRC_FITTING_GROUP[1:]))
                    if self.cfg["geo.generate_splines"]:
                        geometry_advanced.append(("Spline motion fitting",SPL_FITTING_GROUP))
                    self._advanced_settings(
                        fit,"Advanced geometry-fit settings",geometry_advanced)
                else:
                    self._section(fit,"Shape policy",("geo.workflow",))
                    if self.cfg["geo.generate_arcs"]: self._section(fit,"CIRC fitting",CIRC_FITTING_GROUP[1:])
                    if self.cfg["geo.generate_splines"]: self._section(fit,"SPL fitting",SPL_FITTING_GROUP)
                    self.lbl_corner_count=ttk.Label(
                        fit,text="Protected corners: waiting for geometry fit",
                        style="Muted.TLabel")
                    self.lbl_corner_count.pack(anchor="w",pady=(0,6))
                    geometry_advanced=[("Corner handling",CORNER_GROUP)]
                    for title,keys in ADVANCED_GROUPS:
                        if title in ("Resampling","Smoothing") and self.cfg["geo.workflow"]!="Repair noisy boundaries":
                            continue
                        visible=[k for k in keys if not
                            (k=="geo.resample_step_mm" and not self.cfg["geo.enable_resample"])
                            and not (k in ("geo.smoothing_passes","geo.smoothing_strength")
                                     and not self.cfg["geo.enable_smoothing"])
                            and not (k in ("geo.edge_noise_mm","geo.edge_window_mm")
                                     and not self.cfg["geo.edge_noise_enabled"])]
                        if title=="Geometry cleanup" and self.cfg["geo.workflow"]!="Repair noisy boundaries":
                            visible=[k for k in visible if k!="geo.min_spacing_mm"]
                        if visible:geometry_advanced.append((title,tuple(visible)))
                    self._advanced_settings(
                        fit,"Advanced geometry-fit settings",geometry_advanced)
            else:
                fit=self.settings1_tabs["Fitting"]
                add_tooltip(self.btn_fit_geometry,"Direct vector retains supplied paths. Curves are sampled at 0.0025 mm and circular runs use a fixed 0.01 mm sampled-error limit.",replace=True)
            if workflow==IMAGE:
                self._add_diagnostics(fit)
            else:
                self._add_diagnostics_and_layers(
                    self.settings1_tabs["Fitting"],setup)
            if hasattr(self,"lbl_source_selection"):
                self._sync_source_actions()
        finally: self._rebuilding_settings=False
        self._show_source_stage(self.source_stage_index)
        apply_tooltips(self.settings1_stage_host)
        self._restore_settings_view(view)

    def _shared_error_field(self,parent,*,label="Total sampled shape error (mm)",
                            helper="Over-budget contours retain original LIN segments. This is a sampled check.") -> None:
        box=ttk.LabelFrame(parent,text="Allowed shape change",padding=6)
        box.pack(fill="x",pady=(0,8))
        caption=ttk.Label(box,text=label)
        caption.pack(anchor="w")
        entry=ttk.Entry(box,textvariable=self.shared_error_mm,width=12)
        entry.pack(anchor="w")
        entry.bind("<Return>",lambda e:self._on_design_setting_changed("shared error"))
        entry.bind("<FocusOut>",lambda e:self._on_design_setting_changed("shared error"))
        add_tooltip(caption,helper)
        add_tooltip(entry,helper)

    def _advanced_settings(self,parent,title,groups) -> None:
        groups=[(label,tuple(keys)) for label,keys in groups if keys]
        if not groups:
            return
        box=ttk.Frame(parent,style="Card.TFrame")
        box.pack(fill="x",pady=(2,8))
        body=ttk.Frame(box,style="Card.TFrame")
        is_open=bool(self._advanced_settings_open.get(title,False))
        button=ttk.Button(box,command=lambda:self._toggle_advanced_settings(
            title,button,body))
        button.pack(fill="x")
        for label,keys in groups:
            self._section(body,label,keys)
        if is_open:
            body.pack(fill="x",pady=(4,0))
        button.configure(text=("▾ " if is_open else "▸ ")+title)

    def _toggle_advanced_settings(self,key,button,body) -> None:
        is_open=not bool(self._advanced_settings_open.get(key,False))
        self._advanced_settings_open[key]=is_open
        if is_open:
            body.pack(fill="x",pady=(4,0))
        else:
            body.pack_forget()
        button.configure(text=("▾ " if is_open else "▸ ")+key)

    def _add_diagnostics(self,parent) -> None:
        diagnostics=self._section(parent,"Analysis and diagnostics",())
        self.diagnostics=tk.Text(diagnostics,height=8,wrap="word",bg=FIELD,fg=FG,font=("Segoe UI",9))
        self.diagnostics.pack(fill="x")

    def _add_color_layer_selector(self,parent) -> None:
        is_image=self.workflow.get()==IMAGE
        color_mode=is_image and self.cfg["image.mode"] in (
            "Color layers","Color centerlines")
        title=("Choose colors to process" if color_mode else
               "Color selection" if is_image else "Detected color layers")
        if color_mode:
            help_text=("Select the colors to trace. Clear a color to exclude it. "
                       "For each color, choose Boundary or Centerline; Centerline "
                       "keeps that color and traces one path through its region.")
        elif is_image:
            help_text=("Color filtering is available with Color layers and Color "
                       "centerlines image modes.")
        else:
            help_text="Color routing follows the selected Simple or Advanced tool setup."
        layers=self._section(parent,title,())
        self.lbl_layers=ttk.Label(layers,text="Choose an image to detect colors.",style="Muted.TLabel",wraplength=360)
        self.lbl_layers.pack(anchor="w")
        add_tooltip(self.lbl_layers,help_text)
        self.layer_buttons=ttk.Frame(layers)
        self.layer_buttons.pack(fill="x",pady=4)
        self._render_color_layer_selector()

    def _add_diagnostics_and_layers(self,parent,layer_parent=None) -> None:
        self._add_diagnostics(parent)
        self._add_color_layer_selector(layer_parent or parent)

    def _refresh_color_layer_selector(self,force_detect=False) -> None:
        image=self.original_image
        if (image is None or self.workflow.get()!=IMAGE or
                self.cfg["image.mode"] not in ("Color layers","Color centerlines")):
            self._source_color_options=[]
            self._source_color_options_error=""
            self._source_color_options_key=None
            self._render_color_layer_selector()
            return
        settings=workflow_import_settings(self.cfg,self.workflow.get())
        key=(str(self.selected_source_path or ""),id(image),image.size,
             settings.image_mode,settings.image_background,
             settings.image_palette_colors,settings.image_min_color_percent)
        if force_detect or key!=self._source_color_options_key:
            try:
                from color_trace import detect_color_layers
                self._source_color_options=detect_color_layers(image,settings)
                self._source_color_options_error=""
            except Exception as exc:
                self._source_color_options=[]
                self._source_color_options_error=(
                    f"Color detection unavailable: {type(exc).__name__}: {exc}")
            self._source_color_options_key=key
        self._render_color_layer_selector()

    def _render_color_layer_selector(self) -> None:
        if not hasattr(self,"layer_buttons") or not hasattr(self,"lbl_layers"):
            return
        if not self.layer_buttons.winfo_exists() or not self.lbl_layers.winfo_exists():
            return
        for token in tuple(self._settings_anchors):
            if token[0] == "color":
                del self._settings_anchors[token]
        for widget in self.layer_buttons.winfo_children():widget.destroy()
        self._color_choice_vars={}
        self._layer_trace_mode_vars={}
        is_image=(self.workflow.get()==IMAGE and self.cfg["image.mode"] in
                  ("Color layers","Color centerlines"))
        if self.workflow.get()==IMAGE and not is_image:
            self.lbl_layers.configure(
                text="Color selection is available in Color layers and Color centerlines modes.")
            return
        if is_image and self.original_image is None:
            self.lbl_layers.configure(text="Choose an image to detect colors.")
            return
        if is_image:
            if self._source_color_options_error:
                self.lbl_layers.configure(text=self._source_color_options_error)
                return
            options=self._source_color_options
            if not options:
                self.lbl_layers.configure(text="No processable color layers detected with the current palette settings.")
                return
            raw=str(self.cfg["image.include_colors"] or "").strip()
            chosen={value.strip().lower() for value in raw.split(",") if value.strip()}
            all_selected=not chosen
            from collections import Counter
            processed=Counter(ci.color for ci in self.contour_infos if ci.color)
            try:
                import json
                layer_modes=json.loads(self.cfg["image.layer_trace_modes"] or "{}")
                if not isinstance(layer_modes,dict):layer_modes={}
            except (TypeError,ValueError):layer_modes={}
            for option in options:
                color=option["color"]
                selected=all_selected or color in chosen
                row=ttk.Frame(self.layer_buttons);row.pack(fill="x")
                tk.Label(row,text="  ",bg=color).pack(side="left",padx=3)
                var=tk.BooleanVar(value=selected)
                self._color_choice_vars[color]=var
                count_text=f"{option['coverage']:.1f}% · {option['pixels']:,} px"
                if self.result is not None and not self.processing_pending:
                    count_text+=f" · {processed.get(color,0)} contours"
                color_button=ttk.Checkbutton(
                    row,text=f"{color} ({count_text})",variable=var,
                    command=lambda value=color,choice=var:
                        self._toggle_source_color(value,choice))
                color_button.pack(fill="x",anchor="w")
                add_tooltip(color_button,"Include or exclude this detected color from the image trace.")
                self._register_settings_anchor(("color",color,"select"),color_button)
                if self.cfg["image.mode"]=="Color layers":
                    mode=tk.StringVar(value=("Centerline" if str(layer_modes.get(color,"Boundary")).lower()=="centerline" else "Boundary"))
                    self._layer_trace_mode_vars[color]=mode
                    mode_row=ttk.Frame(row);mode_row.pack(fill="x",padx=(24,0),pady=(1,3))
                    ttk.Label(mode_row,text="Trace as:",style="Muted.TLabel").pack(side="left")
                    combo=ttk.Combobox(mode_row,textvariable=mode,
                        values=("Boundary","Centerline"),state="readonly",width=10)
                    combo.pack(side="right",padx=(4,0))
                    add_tooltip(combo,"Boundary follows the color region's edges; Centerline traces through the middle of a stroke.")
                    self._register_settings_anchor(("color",color,"mode"),combo)
                    combo.bind("<<ComboboxSelected>>",
                        lambda _event,value=color,choice=mode:
                            self._set_color_layer_trace_mode(value,choice))
            ttk.Button(self.layer_buttons,text="Select all colors",
                       command=lambda:self._set_source_color_filter("")).pack(anchor="w",pady=(4,0))
            selected_count=sum(var.get() for var in self._color_choice_vars.values())
            if selected_count==len(options):
                self.lbl_layers.configure(text=f"All {len(options)} detected colors selected. Photo preview reflects the selection.")
            elif selected_count:
                self.lbl_layers.configure(text=f"{selected_count} of {len(options)} detected colors selected. Photo preview reflects the selection.")
            else:
                self.lbl_layers.configure(
                    text=("No detected colors match the manual hex filter. Select all colors or edit the filter."
                          if chosen else "Select at least one color to trace."))
            return

        from collections import Counter
        colors=Counter(ci.color for ci in self.contour_infos if ci.color)
        color_help = ("Simple tool setup uses one selected tool for all colors."
                      if self.machine.tool_library.mode == "simple" else
                      "Match each layer hex to a tool Color hex in Machine settings.")
        self.lbl_layers.configure(
            text=color_help if colors else
                 "Color selection is available for Color layers and Color centerlines image imports.")
        for color,count in colors.items():
            row=ttk.Frame(self.layer_buttons);row.pack(fill="x")
            try:tk.Label(row,text="  ",bg=color).pack(side="left",padx=3)
            except tk.TclError:pass
            ttk.Label(row,text=f"{color} ({count} contours)").pack(side="left")

    def _toggle_source_color(self,color,var) -> None:
        selected=[value for value,choice in self._color_choice_vars.items()
                  if choice.get()]
        if not selected:
            var.set(True)
            self.lbl_layers.configure(text="Select at least one color to trace.")
            return
        self._set_source_color_filter(
            "" if len(selected)==len(self._source_color_options)
            else ",".join(selected))

    def _set_color_layer_trace_mode(self,color,var) -> None:
        import json
        try:
            modes=json.loads(self.cfg["image.layer_trace_modes"] or "{}")
            if not isinstance(modes,dict):modes={}
        except (TypeError,ValueError):modes={}
        if var.get()=="Boundary":modes.pop(color,None)
        else:modes[color]="Centerline"
        value=json.dumps(modes,sort_keys=True,separators=(",",":"))
        self.cfg["image.layer_trace_modes"]=value
        if "image.layer_trace_modes" in self.vars:
            self.vars["image.layer_trace_modes"].set(value)
        self._on_design_setting_changed("image.layer_trace_modes")

    def _set_source_color_filter(self,value) -> None:
        self.cfg["image.include_colors"]=value
        if "image.include_colors" in self.vars:
            self.vars["image.include_colors"].set(value)
        self._source_display_cache_key=None
        self._on_design_setting_changed("image.include_colors")

    def _on_workflow_changed(self) -> None:
        if self.workflow.get() in (HIGH_VECTOR,LOW_VECTOR):
            self.last_vector_workflow=self.workflow.get()
        if self.result is not None and self.selected_source_path is None:
            self.selected_source_path=Path(self.result.source)
        had_processed=self.result is not None
        if had_processed:
            self._discard_processed_artwork()
        self.source_stage_index=0
        self._rebuild_settings1()
        self._update_toolpath_mode_ui()
        self.processing_pending=self.selected_source_path is not None
        self.lbl_preview_state.configure(
            text="Artwork staged; run required" if self.processing_pending else "No artwork selected",
            foreground=WARN if self.processing_pending else MUTED)
        try:
            self._load_staged_preview()
            if self._staged_preview_world_contours:
                self.fit_view()
        except Exception as exc:
            self.original_image=None
            self._source_display_cache_key=None;self._source_display_image=None
            self._status(f"Could not preview selected image: {exc}",ERR)
        self._sync_source_actions()
        self._sync_overlay_controls()
        self.redraw_step1()
        if self.selected_source_path is None:
            self._status("Choose an image or vector file first. Vector files offer two processing methods.",MUTED)
        elif self._source_matches_workflow(self.selected_source_path):
            if self.workflow.get()==IMAGE:
                self._status("Image detected. Set image options and colors, then trace when ready.",WARN)
            else:
                self._status("Vector method selected. Review the import settings, then import when ready.",WARN)
        else:
            self._status("The selected file and processing method do not match. Choose the artwork again.",WARN)

    def _update_toolpath_mode_ui(self) -> None:
        if not hasattr(self,"toolpath_options_frame"):
            return
        direct=self.workflow.get()==HIGH_VECTOR
        if direct:
            self.lbl_direct_toolpath.pack(anchor="w",pady=(0,8),before=self.toolpath_options_frame.winfo_children()[1])
        else:
            self.lbl_direct_toolpath.pack_forget()
        def set_controls(parent):
            for child in parent.winfo_children():
                if child is self.origin_box or child is self.marker_compensation_box or child is self.link_control:
                    continue
                if isinstance(child,(ttk.Radiobutton,ttk.Checkbutton,ttk.Entry,ttk.Combobox)):
                    child.state(["disabled"] if direct else ["!disabled"])
                set_controls(child)
        set_controls(self.toolpath_options_frame)
        self._sync_fill_options_visibility()

    def _sync_fill_options_visibility(self) -> None:
        if not hasattr(self,"fill_options_frame") or not hasattr(self,"lbl_plan"):
            return
        visible=(self.var_fill.get() and self.workflow.get()!=HIGH_VECTOR)
        if visible:
            if not self.fill_options_frame.winfo_manager():
                self.fill_options_frame.pack(fill="x",pady=(0,4),before=self.lbl_plan)
        else:
            self.fill_options_frame.pack_forget()

    def _on_fill_toggled(self) -> None:
        self._sync_fill_options_visibility()
        self._on_toolpath_option_changed()

    def _origin_picker(self,parent,setting) -> None:
        box=ttk.LabelFrame(parent,text="Artwork origin"); box.pack(fill="x",pady=6)
        var=tk.StringVar(value=str(self.cfg[setting.key])); self.vars[setting.key]=var; buttons={}
        names=(("Top left","Top center","Top right"),("Center left","Center","Center right"),("Bottom left","Bottom center","Bottom right"))
        glyph=(("NW","N","NE"),("W","C","E"),("SW","S","SE"))
        def choose(value):
            var.set(value); self.cfg[setting.key]=value; self._on_origin_setting_changed(setting.key)
            for v,b in buttons.items(): b.configure(style="Accent.TButton" if v==value else "TButton")
        for r,row in enumerate(names,1):
            for c,value in enumerate(row):
                b=ttk.Button(box,text=glyph[r-1][c],command=lambda v=value:choose(v),width=8); b.grid(row=r,column=c,padx=3,pady=3,sticky="ew"); buttons[value]=b
                add_tooltip(b, f"Anchor the {value.lower()} of the selected reference (artwork bounds or file frame). Origin offsets set its final coordinates.")
        b=ttk.Button(box,text="Keep file origin",command=lambda:choose("Keep file origin")); b.grid(row=4,column=0,columnspan=3,padx=3,pady=5,sticky="ew"); buttons["Keep file origin"]=b
        add_tooltip(b,"Keep the source file's coordinate origin; origin offsets do not apply in this mode.")
        self._origin_buttons=buttons
        for c in range(3): box.columnconfigure(c, weight=1)
        # Set the initial visual state without firing a settings-change event
        # while the application is still constructing its widgets.
        selected = var.get()
        for value, button in buttons.items():
            button.configure(style="Accent.TButton" if value == selected else "TButton")

    def _on_origin_setting_changed(self, key: str) -> None:
        if self.result is None or self.processing_pending:
            self._status("Origin setting saved; it will apply when the artwork is processed.", OK)
            return
        self._reposition_existing()

    def _begin_origin_pick(self) -> None:
        if not self.contour_infos:
            self._status("Fit the artwork before picking a point.", WARN)
            return
        self._picking_origin=True
        self._status("Click a line in the preview to place the origin; drag to pan.", OK)

    def _pick_origin_at(self, event) -> None:
        wx,wy=self._to_world(event.x,event.y)
        best=None
        for info in self.contour_infos:
            points=info.points
            for a,b in zip(points,points[1:]):
                dx,dy=b[0]-a[0],b[1]-a[1]
                denom=dx*dx+dy*dy
                t=max(0.0,min(1.0,((wx-a[0])*dx+(wy-a[1])*dy)/denom)) if denom else 0.0
                point=(a[0]+t*dx,a[1]+t*dy)
                distance=math.hypot(wx-point[0],wy-point[1])
                if best is None or distance < best[0]: best=(distance,point)
        if best is None or best[0] > 10.0/self.zoom:
            self._status("Click closer to a geometry line to set the origin.", WARN)
            return
        self._picking_origin=False
        x,y=best[1]; sx,sy=self.result.placement_shift
        self.cfg["import.origin_point_x_mm"]=x-sx
        self.cfg["import.origin_point_y_mm"]=y-sy
        self.cfg["import.origin_anchor"]="Selected point"
        if "import.origin_anchor" in self.vars: self.vars["import.origin_anchor"].set("Selected point")
        for button in self._origin_buttons.values(): button.configure(style="TButton")
        self._on_origin_setting_changed("import.origin_anchor")

    def _on_design_setting_changed(self,key:str) -> None:
        if self._rebuilding_settings:return
        view=self._capture_settings_view(key)
        try:
            self._apply_design_setting_changed(key)
        finally:
            self._restore_settings_view(view)

    def _apply_design_setting_changed(self,key:str) -> None:
        if key in CONDITIONAL_KEYS:self._rebuild_settings1()
        if key in ("image.contour_fit_enabled","image.contour_fit_shift_mm",
                   "image.contour_fit_window_mm"):
            self._queue_image_contour_refresh()
            return
        if key.startswith(("import.","image.")):
            self._mark_workflow_pending("Import settings changed",key)
            return
        if self.processing_pending:
            self._status("Settings saved. Run the selected workflow when all setup is ready.",WARN)
            return
        if self.result is None:
            self._status("Settings saved. Choose artwork, then run the selected workflow when ready.",MUTED)
            return
        if self.workflow.get() in (IMAGE,LOW_VECTOR) and not self.geometry_fit_ready:
            self._status("Settings saved. Fit robot geometry when the imported path is ready.",OK)
            self._sync_source_actions()
            return
        # Geometry-fit settings reuse the imported contours. Import settings
        # are staged separately and run only after the user presses Run.
        stage = 1
        self.artwork_approved=False
        if self.workflow.get()==IMAGE:
            self.contour_infos=[]
            self.geo_report=None
            self.geometry_fit_ready=False
            self.geometry_preview_mode.set("contour_fit")
            self._queue_refresh(stage, invalidate_step=1)
            self._sync_source_actions()
            self.redraw_step1()
        else:
            self._queue_refresh(stage, invalidate_step=0)

    def _queue_image_contour_refresh(self) -> None:
        if self.processing_pending:
            self._status("Contour-fit settings saved. Trace the selected image, then fit contours.",WARN)
            return
        if self.result is None or self.workflow.get()!=IMAGE:
            self._status("Contour-fit settings saved. Trace an image before fitting its contours.",WARN)
            return
        if self._geometry_after_id is not None:
            self.after_cancel(self._geometry_after_id)
            self._geometry_after_id=None
        self._pending_contour_refresh=True
        self._pending_refresh_stage=None
        self._refresh_rebuild_toolpath=False
        self._refresh_rebuild_export=False
        self.contour_fit_ready=False
        self.geometry_fit_ready=False
        self.artwork_approved=False
        self.contour_infos=[]
        self.geo_report=None
        self._invalidate_from(1)
        self.geometry_preview_mode.set("raw")
        self._show_source_stage(1)
        self.lbl_preview_state.configure(text="Contour fit needs refresh",foreground=WARN)
        self._sync_source_actions()
        self.redraw_step1()
        self._status("Contour settings changed. Fit contours again, then fit robot geometry.",WARN)
        if self.auto_refresh.get():
            self._geometry_after_id=self.after(450,self._debounced_geometry_update)

    def _reposition_existing(self) -> None:
        """Apply origin changes without repeating image tracing or curve fitting."""
        from dataclasses import replace
        from color_trace import ColoredContour
        from svg_native import transform_path

        old_x,old_y=self.result.placement_shift
        bounds=(self.result.unplaced_file_bounds if self.cfg["import.origin_reference"] == "File frame"
                else self.result.unplaced_artwork_bounds)
        new_x,new_y=vector_io.origin_translation(
            bounds,self.cfg["import.origin_anchor"],
            (self.cfg["import.origin_offset_x_mm"],self.cfg["import.origin_offset_y_mm"]),
            (self.cfg["import.origin_point_x_mm"],self.cfg["import.origin_point_y_mm"]))
        dx,dy=new_x-old_x,new_y-old_y
        if abs(dx)<1e-12 and abs(dy)<1e-12:return
        def shift_point(point):return (point[0]+dx,point[1]+dy)
        translation=(1.0,0.0,0.0,1.0,dx,dy)
        self.raw_contours=[ColoredContour(
            [shift_point(p) for p in c],c.color,c.layer,
            transform_path(c.native_path,translation) if c.native_path else None,
            getattr(c,"trace_mode","boundary"))
            for c in self.raw_contours]
        self.contour_fit_contours=[ColoredContour(
            [shift_point(p) for p in c],c.color,c.layer,
            transform_path(c.native_path,translation) if c.native_path else None,
            getattr(c,"trace_mode","boundary"))
            for c in self.contour_fit_contours]
        self.result.contours=self.raw_contours
        self.result.native_paths=[c.native_path for c in self.raw_contours
                                  if c.native_path is not None]
        self.result.placement_shift=(new_x,new_y)
        if self.result.pixel_transform:
            pixel_shift=(1.0,0.0,0.0,1.0,dx,dy)
            self.result.pixel_transform=vector_io.pack_pixel_transform(
                vector_io.compose_affine(pixel_shift,vector_io.affine_matrix(
                    self.result.pixel_transform)))
        self._overlay_cache=None
        def shift_info(info):
            info.points=[shift_point(p) for p in info.points]
            info.corner_points=[shift_point(p) for p in info.corner_points]
            if info.source_curve_path is not None:
                info.source_curve_path=transform_path(
                    info.source_curve_path,translation)
            info.arcs=[replace(a,cx=a.cx+dx,cy=a.cy+dy) for a in info.arcs]
            info.primitives=[replace(p,points=[shift_point(q) for q in p.points],
                                     center=shift_point(p.center) if p.center else None,
                                     aux_point=shift_point(p.aux_point) if p.aux_point else None)
                             for p in info.primitives]
        shifted=set()
        for info in list(self.contour_infos) + ([stroke.contour for stroke in self.toolpath.strokes] if self.toolpath is not None else []):
            if id(info) not in shifted:
                shifted.add(id(info))
                shift_info(info)
        if self.export_files and self.toolpath is not None:
            self._emit_code()
        self.redraw_step1()
        self.redraw_step2()
        self.lbl_preview_state.configure(text="Preview is current",foreground=OK)
        self._status("Artwork origin moved; fitting and toolpath order reused.",OK)

    def _debounced_geometry_update(self):
        self._geometry_after_id=None
        self._run_pending_refresh()

    def _queue_refresh(self, stage: int, *, invalidate_step: int) -> None:
        if stage == 1:
            self.artwork_approved=False
        if self.processing_pending:
            self._status("Finish import settings, then run the selected workflow.",WARN)
            return
        if self.result is None:
            self._status("Choose artwork before refreshing geometry.", WARN)
            return
        if self.toolpath is not None:
            self._refresh_rebuild_toolpath = True
        if self.export_files:
            self._refresh_rebuild_export = True
        self._pending_refresh_stage = (stage if self._pending_refresh_stage is None
                                       else min(stage, self._pending_refresh_stage))
        self._invalidate_from(invalidate_step)
        self.lbl_preview_state.configure(text="Settings changed; refresh pending.",foreground=WARN)
        if self._geometry_after_id is not None:
            self.after_cancel(self._geometry_after_id)
            self._geometry_after_id = None
        if self.auto_refresh.get():
            self._geometry_after_id=self.after(450,self._debounced_geometry_update)

    def _on_auto_refresh_changed(self) -> None:
        if not self.auto_refresh.get():
            if self._geometry_after_id is not None:
                self.after_cancel(self._geometry_after_id)
                self._geometry_after_id=None
        elif self._pending_contour_refresh or self._pending_refresh_stage is not None:
            if self._geometry_after_id is not None:
                self.after_cancel(self._geometry_after_id)
            self._geometry_after_id=self.after(50,self._debounced_geometry_update)

    def _run_pending_refresh(self) -> None:
        if self.processing_pending:
            self._status("Import and geometry are waiting. Use Run in Artwork Setup when ready.",WARN)
            return
        if self._geometry_after_id is not None:
            self.after_cancel(self._geometry_after_id)
            self._geometry_after_id=None
        if self._pending_contour_refresh:
            self._fit_image_contours()
            return
        stage=self._pending_refresh_stage
        if stage is None:
            if self.result is None:
                self._status("Select artwork and run the workflow before refreshing geometry.", WARN)
            else:
                self._status("Preview is already current.", OK)
            return
        self._pending_refresh_stage=None
        radius_error=next((e for e in self.cfg.validate() if "arc radius" in e.lower()),None)
        if radius_error:
            self._pending_refresh_stage=stage
            self.lbl_preview_state.configure(text="Preview out of date",foreground=ERR)
            self._status(radius_error,ERR)
            return
        if stage == 0:
            self._reimport(recalculate=True)
        elif stage == 1:
            if not self._process_geometry():
                self._pending_refresh_stage=stage
                return
        toolpath_was_rebuilt=False
        export_was_rebuilt=False
        if self._refresh_rebuild_toolpath and self.contour_infos:
            if self._generate_toolpath_now():
                toolpath_was_rebuilt=True
                self._refresh_tool_usage()
                self.max_step_reached=max(self.max_step_reached,2)
                self.preview_mode.set("toolpath")
                self.redraw_step2()
                if self._refresh_rebuild_export:
                    self._emit_code()
                    export_was_rebuilt=True
            else:
                self._pending_refresh_stage=stage
                return
        self._refresh_rebuild_toolpath=False
        self._refresh_rebuild_export=False
        if (stage == 2 and self.current_step == 2 and self.toolpath is not None
                and not export_was_rebuilt):
            self._emit_code()
        elif stage == 2 and not toolpath_was_rebuilt:
            self._status("Toolpath settings saved. Generate a toolpath to preview them.", OK)

    def _sync_shared_error(self):
        budget=float(self.shared_error_mm.get())
        if not math.isfinite(budget) or budget<=0:
            raise ValueError("Shared error must be positive and finite")
        self.cfg["geo.total_error_mm"]=budget
        return budget

    def _shared_geometry_options(self):
        budget = self._sync_shared_error()
        return workflow_geometry_options(self.cfg,self.workflow.get(),budget)

    def _reload_with_settings(self) -> None:
        if self.result is None:
            self._status("Select artwork and run the workflow before applying settings.", WARN)
            return
        self._queue_refresh(0, invalidate_step=0)
        self._run_pending_refresh()

    def open_file(self) -> None:
        from image_trace import RASTER_EXTENSIONS
        # Keep formats visible even when optional dependencies are missing so
        # running the staged file reaches vector_io.load(), which can show its
        # specific dependency/install message instead of hiding the extension.
        raster_types=sorted(RASTER_EXTENSIONS)
        vector_types=[".svg", ".dxf", ".pdf", ".eps", ".ai"]
        avail=raster_types+vector_types
        if not avail:
            messagebox.showerror("Import unavailable","No supported formats are available for this workflow. Check optional dependencies.")
            return
        types = [("Supported artwork", " ".join(f"*{e}" for e in avail)),
                 ("Raster images", " ".join(f"*{e}" for e in raster_types)),
                 ("Vector artwork", " ".join(f"*{e}" for e in vector_types))]
        types += [(e.upper()[1:], f"*{e}") for e in avail]
        p = filedialog.askopenfilename(
            title="Choose image or vector artwork",
            filetypes=types)
        if p:
            if not self._confirm_project_replacement("changing artwork"):
                return
            self._stage_source(Path(p))

    def open_sample(self, name: str) -> None:
        path = sample_path(name)
        if not path.is_file():
            messagebox.showerror("Artwork unavailable", f"Built-in artwork could not be found: {name}")
            return
        if self._confirm_project_replacement("changing artwork"):
            self._stage_source(path)

    def _stage_source(self,path: Path) -> None:
        from image_trace import RASTER_EXTENSIONS
        raster_types=set(RASTER_EXTENSIONS)
        vector_types={".svg", ".dxf", ".pdf", ".eps", ".ai"}
        suffix=path.suffix.lower()
        if suffix not in raster_types and suffix not in vector_types:
            self._status(f"Unsupported artwork type: {path.suffix or '(no extension)'}.",ERR)
            return
        if self._text_source!=str(path):
            self.text_overrides=[]
            self._text_source=str(path)
            if hasattr(self,"text_panel"):
                self.text_panel.preview_loops=[]
        self.selected_source_path=path
        target_workflow=(IMAGE if suffix in raster_types else
                         self.last_vector_workflow)
        if self.workflow.get()!=target_workflow:
            self.workflow.set(target_workflow)
            self._on_workflow_changed()
            return
        self._discard_processed_artwork()
        self.processing_pending=True
        self.lbl_preview_state.configure(text="Artwork staged; run required",foreground=WARN)
        self._rebuild_settings1()
        try:
            self._load_staged_preview()
            if self._staged_preview_world_contours:
                self.fit_view()
        except Exception as exc:
            self.original_image=None
            self._status(f"Could not read selected artwork: {exc}",ERR)
            self._sync_source_actions()
            return
        self._sync_source_actions()
        self.redraw_step1()
        if target_workflow==IMAGE:
            self._status(f"Selected {path.name}. Image workflow is ready for setup.",OK)
        else:
            self._status(f"Selected {path.name}. Choose a vector method, then finish import settings.",OK)

    def run_selected_import(self) -> None:
        path=self.selected_source_path
        if path is None:
            self._status("Choose an artwork file before running the workflow.",WARN)
            return
        if not self._source_matches_workflow(path):
            self._status("The selected file does not match the source workflow.",ERR)
            return
        if self._geometry_after_id is not None:
            self.after_cancel(self._geometry_after_id)
            self._geometry_after_id=None
        self.processing_pending=True
        self.artwork_approved=False
        self._invalidate_from(0)
        self._sync_workspace_steps()
        self._pending_refresh_stage=None
        self._status(f"Running {WORKFLOW_LABELS.get(self.workflow.get(),self.workflow.get())} on {path.name}...",MUTED)
        try:
            loaded=self._load_for_recalculation(path)
        except Exception as exc:
            messagebox.showerror("Import failed",f"{type(exc).__name__}: {exc}")
            self._status(f"Import failed: {exc}",ERR)
            loaded=False
        if loaded:
            self.selected_source_path=path
            self.processing_pending=False
            self._show_source_stage(1)
            self._refresh_color_layer_selector()
            self._sync_source_actions()
            self.fit_view()
        else:
            # A failed rerun invalidates the earlier result; return to the
            # import controls so the user can correct settings and retry.
            self._show_source_stage(0)
            self._sync_source_actions()
            self.redraw_step1()

    def fit_selected_contours(self) -> None:
        if self.processing_pending:
            self._status("Trace the selected image after finishing its import settings.",WARN)
            return
        if self.workflow.get()!=IMAGE or self.result is None:
            self._status("Trace an image before fitting its contours.",WARN)
            return
        if self._geometry_after_id is not None:
            self.after_cancel(self._geometry_after_id)
            self._geometry_after_id=None
        self._fit_image_contours()

    def fit_selected_geometry(self) -> None:
        if self.processing_pending:
            action = "trace the image" if self.workflow.get() == IMAGE else "import the vector"
            self._status(f"Finish import settings and {action} first.",WARN)
            return
        if self.workflow.get()==IMAGE and not self.contour_fit_ready:
            self._status("Fit and review image contours before fitting robot geometry.",WARN)
            return
        if self._geometry_after_id is not None:
            self.after_cancel(self._geometry_after_id)
            self._geometry_after_id=None
        if self._pending_refresh_stage is not None:
            self._run_pending_refresh()
            self._sync_source_actions()
            return
        self._pending_contour_refresh=False
        self._pending_refresh_stage=None
        if self._process_geometry():
            self._sync_source_actions()

    def _fit_image_contours(self) -> bool:
        if self.result is None or self.workflow.get()!=IMAGE:
            self._status("Trace an image before fitting its contours.",WARN)
            return False
        try:
            from contour_fit import fit_image_contours
            enabled=bool(self.cfg["image.contour_fit_enabled"])
            shift=float(self.cfg["image.contour_fit_shift_mm"]) if enabled else 0.0
            window=float(self.cfg["image.contour_fit_window_mm"])
            contours,report=self._artwork_task(
                "Fitting image contours", f"{len(self.raw_contours):,} traced contours",
                fit_image_contours, self.raw_contours, shift, window)
        except Exception as exc:
            self._status(f"Contour fitting failed: {exc}",ERR)
            messagebox.showerror("Contour fitting failed",f"{type(exc).__name__}: {exc}")
            return False
        self.contour_fit_contours=contours
        self.contour_fit_report=report
        self.contour_fit_ready=True
        self.geometry_fit_ready=False
        self._pending_contour_refresh=False
        self._pending_refresh_stage=None
        self._refresh_rebuild_toolpath=False
        self._refresh_rebuild_export=False
        self.contour_infos=[]
        self.geo_report=None
        self._invalidate_from(1)
        self.geometry_preview_mode.set("contour_fit")
        self.lbl_preview_state.configure(text="Contour fit is current",foreground=OK)
        self.lbl_geo1.configure(
            text=f"{len(self.raw_contours)} traced contours · fit ready for review")
        self.lbl_geo_detail.configure(
            text=(f"{report.get('input_points',0):,} → {report.get('output_points',0):,} points · "
                  f"max contour shift {report.get('max_shift_mm',0.0):.4f} mm · "
                  f"{report.get('fallback_contours',0)} fallback contours kept unchanged"))
        if hasattr(self,"diagnostics"):
            self.diagnostics.delete("1.0","end")
            self.diagnostics.insert(
                "end", "Contour fit ready. Review Raw trace and Contour fit, then use "
                "Fit robot geometry to create motion primitives.\n")
            fallback_details=report.get("fallback_details",[])
            if fallback_details:
                self.diagnostics.insert(
                    "end", f"\nContours kept unchanged because both candidate paths exceeded "
                    f"the {shift:g} mm maximum shift:\n")
                for detail in fallback_details[:20]:
                    self.diagnostics.insert(
                        "end", f"  Contour {detail['contour_index']}: simplified "
                        f"{detail['simplified_shift_mm']:.4f} mm; smoothed "
                        f"{detail['smoothed_shift_mm']:.4f} mm.\n")
                if len(fallback_details)>20:
                    self.diagnostics.insert(
                        "end", f"  … {len(fallback_details)-20} more contours exceeded the limit.\n")
            self.diagnostics.insert(
                "end", "\n".join(self.result.warnings))
        self._show_source_stage(2)
        self._sync_source_actions()
        self.redraw_step1()
        self._status(
            f"Contours fitted: {report.get('input_points',0):,} → "
            f"{report.get('output_points',0):,} points; max traced-edge shift "
            f"{report.get('max_shift_mm',0.0):.4f} mm. Review this stage before fitting geometry.",OK)
        return True

    def _close_ocr_tool(self):
        window = getattr(self, "ocr_window", None)
        if window is not None:
            window.destroy()
        self.ocr_window = None
        if hasattr(self, "text_panel"):
            del self.text_panel

    def open_ocr_tool(self):
        """Dock text replacement controls beside the artwork canvas."""
        if self.result is None or self.processing_pending:
            messagebox.showinfo("OCR / Replace text", "Run the selected artwork workflow before using OCR.", parent=self)
            return
        window = getattr(self, "ocr_window", None)
        if window is not None and window.winfo_exists():
            self._goto_step(0)
            window.lift()
            return
        from text_region_ui import TextRegionWindow
        self._goto_step(0)
        self.ocr_window = TextRegionWindow(self)
        self.text_panel = self.ocr_window.panel
        self.text_panel.whole_image()
        self.redraw_step1()

    def _text_source_data(self):
        """Return the OCR image and registration for the current artwork."""
        if self.original_image is not None:
            transform = (self._staged_preview_pixel_transform
                         if self.processing_pending else
                         self.result.pixel_transform if self.result else ())
            return self.original_image, transform
        if self.processing_pending or not self.result:
            raise ValueError("Import vector artwork before reading text")
        if getattr(self, "_vector_text_result", None) is not self.result:
            from text_geometry import render_vector_text_source
            image, transform = render_vector_text_source(self.result.contours)
            self._vector_text_image = image
            self.result.pixel_transform = transform
            self._vector_text_result = self.result
        return self._vector_text_image, self.result.pixel_transform

    def _text_pixel(self,event):
        try:
            _image, transform = self._text_source_data()
        except ValueError:
            return None
        if not transform:return None
        x,y=self._to_world(event.x,event.y)
        return vector_io.world_to_pixel(transform,x,y)

    def _text_region_start(self,event):
        if not hasattr(self, "text_panel"):
            return
        self._text_drag=self._text_pixel(event)
        return "break"

    def _text_region_drag(self,event):
        if getattr(self,"_text_drag",None) is None:return "break"
        self.canvas1.delete("text_selection")
        world=vector_io.pixel_to_world(self._text_source_data()[1],*self._text_drag)
        x,y=self._to_screen(*world)
        self.canvas1.create_rectangle(x,y,event.x,event.y,outline="#ff55dd",dash=(4,3),tags="text_selection")
        return "break"

    def _text_region_end(self,event):
        start=getattr(self,"_text_drag",None);end=self._text_pixel(event)
        if start and end and hasattr(self,"text_panel"):
            iw,ih=self._text_source_data()[0].size
            self.text_panel.lines.selection_clear(0,"end")
            x0=max(0,min(iw-1,math.floor(round(min(start[0],end[0]),8))))
            y0=max(0,min(ih-1,math.floor(round(min(start[1],end[1]),8))))
            x1=min(iw,max(x0+1,math.ceil(round(max(start[0],end[0]),8))))
            y1=min(ih,max(y0+1,math.ceil(round(max(start[1],end[1]),8))))
            self.text_panel.region.set(f"{x0},{y0},{x1-x0},{y1-y0}")
        self._text_drag=None
        return "break"

    def _source_image_for_display(self):
        if self.original_image is None:return None
        settings=workflow_import_settings(self.cfg,self.workflow.get())
        key=(id(self.original_image),self.workflow.get(),settings.image_mode,
             settings.image_background,settings.image_palette_colors,
             settings.image_min_color_percent,settings.image_include_colors)
        if key!=self._source_display_cache_key:
            self._source_display_image=self.original_image
            if (self.workflow.get()==IMAGE and settings.image_mode in
                    ("Color layers","Color centerlines")):
                from color_trace import transparent_preview
                self._source_display_image=transparent_preview(
                    self.original_image,settings)
            self._source_display_cache_key=key
        return self._source_display_image

    def _draw_image_overlay(self,canvas):
        if not self.overlay_enabled.get() or self.original_image is None or not self.result or not self.result.pixel_transform:return
        from PIL import ImageTk
        from overlay_render import viewport_image
        display_image=self._source_image_for_display()
        if display_image is None:return
        width=max(1,canvas.winfo_width());height=max(1,canvas.winfo_height())
        key=(id(display_image),self.result.pixel_transform,self.zoom,self.ox,self.oy,width,height,round(self.overlay_opacity.get(),3))
        if self._overlay_cache!=key:
            rendered=viewport_image(display_image,self.result.pixel_transform,self.zoom,self.ox,self.oy,width,height,self.overlay_opacity.get(),background=None)
            self.original_photo=ImageTk.PhotoImage(rendered)
            self._overlay_cache=key
        canvas.create_image(0,0,anchor="nw",image=self.original_photo,
                            tags=("preview_raster",))

    def _draw_staged_image_preview(self,canvas) -> None:
        if self.original_image is None or self._staged_preview_pixel_transform is None:
            return
        from PIL import ImageTk
        from overlay_render import viewport_image
        display_image=self._source_image_for_display()
        if display_image is None:return
        width=max(1,canvas.winfo_width());height=max(1,canvas.winfo_height())
        transform=self._staged_preview_pixel_transform
        key=(id(display_image),transform,self.zoom,self.ox,self.oy,width,height)
        if self._source_preview_cache!=key:
            rendered=viewport_image(
                display_image,transform,self.zoom,self.ox,self.oy,
                width,height,1.0,background=None)
            self.source_preview_photo=ImageTk.PhotoImage(rendered)
            self._source_preview_cache=key
        canvas.create_image(0,0,anchor="nw",image=self.source_preview_photo,
                            tags=("preview_raster",))
        if self._staged_preview_world_contours:
            self._poly(canvas,self._staged_preview_world_contours[0],ACCENT,1,
                       dash=(5,3))
        auto_background=(self.cfg["image.mode"] in ("Color layers","Color centerlines") and
                         self.cfg["image.background"]=="Auto")
        caption=("Source photo · Auto background shown transparent · tracing starts on Run"
                 if auto_background else
                 "Source photo · size and placement preview · tracing starts on Run")
        canvas.create_text(width//2,height-18,
                           text=caption,
                           fill=FG,font=("Segoe UI",9),anchor="s")

    def _artwork_task(self, title, description, function, *args):
        """Run backend work off Tk while preserving the stage's return contract."""
        from concurrent.futures import ThreadPoolExecutor

        dialog = tk.Toplevel(self)
        dialog.withdraw()
        dialog.title(title)
        dialog.transient(self)
        dialog.resizable(False, False)
        dialog.protocol("WM_DELETE_WINDOW", lambda: None)
        body = ttk.Frame(dialog, padding=16)
        body.pack(fill="both", expand=True)
        ttk.Label(body, text=description, wraplength=380).pack(anchor="w")
        progress = ttk.Progressbar(body, mode="indeterminate", length=300)
        progress.pack(fill="x", pady=(12, 0))
        previous_grab = self.grab_current()
        previous_focus = self.focus_get()
        dialog.update_idletasks()
        x = self.winfo_rootx() + max(0, (self.winfo_width() - dialog.winfo_reqwidth()) // 2)
        y = self.winfo_rooty() + max(0, (self.winfo_height() - dialog.winfo_reqheight()) // 2)
        dialog.geometry(f"+{max(0, x)}+{max(0, y)}")
        dialog.deiconify()
        dialog.grab_set()
        dialog.focus_set()
        progress.start(50)
        with ThreadPoolExecutor(max_workers=1) as worker:
            future = worker.submit(function, *args)

            def poll():
                if future.done():
                    progress.stop()
                    dialog.destroy()
                else:
                    dialog.after(50, poll)

            dialog.after(50, poll)
            try:
                self.wait_window(dialog)
            finally:
                if previous_grab is not None and previous_grab.winfo_exists():
                    previous_grab.grab_set()
                if previous_focus is not None and previous_focus.winfo_exists():
                    previous_focus.focus_set()
            return future.result()

    def _load_for_recalculation(self, path: Path) -> bool:
        if not self.text_overrides or self.keep_approved_ocr.get():
            return self._load(path)
        return self._load(path, discard_approved=True)

    def _load(self, path: Path, *, discard_approved=False) -> bool:
        from image_trace import RASTER_EXTENSIONS
        is_image=path.suffix.lower() in RASTER_EXTENSIONS
        if is_image != (self.workflow.get()==IMAGE):
            self._status(f"Select {'Image' if is_image else 'a vector'} workflow for {path.suffix} artwork.",ERR)
            return False
        if self._text_source!=str(path):
            self.text_overrides=[];self._text_source=str(path)
            if hasattr(self,"text_panel"):self.text_panel.preview_loops=[]
        self.original_image=None
        self._source_display_cache_key=None;self._source_display_image=None
        if path.suffix.lower() in RASTER_EXTENSIONS:
            from PIL import Image,ImageOps
            with Image.open(path) as source:self.original_image=ImageOps.exif_transpose(source).convert("RGBA")
        self._overlay_cache=None
        if self.original_image is not None and hasattr(self,"text_panel") and not self.text_overrides:
            iw,ih=self.original_image.size
            self.text_panel.region.set(f"0,0,{iw},{ih}")
        import_settings = workflow_import_settings(self.cfg,self.workflow.get())
        try:
            res = self._artwork_task(
                "Tracing image" if is_image else "Importing artwork", path.name,
                vector_io.load, path, import_settings)
        except Exception as exc:
            messagebox.showerror("Import failed", f"{type(exc).__name__}: {exc}")
            self._status(f"Import failed: {exc}", ERR)
            return False

        if not res.contours:
            messagebox.showwarning("Nothing to draw",
                                   "No usable vector geometry found.\n\n"
                                   + "\n".join(res.warnings))
            self._status("No geometry found.", WARN)
            return False

        if self.text_overrides and not discard_approved:
            try:
                from text_geometry import apply_overrides, render_vector_text_source
                if not is_image:
                    vector_image, res.pixel_transform = render_vector_text_source(res.contours)
                res.contours=apply_overrides(res.contours,res.pixel_transform,self.text_overrides)
                if not is_image:
                    self._vector_text_image=vector_image
                    self._vector_text_result=res
            except ValueError as exc:
                self._status(f"Text replacement rejected: {exc}",ERR)
                return False
        self.result = res
        self._ocr_geometry_history=[]
        self._sync_overlay_controls()
        self.raw_contours = list(res.contours)
        self.reversed_contour_ids=set()
        self.contour_order_ids=[]
        self.contour_fit_contours = []
        self.contour_fit_report = {}
        self.contour_fit_ready = False
        self.geometry_fit_ready = False
        self._pending_contour_refresh = False
        self.enabled = [True] * len(self.raw_contours)
        self.contour_enabled_by_id={i:True for i in range(len(self.raw_contours))}
        self.selected = None
        self._invalidate_from(0)
        if self.workflow.get()==IMAGE:
            self.geometry_preview_mode.set("raw")
            self.lbl_preview_state.configure(text="Image trace is current",foreground=OK)
            self.lbl_geo1.configure(
                text=f"{len(self.raw_contours)} traced contours · robot geometry not fitted")
            self.lbl_geo_detail.configure(
                text=(f"{res.raw_point_count:,} trace points · review the raw paths, "
                      "then run Fit contours."))
            if hasattr(self,"diagnostics"):
                self.diagnostics.delete("1.0","end")
                self.diagnostics.insert(
                    "end", "Image tracing is complete. Review Raw trace, then run "
                    "Fit contours. Robot geometry has not been fitted.\n")
                self.diagnostics.insert("end","\n".join(res.warnings))
            self._status(
                f"Traced {path.name}: {len(self.raw_contours)} contours, "
                f"{res.raw_point_count:,} points. Review the trace, then fit contours.",
                WARN if res.warnings else OK)
            self._sync_source_actions()
            if discard_approved:
                self.text_overrides=[]
            return True
        if self.workflow.get()==LOW_VECTOR:
            self.geometry_preview_mode.set("raw")
            self.lbl_preview_state.configure(text="Vector import is current",foreground=OK)
            self.lbl_geo1.configure(
                text=f"{len(self.raw_contours)} imported contours · robot geometry not fitted")
            self.lbl_geo_detail.configure(
                text=(f"{res.raw_point_count:,} source points · review the imported paths, "
                      "then fit robot geometry."))
            if hasattr(self,"diagnostics"):
                self.diagnostics.delete("1.0","end")
                self.diagnostics.insert(
                    "end", "Vector import is complete. Review the source paths, adjust "
                    "fit options, then run Fit robot geometry.\n")
                self.diagnostics.insert("end","\n".join(res.warnings))
            self._status(
                f"Imported {path.name}: {len(self.raw_contours)} contours, "
                f"{res.raw_point_count} points. Review import, then fit robot geometry.",
                WARN if res.warnings else OK)
            self._sync_source_actions()
            if discard_approved:
                self.text_overrides=[]
            return True
        fitted=self._process_geometry(res, path)
        if fitted and discard_approved:
            self.text_overrides=[]
        return fitted

    def _process_geometry(self, res=None, path=None) -> bool:
        """Rebuild fitted contours using cached imported source contours."""
        is_import = path is not None
        res = res or self.result
        if res is None:
            self._status("Select artwork and run the workflow before refreshing geometry.", WARN)
            return False
        path = Path(path or res.source)
        previous_enabled = list(self.enabled)
        try:
            from motion_cost import MotionCostProfile
            output_profile = MotionCostProfile.from_controller(
                self.machine.controller)
            if self.workflow.get() == HIGH_VECTOR:
                self.contour_infos, self.geo_report = self._artwork_task(
                    "Fitting geometry", f"{path.name} · {len(self.raw_contours):,} contours",
                    direct_vector_geometry, self.raw_contours, output_profile)
            else:
                geo_options = self._shared_geometry_options()
                if self.workflow.get() == IMAGE:
                    if not self.contour_fit_ready:
                        self._status("Fit and review image contours before fitting robot geometry.",WARN)
                        return False
                    # Raster edge cleanup belongs to the previous contour stage;
                    # robot motion fitting now measures only against that result.
                    geo_options.edge_noise_enabled=False
                    geo_options.contour_fit_applied=True
                    self.contour_infos, self.geo_report = self._artwork_task(
                        "Fitting geometry", f"{path.name} - {len(self.contour_fit_contours):,} contours",
                        image_geometry_with_text, self.contour_fit_contours,
                        geo_options, output_profile)
                else:
                    self.contour_infos, self.geo_report = self._artwork_task(
                        "Fitting geometry", f"{path.name} · {len(self.raw_contours):,} contours",
                        image_geometry_with_text, self.raw_contours, geo_options, output_profile)
        except Exception:
            self._status("Geometry processing error -- see dialog.", ERR)
            messagebox.showerror("Geometry failed", traceback.format_exc())
            return False
        by_id={int(ci.index):ci for ci in self.contour_infos}
        if self.reversed_contour_ids:
            from reconstruction import reverse_primitives
            for contour_id in self.reversed_contour_ids:
                contour=by_id.get(contour_id)
                if contour is not None:
                    contour.points.reverse()
                    contour.primitives=reverse_primitives(contour.primitives)
                    contour.arcs=[]
        if self.contour_order_ids:
            order=[value for value in self.contour_order_ids if value in by_id]
            order.extend(value for value in by_id if value not in order)
            self.contour_infos=[by_id[value] for value in order]
        self.enabled=[self.contour_enabled_by_id.get(
            int(ci.index),previous_enabled[i] if i<len(previous_enabled) else True)
            for i,ci in enumerate(self.contour_infos)]
        self.contour_enabled_by_id={int(ci.index):bool(self.enabled[i])
                                    for i,ci in enumerate(self.contour_infos)}
        self.contour_order_ids=[int(ci.index) for ci in self.contour_infos]
        self.geometry_fit_ready=True
        self._refresh_color_layer_selector()
        self._refresh_tree(preserve_selection=False)

        w, h = res.size
        unit_note = ""
        ures = getattr(self.geo_report, "unit_resolution", None)
        if ures is not None and not getattr(ures, "is_confident", True):
            unit_note = "  \u26a0 file declares no physical units -- verify scale!"
        if is_import:
            self._status(
                f"Loaded {path.name}: {len(self.raw_contours)} contours, "
                f"{res.raw_point_count} raw points, {w:.1f} x {h:.1f} mm"
                + unit_note
                + (("  |  " + "; ".join(res.warnings)) if res.warnings else ""),
                WARN if (res.warnings or unit_note) else OK)
        else:
            self._status("Geometry refreshed from cached imported contours.", OK)
        if self.geo_report.warnings:
            self._status(f"{len(self.geo_report.warnings)} geometry notices; {sum(ci.reconstruction_fallback for ci in self.contour_infos)} fallback contours. See diagnostics.",WARN)

        self.diagnostics.delete("1.0","end")
        from collections import Counter
        if self.workflow.get()==IMAGE:
            self.diagnostics.insert(
                "end",
                f"Contour fit: {self.contour_fit_report.get('input_points',0):,} → "
                f"{self.contour_fit_report.get('output_points',0):,} points; "
                f"max traced-edge shift {self.contour_fit_report.get('max_shift_mm',0.0):.4f} mm; "
                f"{self.contour_fit_report.get('fallback_contours',0)} contours kept unchanged.\n")
            fallback_details=self.contour_fit_report.get("fallback_details",[])
            if fallback_details:
                self.diagnostics.insert(
                    "end", "Both simplified and smoothed paths exceeded the configured "
                    "maximum shift for these contours:\n")
                for detail in fallback_details[:20]:
                    self.diagnostics.insert(
                        "end", f"  Contour {detail['contour_index']}: simplified "
                        f"{detail['simplified_shift_mm']:.4f} mm; smoothed "
                        f"{detail['smoothed_shift_mm']:.4f} mm.\n")
                if len(fallback_details)>20:
                    self.diagnostics.insert(
                        "end", f"  … {len(fallback_details)-20} more contours exceeded the limit.\n")
        selected=Counter(ci.fit_selection for ci in self.contour_infos)
        self.diagnostics.insert("end",f"Fit selection: {dict(selected)}\n")
        for ci in self.contour_infos:
            trial=next((t for t in ci.fit_trials if t.get("candidate")==ci.fit_selection),None)
            if trial:
                profile=trial.get("output_profile",{})
                mode=profile.get("curve_mode","KUKA")
                tolerance=profile.get("curve_tolerance_mm",0.0)
                decimals=profile.get("decimals",3)
                self.diagnostics.insert("end",
                    f"Contour {ci.index}: {ci.fit_selection}; sampled max "
                    f"{trial.get('error_mm',ci.measured_error_mm):.4f} mm; "
                    f"{trial.get('drawing_motions',0)} drawing motions / "
                    f"{trial.get('drawing_targets',0)} targets "
                    f"(KUKA {mode}, curve tolerance {tolerance:g} mm, "
                    f"{decimals} decimals); "
                    f"max noncorner tangent {trial.get('max_tangent_deg',0):.1f} deg; "
                    f"curvature reversals {trial.get('curvature_reversals',0)}\n")
        self.diagnostics.insert("end","\n".join(res.warnings+self.geo_report.warnings))
        self.lbl_geo1.configure(
            text=f"{len(self.raw_contours)} contours, {res.raw_point_count} raw points, "
                 f"{w:.1f} x {h:.1f} mm.")
        self.lbl_geo_detail.configure(text="")
        self.max_step_reached = max(self.max_step_reached, 0)
        self.fit_view()
        if self.workflow.get()==IMAGE:
            self.geometry_preview_mode.set("fitted")
        self.lbl_preview_state.configure(text="Preview is current",foreground=OK)
        if hasattr(self,"lbl_corner_count"):
            self.lbl_corner_count.configure(text="Protected corners: not applicable" if self.workflow.get()==HIGH_VECTOR else f"Protected corners: {getattr(self.geo_report, 'corners_protected', 0)}")
        self.redraw_step1()
        self._sync_source_actions()
        return True

    def _reimport(self, *, recalculate=False) -> bool:
        if self.result:
            load=self._load_for_recalculation if recalculate else self._load
            if not load(Path(self.result.source)):
                return False
            if self.workflow.get() == IMAGE:
                if not self._fit_image_contours():
                    return False
                return self._process_geometry()
            if self.workflow.get() == LOW_VECTOR:
                return self._process_geometry()
            return True
        return False

    def redraw_step1(self) -> None:
        start = perf_counter()
        self.preview_timings = dict(sampling=0., transform=0., drawing=0.)
        try:
            self._paint_step1()
        finally:
            self.preview_timings["total"] = perf_counter() - start

    def _paint_step1(self) -> None:
        c=self.canvas1;c.delete("all")
        if self.processing_pending and self.selected_source_path is not None:
            self._update_staged_preview_geometry()
            self._sync_overlay_controls()
            if self.original_image is not None:
                iw,ih=self.original_image.size
                frame_bounds=self._staged_preview_bounds
                if frame_bounds is not None:
                    x0,y0,x1,y1=frame_bounds
                    size_note=f" · photo frame {x1-x0:.2f} × {y1-y0:.2f} mm (approx.)"
                else:
                    size_note=""
                self.lbl_geo1.configure(
                    text=(f"Selected source: {self.selected_source_path.name} · "
                          f"{iw} × {ih} px{size_note}"))
                self.lbl_geo_detail.configure(text=self.source_preview_message)
                self._grid(c)
                self._draw_staged_image_preview(c)
                return
            if self.source_preview_contours:
                if self._staged_preview_world_contours:
                    x0,y0,x1,y1=self._staged_preview_bounds
                    self.lbl_geo1.configure(
                        text=(f"Selected source: {self.selected_source_path.name} · "
                              f"{len(self._staged_preview_world_contours)} paths · "
                              f"{x1-x0:.2f} × {y1-y0:.2f} mm"))
                    self.lbl_geo_detail.configure(
                        text=(f"{self.source_preview_message}. Position, size and "
                              "orientation follow the import settings; tracing and "
                              "geometry fitting wait for Run."))
                    self._grid(c)
                    for contour in self._staged_preview_world_contours:
                        self._poly(c,contour,COL_IMPORTED,2)
                    c.create_text(c.winfo_width()//2,14,
                                  text="Source paths · live import preview · processing waits for Run",
                                  fill=FG,font=("Segoe UI",9),anchor="n")
                    return
                self.lbl_geo1.configure(
                    text=f"Selected source: {self.selected_source_path.name} · no paths to preview")
                self.lbl_geo_detail.configure(text=self.source_preview_message)
                c.create_text(
                    c.winfo_width()//2,c.winfo_height()//2,
                    text=(f"{self.source_preview_message}\n"
                          "Change the import filter or choose another source."),
                    fill=MUTED,font=("Segoe UI",12),
                    width=max(300,c.winfo_width()-60))
                return
            self.lbl_geo1.configure(
                text=f"Selected source: {self.selected_source_path.name} (not processed)")
            detail=self.source_preview_message or "Preview unavailable for this source."
            self.lbl_geo_detail.configure(text=detail)
            c.create_text(
                c.winfo_width()//2,c.winfo_height()//2,
                text=(f"Source selected: {self.selected_source_path.name}\n{detail}\n"
                      "No tracing or geometry fitting has run."),
                fill=MUTED,font=("Segoe UI",13),
                width=max(300,c.winfo_width()-60))
            return
        if not self.raw_contours:
            if self.selected_source_path is not None:
                if self.original_image is not None:
                    iw,ih=self.original_image.size
                    self.lbl_geo1.configure(text=f"Selected source: {self.selected_source_path.name} · {iw} × {ih} px")
                    self.lbl_geo_detail.configure(text="Review geometry and import settings, then run the workflow. This is the original image preview.")
                    self._sync_overlay_controls()
                    self._draw_staged_image_preview(c)
                    return
                if self.source_preview_contours:
                    self.lbl_geo1.configure(text=f"Selected source: {self.selected_source_path.name} · vector preview only")
                    self.lbl_geo_detail.configure(text=f"{self.source_preview_message}. Review geometry and import settings, then run the workflow.")
                    self._sync_overlay_controls()
                    self._grid(c)
                    for contour in self.source_preview_contours:
                        self._poly(c,contour,COL_IMPORTED,2)
                    c.create_text(c.winfo_width()//2,14,
                                  text="Source paths preview · geometry fitting has not run",
                                  fill=FG,font=("Segoe UI",9),anchor="n")
                    return
                self.lbl_geo1.configure(text=f"Selected source: {self.selected_source_path.name} (not processed)")
                detail=self.source_preview_message or "Preview unavailable for this source."
                self.lbl_geo_detail.configure(text=f"{detail} Review geometry and import settings, then run the selected workflow.")
                canvas_text=f"Source selected: {self.selected_source_path.name}\n{detail}\nNo tracing or geometry fitting has run."
            else:
                self.lbl_geo1.configure(text="No artwork selected.")
                self.lbl_geo_detail.configure(text="Choose a vector drawing or raster image to preview its size and placement.")
                self._sync_overlay_controls()
                c.create_window(c.winfo_width() // 2, c.winfo_height() // 2,
                                window=self.empty_artwork_button)
                return
            self._sync_overlay_controls()
            c.create_text(c.winfo_width()//2,c.winfo_height()//2,text=canvas_text,fill=MUTED,font=("Segoe UI",13),width=max(300,c.winfo_width()-60));return
        self._sync_overlay_controls()
        self._draw_image_overlay(c)
        self._grid(c);mode=self.geometry_preview_mode.get()
        if self.geo_show_source.get() or mode=="raw":
            for contour in self.raw_contours:self._poly(c,contour,COL_IMPORTED,1,dash=(6,4) if mode!="raw" else None)
        if mode=="contour_fit":
            for contour in self.contour_fit_contours:
                self._poly(c,contour,"#ffd166",2)
        elif mode=="processed":
            for ci in self.contour_infos:self._poly(c,ci.points,COL_DRAW,2)
        elif mode=="fitted":self._draw_geometry_primitives(c)
        if hasattr(self,"text_panel") and self.result and self.result.pixel_transform:
            for loop in self.text_panel.fitted_preview_loops:
                coords=[v for p in loop for v in self._to_screen(*vector_io.pixel_to_world(self.result.pixel_transform,*p))]
                if len(coords)>=4:c.create_line(*coords,fill="#e02ca0",width=1,tags="ocr_replacement")
            if self.text_panel.region.get().strip():
                try:x,y,r,b=self.text_panel.bounds()
                except ValueError:x=y=r=b=0
                regions=[(self.text_panel.ring_line,(x,y,r-x,b-y))]
                regions.extend((row,row["region"]) for row in self.text_panel.batch_lines)
                for row,(x,y,w,h) in regions:
                    points=(row or {}).get("boundary",[(x,y),(x+w,y),(x+w,y+h),(x,y+h)])
                    coords=[v for p in [*points,points[0]] for v in self._to_screen(*vector_io.pixel_to_world(self.result.pixel_transform,*p))]
                    c.create_line(*coords,fill="#828d99",dash=(4,4),tags="ocr_region")
        if self.contour_infos:
            headline, detail, fallback_count = self._geometry_summary()
            self.lbl_geo1.configure(text=headline, foreground=WARN if fallback_count else FG)
            self.lbl_geo_detail.configure(text=detail)

        overlay = self.deviation_overlay
        if overlay and overlay[0] is self.contour_infos:
            r = overlay[1]
            self._poly(c, r["source"], COL_IMPORTED, 2)
            self._poly(c, r["fitted"], COL_DRAW, 2, dash=(4, 3))
            self._poly(c, r["pair"], ERR, 3)
            x, y = self._to_screen(*r["pair"][0])
            c.create_oval(x-5, y-5, x+5, y+5, outline=ERR, width=2)
            c.create_text(10, 10, anchor="nw", fill=FG, justify="left",
                          text=(f'Gold: source   Blue: fit   Deviation: {r["error"]:.5f} mm   '
                                f'Tolerance: {r["budget"]:.5f} mm\n'
                                f'Source X {r["pair"][0][0]:.3f}   Y {r["pair"][0][1]:.3f} mm'))

    def _geometry_summary(self):
        """Reuse fit statistics while navigating unchanged artwork."""
        cache = self._geometry_summary_cache
        workflow = self.workflow.get()
        if (cache is not None and cache[0] is self.contour_infos
                and cache[1] is self.raw_contours and cache[2] is self.geo_report
                and cache[3] is self.contour_fit_report and cache[4] == workflow
                and cache[5] == len(self.contour_infos)):
            return cache[6]
        counts = {kind: 0 for kind in (PrimitiveKind.LINE, PrimitiveKind.ARC,
                                        PrimitiveKind.SPLINE)}
        worst = 0.0
        for ci in self.contour_infos:
            for prim in ci.primitives:
                counts[prim.kind] += 1
                worst = max(worst, prim.max_error)
        protected = getattr(self.geo_report, "corners_protected", None)
        if protected is None:
            protected = sum(len(ci.corner_points) for ci in self.contour_infos)
        processed = sum(len(ci.points) for ci in self.contour_infos)
        fallback = sum(ci.reconstruction_fallback for ci in self.contour_infos)
        sampled = max((ci.measured_error_mm for ci in self.contour_infos), default=0)
        raw = sum(len(points) for points in self.raw_contours)
        headline = (f"{len(self.contour_infos)} contours  |  Worst local fit {worst:.4f} mm"
                    f"  |  {fallback} fallback contours")
        primitives = (f"LIN {counts[PrimitiveKind.LINE]} · CIRC {counts[PrimitiveKind.ARC]}"
                      f" · SPL {counts[PrimitiveKind.SPLINE]} · protected corners {protected}")
        if workflow == IMAGE:
            detail = (f"Trace {raw:,} → contour fit {self.contour_fit_report.get('output_points', 0):,} points"
                      f" · contour shift {self.contour_fit_report.get('max_shift_mm', 0.0):.4f} mm"
                      f" · {primitives} · robot fit {sampled:.4f} mm")
        else:
            detail = (f"{raw:,} raw → {processed:,} processed points · {primitives}"
                      f" · sampled total {sampled:.4f} mm")
        result = (headline, detail, fallback)
        self._geometry_summary_cache = (self.contour_infos, self.raw_contours,
                                        self.geo_report, self.contour_fit_report,
                                        workflow, len(self.contour_infos), result)
        return result

    def _clear_deviation(self):
        self.deviation_overlay = None
        self.redraw_step1()

    def _inspect_deviation(self):
        if not self.geometry_fit_ready or not self.contour_infos:
            self._status("Fit the artwork before inspecting deviation.", WARN)
            return
        from geometry_diagnostics import inspect_contour
        contours = self.contour_infos
        def inspect():
            return [inspect_contour(ci, ci.imported_points or ci.points) for ci in contours]

        try:
            results = self._artwork_task("Checking deviation", "Comparing fitted paths with source geometry", inspect)
        except Exception as exc:
            messagebox.showerror("Deviation check failed", str(exc), parent=self)
            return
        window = tk.Toplevel(self)
        window.title("Geometry deviation")
        table = ttk.Treeview(window, columns=("id","fit","import","reference","tolerance","fallback"),
                             show="headings", height=14)
        for key, label in zip(table["columns"], ("Contour","Fit error (mm)","Import error (mm)","Reference","Budget check","Fallback")):
            table.heading(key, text=label)
            table.column(key, width=120, anchor="center")
        scrollbar = ttk.Scrollbar(window, command=table.yview)
        table.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        table.pack(fill="both", expand=True)
        for i, r in sorted(enumerate(results), key=lambda item: (
                not item[1]["fallback"], -item[1]["error"])):
            native = r["import_error"] is not None
            table.insert("", "end", iid=str(i), values=(r["index"], f'{r["error"]:.5f}',
                         f'{r["import_error"]:.5f}' if native else "—",
                         "Native SVG" if native else "Polyline",
                         "Over tolerance" if r["error"] > r["budget"] else "Within tolerance",
                         "Yes" if r["fallback"] else ""))
        def select(_event):
            if self.contour_infos is not contours or not table.selection():
                return
            r = results[int(table.selection()[0])]
            self.deviation_overlay = (contours, r)
            x,y = r["pair"][0]
            width,height = self.canvas1.winfo_width(),self.canvas1.winfo_height()
            extent = max(1., 12*r["error"], 20*r["budget"])
            self.zoom = min(400., min(width,height)/extent)
            self.ox, self.oy = width/2-x*self.zoom, height/2+y*self.zoom
            self.redraw_step1()
        table.bind("<<TreeviewSelect>>", select)
        first = table.get_children()
        if first:
            table.selection_set(first[0])

    def _draw_geometry_primitives(self,c) -> None:
        show_points = self.geo_show_boundaries.get()
        show_corners = self.geo_show_corners.get() and self.cfg["geo.preserve_corners"]
        bitmap = None
        margin = 0
        # Thousands of individual Tk items make even a native canvas pan slow.
        # Rasterize only the displayed geometry; the accepted paths stay exact.
        if (not show_points and not show_corners
                and sum(len(ci.primitives) for ci in self.contour_infos) >= 1200):
            try:
                from PIL import Image, ImageDraw
                margin = 128
                bitmap_size = (max(1, c.winfo_width()) + 2 * margin,
                               max(1, c.winfo_height()) + 2 * margin)
                scale = 2 if bitmap_size[0] * bitmap_size[1] <= 1_500_000 else 1
                bitmap = Image.new("RGBA", (bitmap_size[0] * scale, bitmap_size[1] * scale))
                self._preview_bitmap_draw = (c, ImageDraw.Draw(bitmap), margin, scale)
            except ImportError:
                bitmap = None

        def draw():
            for ci in self.contour_infos:
                self._draw_primitive_runs(c, ci.primitives, self.geo_show_types, width=2)
                if show_points:
                    for primitive in ci.primitives:
                        name = self._primitive_name(primitive)
                        if self.geo_show_types[name].get():
                            color = self._primitive_color(name)
                            for point in (primitive.start, primitive.end):
                                x, y = self._to_screen(*point)
                                c.create_oval(x-3, y-3, x+3, y+3, fill="#ffffff", outline=color)
                if show_corners:
                    for b in ci.corner_points:
                        x,y=self._to_screen(*b)
                        c.create_line(x-5,y-5,x+5,y+5,fill=ERR,width=2)
                        c.create_line(x-5,y+5,x+5,y-5,fill=ERR,width=2)
        try:
            draw()
        except (OverflowError, ValueError):
            if bitmap is None:
                raise
            self._preview_bitmap_draw = None
            bitmap = None
            draw()
        finally:
            self._preview_bitmap_draw = None
        if bitmap is not None:
            from PIL import ImageTk
            if scale > 1:
                bitmap = bitmap.resize(bitmap_size, Image.Resampling.BOX)
            c._preview_bitmap_photo = ImageTk.PhotoImage(bitmap)
            c.create_image(-margin, -margin, anchor="nw", image=c._preview_bitmap_photo,
                           tags=("preview_raster", "preview_geometry_raster"))


    # ============================================================ STEP 2: toolpath
    def _build_step2(self) -> None:
        f = ttk.Frame(self.step_host, style="Card.TFrame")
        self.f_step2 = f

        left = ttk.Frame(f, style="Card.TFrame")
        left.pack(side="left", fill="both", expand=True)
        head = ttk.Frame(left, style="Card.TFrame")
        head.pack(fill="x", pady=(0, 4))
        ttk.Label(head, text="Toolpath preview", style="Head.TLabel").pack(side="left")
        views = ttk.Frame(left, style="Card.TFrame")
        views.pack(fill="x", pady=(0, 4))
        ttk.Label(views, text="Compare", style="Muted.TLabel").pack(side="left", padx=(0, 8))
        for value, label in (("raw", "Raw imported"),
                     ("fitted", "Fitted primitives"),
                     ("toolpath", "Generated toolpath")):
            ttk.Radiobutton(views, text=label, value=value,
                    variable=self.preview_mode,
                            command=self._on_preview_mode).pack(side="left", padx=4)
        ttk.Button(head, text="Generate  (Ctrl+G)", style="Accent.TButton",
                   command=self.generate_toolpath).pack(side="right")
        filters=ttk.Frame(left,style="Card.TFrame");filters.pack(fill="x",pady=(0,4));ttk.Label(filters,text="Movement filter:",style="Muted.TLabel").pack(side="left")
        self.preview_move_filters={name:tk.BooleanVar(value=True) for name in ("PTP","LIN","CIRC","SPL")}
        for name,var in self.preview_move_filters.items():ttk.Checkbutton(filters,text=name,variable=var,command=self.redraw_step2).pack(side="left",padx=4)

        ttk.Button(filters,text="Save accepted plan JSON",command=self.save_accepted_plan).pack(side="right")
        self.canvas2 = tk.Canvas(left, bg="#171a20", highlightthickness=1,
                                 highlightbackground=GRID, highlightcolor=ACCENT,
                                 takefocus=True)
        self.canvas2.pack(fill="both", expand=True)
        self._bind_canvas(self.canvas2, self.redraw_step2)
        self._build_view_toolbar(left, self.canvas2, self.redraw_step2)

        layers = self._preview_menu(filters, "Layers")
        layers.add_command(label="Zoom to selected contour", command=self._fit_selected_contour)
        layers.add_command(label="Movement symbols...", command=self._show_preview_symbols)
        layers.add_separator()
        self.show = {}
        for key, label in (("draw", "Draw"), ("travel", "Travel"),
                           ("vertical", "Plunge / retract locations"), ("arrows", "Direction"),
                           ("starts", "Start points"), ("order", "Stroke numbers"),
                           ("imported", "Imported reference")):
            variable = tk.BooleanVar(value=key in ("draw", "travel"))
            self.show[key] = variable
            layers.add_checkbutton(label=label, variable=variable, command=self.redraw_step2)

        side = ttk.Frame(f, style="Card.TFrame", width=420)
        side.pack(side="right", fill="y", padx=(10, 0), before=left)
        side.pack_propagate(False)
        nb = ttk.Notebook(side)
        self.toolpath_tabs = nb
        nb.pack(fill="both", expand=True)
        self._tab_toolpath_options(nb)
        self._tab_contours(nb)

    def _tab_toolpath_options(self, nb) -> None:
        outer=ScrollableFrame(nb,background=PANEL,padding=8)
        nb.add(outer,text="Options")
        self.toolpath_options_scroll=outer
        f=outer.content
        self.toolpath_options_frame=f
        self.lbl_direct_toolpath=ttk.Label(f,text="Direct vector preserves the fitted geometry. Automatic linking controls travel between strokes.",style="Muted.TLabel",wraplength=380)
        self.origin_box=ttk.LabelFrame(f,text="Work origin",padding=6)
        self.origin_box.pack(fill="x",pady=(0,8))
        self._field(self.origin_box,SCHEMA_BY_KEY["import.origin_reference"],on_change=self._on_origin_setting_changed)
        self._origin_picker(self.origin_box,SCHEMA_BY_KEY["import.origin_anchor"])
        pick_origin=ttk.Button(self.origin_box,text="Pick point on geometry",command=self._begin_origin_pick)
        pick_origin.pack(fill="x",pady=3)
        add_tooltip(pick_origin,"Select an existing point on the artwork as its origin reference, then set its coordinates with the offsets.")
        for key in ("import.origin_offset_x_mm","import.origin_offset_y_mm"):
            self._field(self.origin_box,SCHEMA_BY_KEY[key],on_change=self._on_origin_setting_changed)
        self.marker_compensation_box=ttk.LabelFrame(f,text="Marker width",padding=6)
        self.marker_compensation_box.pack(fill="x",pady=(0,8))
        self.var_marker_compensation=tk.StringVar(value=self.cfg["toolpath.marker_compensation"])
        marker_help=("Set a default or override it by layer or contour. Contour rules override layer rules and the artwork default. Closed contours offset by half the tool's tip diameter; open strokes stay centered.")
        scope_row=ttk.Frame(self.marker_compensation_box);scope_row.pack(fill="x",pady=(6,2))
        ttk.Label(scope_row,text="Apply to").pack(side="left")
        self.var_marker_scope=tk.StringVar(value="Entire artwork")
        self.marker_scope_combo=ttk.Combobox(scope_row,textvariable=self.var_marker_scope,
            values=("Entire artwork","Layer","Contour"),state="readonly",width=17)
        self.marker_scope_combo.pack(side="left",padx=6)
        add_tooltip(self.marker_scope_combo,marker_help)
        self.marker_scope_combo.bind("<<ComboboxSelected>>",self._refresh_marker_targets)
        self.var_marker_target=tk.StringVar(value="All artwork")
        self.marker_target_combo=ttk.Combobox(self.marker_compensation_box,
            textvariable=self.var_marker_target,state="readonly",width=34)
        self.marker_target_combo.pack(fill="x",pady=(2,4))
        add_tooltip(self.marker_target_combo,marker_help)
        self.marker_target_combo.bind("<<ComboboxSelected>>",self._sync_marker_mode)
        marker_modes=ttk.Frame(self.marker_compensation_box);marker_modes.pack(fill="x")
        for mode in ("center", "inside", "outside"):
            button=ttk.Radiobutton(marker_modes,text=mode.capitalize(),value=mode,
                                   variable=self.var_marker_compensation)
            button.pack(side="left",padx=(0,12),pady=4)
            add_tooltip(button,marker_help)
        marker_buttons=ttk.Frame(self.marker_compensation_box);marker_buttons.pack(fill="x")
        ttk.Button(marker_buttons,text="Apply setting",command=self._apply_marker_compensation).pack(side="left")
        ttk.Button(marker_buttons,text="Clear overrides",command=self._clear_marker_overrides).pack(side="left",padx=5)
        self._refresh_marker_targets()
        ttk.Label(f, text="Ordering", style="Head.TLabel").pack(anchor="w", pady=(4, 2))

        self.var_order = tk.StringVar(value=OrderStrategy.NEAREST_2OPT.value)
        self.link_control = ttk.Checkbutton(
            f, text="Automatically link strokes", variable=self.var_order,
            onvalue=OrderStrategy.NEAREST_2OPT.value, offvalue=OrderStrategy.AS_IMPORTED.value,
            command=self._on_toolpath_option_changed)
        self.link_control.pack(anchor="w")
        add_tooltip(self.link_control,"Choose stroke order, direction, and closed-loop start points to shorten pen-up travel. Turn off to follow the contour list.")

        ttk.Separator(f, orient="horizontal").pack(fill="x", pady=10)
        self.var_outline = tk.BooleanVar(value=False)
        ttk.Checkbutton(f, text="Outline only (ignore inner contours)",
                        variable=self.var_outline,
                        command=self._on_toolpath_option_changed).pack(anchor="w")
        self.var_allow_rev = tk.BooleanVar(value=True)
        ttk.Separator(f, orient="horizontal").pack(fill="x", pady=10)
        ttk.Label(f, text="Contour fill", style="Head.TLabel").pack(anchor="w")
        self.var_fill = tk.BooleanVar(value=False)
        ttk.Checkbutton(f, text="Fill closed contours with hatch strokes",
                        variable=self.var_fill, command=self._on_fill_toggled).pack(anchor="w", pady=(4, 3))
        self.fill_options_frame=ttk.Frame(f,style="Card.TFrame")
        fill=self.fill_options_frame
        grid = ttk.Frame(fill, style="Card.TFrame"); grid.pack(fill="x")
        self.var_fill_spacing = tk.DoubleVar(value=2.0)
        self.var_fill_angle = tk.DoubleVar(value=0.0)
        self.var_fill_inset = tk.DoubleVar(value=0.25)
        self.var_fill_min_length = tk.DoubleVar(value=0.5)
        self.var_fill_fit_tolerance = tk.DoubleVar(
            value=self.cfg["toolpath.fill_fit_tolerance_mm"])
        fill_help={"Line spacing":"Distance between adjacent hatch lines.",
                   "Hatch angle":"Angle of the hatch lines in degrees.",
                   "Boundary clearance":"Keep hatch strokes this far inside the contour boundary.",
                   "Minimum fill segment":"Exclude hatch strokes shorter than this length.",
                   "Fill path fit tolerance":"Maximum sampled fitting deviation for hatch paths."}
        for row, (label, var, unit) in enumerate((("Line spacing", self.var_fill_spacing, "mm"),
                ("Hatch angle", self.var_fill_angle, "deg"),
                ("Boundary clearance", self.var_fill_inset, "mm"),
                ("Minimum fill segment", self.var_fill_min_length, "mm"),
                ("Fill path fit tolerance", self.var_fill_fit_tolerance, "mm"))):
            caption=ttk.Label(grid, text=label, style="Muted.TLabel")
            caption.grid(row=row,column=0,sticky="w",pady=2)
            e=ttk.Entry(grid,textvariable=var,width=9); e.grid(row=row,column=1,sticky="e",padx=5)
            add_tooltip(caption,fill_help[label]); add_tooltip(e,fill_help[label])
            callback=(self._commit_fill_fit_tolerance if
                      var is self.var_fill_fit_tolerance else
                      self._on_toolpath_option_changed)
            e.bind("<FocusOut>", lambda _e, fn=callback: fn())
            ttk.Label(grid,text=unit,style="Muted.TLabel").grid(row=row,column=2,sticky="w")
        self.var_fill_cross = tk.BooleanVar(value=False)
        self.var_fill_alternate = tk.BooleanVar(value=True)
        self.var_fill_outline = tk.BooleanVar(value=True)
        self.var_fill_selected_only = tk.BooleanVar(value=False)
        ttk.Checkbutton(fill,text="Crosshatch second pass at 90 deg",variable=self.var_fill_cross,command=self._on_toolpath_option_changed).pack(anchor="w",pady=(4,0))
        ttk.Checkbutton(fill,text="Alternate direction on adjacent lines",variable=self.var_fill_alternate,command=self._on_toolpath_option_changed).pack(anchor="w")
        ttk.Checkbutton(fill,text="Keep contour outlines",variable=self.var_fill_outline,command=self._on_toolpath_option_changed).pack(anchor="w")
        ttk.Checkbutton(fill,text="Fill selected contours only",
                        variable=self.var_fill_selected_only,
                        command=self._on_toolpath_option_changed).pack(anchor="w",pady=(3,0))

        self.lbl_plan = ttk.Label(f, text="", style="Muted.TLabel",
                                  wraplength=390, justify="left")
        self.lbl_plan.pack(anchor="w", pady=(16, 0))
        self._sync_fill_options_visibility()

    def _tab_contours(self, nb) -> None:
        outer = ScrollableFrame(nb, background=PANEL, padding=8)
        self.contours_scroll=outer
        nb.add(outer, text="Contours")
        f=outer.content
        ttk.Label(f, text="Review before generating", style="Head.TLabel").pack(anchor="w")

        self.contour_size_min_var = tk.StringVar(value="")
        self.contour_size_max_var = tk.StringVar(value="")
        self.contour_size_min_mm = None
        self.contour_size_max_mm = None
        filter_box = ttk.Frame(f, style="Card.TFrame")
        filter_box.pack(fill="x", pady=(0, 6))
        ttk.Label(filter_box, text="Size = longest bounding-box side (mm)",
                  style="Muted.TLabel").pack(anchor="w")
        filter_row = ttk.Frame(filter_box, style="Card.TFrame")
        filter_row.pack(fill="x", pady=(3, 0))
        ttk.Label(filter_row, text="Min").pack(side="left")
        ttk.Entry(filter_row, textvariable=self.contour_size_min_var,
                  width=8).pack(side="left", padx=(3, 8))
        ttk.Label(filter_row, text="Max").pack(side="left")
        ttk.Entry(filter_row, textvariable=self.contour_size_max_var,
                  width=8).pack(side="left", padx=(3, 8))
        ttk.Button(filter_row, text="Apply", command=self._apply_contour_size_filter).pack(side="left")
        ttk.Button(filter_row, text="Clear", command=self._clear_contour_size_filter).pack(side="left", padx=(4, 0))
        self.lbl_contour_filter = ttk.Label(filter_box, text="Showing all contours.",
                                            style="Muted.TLabel")
        self.lbl_contour_filter.pack(anchor="w", pady=(3, 0))

        cols = ("n", "pts", "len", "size", "dir", "on")
        tree_frame = ttk.Frame(f, style="Card.TFrame")
        tree_frame.pack(fill="x")
        self.tree = ttk.Treeview(tree_frame, columns=cols, show="headings", height=10,
                                 selectmode="extended")
        for c, t, w in (("n", "#", 35), ("pts", "Points", 55),
                        ("len", "Length", 68), ("size", "Size", 60),
                        ("dir", "Dir", 45), ("on", "On", 38)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="center")
        tree_scrollbar=ttk.Scrollbar(tree_frame,orient="vertical",command=self.tree.yview)
        self.tree.configure(yscrollcommand=tree_scrollbar.set)
        tree_scrollbar.pack(side="right",fill="y")
        self.tree.pack(side="left",fill="both",expand=True)
        add_tooltip(self.tree,"Click a path in the preview or Ctrl/Shift-click rows to select. Double-click a row to toggle it. Filter the table by physical size above.")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Double-1>", self._toggle_clicked_stroke)

        actions = ttk.Frame(f, style="Card.TFrame")
        actions.pack(fill="x", pady=6)
        bulk_row = ttk.Frame(actions, style="Card.TFrame")
        bulk_row.pack(fill="x", pady=(0, 3))
        self.btn_contours_off = ttk.Button(bulk_row, text="Turn selected off",
                                           command=lambda: self._set_selected_enabled(False))
        self.btn_contours_off.pack(side="left")
        self.btn_contours_on = ttk.Button(bulk_row, text="Turn selected on",
                                          command=lambda: self._set_selected_enabled(True))
        self.btn_contours_on.pack(side="left", padx=4)
        self.btn_contours_toggle = ttk.Button(bulk_row, text="Toggle selected",
                                              command=self.toggle_stroke)
        self.btn_contours_toggle.pack(side="left")

        select_row = ttk.Frame(actions, style="Card.TFrame")
        select_row.pack(fill="x", pady=(0, 3))
        ttk.Button(select_row, text="Select shown", command=self._select_visible_contours).pack(side="left")
        ttk.Button(select_row, text="Clear selection", command=self._clear_contour_selection).pack(side="left", padx=4)

        edit_row = ttk.Frame(actions, style="Card.TFrame")
        edit_row.pack(fill="x")
        self.btn_reverse_contour = ttk.Button(edit_row, text="Reverse selected",
                                              command=self.reverse_stroke)
        self.btn_reverse_contour.pack(side="left")
        self.btn_move_contour_up = ttk.Button(edit_row, text="Move up",
                                              command=lambda: self.move_stroke(-1))
        self.btn_move_contour_up.pack(side="left", padx=(4, 0))
        self.btn_move_contour_down = ttk.Button(edit_row, text="Move down",
                                                command=lambda: self.move_stroke(1))
        self.btn_move_contour_down.pack(side="left", padx=4)

        marker_box = ttk.LabelFrame(actions, text="Marker width for selected contours", padding=5)
        marker_box.pack(fill="x", pady=(5, 0))
        marker_mode_row = ttk.Frame(marker_box, style="Card.TFrame")
        marker_mode_row.pack(fill="x")
        ttk.Label(marker_mode_row, text="Compensation").pack(side="left")
        self.marker_selection_mode = ttk.Combobox(
            marker_mode_row, textvariable=self.var_marker_compensation,
            values=("center", "inside", "outside"), state="readonly", width=10)
        self.marker_selection_mode.pack(side="left", padx=(5, 6))
        self.btn_marker_apply_selected = ttk.Button(
            marker_mode_row, text="Apply to selected",
            command=self._apply_marker_compensation_to_selection)
        self.btn_marker_apply_selected.pack(side="left")
        self.btn_marker_clear_selected = ttk.Button(
            marker_box, text="Clear selected overrides",
            command=self._clear_selected_marker_overrides)
        self.btn_marker_clear_selected.pack(anchor="w", pady=(4, 0))
        add_tooltip(self.marker_selection_mode,"Inside and outside offset closed contours by half the assigned tip diameter; open strokes stay centered.")

        self.lbl_geo2 = ttk.Label(f, text="", style="Muted.TLabel",
                                  wraplength=390, justify="left")
        self.lbl_geo2.pack(anchor="w", pady=(4, 0))
        self._refresh_tree(preserve_selection=False)

    @staticmethod
    def _contour_size_mm(contour) -> float:
        """Return the contour's longest axis-aligned extent in millimeters."""
        from toolpath_engine import contour_size_mm
        return contour_size_mm(contour)

    def _apply_contour_size_filter(self) -> None:
        bounds = []
        for label, variable in (("Minimum", self.contour_size_min_var),
                                ("Maximum", self.contour_size_max_var)):
            raw = variable.get().strip()
            if not raw:
                bounds.append(None)
                continue
            try:
                value = float(raw)
            except ValueError:
                self._status(f"{label} contour size must be a number in millimeters.", WARN)
                return
            if not math.isfinite(value) or value < 0:
                self._status(f"{label} contour size must be a finite, nonnegative number.", WARN)
                return
            bounds.append(value)
        low, high = bounds
        if low is not None and high is not None and low > high:
            self._status("Minimum contour size must be less than or equal to maximum size.", WARN)
            return
        self.contour_size_min_mm, self.contour_size_max_mm = low, high
        self._refresh_tree()
        self._on_select()
        self._status("Contour size filter applied.", OK)

    def _clear_contour_size_filter(self) -> None:
        self.contour_size_min_var.set("")
        self.contour_size_max_var.set("")
        self.contour_size_min_mm = self.contour_size_max_mm = None
        self._refresh_tree()
        self._on_select()
        self._status("Showing all contour sizes.", MUTED)

    def _refresh_tree(self, preserve_selection: bool = True) -> None:
        if not hasattr(self, "tree"):
            return
        selected = set(self.tree.selection()) if preserve_selection else set()
        if not preserve_selection:
            self.selected = None
        self.tree.delete(*self.tree.get_children())
        visible = 0
        for i, ci in enumerate(self.contour_infos):
            size_mm = self._contour_size_mm(ci)
            if self.contour_size_min_mm is not None and size_mm < self.contour_size_min_mm:
                continue
            if self.contour_size_max_mm is not None and size_mm > self.contour_size_max_mm:
                continue
            visible += 1
            self.tree.insert("", "end", iid=str(i), values=(
                i + 1, ci.point_count, f"{ci.length_mm:.1f}", f"{size_mm:.1f}",
                "loop" if ci.closed else "open",
                "yes" if self.enabled[i] else "no"))
        visible_iids = set(self.tree.get_children())
        restore = [iid for iid in selected if iid in visible_iids]
        if restore:
            self.tree.selection_set(*restore)
        n_on = sum(self.enabled)
        pts = sum(ci.point_count for ci, on in zip(self.contour_infos, self.enabled) if on)
        self.lbl_geo2.configure(
            text=f"{n_on}/{len(self.contour_infos)} contours enabled, {pts} points.")
        if self.contour_size_min_mm is None and self.contour_size_max_mm is None:
            filter_text = f"Showing all {visible} contours."
        else:
            filter_text = f"Showing {visible} of {len(self.contour_infos)} contours by size."
        self.lbl_contour_filter.configure(text=filter_text)
        self._update_contour_action_states()
        self._refresh_marker_targets()

    def _selected_contour_indices(self) -> List[int]:
        indices = []
        for iid in self.tree.selection():
            try:
                index = int(iid)
            except ValueError:
                continue
            if 0 <= index < len(self.contour_infos):
                indices.append(index)
        return indices

    def _update_contour_action_states(self) -> None:
        if not hasattr(self, "tree"):
            return
        count = len(self.tree.selection())
        for button in (self.btn_contours_off, self.btn_contours_on,
                       self.btn_contours_toggle):
            button.configure(state="normal" if count else "disabled")
        single_state = "normal" if count == 1 else "disabled"
        self.btn_reverse_contour.configure(state=single_state)
        filtered = (self.contour_size_min_mm is not None or
                    self.contour_size_max_mm is not None)
        move_state = "normal" if count == 1 and not filtered else "disabled"
        self.btn_move_contour_up.configure(state=move_state)
        self.btn_move_contour_down.configure(state=move_state)
        marker_state = "normal" if count else "disabled"
        self.btn_marker_apply_selected.configure(state=marker_state)
        self.btn_marker_clear_selected.configure(state=marker_state)

    def _select_visible_contours(self) -> None:
        rows = self.tree.get_children()
        if rows:
            self.tree.selection_set(*rows)
        self._on_select()

    def _clear_contour_selection(self) -> None:
        self.tree.selection_remove(*self.tree.selection())
        self._on_select()

    def _marker_rules(self):
        try:
            rules=json.loads(self.cfg["toolpath.marker_compensation_rules"] or "{}")
        except (TypeError,ValueError):
            rules={}
        if not isinstance(rules,dict):rules={}
        layers=rules.get("layers",{});contours=rules.get("contours",{})
        return {"layers":layers if isinstance(layers,dict) else {},
                "contours":contours if isinstance(contours,dict) else {}}

    def _refresh_marker_targets(self,_event=None):
        scope=getattr(self,"var_marker_scope",None)
        combo=getattr(self,"marker_target_combo",None)
        if scope is None or combo is None:return
        kind=scope.get()
        self._marker_target_map={}
        if kind=="Layer":
            names=sorted({ci.layer or ci.color or "(unlayered)" for ci in self.contour_infos})
            for name in names:
                count=sum((ci.layer or ci.color or "(unlayered)")==name for ci in self.contour_infos)
                self._marker_target_map[f"{name} ({count} contours)"]=name
        elif kind=="Contour":
            for ci in self.contour_infos:
                layer=ci.layer or ci.color or "(unlayered)"
                self._marker_target_map[f"Contour {ci.index} - {layer}"]=str(ci.index)
        else:
            self._marker_target_map={"All artwork":""}
        choices=list(self._marker_target_map)
        combo.configure(values=choices)
        if self.var_marker_target.get() not in self._marker_target_map:
            self.var_marker_target.set(choices[0] if choices else "")
        self._sync_marker_mode()

    def _sync_marker_mode(self,_event=None):
        if not hasattr(self,"var_marker_compensation"):return
        scope=self.var_marker_scope.get()
        target=self._marker_target_map.get(self.var_marker_target.get())
        rules=self._marker_rules()
        mode=self.cfg["toolpath.marker_compensation"]
        if scope=="Layer" and target is not None:
            mode=rules["layers"].get(target,mode)
        elif scope=="Contour" and target is not None:
            contour=next((ci for ci in self.contour_infos if str(ci.index)==target),None)
            if contour is not None:
                layer=contour.layer or contour.color or "(unlayered)"
                mode=rules["layers"].get(layer,mode)
            mode=rules["contours"].get(target,mode)
        if mode in ("center","inside","outside"):
            self.var_marker_compensation.set(mode)

    def _apply_marker_compensation(self):
        mode=self.var_marker_compensation.get()
        scope=self.var_marker_scope.get()
        target=self._marker_target_map.get(self.var_marker_target.get())
        if mode not in ("center","inside","outside") or target is None:
            self._status("Choose a valid marker width target and mode.",WARN)
            return
        rules=self._marker_rules()
        if scope=="Entire artwork":
            self.cfg["toolpath.marker_compensation"]=mode
        elif scope=="Layer":
            rules["layers"][target]=mode
        elif scope=="Contour":
            rules["contours"][target]=mode
        self.cfg["toolpath.marker_compensation_rules"]=json.dumps(rules,sort_keys=True)
        self._sync_marker_mode()
        self._on_toolpath_option_changed()

    def _apply_marker_compensation_to_selection(self):
        mode = self.var_marker_compensation.get()
        indices = self._selected_contour_indices()
        if mode not in ("center", "inside", "outside"):
            self._status("Choose center, inside, or outside compensation.", WARN)
            return
        if not indices:
            self._status("Select one or more contours first.", WARN)
            return
        rules = self._marker_rules()
        for index in indices:
            rules["contours"][str(self.contour_infos[index].index)] = mode
        self.cfg["toolpath.marker_compensation_rules"] = json.dumps(rules, sort_keys=True)
        self._status(f"Applied {mode} compensation to {len(indices)} selected contours.", OK)
        self._on_toolpath_option_changed()

    def _clear_selected_marker_overrides(self):
        indices = self._selected_contour_indices()
        if not indices:
            self._status("Select one or more contours first.", WARN)
            return
        rules = self._marker_rules()
        removed = 0
        for index in indices:
            key = str(self.contour_infos[index].index)
            removed += key in rules["contours"]
            rules["contours"].pop(key, None)
        self.cfg["toolpath.marker_compensation_rules"] = json.dumps(rules, sort_keys=True)
        if removed:
            self._status(f"Cleared compensation overrides on {removed} selected contours.", OK)
            self._on_toolpath_option_changed()
        else:
            self._status("The selected contours have no individual compensation overrides.", MUTED)

    def _clear_marker_overrides(self):
        self.cfg["toolpath.marker_compensation_rules"]="{}"
        self._sync_marker_mode()
        self._on_toolpath_option_changed()

    def _on_select(self, _evt=None) -> None:
        sel = self.tree.selection()
        self.selected = int(sel[0]) if sel else None
        self._update_contour_action_states()
        self.redraw_step2()

    def _on_preview_mode(self) -> None:
        if self.current_step == 1:
            self.redraw_step2()

    def _commit_fill_fit_tolerance(self) -> None:
        try:
            value = float(self.var_fill_fit_tolerance.get())
            self.cfg["toolpath.fill_fit_tolerance_mm"] = value
            self.var_fill_fit_tolerance.set(
                self.cfg["toolpath.fill_fit_tolerance_mm"])
        except (tk.TclError, TypeError, ValueError):
            self.var_fill_fit_tolerance.set(
                self.cfg["toolpath.fill_fit_tolerance_mm"])
            self._status("Fill path fit tolerance must be a valid millimeter value.", WARN)
            return
        self._on_toolpath_option_changed()

    def _on_toolpath_option_changed(self) -> None:
        if self.result is not None:
            self._queue_refresh(2, invalidate_step=1)
        else:
            self._invalidate_from(1)
        if self.current_step == 1:
            self.redraw_step2()

    def toggle_stroke(self) -> None:
        indices = self._selected_contour_indices()
        if not indices:
            return
        for index in indices:
            self.enabled[index] = not self.enabled[index]
        self.contour_enabled_by_id={int(ci.index):bool(self.enabled[i])
                                    for i,ci in enumerate(self.contour_infos)}
        self._refresh_tree()
        self._queue_refresh(2, invalidate_step=1)
        self.redraw_step2()

    def _toggle_clicked_stroke(self, event) -> None:
        """Keep the legacy double-click action scoped to the clicked row."""
        iid = self.tree.identify_row(event.y)
        try:
            index = int(iid)
        except (TypeError, ValueError):
            return
        if not 0 <= index < len(self.contour_infos):
            return
        self.tree.selection_set(iid)
        self.selected = index
        self.enabled[index] = not self.enabled[index]
        self.contour_enabled_by_id={int(ci.index):bool(self.enabled[i])
                                    for i,ci in enumerate(self.contour_infos)}
        self._refresh_tree()
        self._queue_refresh(2, invalidate_step=1)
        self.redraw_step2()

    def _set_selected_enabled(self, enabled: bool) -> None:
        indices = self._selected_contour_indices()
        if not indices:
            return
        for index in indices:
            self.enabled[index] = enabled
        self.contour_enabled_by_id={int(ci.index):bool(self.enabled[i])
                                    for i,ci in enumerate(self.contour_infos)}
        self._refresh_tree()
        self._queue_refresh(2, invalidate_step=1)
        self.redraw_step2()

    def reverse_stroke(self) -> None:
        indices = self._selected_contour_indices()
        if len(indices) != 1:
            return
        self.selected = indices[0]
        contour = self.contour_infos[self.selected]
        contour.points=list(reversed(contour.points))
        from reconstruction import reverse_primitives
        contour.primitives = reverse_primitives(contour.primitives)
        contour.arcs = []  # legacy indexed metadata no longer valid after reversal
        if contour.index in self.reversed_contour_ids:
            self.reversed_contour_ids.remove(contour.index)
        else:
            self.reversed_contour_ids.add(contour.index)
        self._refresh_tree()
        self.tree.selection_set(str(self.selected))
        self._queue_refresh(2, invalidate_step=1)
        self.redraw_step2()

    def move_stroke(self, delta: int) -> None:
        indices = self._selected_contour_indices()
        if len(indices) != 1 or self.contour_size_min_mm is not None or self.contour_size_max_mm is not None:
            return
        i = indices[0]
        j = i + delta
        if not 0 <= j < len(self.contour_infos):
            return
        self.contour_infos[i], self.contour_infos[j] = self.contour_infos[j], self.contour_infos[i]
        self.enabled[i], self.enabled[j] = self.enabled[j], self.enabled[i]
        self.contour_order_ids=[ci.index for ci in self.contour_infos]
        self.contour_enabled_by_id={int(ci.index):bool(self.enabled[k])
                                    for k,ci in enumerate(self.contour_infos)}
        self.selected = j
        self._refresh_tree()
        self.tree.selection_set(str(j))
        self._queue_refresh(2, invalidate_step=1)
        self.redraw_step2()

    def save_accepted_plan(self):
        if self.toolpath is None and not self._generate_toolpath_now():return
        path=filedialog.asksaveasfilename(title="Save accepted primitive plan",defaultextension=".json",filetypes=[("JSON","*.json")])
        if path:
            from accepted_plan import write_plan
            write_plan(self.toolpath,path)
            self._status("Accepted primitive plan saved.",WARN)

    def generate_toolpath(self) -> None:
        if self._generate_toolpath_now():
            self.max_step_reached = max(self.max_step_reached, 2)
            self.preview_mode.set("toolpath")
            self.redraw_step2()

    def _generate_toolpath_now(self) -> bool:
        if not self._workspace_step_available(1):
            self._status(self._workspace_step_reason(1),WARN)
            return False
        if not self.contour_infos:
            messagebox.showinfo("No geometry", "Complete step 1 first.")
            return False
        active_indexed = [(i, ci) for i, (ci, on) in enumerate(
            zip(self.contour_infos, self.enabled)) if on]
        if not active_indexed:
            self._status("Every contour is disabled.", WARN)
            return False
        from toolpath_engine import filter_contours_by_size
        allowed = set(id(c) for c in filter_contours_by_size(
            [ci for _i, ci in active_indexed],
            self.contour_size_min_mm, self.contour_size_max_mm))
        active_indexed = [(i, ci) for i, ci in active_indexed if id(ci) in allowed]
        size_filter_excluded = sum(self.enabled) - len(active_indexed)
        if not active_indexed:
            self._status("No enabled contours match the physical size filter.", WARN)
            return False
        active = [ci for _i, ci in active_indexed]
        if self.workflow.get() != HIGH_VECTOR and getattr(self, "var_fill", None) is not None and self.var_fill.get():
            try:
                fill_sources = active
                if self.var_fill_selected_only.get():
                    selected_indices = set(self._selected_contour_indices())
                    if not selected_indices:
                        self._status("Selected-only fill is on. Select contours in the Contours tab first.", WARN)
                        return False
                    fill_sources = [ci for i, ci in active_indexed
                                    if i in selected_indices]
                    if not fill_sources:
                        self._status("Selected-only fill needs at least one selected, enabled contour.", WARN)
                        return False
                from color_fill import layered_fill
                fills = layered_fill(fill_sources, spacing_mm=max(0.01,self.var_fill_spacing.get()),
                    angle_deg=self.var_fill_angle.get(), inset_mm=max(0.0,self.var_fill_inset.get()),
                    crosshatch=self.var_fill_cross.get(), alternate=self.var_fill_alternate.get(),
                    min_segment_mm=max(0.0,self.var_fill_min_length.get()),
                    fit_tolerance_mm=float(
                        self.cfg["toolpath.fill_fit_tolerance_mm"]))
            except (ValueError, tk.TclError) as exc:
                messagebox.showerror("Invalid fill settings", str(exc)); return False
            active = (active if self.var_fill_outline.get() else []) + fills
            if not fills:
                self._status("Fill enabled, but no closed contours produced hatch lines.", WARN)

        compensation = self.cfg["toolpath.marker_compensation"]
        compensation_rules=self._marker_rules()
        fit_tolerance = (0.01 if self.workflow.get() == HIGH_VECTOR
                         else float(self.shared_error_mm.get()))
        automatic = self.var_order.get() == OrderStrategy.NEAREST_2OPT.value
        options = ToolpathOptions(order_strategy=OrderStrategy(self.var_order.get()),
                                  outline_only=self.workflow.get()!=HIGH_VECTOR and self.var_outline.get(),
                                  allow_reverse=automatic and self.var_allow_rev.get(),
                                  rotate_closed_starts=automatic,
                                  group_by_tool=automatic,
                                  marker_compensation=compensation,
                                  marker_compensation_layers=compensation_rules["layers"],
                                  marker_compensation_contours=compensation_rules["contours"],
                                  compensation_fit_tolerance_mm=fit_tolerance)
        try:
            self.toolpath = _run_toolpath(active, self.machine, options)
            self.toolpath_report = getattr(self.toolpath, "report", None)
        except RuntimeError as exc:
            if "requires Shapely" in str(exc):
                messagebox.showerror("Marker compensation unavailable",
                    "Inside/outside marker compensation needs Shapely.\n\n"
                    "Install it in the Python environment running this app:\n"
                    f'"{sys.executable}" -m pip install shapely\n\n'
                    "Then generate the toolpath again.")
                self._status("Install Shapely to use inside/outside compensation.",ERR)
                return False
            self._status("Toolpath planning error -- see dialog.", ERR)
            messagebox.showerror("Toolpath failed", str(exc))
            return False
        except Exception:
            self._status("Toolpath planning error -- see dialog.", ERR)
            messagebox.showerror("Toolpath failed", traceback.format_exc())
            return False

        if self.toolpath_report is not None:
            if size_filter_excluded:
                self.toolpath_report.warnings.append(
                    f"Physical size filter excluded {size_filter_excluded} enabled contour(s).")
            self.lbl_plan.configure(text=self.toolpath_report.summary()
                                    if hasattr(self.toolpath_report, "summary")
                                    else str(self.toolpath_report))
        message = "Toolpath generated. Review strokes, then continue to Robot & Export."
        self._status(message + (f" Size filter excluded {size_filter_excluded} enabled contour(s)."
                                if size_filter_excluded else ""),
                      WARN if size_filter_excluded else OK)
        self._sync_workspace_steps()
        return True

    def redraw_step2(self) -> None:
        c = self.canvas2
        c.delete("all")
        self._preview_pick_runs = []
        if not self.raw_contours:
            c.create_text(c.winfo_width() // 2, c.winfo_height() // 2,
                          text="Complete step 1 first", fill=MUTED, font=("Segoe UI", 13))
            return
        self._grid(c)
        mode = self.preview_mode.get()
        if mode == "raw":
            contour_indices = {ci.index: i for i, ci in enumerate(self.contour_infos)}
            for i, contour in enumerate(self.raw_contours):
                index = contour_indices.get(i + 1)
                selected = index is not None and index == self.selected
                self._poly(c, contour, COL_SEL if selected else COL_IMPORTED,
                           3 if selected else 2,
                           tags=((f"preview_contour_{index}",) if index is not None else ()))
        elif mode == "fitted":
            count = sum(len(ci.primitives) for ci in self.contour_infos)
            self._draw_toolpath_content(c, lambda: self._draw_fitted(c), count)
        elif self.toolpath is not None:
            if self.show["imported"].get():
                for contour in self.raw_contours:
                    self._poly(c, contour, COL_IMPORTED, 1, dash=(6, 4))
            count = sum(len(stroke.contour.primitives) for stroke in self.toolpath.strokes)
            self._draw_toolpath_content(c, lambda: self._draw_program(c), count)
        else:
            c.create_text(c.winfo_width() // 2, c.winfo_height() // 2,
                          text="Generate the toolpath to preview it",
                          fill=MUTED, font=("Segoe UI", 13))

    def _draw_fitted(self, c: tk.Canvas) -> None:
        for i, ci in enumerate(self.contour_infos):
            if not self.enabled[i]:
                continue
            self._draw_primitive_runs(
                c, getattr(ci, "primitives", []), self.preview_move_filters,
                width=3 if i == self.selected else 2,
                selected=i == self.selected, tags=(f"preview_contour_{i}",))

    def _draw_toolpath_content(self, canvas, draw, primitive_count):
        """Keep large toolpaths responsive while preserving contour picking."""
        if primitive_count < 1200:
            draw()
            return
        try:
            from PIL import Image, ImageDraw, ImageTk
        except ImportError:
            draw()
            return
        margin = 128
        bitmap_size = (max(1, canvas.winfo_width()) + 2 * margin,
                       max(1, canvas.winfo_height()) + 2 * margin)
        scale = 2 if bitmap_size[0] * bitmap_size[1] <= 1_500_000 else 1
        bitmap = Image.new("RGBA", (bitmap_size[0] * scale, bitmap_size[1] * scale))
        before = canvas.find_all()
        old_items = set(before)
        self._preview_bitmap_draw = (canvas, ImageDraw.Draw(bitmap), margin, scale)
        try:
            draw()
            if scale > 1:
                bitmap = bitmap.resize(bitmap_size, Image.Resampling.BOX)
            photo = ImageTk.PhotoImage(bitmap)
            canvas._preview_bitmap_photo = photo
            item = canvas.create_image(-margin, -margin, anchor="nw", image=photo,
                                       tags=("preview_raster", "preview_geometry_raster"))
            # Reference paths and grid stay behind the drawing; markers and
            # travel, which were created by draw(), remain in front of it.
            if before:
                canvas.tag_raise(item, before[-1])
            else:
                canvas.tag_lower(item)
        except (OverflowError, ValueError, tk.TclError):
            self._preview_bitmap_draw = None
            self._preview_pick_runs = []
            for item in canvas.find_all():
                if item not in old_items:
                    canvas.delete(item)
            draw()
        finally:
            self._preview_bitmap_draw = None

    @staticmethod
    def _primitive_name(primitive):
        return {PrimitiveKind.LINE: "LIN", PrimitiveKind.ARC: "CIRC",
                PrimitiveKind.SPLINE: "SPL"}[primitive.kind]

    @staticmethod
    def _primitive_color(name):
        return {"LIN": COL_DRAW, "CIRC": OK, "SPL": WARN}[name]

    def _draw_primitive_runs(self, canvas, primitives, filters, width=2,
                             selected=False, tags=()):
        """Combine touching same-color primitives into fewer Tk canvas items."""
        allowed = {key: value.get() for key, value in filters.items()}
        run = []
        run_color = None

        def flush():
            if len(run) >= 2:
                bitmap = self._preview_bitmap_draw
                if bitmap is not None and bitmap[0] is canvas and tags:
                    for tag in tags:
                        if tag.startswith("preview_contour_"):
                            index = int(tag.removeprefix("preview_contour_"))
                            xs, ys = zip(*run)
                            bounds = (min(xs), min(ys), max(xs), max(ys))
                            self._preview_pick_runs.append((index, bounds, run))
                            break
                self._poly(canvas, run, run_color, width, tags=tags)

        for primitive in primitives:
            name = self._primitive_name(primitive)
            if not allowed.get(name, False):
                flush()
                run = []
                run_color = None
                continue
            start = perf_counter()
            points = self._primitive_preview_points(primitive)
            if canvas is self.canvas1:
                self.preview_timings["sampling"] += perf_counter() - start
            if len(points) < 2:
                continue
            color = COL_SEL if selected else self._primitive_color(name)
            if run and color == run_color and math.dist(run[-1], points[0]) <= 1e-8:
                run.extend(points[1:])
            else:
                flush()
                run = list(points)
                run_color = color
        flush()

    def _select_preview_contour(self, event) -> None:
        """Select a visible plotted contour in the existing contour table."""
        def select(iid):
            if not self.tree.exists(iid):
                self._status("This contour is hidden by the size filter. Clear the filter to select it.", WARN)
                return
            self.toolpath_tabs.select(self.contours_scroll)
            self.tree.selection_set(iid)
            self.tree.see(iid)
            self._on_select()

        for item in reversed(event.widget.find_overlapping(
                event.x - 5, event.y - 5, event.x + 5, event.y + 5)):
            for tag in event.widget.gettags(item):
                if not tag.startswith("preview_contour_"):
                    continue
                select(tag.removeprefix("preview_contour_"))
                return

        # Large previews draw to a bitmap. Hit-test the original sampled
        # polylines in world coordinates so clicks still select real contours.
        wx, wy = self._to_world(event.x, event.y)
        tolerance = 6.0 / self.zoom
        for index, bounds, points in reversed(self._preview_pick_runs):
            x0, y0, x1, y1 = bounds
            if not (x0 - tolerance <= wx <= x1 + tolerance
                    and y0 - tolerance <= wy <= y1 + tolerance):
                continue
            for a, b in zip(points, points[1:]):
                dx, dy = b[0] - a[0], b[1] - a[1]
                denom = dx * dx + dy * dy
                t = (max(0.0, min(1.0, ((wx - a[0]) * dx + (wy - a[1]) * dy) / denom))
                     if denom else 0.0)
                if math.hypot(wx - (a[0] + t * dx), wy - (a[1] + t * dy)) <= tolerance:
                    select(str(index))
                    return

    def _fit_selected_contour(self) -> None:
        if self.selected is None or not 0 <= self.selected < len(self.contour_infos):
            self._status("Select a contour to zoom to it.", WARN)
            return
        contour = self.contour_infos[self.selected]
        paths = []
        if self.preview_mode.get() == "toolpath" and self.toolpath is not None:
            paths = [stroke.points for stroke in self.toolpath.strokes
                     if (stroke.contour.index == contour.index and stroke.points
                         and not stroke.contour.is_hatch_fill)]
        if not paths and contour.points:
            paths = [contour.points]
        if paths:
            self.fit_view(bounds=vector_io.bounds_of(paths))

    def _show_preview_symbols(self) -> None:
        messagebox.showinfo(
            "Toolpath preview symbols",
            "Blue LIN, green CIRC, and amber SPL show drawing motion. "
            "Dashed gray lines show travel between drawing blocks using the same tool. "
            "Tool-change motion is not shown.\n\n"
            "White dots mark stroke starts; arrows show drawing direction. "
            "A green circle marks a plunge location and an amber square marks a retract location. "
            "The markers show XY locations, not a view of vertical motion.\n\n"
            "Drag to pan, use the mouse wheel or +/- to zoom, and press Home or Fit to see the artwork. "
            "Click a drawn contour to select it.", parent=self)

    @staticmethod
    def _primitive_preview_points(primitive) -> List[Tuple[float, float]]:
        if primitive.kind is not PrimitiveKind.ARC or primitive.center is None:
            return primitive.points
        return _preview_arc(tuple(primitive.start), tuple(primitive.auxiliary), tuple(primitive.end),
                            tuple(primitive.center))

    # ============================================================ STEP 3: robot & export
    def _build_step3(self) -> None:
        f = ttk.Frame(self.step_host, style="Card.TFrame")
        self.f_step3 = f

        panes = ttk.Panedwindow(f, orient="horizontal")
        panes.pack(fill="both", expand=True)
        left_scroll = ScrollableFrame(panes, background=PANEL, padding=8)
        self.robot_settings_scroll = left_scroll
        panes.add(left_scroll, weight=2)
        left = left_scroll.content
        ttk.Label(left, text="Machine & program", style="Head.TLabel").pack(anchor="w")
        ttk.Label(left, text="Machine profile", style="Muted.TLabel").pack(anchor="w", pady=(10, 3))
        row = ttk.Frame(left, style="Card.TFrame"); row.pack(fill="x")
        self.cb_machine = ttk.Combobox(row, width=20, state="readonly")
        self.cb_machine.pack(side="left", fill="x", expand=True)
        add_tooltip(self.cb_machine,"Select the machine profile used for planning and KRL export.")
        self.cb_machine.bind("<<ComboboxSelected>>", self._on_machine_pick)
        ttk.Button(row, text="Settings...", command=self.open_machine_dialog).pack(side="left", padx=(6, 0))
        manage = ttk.Menubutton(row, text="Manage")
        profile_menu = tk.Menu(manage, tearoff=0)
        profile_menu.add_command(label="Duplicate profile...", command=self.duplicate_machine_profile)
        profile_menu.add_command(label="Set as default", command=self.set_default_machine_profile)
        profile_menu.add_separator()
        profile_menu.add_command(label="Delete profile...", command=self.delete_machine_profile)
        manage.configure(menu=profile_menu); manage.pack(side="left", padx=(6, 0))
        self.machine_profile_menu = profile_menu

        ttk.Label(left, text="KRL program name", style="Muted.TLabel").pack(anchor="w", pady=(12, 3))
        name_row = ttk.Frame(left, style="Card.TFrame"); name_row.pack(fill="x")
        self.var_program_name = tk.StringVar(value=self.machine.controller.program_name)
        ent = ttk.Entry(name_row, textvariable=self.var_program_name, width=20)
        ent.pack(side="left", fill="x", expand=True)
        add_tooltip(ent,"Start with a letter and use up to 24 letters, digits, or underscores. The name is validated when applied, previewed, or exported.")
        ent.bind("<Return>", lambda _e: self._apply_program_name())
        ttk.Button(name_row, text="Apply name", command=self._apply_program_name).pack(side="left", padx=(6, 0))

        ttk.Label(left, text="Machine summary", style="Head.TLabel").pack(anchor="w", pady=(14, 3))
        self.lbl_machine_summary = ttk.Label(left, text="", style="Muted.TLabel",
                                             wraplength=360, justify="left")
        self.lbl_machine_summary.pack(anchor="w", fill="x")

        ttk.Separator(left).pack(fill="x", pady=(14, 10))
        ttk.Label(left, text="Export checks", style="Head.TLabel").pack(anchor="w")
        self.lbl_dynamics = ttk.Label(left, text="Generate a toolpath to check export.",
                                      style="Muted.TLabel", wraplength=360, justify="left")
        self.lbl_dynamics.pack(anchor="w", fill="x", pady=(3, 0))
        robot_warning = ttk.Label(left, text="Spline blocks use KUKA CP interpolation. Verify placement, calibration and clearances in a matching KUKA simulator before robot use.",
                                  foreground=WARN, wraplength=360, justify="left")
        robot_warning.pack(anchor="w", fill="x", pady=(8, 0))

        ttk.Label(left, text="Tools in this toolpath", style="Head.TLabel").pack(anchor="w", pady=(14, 3))
        self.lbl_tool_mode = ttk.Label(left, text="", style="Muted.TLabel", wraplength=360, justify="left")
        self.lbl_tool_mode.pack(anchor="w", fill="x", pady=(0, 4))
        cols = ("tool", "strokes", "speed")
        tools_table = ttk.Frame(left, style="Card.TFrame")
        tools_table.pack(fill="x")
        self.tree_tools = ttk.Treeview(tools_table, columns=cols, show="headings", height=2)
        for c, t, w in (("tool", "Tool", 150), ("strokes", "Strokes", 65),
                        ("speed", "Draw speed", 90)):
            self.tree_tools.heading(c, text=t)
            self.tree_tools.column(c, width=w, minwidth=55, anchor="w" if c == "tool" else "center")
        tool_scrollbar = ttk.Scrollbar(tools_table, orient="vertical", command=self.tree_tools.yview)
        self.tree_tools.configure(yscrollcommand=tool_scrollbar.set)
        self.tree_tools.pack(side="left", fill="x", expand=True)
        tool_scrollbar.pack(side="right", fill="y")
        tool_actions = ttk.Frame(left, style="Card.TFrame")
        tool_actions.pack(fill="x", pady=(10, 4))
        self.btn_tool_setup = ttk.Button(tool_actions, text="Tool setup...",
                                         command=lambda: self.open_machine_dialog(focus_tools=True))
        self.btn_tool_setup.pack(side="left")
        ttk.Button(tool_actions, text="Tool calibration...",
                   command=lambda: open_calibration_dialog(self, self.machine)).pack(side="left", padx=(6, 0))

        def wrap_robot_labels(event):
            width = max(160, event.width - 20)
            for label in (robot_warning, self.lbl_machine_summary, self.lbl_dynamics, self.lbl_tool_mode):
                if int(label.cget("wraplength")) != width:
                    label.configure(wraplength=width)

        left_scroll.canvas.bind("<Configure>", wrap_robot_labels, add="+")

        side = ttk.Frame(panes, style="Card.TFrame", padding=(10, 6, 4, 0))
        panes.add(side, weight=3)
        head = ttk.Frame(side, style="Card.TFrame")
        head.pack(fill="x", pady=(0, 6))
        ttk.Label(head, text="Generated KRL", style="Head.TLabel").pack(side="left")
        self.export_button = ttk.Button(head, text="Export KRL...", style="Accent.TButton",
                                        command=self.export)
        self.export_button.pack(side="right")
        ttk.Button(head, text="Preview motion", command=self.simulate_generated).pack(side="right", padx=(6, 8))

        file_row = ttk.Frame(side, style="Card.TFrame"); file_row.pack(fill="x", pady=(0, 5))
        ttk.Label(file_row, text="File", style="Muted.TLabel").pack(side="left", padx=(0, 6))
        self.code_file_var = tk.StringVar(value="")
        self.cb_code_file = ttk.Combobox(file_row, textvariable=self.code_file_var,
                                         state="disabled", width=20)
        self.cb_code_file.pack(side="left", fill="x", expand=True)
        add_tooltip(self.cb_code_file,"Select which generated KRL file to inspect in the read-only preview.")
        self.cb_code_file.bind("<<ComboboxSelected>>", self._show_generated_file)
        self.lbl_code = ttk.Label(file_row, text="Read-only preview", style="Muted.TLabel")
        self.lbl_code.pack(side="right", padx=(8, 0))

        code_view=ttk.Frame(side,style="Card.TFrame"); code_view.pack(fill="both",expand=True,pady=(6,0))
        self.txt = tk.Text(code_view, bg="#171a20", fg=FG, insertbackground=FG,
                           font=("Consolas", 9), wrap="none", relief="flat", width=60,
                           padx=8, pady=8)
        ys = ttk.Scrollbar(code_view, orient="vertical", command=self.txt.yview)
        xs = ttk.Scrollbar(code_view, orient="horizontal", command=self.txt.xview)
        self.txt.configure(yscrollcommand=ys.set,xscrollcommand=xs.set)
        self.txt.grid(row=0,column=0,sticky="nsew")
        ys.grid(row=0,column=1,sticky="ns")
        xs.grid(row=1,column=0,sticky="ew")
        code_view.rowconfigure(0,weight=1); code_view.columnconfigure(0,weight=1)
        self.txt.tag_configure("cmt", foreground=MUTED)
        self.txt.tag_configure("mov", foreground=COL_DRAW)
        self.txt.tag_configure("sys", foreground=WARN)
        self.txt.configure(state="disabled")

        self._sync_machine_profiles()

    def _apply_program_name(self) -> bool:
        name=self.var_program_name.get().strip().upper()
        if not __import__("re").match(r"^[A-Z][A-Z0-9_]{0,23}$", name):
            messagebox.showerror("Invalid KRL name", "Use 1-24 characters: start with A-Z, then A-Z, 0-9, or underscore.")
            return False
        self.var_program_name.set(name)
        if name == self.machine.controller.program_name:
            return True
        self.machine.controller.program_name=name
        self.export_files={}
        if self.toolpath is not None:
            self._emit_code()
        self._refresh_machine_summary()
        self._status(f"Program renamed to {name}.", OK); return True

    def simulate_generated(self) -> None:
        if hasattr(self, "var_program_name") and not self._apply_program_name(): return
        if self.toolpath is None and not self._generate_toolpath_now(): return
        if not self.export_files: self._emit_code()
        program=next(((k,v) for k,v in self.export_files.items() if k.lower().endswith(".src")),None)
        if not program:
            messagebox.showerror("KRL Playback", "KRL generation did not produce a .src program."); return
        name,src=program
        trace = (self._generated_trace_metadata
                 if src == self._generated_trace_source else None)
        self.krl_sim.set_krl(src, name=f"Generated: {name}", trace_metadata=trace)
        self._goto_step(3)

    def _build_step4(self) -> None:
        f=ttk.Frame(self.step_host,style="Card.TFrame"); self.f_step4=f
        self.krl_sim=KrlSimulatorFrame(f,BG,FG,on_generated=self.simulate_generated)
        self.krl_sim.pack(fill="both",expand=True)

    def _refresh_step4(self) -> None:
        if not self.export_files and self.toolpath is not None:self._emit_code()
        program=next(((k,v) for k,v in self.export_files.items() if k.lower().endswith(".src")),None)
        if program and self.krl_sim.source_kind != "external":
            name,src=program
            trace = (self._generated_trace_metadata
                     if src == self._generated_trace_source else None)
            if (self.krl_sim.text != src or self.krl_sim.source_kind != "generated"
                    or self.krl_sim.trace_metadata != trace):
                self.krl_sim.set_krl(src, name=f"Generated: {name}", trace_metadata=trace)

    def _refresh_step3(self) -> None:
        if self.toolpath is None:
            if not self._generate_toolpath_now():
                self._goto_step(1)
                return
        self._emit_code()
        self._refresh_machine_summary()
        self._refresh_tool_usage()

    def _emit_code(self) -> None:
        if self.toolpath is None:
            self.export_files = {}
            self._status("Generate a toolpath before exporting KRL.", WARN)
            return
        try:
            if self.workflow.get()!=HIGH_VECTOR:
                self.machine.primitive_fit_options=self._shared_geometry_options().primitive_options()
            primitive_count = sum(
                len(getattr(getattr(stroke, "contour", None), "primitives", ()))
                for stroke in getattr(self.toolpath, "strokes", ()))
            if primitive_count >= 1200:
                result = self._artwork_task(
                    "Generating KRL", "Preparing the robot program for playback and export.",
                    _run_export, self.toolpath, self.machine)
            else:
                result = _run_export(self.toolpath, self.machine)
            self.export_files = _export_files(result)
            from krl_preview import generated_trace_metadata
            self._generated_trace_source = next(
                (text for name, text in self.export_files.items() if name.lower().endswith(".src")), "")
            try:
                self._generated_trace_metadata = generated_trace_metadata(
                    self._generated_trace_source, getattr(result, "program", None), self.machine)
            except (AttributeError, TypeError, ValueError):
                # Missing preview metadata must not invalidate otherwise valid KRL.
                self._generated_trace_metadata = None
            warns = _export_warnings(result)
        except Exception:
            self.export_files = {}
            self._refresh_generated_files()
            self.lbl_dynamics.configure(text="KRL generation failed; review the error and try again.", foreground=ERR)
            self._sync_workspace_steps()
            self._status("Export generation error -- see dialog.", ERR)
            messagebox.showerror("Export failed", traceback.format_exc())
            return

        self._refresh_generated_files()
        if warns:
            self.lbl_dynamics.configure(text="\n".join(f"• {warning}" for warning in warns), foreground=WARN)
        else:
            self.lbl_dynamics.configure(text="No export warnings reported.", foreground=OK)
        self._sync_workspace_steps()

    def _refresh_generated_files(self) -> None:
        """Keep the selected read-only preview aligned with the exported files."""
        names = list(self.export_files)
        selected = self.code_file_var.get()
        if selected not in self.export_files:
            selected = next((name for name in names if name.lower().endswith(".src")),
                            names[0] if names else "")
        self.cb_code_file.configure(values=names, state="readonly" if names else "disabled")
        self.code_file_var.set(selected)
        self._show_generated_file()

    def _show_generated_file(self, _event=None) -> None:
        text = self.export_files.get(self.code_file_var.get(), "")
        self.txt.configure(state="normal")
        self.txt.delete("1.0", "end")
        groups = []
        for line in text.splitlines():
            stripped = line.lstrip()
            tag = ("cmt" if stripped.startswith(";")
                   else "mov" if stripped.startswith(("LIN", "PTP", "CIRC", "SLIN", "SCIRC", "SPL"))
                   else "sys" if stripped.startswith("$") else "")
            if groups and groups[-1][0] == tag:
                groups[-1][1].append(line + "\n")
            else:
                groups.append((tag, [line + "\n"]))
        # One Tcl insertion per batch avoids thousands of UI calls for large jobs.
        for start in range(0, len(groups), 256):
            args = []
            for tag, lines in groups[start:start + 256]:
                args.extend(("".join(lines), tag))
            self.txt.insert("end", *args)
        self.txt.configure(state="disabled")
        self.lbl_code.configure(text=f"Read-only • {len(text.splitlines()):,} lines")

    def _refresh_machine_summary(self) -> None:
        m = self.machine
        ws = getattr(m, "workspace", None)
        env = ""
        if ws is not None:
            try:
                env = (f"envelope X[{ws.x_min:.0f}, {ws.x_max:.0f}] "
                       f"Y[{ws.y_min:.0f}, {ws.y_max:.0f}] mm, "
                       f"draw Z {ws.draw_z:.1f}, standoff {ws.standoff_z:.1f}, "
                       f"clearance {ws.clearance_z:.1f}")
            except AttributeError:
                env = "(workspace fields unavailable -- check Workspace dataclass)"
        ctl = getattr(m, "controller", None)
        ctl_name = getattr(ctl, "program_name", "?") if ctl else "?"
        if hasattr(self, "var_program_name") and self.var_program_name.get() != ctl_name:
            self.var_program_name.set(ctl_name)
        self.lbl_machine_summary.configure(
            text=f"{getattr(m, 'name', '(unnamed)')}  |  "
                 f"robot: {getattr(m, 'robot_model', '?')}  |  program: {ctl_name}\n{env}")

    def _refresh_tool_usage(self) -> None:
        self.tree_tools.delete(*self.tree_tools.get_children())
        library = self.machine.tool_library
        active = library.active
        description = (f"Simple: all artwork uses {active.name if active else 'the selected tool'}."
                       if library.mode == "simple" else
                       "Advanced: artwork colors can select different tools.")
        self.lbl_tool_mode.configure(text=description)
        if self.toolpath is None:
            return
        counts: Dict[str, int] = {}
        for st in getattr(self.toolpath, "strokes", []):
            counts[st.tool_id] = counts.get(st.tool_id, 0) + 1
        self.tree_tools.configure(height=max(1, min(4, len(counts))))
        lib = getattr(self.machine, "tool_library", None)
        for tool_id, n in counts.items():
            tool = None
            if lib is not None:
                get = getattr(lib, "get", None)
                tool = get(tool_id) if callable(get) else None
            name = getattr(tool, "name", tool_id)
            speed = f"{getattr(tool, 'draw_speed_ms', 0):.3f} m/s" if tool else "?"
            self.tree_tools.insert("", "end", values=(name, n, speed))

    # -------------------------------------------------- machine profile mgmt
    def _sync_machine_profiles(self) -> None:
        names = _profile_names(self.machine_store)
        self.cb_machine.configure(values=names)
        if getattr(self.machine, "name", None) in names:
            self.cb_machine.set(self.machine.name)

    def _on_machine_pick(self, _evt=None) -> None:
        name = self.cb_machine.get()
        if not name:
            return
        previous_machine = self.machine
        try:
            self.machine = _profile_load(self.machine_store, name)
        except Exception as exc:
            messagebox.showerror("Load failed", str(exc))
            return
        self._refresh_for_machine_change(previous_machine)
        self._status(f"Machine profile '{name}' loaded.", OK)

    def _refresh_for_machine_change(self, previous_machine) -> None:
        """Refit only when profile settings change accepted drawing cost."""
        from motion_cost import MotionCostProfile
        cost_changed = (MotionCostProfile.from_controller(previous_machine.controller) !=
                        MotionCostProfile.from_controller(self.machine.controller))
        self._render_color_layer_selector()
        if self.result is not None:
            self._queue_refresh(1 if cost_changed else 2,
                                invalidate_step=0 if cost_changed else 1)
        else:
            self._invalidate_from(0 if cost_changed else 1)
        self._refresh_tool_usage()

    def open_machine_dialog(self, *, focus_tools=False) -> None:
        def _applied(new_profile: MachineProfile) -> None:
            previous_machine = self.machine
            self.machine = new_profile
            self._sync_machine_profiles()
            self._refresh_for_machine_change(previous_machine)
            self._status("Machine settings applied.", OK)
        dialog = open_machine_settings(self, self.machine_store, self.machine, on_applied=_applied)
        if focus_tools:
            dialog.tool_tab.master.select(dialog.tool_tab)

    def duplicate_machine_profile(self) -> None:
        name = self.cb_machine.get()
        if not name:
            return
        new_name = simpledialog.askstring("Duplicate profile", "New profile name:",
                                          initialvalue=f"{name} copy", parent=self)
        if not new_name:
            return
        try:
            _profile_duplicate(self.machine_store, name, new_name)
        except Exception as exc:
            messagebox.showerror("Duplicate failed", str(exc))
            return
        self._sync_machine_profiles()
        self.cb_machine.set(new_name)
        self._status(f"Duplicated '{name}' -> '{new_name}'.", OK)

    def delete_machine_profile(self) -> None:
        name = self.cb_machine.get()
        if not name:
            return
        if messagebox.askyesno("Delete", f"Delete machine profile '{name}'?"):
            try:
                _profile_delete(self.machine_store, name)
            except Exception as exc:
                messagebox.showerror("Delete failed", str(exc))
                return
            self._sync_machine_profiles()
            self._status(f"Deleted '{name}'.", MUTED)

    def set_default_machine_profile(self) -> None:
        name = self.cb_machine.get()
        if not name:
            return
        try:
            _profile_set_default(self.machine_store, name)
        except Exception as exc:
            messagebox.showerror("Failed", str(exc))
            return
        self._status(f"'{name}' will load automatically at startup.", OK)

    def import_machine_profile(self) -> None:
        p = filedialog.askopenfilename(title="Import machine profile",
                                       filetypes=[("JSON", "*.json"), ("All files", "*.*")])
        if not p:
            return
        try:
            name = _profile_import(self.machine_store, Path(p))
        except Exception as exc:
            messagebox.showerror("Import failed", str(exc))
            return
        self._sync_machine_profiles()
        self._status(f"Imported machine profile '{name}'.", OK)

    def export_machine_profile(self) -> None:
        name = self.cb_machine.get()
        if not name:
            messagebox.showinfo("No profile", "Select a machine profile first.")
            return
        p = filedialog.asksaveasfilename(title="Export machine profile", initialfile=f"{name}.json",
                                         defaultextension=".json",
                                         filetypes=[("JSON", "*.json")])
        if not p:
            return
        try:
            _profile_export(self.machine_store, name, Path(p))
        except Exception as exc:
            messagebox.showerror("Export failed", str(exc))
            return
        self._status(f"Exported '{name}' to {p}.", OK)

    # ============================================================ portable project files
    def _project_fingerprint(self):
        """Summarize the state that would be written to a project file."""
        import hashlib
        try:
            state = {
                "source": str(self.selected_source_path or ""),
                "workflow": self.workflow.get(),
                "job_settings": self.cfg.to_dict(),
                "machine_profile": self.machine.to_dict(),
                "runtime": self._project_runtime_state(),
                "shared_error": self.shared_error_mm.get(),
                "fill_tolerance": self.var_fill_fit_tolerance.get(),
                "artwork_fields": {key: variable.get()
                                   for key, variable in self._field_variables.items()},
            }
            content = json.dumps(state, sort_keys=True, separators=(",", ":"), allow_nan=False)
            return hashlib.sha256(content.encode("utf-8")).hexdigest()
        except (ValueError, TypeError, tk.TclError):
            return None

    def _confirm_project_replacement(self, action: str) -> bool:
        if self.selected_source_path is None:
            return True
        current = self._project_fingerprint()
        if current is not None and current == self._saved_project_fingerprint:
            return True
        answer = messagebox.askyesnocancel(
            "Unsaved project", f"Save the current artwork and settings before {action}?",
            parent=self)
        if answer is None:
            return False
        return bool(self.save_project()) if answer else True

    def _project_runtime_state(self) -> Dict[str, object]:
        def value(name, default):
            variable=getattr(self,name,None)
            if variable is None:
                return default
            try:
                return variable.get()
            except (tk.TclError,TypeError,ValueError):
                return default

        try:
            selected=self._selected_contour_indices()
        except (AttributeError,tk.TclError,ValueError):
            selected=[]
        selected_ids=[self.contour_infos[i].index for i in selected
                      if 0<=i<len(self.contour_infos)]
        return {
            "text_overrides":self.text_overrides,
            "keep_approved_ocr":value("keep_approved_ocr",True),
            "contours":{
                "order":[ci.index for ci in self.contour_infos],
                "enabled_by_id":{str(ci.index):bool(self.enabled[i])
                                 for i,ci in enumerate(self.contour_infos)
                                 if i<len(self.enabled)},
                "reversed_ids":sorted(self.reversed_contour_ids),
            },
            "toolpath_options":{
                "order":value("var_order",OrderStrategy.NEAREST_2OPT.value),
                "outline_only":value("var_outline",False),
                "allow_reverse":value("var_allow_rev",True),
                "fill":value("var_fill",False),
                "fill_spacing_mm":value("var_fill_spacing",2.0),
                "fill_angle_deg":value("var_fill_angle",0.0),
                "fill_inset_mm":value("var_fill_inset",0.25),
                "fill_min_length_mm":value("var_fill_min_length",0.5),
                "fill_crosshatch":value("var_fill_cross",False),
                "fill_alternate":value("var_fill_alternate",True),
                "fill_outline":value("var_fill_outline",True),
                "fill_selected_only":value("var_fill_selected_only",False),
                "size_min_mm":self.contour_size_min_mm,
                "size_max_mm":self.contour_size_max_mm,
                "selected_contour_ids":selected_ids,
                "marker_scope":value("var_marker_scope","Entire artwork"),
                "marker_target":value("var_marker_target","All artwork"),
            },
            "progress":{
                "imported":self.result is not None and not self.processing_pending,
                "contours_fitted":bool(self.contour_fit_ready),
                "geometry_fitted":bool(self.geometry_fit_ready),
                "artwork_approved":bool(self.artwork_approved),
                "toolpath_generated":self.toolpath is not None,
            },
        }

    def _write_project(self,path:Path) -> bool:
        source=self.selected_source_path
        if source is None:
            messagebox.showinfo("No artwork selected","Choose an image or vector file before saving a project.")
            return False
        try:
            focused = self.focus_get()
            commit = self._field_commit_callbacks.get(str(focused)) if focused is not None else None
            if commit is not None and not commit():
                return False
            self._sync_shared_error()
            fill_tolerance=float(self.var_fill_fit_tolerance.get())
            if not math.isfinite(fill_tolerance) or fill_tolerance<=0:
                raise ValueError("Fill path fit tolerance must be positive and finite.")
            self.cfg["toolpath.fill_fit_tolerance_mm"]=fill_tolerance
            manifest={
                "workflow":self.workflow.get(),
                "job_settings":self.cfg.to_dict(),
                "machine_profile":self.machine.to_dict(),
                "runtime":self._project_runtime_state(),
            }
            saved_path=write_project_file(path,source,manifest)
        except Exception as exc:
            messagebox.showerror("Save project failed",f"{type(exc).__name__}: {exc}")
            return False
        self.project_path=saved_path
        self._saved_project_fingerprint=self._project_fingerprint()
        self.title(f"Vector2KRL — {saved_path.name}")
        self._status(f"Project saved with artwork and export settings: {saved_path.name}",OK)
        return True

    def save_project(self) -> bool:
        if self.project_path is None:
            return self.save_project_as()
        return self._write_project(self.project_path)

    def save_project_as(self) -> bool:
        source=self.selected_source_path
        initial=(f"{source.stem}{PROJECT_EXTENSION}" if source is not None
                 else f"Untitled{PROJECT_EXTENSION}")
        initial_dir=(self.project_path.parent if self.project_path is not None else
                     source.parent if source is not None else None)
        path=filedialog.asksaveasfilename(
            title="Save Vector2KRL project",initialdir=initial_dir,
            initialfile=initial,defaultextension=PROJECT_EXTENSION,
            filetypes=[("Vector2KRL project",f"*{PROJECT_EXTENSION}"),
                       ("All files","*.*")])
        if path:
            return self._write_project(Path(path))
        return False

    @staticmethod
    def _validated_project_text_overrides(raw) -> List[dict]:
        if not isinstance(raw,list):
            raise ValueError("Project text replacements must be a list.")
        result=[]
        for item in raw:
            if not isinstance(item,dict):
                raise ValueError("A saved text replacement is invalid.")
            region=item.get("region")
            loops=item.get("loops")
            color=item.get("color")
            if not isinstance(region,(list,tuple)) or len(region)!=4:
                raise ValueError("A saved text region is invalid.")
            if not isinstance(loops,list) or not loops:
                raise ValueError("A saved replacement outline is missing.")
            try:
                region=[float(v) for v in region]
                loops=[[[float(point[0]),float(point[1])] for point in loop]
                       for loop in loops if isinstance(loop,(list,tuple))]
            except (TypeError,ValueError,IndexError) as exc:
                raise ValueError("A saved replacement outline contains invalid coordinates.") from exc
            if not all(math.isfinite(v) for v in region) or not loops:
                raise ValueError("A saved replacement outline contains invalid coordinates.")
            if any(len(loop)<3 or not all(math.isfinite(x) and math.isfinite(y)
                    for x,y in loop) for loop in loops):
                raise ValueError("A saved replacement outline contains invalid coordinates.")
            if not isinstance(color,str) or len(color)!=7 or not color.startswith("#"):
                raise ValueError("A saved replacement color is invalid.")
            try:int(color[1:],16)
            except ValueError as exc:raise ValueError("A saved replacement color is invalid.") from exc
            result.append({"region":region,"loops":loops,"color":color.lower()})
            if "glyph_boxes" in item:
                boxes=item["glyph_boxes"]
                if not isinstance(boxes,list) or not boxes or any(
                    not isinstance(box,(list,tuple)) or len(box)!=4 or
                    not all(isinstance(v,(int,float)) and math.isfinite(v) for v in box)
                    or box[2]<=box[0] or box[3]<=box[1] for box in boxes):
                    raise ValueError("Invalid saved letter positions.")
                result[-1]["glyph_boxes"]=boxes
        return result

    def _restore_project_toolpath_options(self,raw) -> None:
        if not isinstance(raw,dict):
            raw={}
        def boolean(key,default):
            value=raw.get(key,default)
            return value if isinstance(value,bool) else default
        def number(key,default):
            try:value=float(raw.get(key,default))
            except (TypeError,ValueError):return default
            return value if math.isfinite(value) else default
        order=raw.get("order",OrderStrategy.NEAREST_2OPT.value)
        self.var_order.set(OrderStrategy.AS_IMPORTED.value if order == OrderStrategy.AS_IMPORTED.value else OrderStrategy.NEAREST_2OPT.value)
        self.var_outline.set(boolean("outline_only",False))
        self.var_allow_rev.set(boolean("allow_reverse",True))
        self.var_fill.set(boolean("fill",False))
        self.var_fill_spacing.set(number("fill_spacing_mm",2.0))
        self.var_fill_angle.set(number("fill_angle_deg",0.0))
        self.var_fill_inset.set(number("fill_inset_mm",0.25))
        self.var_fill_min_length.set(number("fill_min_length_mm",0.5))
        self.var_fill_cross.set(boolean("fill_crosshatch",False))
        self.var_fill_alternate.set(boolean("fill_alternate",True))
        self.var_fill_outline.set(boolean("fill_outline",True))
        self.var_fill_selected_only.set(boolean("fill_selected_only",False))
        self.var_fill_fit_tolerance.set(self.cfg["toolpath.fill_fit_tolerance_mm"])
        low=raw.get("size_min_mm");high=raw.get("size_max_mm")
        def bound(value):
            if value is None:return None
            try:value=float(value)
            except (TypeError,ValueError):return None
            return value if math.isfinite(value) and value>=0 else None
        low,high=bound(low),bound(high)
        if low is not None and high is not None and low>high:
            low=high=None
        self.contour_size_min_mm,self.contour_size_max_mm=low,high
        self.contour_size_min_var.set("" if low is None else f"{low:g}")
        self.contour_size_max_var.set("" if high is None else f"{high:g}")
        scope=raw.get("marker_scope","Entire artwork")
        self.var_marker_scope.set(scope if scope in ("Entire artwork","Layer","Contour")
                                  else "Entire artwork")
        target=raw.get("marker_target","All artwork")
        self.var_marker_target.set(target if isinstance(target,str) else "All artwork")
        self._sync_fill_options_visibility()

    def _restore_project_contour_state(self,runtime,options) -> None:
        if not self.geometry_fit_ready:
            return
        contour_state=runtime.get("contours",{}) if isinstance(runtime,dict) else {}
        if not isinstance(contour_state,dict):
            contour_state={}
        by_id={int(ci.index):ci for ci in self.contour_infos}
        reversed_ids=set()
        raw_reversed=contour_state.get("reversed_ids",[])
        if isinstance(raw_reversed,list):
            reversed_ids={value for value in raw_reversed
                          if isinstance(value,int) and not isinstance(value,bool)
                          and value in by_id}
        if reversed_ids:
            from reconstruction import reverse_primitives
            for contour_id in reversed_ids:
                contour=by_id[contour_id]
                contour.points.reverse()
                contour.primitives=reverse_primitives(contour.primitives)
                contour.arcs=[]
        order=contour_state.get("order",[])
        ordered_ids=[]
        if isinstance(order,list):
            for value in order:
                if (isinstance(value,int) and not isinstance(value,bool) and
                        value in by_id and value not in ordered_ids):
                    ordered_ids.append(value)
        ordered_ids.extend(value for value in by_id if value not in ordered_ids)
        self.contour_infos=[by_id[value] for value in ordered_ids]
        self.contour_order_ids=list(ordered_ids)
        self.reversed_contour_ids=reversed_ids
        enabled_by_id=contour_state.get("enabled_by_id",{})
        if not isinstance(enabled_by_id,dict):
            enabled_by_id={}
        self.enabled=[(enabled_by_id.get(str(ci.index))
                       if isinstance(enabled_by_id.get(str(ci.index)),bool) else True)
                      for ci in self.contour_infos]
        self.contour_enabled_by_id={int(ci.index):bool(self.enabled[i])
                                    for i,ci in enumerate(self.contour_infos)}
        self._refresh_tree(preserve_selection=False)
        selected_ids=options.get("selected_contour_ids",[]) if isinstance(options,dict) else []
        selected_ids={value for value in selected_ids if isinstance(value,int)
                      and not isinstance(value,bool)} if isinstance(selected_ids,list) else set()
        visible=set(self.tree.get_children()) if hasattr(self,"tree") else set()
        rows=[str(index) for index,ci in enumerate(self.contour_infos)
              if ci.index in selected_ids and str(index) in visible]
        if rows:
            self.tree.selection_set(*rows)
        self._on_select()

    def open_project(self) -> None:
        path=filedialog.askopenfilename(
            title="Open Vector2KRL project",
            filetypes=[("Vector2KRL project",f"*{PROJECT_EXTENSION}"),
                       ("All files","*.*")])
        if not path:
            return
        if not self._confirm_project_replacement("opening another project"):
            return
        new_tempdir=None
        try:
            document,source,new_tempdir=read_project_file(Path(path))
            workflow=document.get("workflow")
            if workflow not in WORKFLOWS:
                raise ValueError("The project has an unknown source workflow.")
            settings_data=document.get("job_settings")
            machine_data=document.get("machine_profile")
            runtime=document.get("runtime",{})
            if not isinstance(settings_data,dict) or not isinstance(machine_data,dict):
                raise ValueError("The project is missing job or machine settings.")
            if not isinstance(runtime,dict):
                raise ValueError("The project runtime data is invalid.")
            from image_trace import RASTER_EXTENSIONS
            is_image=source.suffix.lower() in RASTER_EXTENSIONS
            if is_image!=(workflow==IMAGE):
                raise ValueError("The saved artwork file does not match its workflow.")
            config=Config.from_dict(settings_data)
            machine=MachineProfile.from_dict(machine_data)
            text_overrides=self._validated_project_text_overrides(
                runtime.get("text_overrides",[]))
            progress=runtime.get("progress",{})
            if not isinstance(progress,dict):
                raise ValueError("The project workflow progress is invalid.")
            options=runtime.get("toolpath_options",{})
            if not isinstance(options,dict):
                raise ValueError("The saved toolpath settings are invalid.")
        except Exception as exc:
            if new_tempdir is not None:
                new_tempdir.cleanup()
            messagebox.showerror("Open project failed",f"{type(exc).__name__}: {exc}")
            return

        old_tempdir=self._project_tempdir
        self._discard_processed_artwork()
        self.workflow.set(workflow)
        self.cfg=config
        self.machine=machine
        self.shared_error_mm.set(self.cfg["geo.total_error_mm"])
        self.var_marker_compensation.set(self.cfg["toolpath.marker_compensation"])
        self.image_trace_settings={}
        self.keep_approved_ocr.set(runtime.get('keep_approved_ocr',True) is not False)
        self.text_overrides=text_overrides
        self._text_source=str(source)
        self.selected_source_path=source
        self.processing_pending=True
        self.source_stage_index=0
        self.project_path=Path(path)
        self._saved_project_fingerprint=None
        self._project_tempdir=new_tempdir
        self._restore_project_toolpath_options(options)
        self._rebuild_settings1()
        if text_overrides and hasattr(self,"text_panel"):
            count=len(text_overrides)
            self.text_panel.status.configure(
                text=f"Restored {count} approved text replacement{'s' if count!=1 else ''}.")
        self._update_toolpath_mode_ui()
        self._sync_job_profiles()
        self.job_profile_var.set("")
        self._sync_machine_profiles()
        self.cb_machine.set(f"{self.machine.name} (project)")
        self._refresh_machine_summary()
        self.title(f"Vector2KRL — {self.project_path.name}")
        opened_status=True
        try:
            self._load_staged_preview()
            if self._staged_preview_world_contours:
                self.fit_view()
            self._sync_overlay_controls()
        except Exception as exc:
            opened_status=False
            self._status(f"Project artwork preview failed: {exc}",WARN)

        imported=progress.get("imported") is True
        if imported:
            try:
                if not self._load(source):
                    raise ValueError("The source artwork could not be imported.")
                self.processing_pending=False
                self.artwork_approved=(
                    progress.get("artwork_approved") is True or
                    progress.get("toolpath_generated") is True)
                self._show_source_stage(1)
                if workflow==IMAGE and progress.get("contours_fitted") is True:
                    if not self._fit_image_contours():
                        raise ValueError("The saved contour fit could not be rebuilt.")
                geometry_saved=progress.get("geometry_fitted") is True
                if workflow==HIGH_VECTOR:
                    geometry_saved=self.geometry_fit_ready
                if (workflow!=HIGH_VECTOR and geometry_saved and
                        (workflow!=IMAGE or self.contour_fit_ready)):
                    if not self._process_geometry():
                        raise ValueError("The saved robot geometry fit could not be rebuilt.")
                self._restore_project_contour_state(runtime,options)
                self._refresh_marker_targets()
                target=options.get("marker_target")
                if isinstance(target,str) and target in self._marker_target_map:
                    self.var_marker_target.set(target)
                    self._sync_marker_mode()
                if (progress.get("toolpath_generated") is True and
                        self.geometry_fit_ready and self._generate_toolpath_now()):
                    self._goto_step(2)
                elif self.geometry_fit_ready and workflow!=HIGH_VECTOR:
                    self._goto_step(1)
                self._sync_source_actions()
                self.redraw_step1()
                self.redraw_step2()
            except Exception as exc:
                opened_status=False
                messagebox.showerror("Project workflow could not be rebuilt",
                                     f"{type(exc).__name__}: {exc}\n\n"
                                     "The artwork and settings remain loaded; continue from the current step.")
                self._status("Project loaded, but part of its saved workflow needs to be run again.",WARN)
        else:
            self._show_source_stage(0)
            self._sync_source_actions()
            self.redraw_step1()
            if opened_status:
                self._status("Project opened. Review the common import page, then run the workflow.",OK)
        if old_tempdir is not None:
            old_tempdir.cleanup()
        if opened_status:
            self._saved_project_fingerprint=self._project_fingerprint()
            self._status(f"Opened project {self.project_path.name}.",OK)

    def _close_app(self) -> None:
        if not self._confirm_project_replacement("closing the app"):
            return
        if self._project_tempdir is not None:
            self._project_tempdir.cleanup()
            self._project_tempdir=None
        self.destroy()

    # ============================================================ job (artwork) profiles
    def save_job_profile(self):
        name=simpledialog.askstring("Save job settings profile","Profile name",initialvalue=self.cfg.name,parent=self)
        if not name:return
        if not __import__("re").fullmatch(r"[A-Za-z0-9 _-]{1,80}",name):
            messagebox.showerror("Invalid name","Use letters, numbers, spaces, underscores or dashes.");return
        try:
            self._sync_shared_error()
            self.job_profiles.save(self.cfg,name)
            self._sync_job_profiles()
            self._status("Job settings profile saved, including image interpretation and reconstruction settings.",OK)
        except Exception as exc:messagebox.showerror("Save failed",str(exc))

    def _sync_job_profiles(self) -> None:
        names = self.job_profiles.list()
        self.job_profile_menu.delete(2, "end")
        self.job_profile_var.set(self.cfg.name if self.cfg.name in names else "")
        if names:
            for name in names:
                self.job_profile_menu.add_radiobutton(
                    label=name, variable=self.job_profile_var, value=name,
                    command=self._on_job_profile_pick)
        else:
            self.job_profile_menu.add_command(label="No saved job presets", state="disabled")

    def _on_job_profile_pick(self, _evt=None) -> None:
        name = self.job_profile_var.get()
        if not name:
            return
        try:
            self.cfg = self.job_profiles.load(name)
        except Exception as exc:
            self.job_profile_var.set(self.cfg.name if self.cfg.name in self.job_profiles.list() else "")
            messagebox.showerror("Load failed", str(exc))
            return
        self.shared_error_mm.set(self.cfg["geo.total_error_mm"])
        self.var_marker_compensation.set(self.cfg["toolpath.marker_compensation"])
        self.image_trace_settings={}
        self._rebuild_settings1()
        if self.result is not None or self.selected_source_path is not None:
            self._mark_workflow_pending(f"Loaded job profile '{name}'")
        else:
            self._status(f"Loaded job profile '{name}'. Choose artwork and run the workflow when ready.", OK)

    # ============================================================ export (final)
    def export(self) -> None:
        if hasattr(self, "var_program_name") and not self._apply_program_name():
            return
        if not self.export_files:
            self._refresh_step3()
        if not self.export_files:
            messagebox.showinfo("Nothing to export", "Generate the toolpath first.")
            return
        d = filedialog.askdirectory(title="Export KRL to folder")
        if not d:
            return
        try:
            encoding = self.machine.controller.encoding
            ending = self.machine.controller.line_ending
            prepared = [(Path(d) / fn,
                         text.replace("\r\n","\n").replace("\r","\n").replace("\n",ending).encode(encoding))
                        for fn, text in self.export_files.items()]
        except (UnicodeError, LookupError) as exc:
            messagebox.showerror("Export failed", f"Cannot encode the KRL with {encoding}: {exc}")
            self._status("KRL export failed because the selected encoding cannot represent the text.", ERR)
            return
        try:
            written = []
            for p, data in prepared:
                p.write_bytes(data)
                written.append(p.name)
        except OSError as exc:
            messagebox.showerror("Export failed", str(exc))
            return
        self._status(f"Exported {', '.join(written)} to {d}", OK)
        messagebox.showinfo("Exported", "Wrote:\n" + "\n".join(written))

    # ============================================================ shared field builder
    def _field(self, parent, s, on_change=None) -> None:
        row = ttk.Frame(parent, style="Card.TFrame")
        row.pack(fill="x", pady=2)
        unit = f"  ({s.unit})" if s.unit else ""
        val = self.cfg[s.key]

        def commit(k, var):
            old = self.cfg[k]
            raw = var.get()
            if s.kind in ("int", "float"):
                try:
                    number = float(raw)
                    valid = (math.isfinite(number) and
                             (s.kind != "int" or number.is_integer()) and
                             (s.minimum is None or number >= s.minimum) and
                             (s.maximum is None or number <= s.maximum))
                except (TypeError, ValueError):
                    valid = False
                if not valid:
                    var.set(str(old))
                    description = "a whole number" if s.kind == "int" else "a finite number"
                    limits = (f" between {s.minimum:g} and {s.maximum:g}"
                              if s.minimum is not None and s.maximum is not None else
                              f" of at least {s.minimum:g}" if s.minimum is not None else
                              f" no greater than {s.maximum:g}" if s.maximum is not None else "")
                    self._status(f"{s.label}: enter {description}{limits}; previous value kept.", WARN)
                    return False
            self.cfg[k] = raw
            new = self.cfg[k]
            if not isinstance(var, tk.BooleanVar):
                var.set(str(new))
            if new != old and on_change:
                on_change(k)
            return True

        if s.kind == "bool":
            v = tk.BooleanVar(value=bool(val))
            control=ttk.Checkbutton(row, text=s.label, variable=v,
                                    command=lambda k=s.key, var=v: commit(k, var))
            control.pack(side="left")
            caption=control
        else:
            long_label=len(s.label + unit)>22
            if long_label:
                caption=ttk.Label(row, text=s.label + unit, style="TLabel",
                                  wraplength=360, justify="left")
                caption.pack(anchor="w")
            else:
                caption=ttk.Label(row, text=s.label + unit, width=22, style="TLabel")
                caption.pack(side="left")
            if s.kind == "choice":
                v = tk.StringVar(value=str(val))
                cb = ttk.Combobox(row, textvariable=v, values=list(s.choices),
                                  state="readonly", width=18 if s.key=="image.mode" else 14)
                cb.pack(fill="x", expand=True) if long_label else cb.pack(side="left", fill="x", expand=True)
                cb.bind("<<ComboboxSelected>>", lambda e, k=s.key, var=v: commit(k, var))
                control=cb
            else:
                v = tk.StringVar(value=str(val))
                e = ttk.Entry(row, textvariable=v, width=12)
                e.pack(fill="x", expand=True) if long_label else e.pack(side="left", fill="x", expand=True)
                e.bind("<FocusOut>", lambda ev, k=s.key, var=v: commit(k, var))
                e.bind("<Return>", lambda ev, k=s.key, var=v: commit(k, var))
                self._field_commit_callbacks[str(e)] = lambda k=s.key, var=v: commit(k, var)
                control=e

        self._field_variables[s.key] = v
        self._register_settings_anchor(("setting",s.key),control)

        description=setting_help(s)
        add_tooltip(caption,description)
        add_tooltip(control,description)

    # ============================================================ shared view / canvas
    def _build_view_toolbar(self, parent, canvas, redraw) -> None:
        """Keep navigation, movement colors, and physical coordinates near the work."""
        bar = ttk.Frame(parent, style="Card.TFrame")
        bar.pack(fill="x", pady=(4, 0))
        ttk.Label(bar, text="View", style="Muted.TLabel").pack(side="left", padx=(0, 4))
        for label, factor in (("−", 1 / 1.25), ("+", 1.25)):
            ttk.Button(bar, text=label, width=2,
                       command=lambda k=factor: self._zoom_center(canvas, k, redraw)).pack(
                           side="left", padx=(0, 3))
        ttk.Button(bar, text="Fit", width=4, command=self.fit_view).pack(side="left", padx=(0, 5))
        ttk.Checkbutton(bar, text="Grid", variable=self.view_show_grid,
                        command=self._redraw_active_preview).pack(side="left")

        info = ttk.Label(bar, text="", style="Muted.TLabel", anchor="e")
        info.pack(side="right", padx=(5, 0))
        self._view_readouts[canvas] = info
        # The legend uses labels as well as color to identify the plotted paths.
        legend = [("Source", COL_IMPORTED), ("LIN", COL_DRAW), ("CIRC", OK), ("SPL", WARN)]
        if canvas is getattr(self, "canvas2", None):
            legend.append(("PTP", COL_TRAVEL))
        for text, color in reversed(legend):
            ttk.Label(bar, text=text, foreground=color,
                      font=("Segoe UI", 8, "bold")).pack(side="right", padx=(4, 0))
        self._update_view_readout(canvas)

    def _redraw_active_preview(self) -> None:
        if self.current_step == 0:
            self.redraw_step1()
        elif self.current_step == 1:
            self.redraw_step2()

    def _grid_step(self) -> float:
        """Choose a readable 1/2/5 physical grid interval."""
        target = 65.0 / max(self.zoom, 1e-12)
        decade = 10.0 ** math.floor(math.log10(target))
        return min((decade, 2 * decade, 5 * decade, 10 * decade),
                   key=lambda value: abs(math.log(value / target)))

    def _update_view_readout(self, canvas, x=None, y=None) -> None:
        label = self._view_readouts.get(canvas)
        if label is None:
            return
        step = self._grid_step()
        grid = f"Grid {step:g} mm" if self.view_show_grid.get() else "Grid off"
        if x is None or y is None:
            label.configure(text=grid)
        else:
            wx, wy = self._to_world(x, y)
            label.configure(text=f"X {wx:.2f}  Y {wy:.2f} mm  ·  {grid}")

    def _schedule_view_redraw(self, canvas, redraw) -> None:
        """Coalesce a burst of wheel/key events into one high-quality repaint."""
        job = self._view_redraw_jobs.pop(canvas, None)
        if job is not None:
            canvas.after_cancel(job)

        def finish():
            self._view_redraw_jobs.pop(canvas, None)
            if canvas.winfo_exists():
                redraw()
                self._update_view_readout(canvas)

        self._view_redraw_jobs[canvas] = canvas.after(70, finish)

    def _bind_canvas(self, canvas: tk.Canvas, redraw) -> None:
        pending = None

        def paint():
            nonlocal pending
            pending = None
            redraw()

        def request_redraw():
            nonlocal pending
            if pending is None:
                pending = canvas.after_idle(paint)

        def cleanup(_event):
            nonlocal pending
            jobs = (pending, self._view_redraw_jobs.pop(canvas, None))
            pending = None
            for job in jobs:
                if job is not None:
                    try:
                        canvas.after_cancel(job)
                    except tk.TclError:
                        pass

        canvas.bind("<ButtonPress-1>", self._press)
        canvas.bind("<B1-Motion>", self._drag(request_redraw))
        canvas.bind("<ButtonRelease-1>", lambda e: self._release_canvas(e, request_redraw))
        canvas.bind("<MouseWheel>", self._wheel(redraw))
        canvas.bind("<Button-4>", lambda e: self._zoom_at(1.15, e.x, e.y, redraw, canvas))
        canvas.bind("<Button-5>", lambda e: self._zoom_at(1 / 1.15, e.x, e.y, redraw, canvas))
        canvas.bind("<Motion>", lambda e: self._update_view_readout(canvas, e.x, e.y))
        canvas.bind("<Leave>", lambda e: self._update_view_readout(canvas))
        for key, factor in (("plus", 1.25), ("equal", 1.25), ("minus", 1 / 1.25)):
            canvas.bind(f"<KeyPress-{key}>",
                        lambda e, k=factor: self._zoom_center(canvas, k, redraw))
        canvas.bind("<KeyPress-Home>", lambda e: self.fit_view())
        for key, dx, dy in (("Left", -40, 0), ("Right", 40, 0),
                            ("Up", 0, -40), ("Down", 0, 40)):
            canvas.bind(f"<KeyPress-{key}>",
                        lambda e, x=dx, y=dy: self._nudge_view(canvas, x, y, redraw))
        canvas.bind("<Configure>", lambda e: request_redraw())
        canvas.bind("<Destroy>", cleanup, add="+")

    def fit_view(self, *, bounds=None) -> None:
        if self.processing_pending and self.selected_source_path is not None:
            self._update_staged_preview_geometry()
            contours=self._staged_preview_world_contours
        elif (self.current_step == 1 and self.preview_mode.get() == "toolpath"
              and self.toolpath is not None):
            contours = [stroke.points for stroke in self.toolpath.strokes if stroke.points]
        else:
            contours=self.raw_contours
        if not contours:
            return
        x0, y0, x1, y1 = bounds if bounds is not None else vector_io.bounds_of(contours)
        active_canvas = (self.canvas1 if self.current_step == 0
                        else self.canvas2 if self.current_step == 1 else None)
        if active_canvas is None:
            return
        cw, ch = active_canvas.winfo_width(), active_canvas.winfo_height()
        if cw <= 1 or ch <= 1:
            other = self.canvas2 if active_canvas is self.canvas1 else self.canvas1
            cw, ch = other.winfo_width(), other.winfo_height()
        cw, ch = max(cw, 100), max(ch, 100)
        w, h = max(x1 - x0, 1e-6), max(y1 - y0, 1e-6)
        self.zoom = max(1e-6, min(400.0, (cw - 70) / w, (ch - 70) / h))
        self.ox = (cw - w * self.zoom) / 2 - x0 * self.zoom
        self.oy = ch - ((ch - h * self.zoom) / 2 - y0 * self.zoom)
        if self.current_step == 0:
            self.redraw_step1()
        else:
            self.redraw_step2()
        self._update_view_readout(active_canvas)

    def _press(self, e) -> None:
        self._pan = (e.x, e.y)
        self._pan_origin = (e.x, e.y)
        self._pan_redraw_origin = (e.x, e.y)
        self._pan_moved = False
        e.widget.focus_set()

    def _drag(self, redraw):
        def handler(e):
            if not self._pan:
                return
            if not self._pan_moved:
                if math.dist((e.x, e.y), self._pan_origin) < 4:
                    return
                self._pan_moved = True
            dx, dy = e.x - self._pan[0], e.y - self._pan[1]
            self.ox += dx
            self.oy += dy
            self._pan = (e.x, e.y)
            # Tk translates existing items in native code. Rebuild the grid,
            # registered raster and geometry once when the drag ends.
            e.widget.move("all", dx, dy)
            self._update_view_readout(e.widget, e.x, e.y)
            if (e.widget.find_withtag("preview_raster") and
                    math.dist((e.x, e.y), self._pan_redraw_origin) >= 96):
                self._pan_redraw_origin = (e.x, e.y)
                redraw()
        return handler

    def _release_canvas(self, event, redraw) -> None:
        moved = self._pan_moved
        self._pan = self._pan_origin = self._pan_redraw_origin = None
        self._pan_moved = False
        if moved:
            redraw()
        elif event.widget is self.canvas2:
            if getattr(self,"_picking_origin",False):
                self._pick_origin_at(event)
            else:
                self._select_preview_contour(event)

    def _wheel(self, redraw):
        return lambda e: self._zoom_at(1.15 if e.delta > 0 else 1 / 1.15,
                                       e.x, e.y, redraw, e.widget)

    def _zoom_center(self, canvas, factor, redraw) -> None:
        self._zoom_at(factor, canvas.winfo_width() / 2,
                      canvas.winfo_height() / 2, redraw, canvas)

    def _zoom_at(self, k: float, px: int, py: int, redraw, canvas=None) -> None:
        canvas = canvas or (self.canvas1 if self.current_step == 0 else self.canvas2)
        wx, wy = self._to_world(px, py)
        old_zoom = self.zoom
        self.zoom = max(1e-6, min(400.0, self.zoom * k))
        sx, sy = self._to_screen(wx, wy)
        self.ox += px - sx
        self.oy += py - sy
        # A Tk image cannot be scaled along with canvas lines. Keep the entire
        # registered image view still until its accurate repaint is ready.
        if not canvas.find_withtag("preview_raster"):
            canvas.scale("all", px, py, self.zoom / old_zoom, self.zoom / old_zoom)
        self._update_view_readout(canvas, px, py)
        self._schedule_view_redraw(canvas, redraw)

    def _nudge_view(self, canvas, dx, dy, redraw) -> str:
        self.ox += dx
        self.oy += dy
        canvas.move("all", dx, dy)
        self._schedule_view_redraw(canvas, redraw)
        return "break"

    def _to_screen(self, x: float, y: float) -> Tuple[float, float]:
        return (self.ox + x * self.zoom, self.oy - y * self.zoom)

    def _to_world(self, px: float, py: float) -> Tuple[float, float]:
        return ((px - self.ox) / self.zoom, (self.oy - py) / self.zoom)

    def _grid(self, c: tk.Canvas) -> None:
        if not self.view_show_grid.get():
            return
        w, h = c.winfo_width(), c.winfo_height()
        step = self._grid_step()

        def tick_text(value: float) -> str:
            if abs(value) < step * 1e-9:
                value = 0.0
            return f"{value:.6f}".rstrip("0").rstrip(".") or "0"

        x0, y0 = self._to_world(0, h)
        x1, y1 = self._to_world(w, 0)
        gx = math.floor(x0 / step) * step
        while gx < x1:
            sx, _ = self._to_screen(gx, 0)
            major = abs(gx) < 1e-9
            c.create_line(sx, 0, sx, h, fill=PREVIEW_AXIS if major else PREVIEW_GRID,
                          width=1)
            if 0 <= sx <= w:
                c.create_text(sx + 3, h - 4, text=tick_text(gx), anchor="sw",
                              fill=MUTED, font=("Segoe UI", 8))
            gx += step
        gy = math.floor(y0 / step) * step
        while gy < y1:
            _, sy = self._to_screen(0, gy)
            major = abs(gy) < 1e-9
            c.create_line(0, sy, w, sy, fill=PREVIEW_AXIS if major else PREVIEW_GRID,
                          width=1)
            if 0 <= sy <= h:
                c.create_text(4, sy - 3, text=tick_text(gy), anchor="nw",
                              fill=MUTED, font=("Segoe UI", 8))
            gy += step

    def _poly(self, c: tk.Canvas, pts, colour: str, width: int,
              dash: Optional[Tuple[int, int]] = None, tags=()) -> None:
        if len(pts) < 2:
            return
        start = perf_counter()
        flat: List[float] = []
        ox, oy, zoom = self.ox, self.oy, self.zoom
        bitmap = self._preview_bitmap_draw
        margin = bitmap[2] if bitmap is not None and bitmap[0] is c and dash is None else 0
        scale = bitmap[3] if bitmap is not None and bitmap[0] is c and dash is None else 1
        for x, y in pts:
            flat.extend(((ox + x * zoom + margin) * scale, (oy - y * zoom + margin) * scale))
        converted = perf_counter()
        if bitmap is not None and bitmap[0] is c and dash is None:
            bitmap[1].line(flat, fill=colour, width=width * scale, joint="curve")
        elif dash is None:
            c.create_line(*flat, fill=colour, width=width,
                          capstyle="round", joinstyle="round", tags=tags)
        else:
            c.create_line(*flat, fill=colour, width=width, dash=dash,
                          capstyle="round", joinstyle="round", tags=tags)

        if c is self.canvas1 and self.preview_timings:
            self.preview_timings["transform"] += converted - start
            self.preview_timings["drawing"] += perf_counter() - converted

    def _draw_direction(self, canvas, primitives, allowed):
        """Place one arrow on an actual visible draw primitive."""
        visible = [p for p in primitives if allowed.get(self._primitive_name(p), False)]
        if not visible:
            return
        middle = len(visible) // 2
        for primitive in visible[middle:] + visible[:middle]:
            points = self._primitive_preview_points(primitive)
            if len(points) < 2:
                continue
            center = len(points) // 2
            first = max(0, center - 1)
            last = center
            while last < len(points) - 1 and math.dist(points[first], points[last]) * self.zoom < 3:
                last += 1
            x0, y0 = self._to_screen(*points[first])
            x1, y1 = self._to_screen(*points[last])
            length = math.hypot(x1 - x0, y1 - y0)
            if length < 1:
                continue
            ux, uy = (x1 - x0) / length, (y1 - y0) / length
            cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
            canvas.create_line(cx - ux * 7, cy - uy * 7, cx + ux * 7, cy + uy * 7,
                               fill=FG, width=2, arrow="last", arrowshape=(7, 8, 3),
                               tags=("preview_direction",))
            return

    def _draw_program(self, c: tk.Canvas) -> None:
        if self.toolpath is None:
            return
        strokes = [stroke for stroke in self.toolpath.strokes if stroke.points]
        selected_indices = {ci.index: i for i, ci in enumerate(self.contour_infos)}
        layers = {name: var.get() for name, var in self.show.items()}
        allowed = {name: var.get() for name, var in self.preview_move_filters.items()}
        prev = None
        previous_tool = None
        for si, stroke in enumerate(strokes):
            points = stroke.points
            connected = (prev is not None and previous_tool == stroke.tool_id
                         and math.dist(prev, points[0]) <= 1e-9)
            if (prev is not None and previous_tool == stroke.tool_id and not connected
                    and allowed["PTP"] and layers["travel"]):
                c.create_line(*self._to_screen(*prev), *self._to_screen(*points[0]),
                              fill=COL_TRAVEL, width=1, dash=(4, 3),
                              tags=("preview_travel",))
            index = (None if stroke.contour.is_hatch_fill else
                     selected_indices.get(stroke.contour.index))
            selected = index is not None and index == self.selected
            tags = (f"preview_contour_{index}",) if index is not None else ()
            if layers["draw"]:
                self._draw_primitive_runs(c, stroke.contour.primitives,
                                          self.preview_move_filters,
                                          width=3 if selected else 2,
                                          selected=selected, tags=tags)
            if layers["arrows"]:
                self._draw_direction(c, stroke.contour.primitives, allowed)
            x, y = self._to_screen(*points[0])
            if layers["starts"]:
                c.create_oval(x-3, y-3, x+3, y+3, fill=FG, outline="#171a20",
                              tags=("preview_start",))
            if layers["order"]:
                c.create_text(x+10, y-10, text=str(si+1), fill=FG,
                              font=("Segoe UI", 9, "bold"), tags=("preview_order",))
            if layers["vertical"]:
                if not connected:
                    c.create_oval(x-6, y-6, x+6, y+6, outline=COL_PLUNGE, width=2,
                                  tags=("preview_plunge",))
                following = strokes[si+1] if si+1 < len(strokes) else None
                next_connected = (following is not None and following.tool_id == stroke.tool_id
                                  and math.dist(points[-1], following.points[0]) <= 1e-9)
                if not next_connected:
                    ex, ey = self._to_screen(*points[-1])
                    c.create_rectangle(ex-3, ey-3, ex+3, ey+3,
                                       outline=COL_RETRACT, width=2,
                                       tags=("preview_retract",))
            prev, previous_tool = points[-1], stroke.tool_id



def main() -> None:
    app = App()
    app.mainloop()


if __name__ == "__main__":
    main()
