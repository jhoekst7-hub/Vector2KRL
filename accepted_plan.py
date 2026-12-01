"""Versioned, controller-neutral accepted geometry and job metadata."""
from __future__ import annotations

import copy
import json
import math
from pathlib import Path
from typing import Any, Dict, Optional

from curve_model import path_from_dict, path_from_fitted_primitives


JOB_SCHEMA_VERSION = 2
IDENTITY_PLACEMENT = {
    "parent_frame_id": None,
    "translation_mm": [0.0, 0.0, 0.0],
    "rotation_xyzw": [0.0, 0.0, 0.0, 1.0],
    "resolved": False,
}


def _float_or_none(value: Any) -> Optional[float]:
    if value is None:
        return None
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("job values must be finite")
    return result


def _json_safe(value: Any):
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if hasattr(value, "value"):
        return _json_safe(value.value)
    return value


def _tool_record(tool: Any, tool_id: str) -> dict:
    """Serialize per-tool process intent without controller-specific TCP data."""
    speed_scale = 1000.0  # Machine tool speeds are stored in m/s; the job uses mm/s.
    tool_type = getattr(tool, "tool_type", "unknown")
    tool_type = getattr(tool_type, "value", tool_type)
    return {
        "tool_id": tool_id,
        "name": str(getattr(tool, "name", tool_id)),
        "type": str(tool_type),
        "tip_diameter_mm": _float_or_none(getattr(tool, "tip_diameter_mm", None)),
        "color": {
            "name": str(getattr(tool, "color_name", "")),
            "hex": str(getattr(tool, "color_hex", "")),
        },
        "process": {
            "draw_speed_mm_s": _float_or_none(
                getattr(tool, "draw_speed_ms", 0.08) * speed_scale),
            "draw_acceleration_mm_s2": _float_or_none(
                getattr(tool, "draw_accel_ms2", 2.5) * speed_scale),
            "plunge_speed_mm_s": _float_or_none(
                getattr(tool, "plunge_speed_ms", 0.03) * speed_scale),
            "plunge_acceleration_mm_s2": _float_or_none(
                getattr(tool, "plunge_accel_ms2", 1.0) * speed_scale),
            "retract_speed_mm_s": _float_or_none(
                getattr(tool, "retract_speed_ms", 0.05) * speed_scale),
            "retract_acceleration_mm_s2": _float_or_none(
                getattr(tool, "retract_accel_ms2", 1.5) * speed_scale),
            "contact_z_offset_mm": _float_or_none(
                getattr(tool, "contact_z_offset_mm", 0.0)),
            "overtravel_mm": _float_or_none(getattr(tool, "overtravel_mm", 0.0)),
        },
    }


def build_plan(toolpath, frame_id: str = "artwork_xy", *,
               placement_transform: Optional[dict] = None,
               orientation_policy: Optional[dict] = None,
               provenance: Optional[dict] = None) -> dict:
    if not frame_id:
        raise ValueError("frame_id is required")

    tools: Dict[str, dict] = {}
    for assignment in getattr(toolpath, "assignments", ()):
        tool_id = str(assignment.tool_id)
        tools[tool_id] = _tool_record(assignment.tool, tool_id)

    strokes = []
    for stroke in toolpath.strokes:
        tool_id = str(stroke.tool_id)
        if tool_id not in tools:
            tools[tool_id] = _tool_record(None, tool_id)
        primitives = []
        for primitive in stroke.contour.primitives:
            primitives.append({
                "kind": primitive.kind.value,
                "points": primitive.points,
                "center": primitive.center,
                "radius": primitive.radius,
                "ccw": primitive.ccw,
                "auxiliary": primitive.aux_point,
                "max_local_error_mm": primitive.max_error,
            })
        fitted = path_from_fitted_primitives(
            stroke.contour.primitives, closed=stroke.contour.closed,
            color=stroke.contour.color, layer=stroke.contour.layer,
            frame_id=frame_id)
        source = getattr(stroke.contour, "source_curve_path", None)
        if source is not None and source.frame_id != frame_id:
            source = copy.copy(source)
            source = type(source)(
                segments=source.segments, closed=source.closed, units=source.units,
                frame_id=frame_id, color=source.color, layer=source.layer,
                schema_version=source.schema_version)
        measured = _float_or_none(stroke.contour.measured_error_mm)
        budget = _float_or_none(getattr(stroke.contour, "error_budget_mm", None))
        strokes.append({
            "order": int(stroke.order),
            "motion_type": "contact_path",
            "contact_state": "engaged",
            "tool_id": tool_id,
            "color": stroke.contour.color,
            "layer": stroke.contour.layer,
            "closed": bool(stroke.contour.closed),
            "direction_reversed": bool(stroke.reversed_),
            "start_rotated": bool(stroke.start_rotated),
            "travel_before_mm": _float_or_none(stroke.travel_in_mm),
            "curve_path": fitted.to_dict(),
            "source_curve_path": source.to_dict() if source is not None else None,
            "fit_validation": {
                "selection": stroke.contour.fit_selection,
                "measured_sampled_error_mm": measured,
                "error_budget_mm": budget,
                "fallback_to_source_lines": bool(
                    stroke.contour.reconstruction_fallback),
                "candidate_trials": copy.deepcopy(stroke.contour.fit_trials),
            },
            # Preserve the existing fitted-primitive representation for
            # applications that need per-primitive fitting diagnostics.
            "primitives": primitives,
        })

    placement = copy.deepcopy(placement_transform or IDENTITY_PLACEMENT)
    orientation = copy.deepcopy(orientation_policy or {
        "kind": "resolve_from_cell_tool_frame", "resolved": False})
    report = getattr(toolpath, "report", None)
    toolpath_summary = {
        "stroke_count": int(getattr(report, "stroke_count", len(strokes))),
        "draw_length_mm": _float_or_none(getattr(report, "draw_length_mm", 0.0)),
        "travel_length_mm": _float_or_none(getattr(report, "travel_length_mm", 0.0)),
        "travel_before_mm": _float_or_none(getattr(report, "travel_before_mm", 0.0)),
        "tool_changes": int(getattr(report, "tool_changes", 0)),
        "tools_used": list(getattr(report, "tools_used", tools.keys())),
    }
    artifact = {
        "schema_version": JOB_SCHEMA_VERSION,
        "units": "mm",
        "frame_id": frame_id,  # retained as a convenience alias for v1 readers
        "coordinate_frame": {
            "id": frame_id,
            "handedness": "right",
            "x_axis": "artwork_right",
            "y_axis": "artwork_up",
            "normal_axis": "+z",
        },
        "placement_transform": placement,
        "orientation_policy": orientation,
        "travel_policy": {
            "between_strokes": "cell_planner",
            "requires_clearance_motion": True,
        },
        "tools": list(tools.values()),
        "strokes": strokes,
        "toolpath_summary": toolpath_summary,
        "diagnostics": {
            "warnings": list(getattr(report, "warnings", ())),
            "provenance": copy.deepcopy(provenance or {}),
        },
    }
    artifact = _json_safe(artifact)
    validate_plan(artifact)
    return artifact


def validate_plan(data: dict) -> None:
    """Validate the portable job contract before any downstream consumer uses it."""
    if not isinstance(data, dict) or data.get("schema_version") != JOB_SCHEMA_VERSION:
        raise ValueError(f"job schema_version must be {JOB_SCHEMA_VERSION}")
    if data.get("units") != "mm":
        raise ValueError("job coordinates must use millimeters")
    frame = data.get("coordinate_frame")
    if not isinstance(frame, dict) or not isinstance(frame.get("id"), str) or not frame["id"]:
        raise ValueError("coordinate_frame.id is required")
    if data.get("frame_id") != frame["id"]:
        raise ValueError("frame_id must match coordinate_frame.id")
    if frame.get("handedness") != "right":
        raise ValueError("only a right-handed job frame is supported")
    transform = data.get("placement_transform")
    if not isinstance(transform, dict):
        raise ValueError("placement_transform is required")
    if not isinstance(transform.get("resolved"), bool):
        raise ValueError("placement_transform.resolved must be boolean")
    parent_frame_id = transform.get("parent_frame_id")
    if transform["resolved"] and (not isinstance(parent_frame_id, str) or not parent_frame_id):
        raise ValueError("resolved placement_transform requires parent_frame_id")
    translation = transform.get("translation_mm")
    rotation = transform.get("rotation_xyzw")
    if not isinstance(translation, list) or len(translation) != 3:
        raise ValueError("placement translation_mm must contain three values")
    if not isinstance(rotation, list) or len(rotation) != 4:
        raise ValueError("placement rotation_xyzw must contain four values")
    if any(not math.isfinite(float(v)) for v in (*translation, *rotation)):
        raise ValueError("placement transform values must be finite")
    norm = math.sqrt(sum(float(v) ** 2 for v in rotation))
    if abs(norm - 1.0) > 1e-6:
        raise ValueError("placement rotation_xyzw must be a unit quaternion")
    orientation = data.get("orientation_policy")
    if (not isinstance(orientation, dict) or not orientation.get("kind")
            or not isinstance(orientation.get("resolved"), bool)):
        raise ValueError("orientation_policy.kind is required")
    tools = data.get("tools")
    if not isinstance(tools, list):
        raise ValueError("tools must be a list")
    tool_ids = [tool.get("tool_id") for tool in tools if isinstance(tool, dict)]
    if (len(tool_ids) != len(tools)
            or any(not isinstance(tool_id, str) or not tool_id for tool_id in tool_ids)
            or len(tool_ids) != len(set(tool_ids))):
        raise ValueError("tools must have unique tool_id values")
    for tool in tools:
        if not isinstance(tool.get("process"), dict):
            raise ValueError("each tool must define process metadata")
        tip_diameter = _float_or_none(tool.get("tip_diameter_mm"))
        if tip_diameter is not None and tip_diameter <= 0:
            raise ValueError("tool tip diameter must be positive")
        nonnegative_process_keys = {
            "draw_speed_mm_s", "draw_acceleration_mm_s2",
            "plunge_speed_mm_s", "plunge_acceleration_mm_s2",
            "retract_speed_mm_s", "retract_acceleration_mm_s2",
            "overtravel_mm",
        }
        for key, value in tool["process"].items():
            numeric = _float_or_none(value) if isinstance(value, (int, float)) else None
            if numeric is not None and key in nonnegative_process_keys and numeric < 0:
                raise ValueError("tool process values cannot be negative")
    strokes = data.get("strokes")
    if not isinstance(strokes, list):
        raise ValueError("strokes must be a list")
    prior_order = 0
    for stroke in strokes:
        if not isinstance(stroke, dict):
            raise ValueError("each stroke must be an object")
        order = int(stroke.get("order", 0))
        if order <= prior_order:
            raise ValueError("stroke order must be strictly increasing")
        prior_order = order
        if stroke.get("motion_type") != "contact_path" or stroke.get("contact_state") != "engaged":
            raise ValueError("stroke motion/contact semantics are unsupported")
        if stroke.get("tool_id") not in tool_ids:
            raise ValueError("stroke references an undefined tool_id")
        travel = _float_or_none(stroke.get("travel_before_mm"))
        if travel is not None and travel < 0:
            raise ValueError("stroke travel_before_mm cannot be negative")
        for key in ("curve_path", "source_curve_path"):
            path = stroke.get(key)
            if path is None:
                if key == "curve_path":
                    raise ValueError("stroke curve_path is required")
                continue
            curve_path = path_from_dict(path)
            if curve_path.units != "mm" or curve_path.frame_id != frame["id"]:
                raise ValueError(f"{key} units/frame do not match the job")
            if not curve_path.is_continuous():
                raise ValueError(f"{key} contains a discontinuity")
            if key == "curve_path" and curve_path.closed != bool(stroke.get("closed")):
                raise ValueError("stroke closed flag does not match curve_path")
        fit = stroke.get("fit_validation")
        if not isinstance(fit, dict):
            raise ValueError("fit_validation is required for each stroke")
        measured = _float_or_none(fit.get("measured_sampled_error_mm"))
        budget = _float_or_none(fit.get("error_budget_mm"))
        if measured is not None and measured < 0:
            raise ValueError("measured fit error cannot be negative")
        if budget is not None and budget <= 0:
            raise ValueError("fit error budget must be positive")
        if measured is not None and budget is not None and measured > budget + 1e-9:
            raise ValueError("stroke exceeds its recorded fit error budget")

    summary = data.get("toolpath_summary")
    if not isinstance(summary, dict):
        raise ValueError("toolpath_summary is required")
    summary_stroke_count = summary.get("stroke_count")
    if (isinstance(summary_stroke_count, bool)
            or not isinstance(summary_stroke_count, int)
            or summary_stroke_count != len(strokes)):
        raise ValueError("toolpath_summary.stroke_count must match strokes")
    for key in ("draw_length_mm", "travel_length_mm", "travel_before_mm"):
        value = _float_or_none(summary.get(key))
        if value is not None and value < 0:
            raise ValueError(f"toolpath_summary.{key} cannot be negative")
    tool_changes = summary.get("tool_changes")
    if isinstance(tool_changes, bool) or not isinstance(tool_changes, int) or tool_changes < 0:
        raise ValueError("toolpath_summary.tool_changes must be a nonnegative integer")
    tools_used = summary.get("tools_used")
    if (not isinstance(tools_used, list)
            or any(not isinstance(tool_id, str) or tool_id not in tool_ids
                   for tool_id in tools_used)
            or len(tools_used) != len(set(tools_used))):
        raise ValueError("toolpath_summary.tools_used must reference defined tools")
    diagnostics = data.get("diagnostics")
    if (not isinstance(diagnostics, dict)
            or not isinstance(diagnostics.get("warnings"), list)
            or not isinstance(diagnostics.get("provenance"), dict)):
        raise ValueError("diagnostics must contain warnings and provenance")
    if any(not isinstance(warning, str) for warning in diagnostics["warnings"]):
        raise ValueError("diagnostic warnings must be strings")


def migrate_plan(data: dict) -> dict:
    """Upgrade an internal version-1 accepted-plan artifact to schema version 2."""
    if not isinstance(data, dict):
        raise ValueError("job document must be a JSON object")
    version = data.get("schema_version")
    if version == JOB_SCHEMA_VERSION:
        result = copy.deepcopy(data)
    elif version == 1:
        result = copy.deepcopy(data)
        frame_id = str(result.get("frame_id") or "artwork_xy")
        tools = []
        tool_ids = sorted({str(s.get("tool_id", "")) for s in result.get("strokes", [])
                           if s.get("tool_id")})
        for tool_id in tool_ids:
            tools.append({"tool_id": tool_id, "name": tool_id,
                          "type": "unknown", "tip_diameter_mm": None,
                          "color": {"name": "", "hex": ""},
                          "metadata_available": False, "process": {}})
        for stroke in result.get("strokes", []):
            stroke["motion_type"] = "contact_path"
            stroke["contact_state"] = "engaged"
            stroke.setdefault("direction_reversed", False)
            stroke.setdefault("start_rotated", False)
            stroke.setdefault("travel_before_mm", 0.0)
            stroke["fit_validation"] = {
                "selection": stroke.get("fit_selection", "legacy_v1"),
                "measured_sampled_error_mm": stroke.get("sampled_error_mm"),
                "error_budget_mm": None,
                "fallback_to_source_lines": bool(
                    stroke.get("original_line_fallback", False)),
                "candidate_trials": copy.deepcopy(stroke.get("fit_trials", [])),
            }
        result.update({
            "schema_version": JOB_SCHEMA_VERSION,
            "frame_id": frame_id,
            "coordinate_frame": {
                "id": frame_id, "handedness": "right",
                "x_axis": "artwork_right", "y_axis": "artwork_up",
                "normal_axis": "+z",
            },
            "placement_transform": copy.deepcopy(IDENTITY_PLACEMENT),
            "orientation_policy": {
                "kind": "resolve_from_cell_tool_frame", "resolved": False},
            "travel_policy": {
                "between_strokes": "cell_planner",
                "requires_clearance_motion": True,
            },
            "tools": tools,
            "diagnostics": {
                "warnings": ["Migrated from schema version 1; cell placement, tool process metadata, and orientation remain unresolved."],
                "provenance": {},
            },
            "migration": {"from_schema_version": 1},
        })
        result.setdefault("toolpath_summary", {
            "stroke_count": len(result.get("strokes", [])),
            "draw_length_mm": None,
            "travel_length_mm": None,
            "travel_before_mm": None,
            "tool_changes": 0,
            "tools_used": tool_ids,
        })
        result["diagnostics"]["warnings"].append(
            "Migrated v1 job has no recorded toolpath length summary; lengths are unknown.")
    else:
        raise ValueError(f"unsupported job schema version: {version!r}")
    validate_plan(result)
    return result


def read_plan(path) -> dict:
    """Read and validate a current job document, migrating schema v1 if needed."""
    return migrate_plan(json.loads(Path(path).read_text(encoding="utf-8")))


def write_plan(toolpath, path, frame_id="artwork_xy", *,
               placement_transform=None, orientation_policy=None,
               provenance=None):
    artifact = build_plan(
        toolpath, frame_id, placement_transform=placement_transform,
        orientation_policy=orientation_policy, provenance=provenance)
    Path(path).write_text(json.dumps(artifact, indent=2, allow_nan=False) + "\n",
                          encoding="utf-8")
    return artifact
