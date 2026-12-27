"""Browser adapter for the existing Vector2KRL SVG-to-KRL engine.

The caller supplies SVG text; the only file written is in Python's temporary
filesystem (Pyodide's in-memory filesystem in the browser). No UI or networking
is performed here. ``run`` accepts and returns JSON-compatible dictionaries.
"""
from __future__ import annotations

import base64
import json
import math
import re
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from config import Config
from export_engine import export
from machine import MachineProfile, ToolDefinition
from motion_cost import MotionCostProfile
from reconstruction import primitive_points
from toolpath_engine import OrderStrategy, ToolpathEngine, ToolpathOptions
from vector_io import load
from workflow_options import HIGH_VECTOR, direct_vector_geometry, import_settings

_MAX_SVG_BYTES = 10_000_000
_LENGTH = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*([a-zA-Z%]*)\s*$")
_LENGTH_TO_MM = {"mm": 1.0, "cm": 10.0, "in": 25.4, "pt": 25.4 / 72,
                 "pc": 25.4 / 6, "px": 25.4 / 96, "": 25.4 / 96}
_PHYSICAL_UNITS = {"mm", "cm", "in", "pt", "pc"}
_ORIGINS = {"Bottom left", "Bottom center", "Bottom right", "Center left",
            "Center", "Center right", "Top left", "Top center", "Top right"}
SITE_PRESET = json.loads(Path(__file__).with_name("lite-settings.json").read_text(encoding="utf-8"))
_geometry_cache = None


def _dimension(value):
    if value is None:
        return None, "missing"
    match = _LENGTH.fullmatch(value)
    if not match:
        return None, "unrecognized"
    number, unit = float(match.group(1)), match.group(2).lower()
    if not math.isfinite(number) or number <= 0 or unit not in _LENGTH_TO_MM:
        return None, unit or "unitless"
    return number * _LENGTH_TO_MM[unit], unit or "unitless"


def _source(svg):
    if not isinstance(svg, str) or not svg.strip():
        raise ValueError("Choose a nonempty SVG file.")
    if len(svg.encode("utf-8")) > _MAX_SVG_BYTES:
        raise ValueError("SVG exceeds the 10 MB Lite file limit.")
    # External entities are not useful to the converter, and DTD expansion
    # must not consume unbounded memory in a browser worker.
    if re.search(r"<!\s*(?:DOCTYPE|ENTITY)\b", svg, re.IGNORECASE):
        raise ValueError("SVG document type and entity declarations are not supported.")
    try:
        root = ET.fromstring(svg)
    except ET.ParseError as exc:
        raise ValueError(f"Invalid SVG XML: {exc}") from exc
    if root.tag.split("}")[-1].lower() != "svg":
        raise ValueError("The uploaded document is not an SVG.")
    width, height = root.get("width"), root.get("height")
    width_mm, width_unit = _dimension(width)
    height_mm, height_unit = _dimension(height)
    confident = (width_unit in _PHYSICAL_UNITS and height_unit in _PHYSICAL_UNITS
                 and width_mm is not None and height_mm is not None)
    units = (width_unit if width_unit == height_unit else
             f"width: {width_unit}; height: {height_unit}")
    warnings = []
    if not confident:
        warnings.append("SVG physical dimensions are not both explicitly declared in physical units. "
                        "Pixel or unitless coordinates use the desktop importer's 96 dpi assumption; "
                        "verify the artwork size before generating robot motion.")
    if any(u in {"%", "unrecognized"} or (value is not None and dim is None)
           for u, value, dim in ((width_unit, width, width_mm), (height_unit, height, height_mm))):
        warnings.append("A declared SVG viewport dimension is unsupported or invalid; "
                        "the desktop importer may interpret it approximately. Verify the size.")
    return ({"width_attribute": width, "height_attribute": height,
             "width_mm": width_mm, "height_mm": height_mm, "units": units,
             "unit_confident": confident}, warnings)


def _number(settings, name, default, minimum, maximum, *, integer=False):
    value = settings.get(name, default)
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a number.")
    try:
        value = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number.") from exc
    if not math.isfinite(value) or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be between {minimum:g} and {maximum:g}.")
    if integer:
        if value != int(value):
            raise ValueError(f"{name} must be a whole number.")
        return int(value)
    return value


def _optional_dimension(settings, name):
    if settings.get(name) is None or settings.get(name) == "":
        return None
    return _number(settings, name, 0, 0, 10000)


def _preset_settings():
    """Validate the publisher-controlled settings used by every Lite job."""
    if not isinstance(SITE_PRESET, dict):
        raise ValueError("The preset robot settings must be an object.")
    rules = {
        "travel_speed_pct": (1, 60, True),
        "axis_acceleration_pct": (1, 100, True),
        "draw_speed_ms": (0.001, 2, False),
        "plunge_speed_ms": (0.001, 2, False),
        "retract_speed_ms": (0.001, 2, False),
        "draw_accel_ms2": (0.01, 10, False),
        "plunge_accel_ms2": (0.01, 10, False),
        "retract_accel_ms2": (0.01, 10, False),
        "max_cp_velocity_ms": (0.001, 2, False),
        "max_cp_accel_ms2": (0.01, 10, False),
        "apo_cdis_mm": (0, 20, False),
        "apo_cvel_pct": (1, 100, True),
        "apo_cptp_pct": (1, 100, True),
        "advance_run": (0, 5, True),
        "home_a1": (-360, 360, False),
        "home_a2": (-360, 360, False),
        "home_a3": (-360, 360, False),
        "home_a4": (-360, 360, False),
        "home_a5": (-360, 360, False),
        "home_a6": (-360, 360, False),
        "orientation_a": (-180, 180, False),
        "orientation_b": (-180, 180, False),
        "orientation_c": (-180, 180, False),
        "payload_kg": (0, 100, False),
    }
    preset = {name: _number(SITE_PRESET, name, None, low, high, integer=integer)
              for name, (low, high, integer) in rules.items()}
    if any(preset[name] > preset["max_cp_velocity_ms"]
           for name in ("draw_speed_ms", "plunge_speed_ms", "retract_speed_ms")):
        raise ValueError("A preset speed exceeds the preset maximum Cartesian speed.")
    if preset["draw_accel_ms2"] > preset["max_cp_accel_ms2"]:
        raise ValueError("Preset drawing acceleration exceeds the preset maximum Cartesian acceleration.")
    return preset


def _settings(settings):
    if not isinstance(settings, dict):
        raise ValueError("Settings must be an object.")
    origin = settings.get("origin", "Bottom left")
    if origin not in _ORIGINS:
        raise ValueError("Choose a supported artwork origin.")
    name = settings.get("program_name", "DRAW")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,23}", name):
        raise ValueError("Program name must start with a letter and contain at most 24 letters, digits, or underscores.")
    preset = _preset_settings()
    if any(key in settings for key in preset):
        raise ValueError("Robot settings are fixed by the website and cannot be changed for a job.")
    return {
        "width_mm": _optional_dimension(settings, "width_mm"),
        "height_mm": _optional_dimension(settings, "height_mm"),
        "origin": origin,
        "offset_x_mm": _number(settings, "offset_x_mm", 0, -10000, 10000),
        "offset_y_mm": _number(settings, "offset_y_mm", 0, -10000, 10000),
        "rotation_deg": _number(settings, "rotation_deg", 0, -360, 360),
        "tool_number": _number(settings, "tool_number", 3, 1, 16, integer=True),
        "base_number": _number(settings, "base_number", 3, 1, 32, integer=True),
        "draw_z_mm": _number(settings, "draw_z_mm", 0, -5000, 5000),
        "standoff_z_mm": _number(settings, "standoff_z_mm", 5, -5000, 5000),
        "clearance_z_mm": _number(settings, "clearance_z_mm", 25, -5000, 5000),
        **preset,
        "program_name": name,
    }


def _import(path, settings, scale=1.0):
    # Use the same SVG and geometry settings as a default desktop job; the
    # scaling ratio is supplied directly so line-only drawings can be sized.
    cfg = Config()
    cfg["import.unit_scale"] = scale
    cfg["import.origin_anchor"] = settings["origin"]
    cfg["import.origin_offset_x_mm"] = settings["offset_x_mm"]
    cfg["import.origin_offset_y_mm"] = settings["offset_y_mm"]
    options = import_settings(cfg, HIGH_VECTOR)
    # Config's desktop unit-scale clamp is inappropriate for the calculated
    # ratio; the requested final dimensions were validated above instead.
    options.unit_scale = scale
    options.origin_offset = (settings["offset_x_mm"], settings["offset_y_mm"])
    options.rotation_deg = settings["rotation_deg"]
    return load(path, options)


def _scaled_import(path, settings):
    # Width and height describe the original drawing, so rotating it cannot
    # silently resize the job or cause an aspect-ratio validation error.
    initial = _import(path, {**settings, "rotation_deg": 0})
    if not initial.contours:
        raise ValueError("No supported vector geometry found. Convert text to outlines and embedded images to paths.")
    if any(not math.isfinite(coordinate)
           for contour in initial.contours for point in contour for coordinate in point):
        raise ValueError("Artwork contains non-finite coordinates. Correct the SVG and import it again.")
    width, height = initial.size
    target_w, target_h = settings["width_mm"], settings["height_mm"]
    eps = 1e-12
    if width <= eps and target_w not in (None, 0):
        raise ValueError("This drawing has zero width. Set its height instead.")
    if height <= eps and target_h not in (None, 0):
        raise ValueError("This drawing has zero height. Set its width instead.")
    if width > eps and target_w is not None:
        if target_w <= 0:
            raise ValueError("Artwork width must be positive.")
        scale = target_w / width
    elif height > eps and target_h is not None:
        if target_h <= 0:
            raise ValueError("Artwork height must be positive.")
        scale = target_h / height
    else:
        scale = 1.0
    if width <= eps and height <= eps:
        raise ValueError("The artwork has no measurable width or height.")
    if target_w is not None and target_h is not None and width > eps and height > eps:
        if abs(height * scale - target_h) > max(0.02, target_h * 0.002):
            raise ValueError("Width and height must preserve the SVG artwork's aspect ratio.")
    if not math.isfinite(scale) or scale <= 0 or scale > 1_000_000:
        raise ValueError("The requested artwork scale is outside the supported range.")
    result = (initial if abs(scale - 1.0) < 1e-12 and abs(settings["rotation_deg"]) < 1e-12
              else _import(path, settings, scale))
    if any(not math.isfinite(coordinate)
           for contour in result.contours for point in contour for coordinate in point):
        raise ValueError("Artwork contains non-finite coordinates after scaling.")
    return result


def _profile(settings):
    if not settings["draw_z_mm"] < settings["standoff_z_mm"] < settings["clearance_z_mm"]:
        raise ValueError("Heights must satisfy draw < standoff < clearance.")
    profile = MachineProfile(name="Vector2KRL Lite")
    profile.workspace.draw_z = settings["draw_z_mm"]
    profile.workspace.standoff_z = settings["standoff_z_mm"]
    profile.workspace.clearance_z = settings["clearance_z_mm"]
    # These are validation bounds for the adapter, not a real cell envelope.
    profile.workspace.z_min, profile.workspace.z_max = -5000, 5000
    profile.motion_limits.max_axis_velocity_pct = settings["travel_speed_pct"]
    profile.motion_limits.max_axis_accel_pct = settings["axis_acceleration_pct"]
    for name in ("max_cp_velocity_ms", "max_cp_accel_ms2", "apo_cdis_mm",
                 "apo_cvel_pct", "apo_cptp_pct", "advance_run"):
        setattr(profile.motion_limits, name, settings[name])
    profile.motion_limits.payload_kg = settings["payload_kg"]
    for number in range(1, 7):
        profile.home.values[f"A{number}"] = settings[f"home_a{number}"]
    profile.controller.program_name = settings["program_name"]
    # auto emits LIN/CIRC and linearizes freeform residuals; it does not ask
    # the preview to emulate the controller's freeform SPL interpolation.
    profile.controller.curve_mode = "auto"
    profile.tool_library.mode = "simple"
    tool = ToolDefinition(
        tool_id="marker", name="MARKER", tool_number=settings["tool_number"],
        base_number=settings["base_number"], draw_speed_ms=settings["draw_speed_ms"],
        plunge_speed_ms=settings["plunge_speed_ms"], retract_speed_ms=settings["retract_speed_ms"],
        draw_accel_ms2=settings["draw_accel_ms2"], plunge_accel_ms2=settings["plunge_accel_ms2"],
        retract_accel_ms2=settings["retract_accel_ms2"])
    tool.offset.a, tool.offset.b, tool.offset.c = (settings["orientation_a"],
                                                   settings["orientation_b"],
                                                   settings["orientation_c"])
    profile.tool_library.add(tool)
    return profile


def _serialize_move(move):
    return {"kind": move.kind.value, "interp": move.interp.value,
            "x": move.x, "y": move.y, "z": move.z, "a": move.a, "b": move.b,
            "c": move.c, "aux_x": move.aux_x, "aux_y": move.aux_y,
            "aux_z": move.aux_z, "axis": move.axis, "blend": move.blend.value,
            "comment": move.comment}


def _fit_geometry(svg, settings, artwork, output_profile):
    """Reuse the last fitted drawing when only robot settings have changed."""
    global _geometry_cache
    key = (svg, settings["width_mm"], settings["height_mm"], settings["rotation_deg"], settings["origin"],
           settings["offset_x_mm"], settings["offset_y_mm"], output_profile)
    if _geometry_cache is None or _geometry_cache[0] != key:
        geometry, report = direct_vector_geometry(artwork.contours, output_profile=output_profile)
        _geometry_cache = (key, geometry, report)
    return _geometry_cache[1], _geometry_cache[2]


def _run(request):
    if not isinstance(request, dict):
        raise ValueError("Request must be an object.")
    action = request.get("action")
    if action not in {"inspect", "generate"}:
        raise ValueError("Action must be inspect or generate.")
    svg = request.get("svg")
    source, warnings = _source(svg)
    settings = _settings(request.get("settings") or {})
    with tempfile.TemporaryDirectory(prefix="vector2krl-") as tmp:
        path = Path(tmp) / "artwork.svg"
        path.write_text(svg, encoding="utf-8")
        artwork = _scaled_import(path, settings)
        warnings.extend(artwork.warnings)
        response = {"ok": True, "source": source,
                    "artwork": {"width_mm": artwork.size[0], "height_mm": artwork.size[1],
                                "bounds_mm": list(artwork.bounds), "contour_count": len(artwork.contours)},
                    "contours": [list(map(list, c)) for c in artwork.contours],
                    "warnings": warnings}
        if action == "inspect":
            return response

        profile = _profile(settings)
        geometry, geometry_report = _fit_geometry(
            svg, settings, artwork, MotionCostProfile.from_controller(profile.controller))
        if not geometry:
            raise ValueError("No drawable geometry remains after cleanup. Review the SVG contours.")
        plan = ToolpathEngine(ToolpathOptions(
            order_strategy=OrderStrategy.AS_IMPORTED, allow_reverse=False,
            rotate_closed_starts=False, group_by_tool=False)).plan(geometry, profile)
        if not plan.strokes:
            raise ValueError("No drawable strokes were generated.")
        result = export(plan, profile)
        warnings.extend(geometry_report.warnings)
        warnings.extend(plan.report.warnings)
        warnings.extend(result.warnings)
        home = ", ".join(f"A{i}={settings[f'home_a{i}']:g}" for i in range(1, 7))
        orientation = ", ".join(f"{axis.upper()}={settings[f'orientation_{axis}']:g}"
                                for axis in "abc")
        payload_warning = (f"The program sets $LOAD.M to {settings['payload_kg']:g} kg. Verify the payload and other load data for the installed tool."
                           if settings["payload_kg"] > 0 else
                           "Payload is zero, so this program does not set $LOAD.M; the controller's existing load remains in effect. Verify all load data.")
        warnings.extend([
            f"HOME is {home} degrees. Verify that joint pose and both HOME moves for your robot and cell.",
            f"Drawing orientation is {orientation} degrees in the selected base. Verify it and the taught tool and base for your setup.",
            payload_warning,
            "No robot reach, workspace, joint limits, fixtures, or collision checks are performed. Review the generated KRL and validate it in a matching controller simulator before physical operation.",
            "Travel is joint-space PTP with blending; the preview connects travel targets and does not predict the robot's actual swept path. Arc drawings are sampled approximations; KRL coordinates are rounded to three decimals.",
        ])
        files = []
        for name, content in result.files.items():
            ending = profile.controller.line_ending
            normalized = content.replace("\r\n", "\n").replace("\r", "\n").replace("\n", ending)
            data = normalized.encode(profile.controller.encoding)
            files.append({"name": name, "content": normalized,
                          "encoding": profile.controller.encoding, "line_ending": "CRLF",
                          "bytes_base64": base64.b64encode(data).decode("ascii")})
        response.update({"strokes": [{"order": s.order,
                                      "points": [list(p) for p in primitive_points(s.contour.primitives, 0.01)],
                                      "closed": s.contour.closed} for s in plan.strokes],
                         "moves": [_serialize_move(m) for m in result.program.moves],
                         "report": {"stroke_count": plan.report.stroke_count,
                                    "draw_length_mm": plan.report.draw_length_mm,
                                    "travel_length_mm": plan.report.travel_length_mm},
                         "files": files})
        return response


def run(request):
    """Run a bridge request without allowing a malformed job to kill the worker."""
    try:
        return _run(request)
    except (ValueError, TypeError, OSError, ArithmeticError, OverflowError) as exc:
        return {"ok": False, "error": str(exc)}
