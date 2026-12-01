"""Configuration and profile management.

Every setting is declared once in ``SCHEMA`` with its category, type, range,
unit and help text. The UI builds itself from that schema, so adding a
parameter means adding one ``Setting`` entry -- no widget code, no validation
code, no serialization code.

Profiles live as JSON under a per-user config directory. One profile can be
marked default and is loaded automatically at startup.
"""

from __future__ import annotations

import json
import os
import platform
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

APP_NAME = "vector2krl"
SCHEMA_VERSION = 8


# ===================================================================== #
# Storage location                                                      #
# ===================================================================== #
def config_dir() -> Path:
    sysname = platform.system()
    if sysname == "Windows":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming"))
    elif sysname == "Darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    d = base / APP_NAME
    (d / "profiles").mkdir(parents=True, exist_ok=True)
    return d


def profiles_dir() -> Path:
    return config_dir() / "profiles"


# ===================================================================== #
# Schema                                                                #
# ===================================================================== #
@dataclass(frozen=True)
class Setting:
    key: str
    label: str
    category: str
    kind: str                      # int | float | bool | str | choice
    default: Any
    unit: str = ""
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    choices: Tuple[str, ...] = ()
    help: str = ""
    advanced: bool = False


CATEGORIES = ("Import", "Geometry", "Robot", "Tool & Base", "Heights",
              "Speeds & Dynamics", "Blending", "Output")

SCHEMA: Tuple[Setting, ...] = (
    # ---------------- Import ---------------- #
    # These map onto vector_io.ImportSettings. A file that declares no
    # physical size (SVG with a viewBox but no width/height, or a
    # unitless DXF) is the single most common cause of artwork arriving
    # at the wrong scale -- unit_scale is the direct fix for that without
    # re-exporting the source file.
    Setting("import.unit_scale", "Extra scale factor", "Import", "float", 1.0,
            minimum=0.001, maximum=1000.0, advanced=True,
            help="Multiplies every imported coordinate. Use this to correct "
                 "a file that imported at the wrong physical size (e.g. an "
                 "SVG with no declared width/height, or a unitless DXF)."),
    Setting("import.flip_y", "Convert source Y-down to robot Y-up", "Import", "bool", True,
            advanced=True,
            help="Convert source coordinates from Y-down to robot Y-up. This "
                 "is a coordinate-system conversion; use the mirror controls "
                 "below to change the artwork's orientation."),
    Setting("import.rotation_deg", "Rotate artwork", "Import", "float", 0.0,
            unit="deg", minimum=-360.0, maximum=360.0,
            help="Rotate around the artwork center before fitting it to the "
                 "target box and placing its origin."),
    Setting("import.mirror_x", "Flip left / right", "Import", "bool", False,
            help="Mirror the artwork horizontally around its center."),
    Setting("import.mirror_y", "Flip up / down", "Import", "bool", False,
            help="Mirror the artwork vertically around its center after the "
                 "source Y-axis conversion."),
    Setting("import.curve_tolerance_mm", "Source curve accuracy",
            "Import", "float", 0.01, unit="mm", minimum=0.001, maximum=5.0,
            advanced=True,
            help="Chord error allowed when flattening Bezier curves and "
                 "arcs into line segments during import. Smaller values "
                 "keep curves smoother but produce more raw points before "
                 "geometry reduction runs."),
    Setting("import.fit_enabled", "Fit inside width × height box", "Import", "bool", False,
            help="Uniformly scale the imported artwork to fit within the "
                 "width/height below, preserving aspect ratio. This sets a "
                 "maximum size; origin and offset control final placement."),
    Setting("import.fit_reference", "Fit using", "Import", "choice", "Artwork bounds",
            choices=("Artwork bounds", "File frame"),
            help="Artwork bounds exclude empty borders after the artwork is imported. File frame includes the full image or page when available."),
    Setting("import.fit_width_mm", "Fit width", "Import", "float", 200.0,
            unit="mm", minimum=1.0, maximum=5000.0),
    Setting("import.fit_height_mm", "Fit height", "Import", "float", 200.0,
            unit="mm", minimum=1.0, maximum=5000.0),
    Setting("import.margin_mm", "Fit margin", "Import", "float", 0.0,
            unit="mm", minimum=0.0, maximum=500.0, advanced=True,
            help="Reduces the width and height available to the fit. This "
                 "controls scaling; origin and offsets control placement."),
    Setting("import.origin_anchor", "Artwork origin", "Import", "choice",
            "Bottom left", choices=("Bottom left", "Bottom center", "Bottom right",
            "Center left", "Center", "Center right",
            "Top left", "Top center", "Top right", "Keep file origin", "Selected point"),
            help="Choose which point on the artwork bounding box becomes X=0, Y=0."),
    Setting("import.origin_reference", "Anchor reference", "Import", "choice", "Artwork bounds",
            choices=("Artwork bounds", "File frame")),
    Setting("import.origin_point_x_mm", "Selected point X", "Import", "float", 0.0),
    Setting("import.origin_point_y_mm", "Selected point Y", "Import", "float", 0.0),
    Setting("import.origin_offset_x_mm", "Origin X offset", "Import", "float", 0.0,
            unit="mm", minimum=-5000.0, maximum=5000.0,
            help="Move the selected artwork anchor to this X coordinate. "
                 "Offsets do not apply when Keep file origin is selected."),
    Setting("import.origin_offset_y_mm", "Origin Y offset", "Import", "float", 0.0,
            unit="mm", minimum=-5000.0, maximum=5000.0,
            help="Move the selected artwork anchor to this Y coordinate. "
                 "Offsets do not apply when Keep file origin is selected."),
    Setting("import.close_tolerance_mm", "Loop close tolerance", "Import",
            "float", 0.0, unit="mm", minimum=0.0, maximum=5.0, advanced=True,
            help="Optional endpoint snap distance. A positive value changes "
                 "source coordinates to close near-touching contours."),
    Setting("import.min_contour_length_mm", "Discard contours shorter than",
            "Import", "float", 0.0, unit="mm", minimum=0.0, maximum=50.0,
            help="Discard paths whose total contour length is below this "
                 "threshold in millimeters at the final imported size. "
                 "Zero keeps every path. Import reports how many were removed."),
    Setting("import.svg_color_merge_delta_e", "Merge near SVG colors", "Import",
            "float", 0.0, unit="ΔE", minimum=0.0, maximum=30.0,
            help="Optional CIE76 palette merge for SVG fills and strokes. "
                 "Zero preserves exact source colors. Similar colors merge to "
                 "the dominant contour color within each SVG layer; review "
                 "the import warning before assigning tools."),

    # ---------------- Geometry ---------------- #
    # These map onto geometry_engine.GeometryOptions and run after import,
    # once contours already exist. Order matters inside the engine: clean,
    # despeckle, protect corners, reduce, enforce spacing, then arcs --
    # these controls are grouped to match that pipeline.
    Setting("geo.reduction_tol_mm", "Pre-fit point reduction", "Geometry",
            "float", 0.005, unit="mm", minimum=0.0, maximum=5.0,
            help="Maximum chord error allowed when simplifying a contour. "
                 "Larger values remove more points but flatten curves more."),
    Setting("geo.preserve_corners", "Protect intentional corners", "Geometry",
            "bool", True,
            help="Vertices where the path turns sharper than the corner "
                 "angle below are never removed by reduction, even at a "
                 "large tolerance -- keeps letterforms and logos crisp."),
    Setting("geo.corner_angle_deg", "Minimum direction change", "Geometry",
            "float", 35.0, unit="deg", minimum=1.0, maximum=179.0,
            advanced=True,
            help="A point is protected when the path changes direction by at least this angle. Lower values detect more corners. Higher values protect only sharper turns. A square corner changes direction by 90 degrees."),
    Setting("geo.min_spacing_mm", "Minimum point spacing", "Geometry",
            "float", 0.0, unit="mm", minimum=0.0, maximum=10.0,
            help="Points closer together than this along a contour are "
                 "dropped after reduction -- sub-cycle segments cost "
                 "planner slots without adding visible geometry."),
    Setting("geo.min_length_mm", "Discard contours shorter than", "Geometry",
            "float", 0.0, unit="mm", minimum=0.0, maximum=50.0,
            advanced=True,
            help="Zero preserves short contours. A positive value removes "
                 "short contours after cleanup and reports the count."),
    Setting("geo.enable_resample", "Enable resampling", "Geometry",
            "bool", False, advanced=True,
            help="Re-space points evenly along each contour at the step "
                 "size below, instead of relying on the original vertex "
                 "spacing. Rarely needed -- mainly for very sparse source "
                 "geometry."),
    Setting("geo.resample_step_mm", "Resample step", "Geometry", "float",
            1.0, unit="mm", minimum=0.01, maximum=50.0, advanced=True),
    Setting("geo.generate_arcs", "Generate CIRC arcs", "Geometry", "bool", True),
    Setting("geo.generate_splines", "Generate KUKA SPL motions", "Geometry", "bool", True,
            help="Fit smooth residual curves as SPL waypoint segments for KUKA CP spline blocks."),
    Setting("geo.spline_policy", "Freeform output policy", "Geometry", "choice", "KUKA SPL", choices=("Linearized LIN approximation","KUKA SPL","Reject residual geometry")),
    Setting("geo.corner_neighborhood_mm", "Corner consolidation distance", "Geometry", "float", 1.5, unit="mm", minimum=0.05, maximum=50.0,
            help="Physical path distance used to consolidate nearby corner candidates and reject candidates that lie on a smooth circular bend. Larger values produce fewer protected corner markers. Smaller values preserve closely spaced details."),
    Setting("geo.force_corner_lines", "Force LIN around corners", "Geometry", "bool", True),
    Setting("geo.line_tolerance_mm", "Line tolerance", "Geometry", "float", 0.02, unit="mm", minimum=0.001, maximum=5.0, help="Maximum deviation allowed when replacing a run of source points with one straight LIN move. Smaller values create more LIN sections. The effective value cannot exceed Maximum path deviation."),
    Setting("geo.minimum_line_length_mm", "Minimum line length", "Geometry", "float", 0.5, unit="mm", minimum=0.0, maximum=500.0, advanced=True),
    Setting("geo.line_merge_angle_deg", "Line merge angle", "Geometry", "float", 0.5, unit="deg", minimum=0.0, maximum=10.0, advanced=True),
    Setting("geo.minimum_arc_length_mm", "Minimum arc length", "Geometry", "float", 0.5, unit="mm", minimum=0.0, maximum=500.0, help="Circular runs shorter than this remain LIN or freeform geometry."),
    Setting("geo.minimum_radius_mm", "Minimum arc radius", "Geometry", "float", 0.5, unit="mm", minimum=0.001, maximum=10000.0, advanced=True, help="Reject fitted circles or arcs with a radius smaller than this value."),
    Setting("geo.maximum_radius_mm", "Maximum arc radius", "Geometry", "float", 1000000.0, unit="mm", minimum=0.001, maximum=10000000.0, advanced=True, help="Reject fitted circles or arcs with a radius larger than this value. Reduce this value if nearly straight geometry is incorrectly accepted as a very-large-radius CIRC command."),
    Setting("geo.spline_tolerance_mm", "Spline tolerance", "Geometry", "float", 0.05, unit="mm", minimum=0.001, maximum=5.0, advanced=True),
    Setting("geo.minimum_spline_length_mm", "Minimum spline length", "Geometry", "float", 2.0, unit="mm", minimum=0.0, maximum=500.0, advanced=True),
    Setting("geo.maximum_spline_spacing_mm", "Maximum spline waypoint spacing", "Geometry", "float", 2.0, unit="mm", minimum=0.1, maximum=100.0, advanced=True),
    Setting("geo.maximum_spline_points", "Maximum spline points", "Geometry", "int", 12, minimum=3, maximum=100, advanced=True),
    Setting("geo.arc_tolerance_mm", "Arc fit tolerance", "Geometry",
            "float", 0.05, unit="mm", minimum=0.001, maximum=5.0,
            advanced=True),
    Setting("geo.arc_min_sweep_deg", "Minimum arc sweep", "Geometry",
            "float", 5.0, unit="deg", minimum=1.0, maximum=360.0,
            advanced=True,
            help="Runs sweeping less than this are left as line segments "
                 "rather than fitted as an arc."),
    Setting("geo.enable_smoothing", "Enable smoothing", "Geometry",
            "bool", False, advanced=True,
            help="Laplacian smoothing pass applied before RDP reduction. "
                 "Can help noisy scanned or hand-traced artwork; usually "
                 "unnecessary for clean vector files."),
    Setting("geo.smoothing_passes", "Smoothing passes", "Geometry", "int",
            1, minimum=1, maximum=10, advanced=True),
    Setting("geo.smoothing_strength", "Smoothing strength", "Geometry",
            "float", 0.25, minimum=0.0, maximum=0.5, advanced=True),

    # ---------------- Robot ---------------- #
    Setting("robot.name", "Robot model", "Robot", "str", "KR C4 / generic 6-axis",
            help="Free-text label written into the program header."),
    Setting("robot.target", "Code target", "Robot", "choice", "kuka_krl",
            choices=("kuka_krl",),
            help="Output dialect. New controllers register their own emitter."),
    Setting("robot.payload_kg", "Payload", "Robot", "float", 0.5, unit="kg",
            minimum=0.0, maximum=100.0,
            help="Marker + holder mass. Emitted as $LOAD.M when non-zero; "
                 "correct payload lets the controller plan accel honestly."),
    Setting("robot.home_a1", "HOME A1", "Robot", "float", 0.0, unit="deg",
            minimum=-350, maximum=350, advanced=True),
    Setting("robot.home_a2", "HOME A2", "Robot", "float", -90.0, unit="deg",
            minimum=-350, maximum=350, advanced=True),
    Setting("robot.home_a3", "HOME A3", "Robot", "float", 90.0, unit="deg",
            minimum=-350, maximum=350, advanced=True),
    Setting("robot.home_a4", "HOME A4", "Robot", "float", 0.0, unit="deg",
            minimum=-350, maximum=350, advanced=True),
    Setting("robot.home_a5", "HOME A5", "Robot", "float", 90.0, unit="deg",
            minimum=-350, maximum=350, advanced=True),
    Setting("robot.home_a6", "HOME A6", "Robot", "float", 0.0, unit="deg",
            minimum=-350, maximum=350, advanced=True),

    # ---------------- Tool & Base ---------------- #
    Setting("tool.number", "Tool number", "Tool & Base", "int", 3,
            minimum=1, maximum=16,
            help="TOOL_DATA index. Emitted via BAS(#TOOL,n) so the smartPAD "
                 "status display matches -- setting $TOOL alone leaves the pad "
                 "showing the old number."),
    Setting("tool.name", "Tool name", "Tool & Base", "str", "MARKER"),
    Setting("base.number", "Base number", "Tool & Base", "int", 3,
            minimum=1, maximum=32,
            help="BASE_DATA index, emitted via BAS(#BASE,n)."),
    Setting("base.name", "Base name", "Tool & Base", "str", "WHITEBOARD"),
    Setting("tool.ori_a", "Orientation A", "Tool & Base", "float", 0.0, unit="deg",
            minimum=-180, maximum=180),
    Setting("tool.ori_b", "Orientation B", "Tool & Base", "float", 180.0, unit="deg",
            minimum=-180, maximum=180,
            help="B=180 points the tool Z straight down onto the work surface."),
    Setting("tool.ori_c", "Orientation C", "Tool & Base", "float", 0.0, unit="deg",
            minimum=-180, maximum=180),
    Setting("tool.write_status_turn", "Write S/T on first point",
            "Tool & Base", "bool", False, advanced=True,
            help="Status/Turn pins the arm configuration. Only enable once you "
                 "have verified the real value on the pendant -- a guessed S/T "
                 "can fault or force an unexpected reconfiguration."),
    Setting("tool.status", "Status (S)", "Tool & Base", "int", 2,
            minimum=0, maximum=7, advanced=True),
    Setting("tool.turn", "Turn (T)", "Tool & Base", "int", 2,
            minimum=0, maximum=63, advanced=True),

    # ---------------- Heights ---------------- #
    Setting("z.draw", "Draw height", "Heights", "float", 0.0, unit="mm",
            minimum=-50, maximum=50,
            help="Surface contact plane in BASE coordinates."),
    Setting("z.standoff", "Standoff height", "Heights", "float", 5.0, unit="mm",
            minimum=0.5, maximum=50,
            help="LIN/PTP handover height. Contact moves below this stay LIN "
                 "for a straight, predictable touchdown."),
    Setting("z.clearance", "Travel height", "Heights", "float", 25.0, unit="mm",
            minimum=1.0, maximum=300,
            help="PTP hop height between strokes. PTP is joint-interpolated, "
                 "so keep this generous if anything sits near the path."),

    # ---------------- Speeds & Dynamics ---------------- #
    Setting("vel.draw", "Draw speed", "Speeds & Dynamics", "float", 0.08,
            unit="m/s", minimum=0.005, maximum=2.0,
            help="Cartesian $VEL.CP while the pen is down."),
    Setting("acc.draw", "Draw acceleration", "Speeds & Dynamics", "float", 2.5,
            unit="m/s^2", minimum=0.05, maximum=10.0,
            help="$ACC.CP. Ramp distance is v^2/2a -- if segments are shorter "
                 "than that, moves never reach commanded speed and the result "
                 "looks unevenly slow. Raise this before lowering speed."),
    Setting("vel.plunge", "Plunge speed", "Speeds & Dynamics", "float", 0.03,
            unit="m/s", minimum=0.002, maximum=0.5,
            help="Final approach onto the surface -- slow and controlled."),
    Setting("acc.plunge", "Plunge acceleration", "Speeds & Dynamics", "float", 1.0,
            unit="m/s^2", minimum=0.05, maximum=10.0, advanced=True),
    Setting("vel.retract", "Retract speed", "Speeds & Dynamics", "float", 0.05,
            unit="m/s", minimum=0.002, maximum=1.0,
            help="First move off the surface."),
    Setting("acc.retract", "Retract acceleration", "Speeds & Dynamics", "float", 1.5,
            unit="m/s^2", minimum=0.05, maximum=10.0, advanced=True),
    Setting("vel.travel_pct", "Travel speed", "Speeds & Dynamics", "int", 60,
            unit="%", minimum=1, maximum=100,
            help="$VEL_AXIS percent of axis maximum for horizontal hops. "
                 "This array is INT percent [0,100] -- writing 0.6 would mean "
                 "0.6 %, i.e. a crawl."),
    Setting("acc.travel_pct", "Travel acceleration", "Speeds & Dynamics", "int", 60,
            unit="%", minimum=1, maximum=100),
    Setting("vel.lift_pct", "Lift speed", "Speeds & Dynamics", "int", 40,
            unit="%", minimum=1, maximum=100,
            help="Short vertical PTP legs between standoff and clearance "
                 "height."),
    Setting("acc.lift_pct", "Lift acceleration", "Speeds & Dynamics", "int",
            40, unit="%", minimum=1, maximum=100, advanced=True),

    # ---------------- Blending ---------------- #
    Setting("apo.cvel_pct", "Draw blend (C_VEL)", "Blending", "int", 100,
            unit="%", minimum=0, maximum=100,
            help="Velocity-drop blending for draw moves -- length-independent, "
                 "so it works regardless of segment size. Draw contours "
                 "should use this rather than C_DIS."),
    Setting("apo.cdis_mm", "Plunge/retract blend (C_DIS)", "Blending",
            "float", 1.0, unit="mm", minimum=0.0, maximum=20.0, advanced=True,
            help="Distance-based blend for plunge and retract. Keep this "
                 "smaller than half the shortest plunge/retract segment or "
                 "it degrades toward an exact stop."),
    Setting("apo.cptp_pct", "Travel blend (C_PTP)", "Blending", "int", 50,
            unit="%", minimum=0, maximum=100,
            help="Joint-space blend chaining the raise/hop/descend travel "
                 "legs into one continuous motion instead of three "
                 "stop-start moves."),
    Setting("advance", "Look-ahead (ADVANCE)", "Blending", "int", 5,
            minimum=1, maximum=5, advanced=True,
            help="Motion planner look-ahead depth. Use the maximum for "
                 "dense, decimated point clouds."),

    # ---------------- Output ---------------- #
    Setting("out.program_name", "Program name", "Output", "str", "LOGO",
            help="KRL module name -- must be a valid identifier."),
    Setting("out.self_contained", "Self-contained (no DAT file)", "Output",
            "bool", True,
            help="Emit all points as inline literals in the SRC file. "
                 "Trades pendant touch-up correction for a single portable "
                 "file with no DAT dependency."),
    Setting("out.emit_status_turn", "Emit Status/Turn", "Output", "bool",
            False, advanced=True,
            help="Mirrors tool.write_status_turn; kept separate so export "
                 "formatting can be toggled without touching tool config."),
)

SCHEMA += (
    Setting("geo.prefer_smooth_fit","Prefer smooth final motion","Geometry","bool",True),
    Setting("geo.edge_noise_enabled","Reconstruct noisy edges","Geometry","bool",True),
    Setting("geo.edge_noise_mm","Max edge shift","Geometry","float",0.025,unit="mm",minimum=0,maximum=1,
            help="Maximum distance edge repair may move a contour; the total shape-error limit can reduce it further."),
    Setting("geo.edge_window_mm","Noise scale","Geometry","float",0.4,unit="mm",minimum=0.01,maximum=10,
            help="Approximate size of edge waviness to smooth. Larger values affect broader variations."),
    Setting("geo.auto_fit","Optimize fitted motion (slower)","Geometry","bool",True,
            help="Try alternate fits to reduce robot commands and improve joins. Turn off for a faster single fit; review the larger program before export."),
    Setting("geo.workflow","Shape policy","Geometry","choice","Preserve source",choices=("Preserve source","Repair noisy boundaries")),
    Setting("image.mode","Image interpretation","Import","choice","Color layers",choices=("Color layers","Color centerlines","Monochrome","Centerline")),
    Setting("image.background","Background handling","Import","choice","Auto",choices=("Auto","Keep all colors")),
    Setting("image.min_color_percent","Minimum color coverage","Import","float",1.5,unit="%",minimum=0.05,maximum=20),
    Setting("image.palette_colors","Maximum palette colors","Import","int",8,minimum=2,maximum=16),
    Setting("image.include_colors","Include hex colors","Import","str","",
            help="Leave blank to include all colors, or separate hex colors with commas. The color checkboxes update this filter."),
    Setting("image.layer_trace_modes","Per-color trace mode","Import","str","{}",
            advanced=True,
            help="Optional JSON map of color hex values to Boundary or Centerline. All selected colors remain included."),
    Setting("image.contour_fit_enabled","Smooth traced contours","Contour fit","bool",True,
            help="Remove raster edge waviness before robot geometry fitting. Review Raw trace and Contour fit separately."),
    Setting("image.contour_fit_shift_mm","Maximum contour shift","Contour fit","float",0.05,unit="mm",minimum=0,maximum=1,
            help="Maximum distance this contour-fit step may move a traced boundary. Robot fitting has a separate error limit."),
    Setting("image.contour_fit_window_mm","Smoothing window","Contour fit","float",0.8,unit="mm",minimum=0.01,maximum=10,
            help="Approximate physical width of edge waviness to smooth. Larger values affect broader variations."),

    Setting("image.width_mm","Raster artwork width","Import","float",100.0,unit="mm",minimum=0.001,maximum=5000,
            help="Raster images have no physical units, so this width sets "
                 "their size when Fit inside work area is off. When fitting "
                 "to a box, the box controls the final size instead."),
    Setting("image.threshold","Monochrome threshold","Import","float",128.0,minimum=1,maximum=254),
    Setting("image.centerline_min_spur_mm","Centerline spur pruning","Import","float",0.0,unit="mm",minimum=0,maximum=100,
            help="Remove endpoint branches shorter than this physical length when tracing centerlines. Zero preserves every branch."),
    Setting("image.blur_px","Image noise blur","Import","float",1.0,unit="px",minimum=0,maximum=5,
            help="Smooth pixel stair-steps before tracing. Higher values can round small details or close narrow gaps."),
    Setting("geo.total_error_mm","Total sampled shape error","Geometry","float",0.075,unit="mm",minimum=0.001,maximum=5),
    Setting("toolpath.marker_compensation", "Marker compensation", "Geometry", "choice", "center",
            choices=("center", "inside", "outside")),
    Setting("toolpath.marker_compensation_rules", "Marker compensation overrides", "Geometry", "str", "{}"),
    Setting("toolpath.fill_fit_tolerance_mm", "Fill path fit tolerance", "Geometry", "float", 0.075, unit="mm", minimum=0.001, maximum=5.0,
            help="Maximum deviation when hatch lines are fitted to robot primitives."),
)
SCHEMA_BY_KEY: Dict[str, Setting] = {s.key: s for s in SCHEMA}


# ===================================================================== #
# Config -- a validated, clamped bag of setting values                  #
# ===================================================================== #
class Config:
    """Runtime settings. Get/set by key; every value is range-clamped and
    type-coerced against ``SCHEMA`` so the UI can never put the object into
    an invalid state."""

    def __init__(self, name: str = "Untitled", values: Optional[Dict[str, Any]] = None) -> None:
        self.name = name
        self._values: Dict[str, Any] = {s.key: s.default for s in SCHEMA}
        if values:
            legacy_fill_tolerance = values.get("geo.primitive_fit_tolerance_mm")
            if ("toolpath.fill_fit_tolerance_mm" not in values and
                    legacy_fill_tolerance is not None):
                self["toolpath.fill_fit_tolerance_mm"] = legacy_fill_tolerance
            for k, v in values.items():
                if k in SCHEMA_BY_KEY:
                    self[k] = v

    def __getitem__(self, key: str) -> Any:
        return self._values[key]

    def __setitem__(self, key: str, raw: Any) -> None:
        s = SCHEMA_BY_KEY.get(key)
        if s is None:
            return
        self._values[key] = _coerce_clamp(s, raw)

    def categories(self, show_advanced: bool) -> Dict[str, List[Setting]]:
        out: Dict[str, List[Setting]] = {c: [] for c in CATEGORIES}
        for s in SCHEMA:
            if s.advanced and not show_advanced:
                continue
            out.setdefault(s.category, []).append(s)
        return {k: v for k, v in out.items() if v}

    def validate(self) -> List[str]:
        errs: List[str] = []
        if self["z.standoff"] <= self["z.draw"]:
            errs.append("Standoff height must be above draw height.")
        if self["z.clearance"] <= self["z.standoff"]:
            errs.append("Travel height must be above standoff height.")
        if self["apo.cdis_mm"] > (self["z.standoff"] - self["z.draw"]) * 2:
            errs.append("Plunge/retract blend (C_DIS) is large relative to "
                        "the standoff-to-draw distance; motion may degrade "
                        "toward exact stops.")
        if not str(self["out.program_name"]).isidentifier():
            errs.append("Program name must be a valid KRL identifier "
                        "(letters, digits, underscore; not starting with a digit).")
        if self["geo.minimum_radius_mm"] > self["geo.maximum_radius_mm"]:
            errs.append("Minimum arc radius must be less than or equal to Maximum arc radius.")
        if self["import.fit_enabled"]:
            if self["import.fit_width_mm"] <= 0 or self["import.fit_height_mm"] <= 0:
                errs.append("Fit width/height must be positive when "
                            "'Fit to work area' is enabled.")
            elif 2.0 * self["import.margin_mm"] >= min(
                    self["import.fit_width_mm"], self["import.fit_height_mm"]):
                errs.append("Fit margin must leave positive usable width and height.")
        return errs

    def to_dict(self) -> Dict[str, Any]:
        return {"schema_version": SCHEMA_VERSION, "name": self.name,
                "values": dict(self._values)}

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Config":
        return cls(name=d.get("name", "Untitled"), values=d.get("values", {}))


def _coerce_clamp(s: Setting, raw: Any) -> Any:
    try:
        if s.kind == "bool":
            v = bool(raw) if isinstance(raw, (bool, int)) else str(raw).lower() in ("1", "true", "yes")
        elif s.kind == "int":
            v = int(float(raw))
        elif s.kind == "float":
            v = float(raw)
        elif s.kind == "choice":
            v = str(raw)
            if s.choices and v not in s.choices:
                v = s.default
        else:
            v = str(raw)
    except (TypeError, ValueError):
        return s.default

    if s.kind in ("int", "float"):
        if s.minimum is not None:
            v = max(s.minimum, v)
        if s.maximum is not None:
            v = min(s.maximum, v)
        if s.kind == "int":
            v = int(v)
    return v


# ===================================================================== #
# Profile storage                                                       #
# ===================================================================== #
class ProfileManager:
    """Save / load / duplicate / delete job-setting profiles as JSON."""

    def __init__(self) -> None:
        self._dir = profiles_dir()
        self._meta = self._dir.parent / "meta.json"

    def list(self) -> List[str]:
        return sorted(p.stem for p in self._dir.glob("*.json"))

    def load(self, name: str) -> Config:
        p = self._dir / f"{name}.json"
        data = json.loads(p.read_text(encoding="utf-8"))
        return Config.from_dict(data)

    def save(self, cfg: Config, name: str) -> None:
        cfg.name = name
        tmp = self._dir / f"{name}.json.tmp"
        tmp.write_text(json.dumps(cfg.to_dict(), indent=2), encoding="utf-8")
        tmp.replace(self._dir / f"{name}.json")

    def delete(self, name: str) -> None:
        p = self._dir / f"{name}.json"
        if p.exists():
            p.unlink()
        if self._read_meta().get("default") == name:
            self._write_meta({})

    def duplicate(self, name: str, new_name: str) -> None:
        self.save(self.load(name), new_name)

    def import_profile(self, path: Path) -> str:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        cfg = Config.from_dict(data)
        name = cfg.name or Path(path).stem
        self.save(cfg, name)
        return name

    def export_profile(self, name: str, dest: Path) -> None:
        cfg = self.load(name)
        Path(dest).write_text(json.dumps(cfg.to_dict(), indent=2), encoding="utf-8")

    def get_default_name(self) -> Optional[str]:
        return self._read_meta().get("default")

    def set_default(self, name: str) -> None:
        self._write_meta({"default": name})

    def load_startup(self) -> Config:
        name = self.get_default_name()
        if name and name in self.list():
            try:
                return self.load(name)
            except (OSError, json.JSONDecodeError):
                pass
        return Config(name="Defaults")

    def _read_meta(self) -> Dict[str, Any]:
        if self._meta.exists():
            try:
                return json.loads(self._meta.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return {}
        return {}

    def _write_meta(self, d: Dict[str, Any]) -> None:
        self._meta.write_text(json.dumps(d), encoding="utf-8")


# ===================================================================== #
# Bridge to engine option objects                                       #
# ===================================================================== #
def build_import_settings(cfg: Config):
    """Config -> vector_io.ImportSettings."""
    from vector_io import ImportSettings
    fit_to = None
    if cfg["import.fit_enabled"]:
        fit_to = (cfg["import.fit_width_mm"], cfg["import.fit_height_mm"])
    return ImportSettings(
        image_min_color_percent=cfg["image.min_color_percent"], image_mode=cfg["image.mode"], image_centerline_min_spur_mm=cfg["image.centerline_min_spur_mm"], image_background=cfg["image.background"], image_palette_colors=cfg["image.palette_colors"], image_include_colors=cfg["image.include_colors"], image_layer_trace_modes=cfg["image.layer_trace_modes"],
        svg_color_merge_delta_e=cfg["import.svg_color_merge_delta_e"],
        image_width_mm=cfg["image.width_mm"], image_threshold=cfg["image.threshold"], image_blur_px=cfg["image.blur_px"],
        curve_tolerance=cfg["import.curve_tolerance_mm"],
        unit_scale=cfg["import.unit_scale"],
        flip_y=cfg["import.flip_y"],
        rotation_deg=cfg["import.rotation_deg"],
        mirror_x=cfg["import.mirror_x"],
        mirror_y=cfg["import.mirror_y"],
        fit_to=fit_to,
        fit_reference=cfg["import.fit_reference"],
        origin_reference=cfg["import.origin_reference"],
        origin_point=(cfg["import.origin_point_x_mm"], cfg["import.origin_point_y_mm"]),
        margin=cfg["import.margin_mm"],
        origin_anchor=cfg["import.origin_anchor"],
        origin_offset=(cfg["import.origin_offset_x_mm"], cfg["import.origin_offset_y_mm"]),
        close_tolerance=cfg["import.close_tolerance_mm"],
        min_contour_length=cfg["import.min_contour_length_mm"],
        optimize_order=False,
    )


def build_geometry_options(cfg: Config):
    """Config -> geometry_engine.GeometryOptions."""
    from geometry_engine import GeometryOptions
    return GeometryOptions(
        duplicate_tolerance_mm=0.005,
        close_tolerance_mm=cfg["import.close_tolerance_mm"],
        prefer_smooth_fit=cfg["geo.prefer_smooth_fit"],
        edge_noise_enabled=cfg["geo.edge_noise_enabled"], edge_noise_mm=cfg["geo.edge_noise_mm"], edge_window_mm=cfg["geo.edge_window_mm"],
        total_error_mm=cfg["geo.total_error_mm"], auto_fit=cfg["geo.auto_fit"],
        min_contour_length_mm=cfg["geo.min_length_mm"],
        reduction_tolerance_mm=cfg["geo.reduction_tol_mm"],
        preserve_corners=cfg["geo.preserve_corners"],
        corner_angle_deg=cfg["geo.corner_angle_deg"],
        min_point_spacing_mm=cfg["geo.min_spacing_mm"] if cfg["geo.workflow"]=="Repair noisy boundaries" else 0,
        enable_resample=cfg["geo.enable_resample"] and cfg["geo.workflow"]=="Repair noisy boundaries",
        resample_step_mm=cfg["geo.resample_step_mm"],
        primitive_fit_tolerance_mm=cfg["geo.total_error_mm"],
        arc_tolerance_mm=cfg["geo.arc_tolerance_mm"],
        arc_min_sweep_deg=cfg["geo.arc_min_sweep_deg"],
        enable_smoothing=cfg["geo.enable_smoothing"] and cfg["geo.workflow"]=="Repair noisy boundaries",
        smoothing_passes=cfg["geo.smoothing_passes"],
        smoothing_strength=cfg["geo.smoothing_strength"],
        generate_arcs=cfg["geo.generate_arcs"], generate_lines=True, generate_splines=cfg["geo.generate_splines"],
        spline_policy=cfg["geo.spline_policy"], corner_neighborhood_mm=cfg["geo.corner_neighborhood_mm"], force_corner_lines=cfg["geo.force_corner_lines"],
        line_tolerance_mm=cfg["geo.line_tolerance_mm"], minimum_line_length_mm=cfg["geo.minimum_line_length_mm"], line_merge_angle_deg=cfg["geo.line_merge_angle_deg"],
        minimum_arc_length_mm=cfg["geo.minimum_arc_length_mm"], minimum_radius_mm=cfg["geo.minimum_radius_mm"], maximum_radius_mm=cfg["geo.maximum_radius_mm"],
        spline_tolerance_mm=cfg["geo.spline_tolerance_mm"], minimum_spline_length_mm=cfg["geo.minimum_spline_length_mm"],
        maximum_spline_spacing_mm=cfg["geo.maximum_spline_spacing_mm"], maximum_spline_points=cfg["geo.maximum_spline_points"],
    )
