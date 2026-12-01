"""Machine configuration, tool libraries and profile management.

Design rule
-----------
**Machine settings describe the cell. Job settings describe the artwork.**

Nothing in this module knows about SVG files, contours, or drawing order. It
describes *where the robot is and what it is holding* -- workspace envelope,
home pose, tool offsets, tool-change locations, motion ceilings, controller
dialect. Those facts are true whether you draw a logo or a calibration grid.

That separation is the whole point: swapping "Robot Marker Cell A" for
"Cell B" must never touch the artwork, and loading new artwork must never
touch the cell calibration.

Layering
--------
    ToolDefinition   one physical pen/marker + its offsets and feeds
    ToolLibrary      the tools mounted in / available to one cell
    Workspace        reachable envelope + the three drawing Z planes
    MotionLimits     hard ceilings the toolpath planner may not exceed
    ControllerCfg    output dialect and program formatting
    MachineProfile   all of the above, named, versioned, serialisable
    ProfileStore     save / load / duplicate / import / export / default

Every dataclass round-trips through plain dicts (``to_dict`` / ``from_dict``)
rather than ``asdict``, so adding a field never breaks an existing profile on
disk -- unknown keys are ignored and missing keys take defaults.
"""

from __future__ import annotations

import json
import logging
import math
import os
import platform
import re
import shutil
import datetime as _dt
from dataclasses import dataclass, field, replace
from enum import Enum
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

log = logging.getLogger(__name__)

APP_NAME = "vector2krl"
MACHINE_SCHEMA_VERSION = 2

# --------------------------------------------------------------------- #
# Physical constants that used to be scattered as magic numbers          #
# --------------------------------------------------------------------- #
AXIS_NAMES: Tuple[str, ...] = ("A1", "A2", "A3", "A4", "A5", "A6")
EXT_AXIS_NAMES: Tuple[str, ...] = ("E1", "E2", "E3", "E4", "E5", "E6")

#: ``$VEL_AXIS[]`` / ``$ACC_AXIS[]`` are INT PERCENT in this range.
AXIS_PCT_MIN, AXIS_PCT_MAX = 1, 100

#: ``$APO.CPTP`` is percent; ``$APO.CVEL`` is percent; ``$APO.CDIS`` is mm.
APO_PCT_MIN, APO_PCT_MAX = 1, 100


class Severity(str, Enum):
    OK = "ok"
    WARN = "warn"
    ERROR = "error"


@dataclass(frozen=True)
class ValidationIssue:
    """One problem found in a profile. ``ERROR`` blocks export; ``WARN`` does not."""
    severity: Severity
    field_path: str
    message: str

    def __str__(self) -> str:  # pragma: no cover - display only
        return f"[{self.severity.value.upper()}] {self.field_path}: {self.message}"


def _f(d: Dict[str, Any], key: str, default: float) -> float:
    try:
        return float(d.get(key, default))
    except (TypeError, ValueError):
        return default


def _i(d: Dict[str, Any], key: str, default: int) -> int:
    try:
        return int(float(d.get(key, default)))
    except (TypeError, ValueError):
        return default


def _s(d: Dict[str, Any], key: str, default: str) -> str:
    v = d.get(key, default)
    return default if v is None else str(v)


def _b(d: Dict[str, Any], key: str, default: bool) -> bool:
    v = d.get(key, default)
    return bool(v) if isinstance(v, (bool, int)) else str(v).lower() in ("1", "true", "yes")


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


# ===================================================================== #
# Pose helper                                                           #
# ===================================================================== #
@dataclass
class AxisPose:
    """A joint-space pose. Used for HOME and tool-change locations.

    Axis-space is deliberate: a Cartesian HOME needs a Status/Turn guess to be
    unambiguous, and a wrong guess is exactly what causes surprise
    reconfiguration moves on the first BCO run.
    """
    values: Dict[str, float] = field(default_factory=lambda: {
        "A1": 0.0, "A2": -90.0, "A3": 90.0, "A4": 0.0, "A5": 90.0, "A6": 0.0})
    label: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"values": dict(self.values), "label": self.label}

    @classmethod
    def from_dict(cls, d: Optional[Dict[str, Any]]) -> "AxisPose":
        if not d:
            return cls()
        raw = d.get("values") or {}
        vals = {}
        for a in AXIS_NAMES:
            try:
                vals[a] = float(raw.get(a, 0.0))
            except (TypeError, ValueError):
                vals[a] = 0.0
        return cls(values=vals, label=_s(d, "label", ""))

    def validate(self, path: str) -> List[ValidationIssue]:
        out: List[ValidationIssue] = []
        for a in AXIS_NAMES:
            if a not in self.values:
                out.append(ValidationIssue(
                    Severity.ERROR, f"{path}.{a}", "axis value missing"))
            elif not math.isfinite(self.values[a]):
                out.append(ValidationIssue(
                    Severity.ERROR, f"{path}.{a}", "axis value must be finite"))
            elif abs(self.values[a]) > 360.0:
                out.append(ValidationIssue(
                    Severity.WARN, f"{path}.{a}",
                    f"{self.values[a]:.1f} deg is outside +/-360; check units"))
        return out


@dataclass
class ToolOffset:
    """TCP offset of the pen tip relative to the mounting flange."""
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    a: float = 0.0
    b: float = 180.0     # B=180 -> tool Z points down at the work surface
    c: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {"x": self.x, "y": self.y, "z": self.z,
                "a": self.a, "b": self.b, "c": self.c}

    @classmethod
    def from_dict(cls, d: Optional[Dict[str, Any]]) -> "ToolOffset":
        d = d or {}
        return cls(_f(d, "x", 0.0), _f(d, "y", 0.0), _f(d, "z", 0.0),
                   _f(d, "a", 0.0), _f(d, "b", 180.0), _f(d, "c", 0.0))


# ===================================================================== #
# Tool definitions and library                                          #
# ===================================================================== #
class ToolType(str, Enum):
    MARKER = "marker"
    PEN = "pen"
    BRUSH = "brush"
    SCRIBE = "scribe"
    PROBE = "probe"


@dataclass
class ToolDefinition:
    """One physical drawing implement plus how the robot should drive it.

    Feeds live on the tool, not on the job: a chisel-tip whiteboard marker and
    a 0.3 mm fineliner want genuinely different draw speeds and contact
    pressure, and that difference belongs to the tool.
    """
    tool_id: str
    name: str = "MARKER"
    tool_type: ToolType = ToolType.MARKER
    tool_number: int = 3               # TOOL_DATA[] index
    base_number: int = 3               # BASE_DATA[] index this tool draws in
    tip_diameter_mm: float = 2.0
    color_name: str = "black"
    color_hex: str = "#000000"
    offset: ToolOffset = field(default_factory=ToolOffset)

    # ---- feeds & speeds (SI; percent values are axis-space) ---------- #
    draw_speed_ms: float = 0.08
    draw_accel_ms2: float = 2.5
    plunge_speed_ms: float = 0.03
    plunge_accel_ms2: float = 1.0
    retract_speed_ms: float = 0.05
    retract_accel_ms2: float = 1.5

    # ---- contact geometry -------------------------------------------- #
    contact_z_offset_mm: float = 0.0   # + = tip stops higher (worn nib comp.)
    overtravel_mm: float = 0.0         # spring-loaded holders: push in this far

    # ---- tool change -------------------------------------------------- #
    requires_tool_change: bool = False
    change_pose: Optional[AxisPose] = None
    change_dwell_s: float = 0.0

    notes: str = ""
    enabled: bool = True

    # ------------------------------------------------------------------ #
    def to_dict(self) -> Dict[str, Any]:
        return {
            "tool_id": self.tool_id, "name": self.name,
            "tool_type": self.tool_type.value,
            "tool_number": self.tool_number, "base_number": self.base_number,
            "tip_diameter_mm": self.tip_diameter_mm,
            "color_name": self.color_name, "color_hex": self.color_hex,
            "offset": self.offset.to_dict(),
            "draw_speed_ms": self.draw_speed_ms,
            "draw_accel_ms2": self.draw_accel_ms2,
            "plunge_speed_ms": self.plunge_speed_ms,
            "plunge_accel_ms2": self.plunge_accel_ms2,
            "retract_speed_ms": self.retract_speed_ms,
            "retract_accel_ms2": self.retract_accel_ms2,
            "contact_z_offset_mm": self.contact_z_offset_mm,
            "overtravel_mm": self.overtravel_mm,
            "requires_tool_change": self.requires_tool_change,
            "change_pose": self.change_pose.to_dict() if self.change_pose else None,
            "change_dwell_s": self.change_dwell_s,
            "notes": self.notes, "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "ToolDefinition":
        try:
            ttype = ToolType(_s(d, "tool_type", "marker"))
        except ValueError:
            ttype = ToolType.MARKER
        cp = d.get("change_pose")
        return cls(
            tool_id=_s(d, "tool_id", "tool"),
            name=_s(d, "name", "MARKER"),
            tool_type=ttype,
            tool_number=_i(d, "tool_number", 3),
            base_number=_i(d, "base_number", 3),
            tip_diameter_mm=_f(d, "tip_diameter_mm", 2.0),
            color_name=_s(d, "color_name", "black"),
            color_hex=_s(d, "color_hex", "#000000"),
            offset=ToolOffset.from_dict(d.get("offset")),
            draw_speed_ms=_f(d, "draw_speed_ms", 0.08),
            draw_accel_ms2=_f(d, "draw_accel_ms2", 2.5),
            plunge_speed_ms=_f(d, "plunge_speed_ms", 0.03),
            plunge_accel_ms2=_f(d, "plunge_accel_ms2", 1.0),
            retract_speed_ms=_f(d, "retract_speed_ms", 0.05),
            retract_accel_ms2=_f(d, "retract_accel_ms2", 1.5),
            contact_z_offset_mm=_f(d, "contact_z_offset_mm", 0.0),
            overtravel_mm=_f(d, "overtravel_mm", 0.0),
            requires_tool_change=_b(d, "requires_tool_change", False),
            change_pose=AxisPose.from_dict(cp) if cp else None,
            change_dwell_s=_f(d, "change_dwell_s", 0.0),
            notes=_s(d, "notes", ""),
            enabled=_b(d, "enabled", True),
        )

    # ------------------------------------------------------------------ #
    @property
    def ramp_distance_mm(self) -> float:
        """Distance needed to reach ``draw_speed`` -- ``v^2 / 2a``, in mm.

        Segments shorter than this never reach commanded speed. This is the
        single most useful number for diagnosing "some moves crawl".
        """
        if self.draw_accel_ms2 <= 0:
            return float("inf")
        return (self.draw_speed_ms ** 2) / (2.0 * self.draw_accel_ms2) * 1000.0

    def validate(self, path: str) -> List[ValidationIssue]:
        out: List[ValidationIssue] = []
        if not self.tool_id or not re.match(r"^[A-Za-z0-9_\-]+$", self.tool_id):
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.tool_id",
                "must be non-empty and alphanumeric/underscore/dash"))
        if not 1 <= self.tool_number <= 16:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.tool_number",
                f"TOOL_DATA index {self.tool_number} outside 1..16"))
        if not 1 <= self.base_number <= 32:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.base_number",
                f"BASE_DATA index {self.base_number} outside 1..32"))
        if not math.isfinite(self.tip_diameter_mm) or self.tip_diameter_mm <= 0:
            out.append(ValidationIssue(Severity.ERROR, f"{path}.tip_diameter_mm",
                                       "must be positive and finite"))
        for nm, v in (("draw_speed_ms", self.draw_speed_ms),
                      ("plunge_speed_ms", self.plunge_speed_ms),
                      ("retract_speed_ms", self.retract_speed_ms)):
            if not math.isfinite(v) or v <= 0:
                out.append(ValidationIssue(
                    Severity.ERROR, f"{path}.{nm}", "must be > 0"))
        for nm, v in (("draw_accel_ms2", self.draw_accel_ms2),
                      ("plunge_accel_ms2", self.plunge_accel_ms2),
                      ("retract_accel_ms2", self.retract_accel_ms2)):
            if not math.isfinite(v) or v <= 0:
                out.append(ValidationIssue(
                    Severity.ERROR, f"{path}.{nm}", "must be > 0"))
        if self.plunge_speed_ms > self.draw_speed_ms:
            out.append(ValidationIssue(
                Severity.WARN, f"{path}.plunge_speed_ms",
                "plunge is faster than draw; touchdown will be harsh"))
        if self.requires_tool_change and self.change_pose is None:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.change_pose",
                "tool is flagged for change but has no change pose"))
        if abs(self.offset.b - 180.0) > 90.0 and abs(self.offset.b) > 90.0:
            out.append(ValidationIssue(
                Severity.WARN, f"{path}.offset.b",
                f"B={self.offset.b:.1f} may not point the tool at the surface"))
        if self.change_pose:
            out.extend(self.change_pose.validate(f"{path}.change_pose"))
        return out


@dataclass
class ToolLibrary:
    """The set of tools available in one cell, keyed by ``tool_id``."""
    tools: Dict[str, ToolDefinition] = field(default_factory=dict)
    active_tool_id: str = ""
    # Existing profiles default to advanced so their color routing is unchanged.
    mode: str = "advanced"

    # -- container behaviour ------------------------------------------- #
    def __len__(self) -> int:
        return len(self.tools)

    def __iter__(self):
        return iter(self.tools.values())

    def __contains__(self, tool_id: object) -> bool:
        return tool_id in self.tools

    def get(self, tool_id: str) -> Optional[ToolDefinition]:
        return self.tools.get(tool_id)

    def enabled_tools(self) -> List[ToolDefinition]:
        return [t for t in self.tools.values() if t.enabled]

    def add(self, tool: ToolDefinition, *, overwrite: bool = False) -> None:
        if tool.tool_id in self.tools and not overwrite:
            raise KeyError(f"tool '{tool.tool_id}' already exists")
        self.tools[tool.tool_id] = tool
        if not self.active_tool_id:
            self.active_tool_id = tool.tool_id

    def remove(self, tool_id: str) -> None:
        self.tools.pop(tool_id, None)
        if self.active_tool_id == tool_id:
            self.active_tool_id = next(iter(self.tools), "")

    def duplicate(self, tool_id: str, new_id: str, new_name: str = "") -> ToolDefinition:
        src = self.tools[tool_id]
        cp = replace(src, tool_id=new_id, name=new_name or f"{src.name} copy")
        cp.offset = ToolOffset.from_dict(src.offset.to_dict())
        if src.change_pose:
            cp.change_pose = AxisPose.from_dict(src.change_pose.to_dict())
        self.tools[new_id] = cp
        return cp

    @property
    def active(self) -> Optional[ToolDefinition]:
        return self.tools.get(self.active_tool_id) or next(iter(self.tools.values()), None)

    def by_color(self, color_name: str) -> Optional[ToolDefinition]:
        """Map an artwork layer colour onto a physical pen."""
        key = color_name.strip().lower()
        for t in self.tools.values():
            if t.enabled and (t.color_name.strip().lower() == key or t.color_hex.strip().lower() == key):
                return t
        return None

    # -- serialisation -------------------------------------------------- #
    def to_dict(self) -> Dict[str, Any]:
        return {"active_tool_id": self.active_tool_id, "mode": self.mode,
                "tools": [t.to_dict() for t in self.tools.values()]}

    @classmethod
    def from_dict(cls, d: Optional[Dict[str, Any]]) -> "ToolLibrary":
        d = d or {}
        lib = cls(active_tool_id=_s(d, "active_tool_id", ""),
                  mode=_s(d, "mode", "advanced").strip().lower())
        for raw in d.get("tools") or []:
            try:
                t = ToolDefinition.from_dict(raw)
                lib.tools[t.tool_id] = t
            except Exception as exc:            # never let one bad tool kill a load
                log.warning("skipping malformed tool entry: %s", exc)
        if lib.active_tool_id not in lib.tools:
            lib.active_tool_id = next(iter(lib.tools), "")
        return lib

    def validate(self, path: str = "tool_library") -> List[ValidationIssue]:
        out: List[ValidationIssue] = []
        if self.mode not in ("simple", "advanced"):
            out.append(ValidationIssue(Severity.ERROR, f"{path}.mode",
                                       "must be simple or advanced"))
        if not self.tools:
            out.append(ValidationIssue(
                Severity.ERROR, path, "library contains no tools"))
            return out
        if not self.enabled_tools():
            out.append(ValidationIssue(
                Severity.ERROR, path, "every tool is disabled"))
        if self.mode == "simple":
            active = self.tools.get(self.active_tool_id)
            if active is None:
                out.append(ValidationIssue(Severity.ERROR, f"{path}.active_tool_id",
                                           "select a tool for simple mode"))
            elif not active.enabled:
                out.append(ValidationIssue(Severity.ERROR, f"{path}.active_tool_id",
                                           "the selected tool must be enabled"))
            else:
                # Rack poses are unused in single-tool mode and are retained
                # for a later switch back to advanced mode.
                single = replace(active, requires_tool_change=False, change_pose=None)
                out.extend(single.validate(f"{path}.{active.tool_id}"))
            return out
        seen: Dict[Tuple[int, int], str] = {}
        for tid, t in self.tools.items():
            out.extend(t.validate(f"{path}.{tid}"))
            key = (t.tool_number, t.base_number)
            if t.enabled and key in seen:
                out.append(ValidationIssue(
                    Severity.WARN, f"{path}.{tid}",
                    f"shares TOOL_DATA[{t.tool_number}]/BASE_DATA[{t.base_number}] "
                    f"with '{seen[key]}'"))
            elif t.enabled:
                seen[key] = tid
        if self.active_tool_id and self.active_tool_id not in self.tools:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.active_tool_id",
                f"'{self.active_tool_id}' is not in the library"))
        return out


# ===================================================================== #
# Workspace, limits, controller                                         #
# ===================================================================== #
@dataclass
class Workspace:
    """Reachable envelope in BASE coordinates, plus the three drawing planes.

    ``draw_z``/``standoff_z``/``clearance_z`` are machine facts, not artwork
    facts -- they depend on where the board is and how tall the fixturing is.
    """
    x_min: float = 0.0
    x_max: float = 600.0
    y_min: float = 0.0
    y_max: float = 400.0
    z_min: float = -10.0
    z_max: float = 300.0

    draw_z: float = 0.0          # surface contact plane
    standoff_z: float = 5.0      # LIN <-> PTP handover height
    clearance_z: float = 25.0    # PTP travel ("pen up") height

    margin_mm: float = 5.0       # inset kept clear of the envelope edge

    @property
    def width(self) -> float:
        return self.x_max - self.x_min

    @property
    def height(self) -> float:
        return self.y_max - self.y_min

    @property
    def drawable_size(self) -> Tuple[float, float]:
        m = 2.0 * self.margin_mm
        return (max(0.0, self.width - m), max(0.0, self.height - m))

    def contains_xy(self, x: float, y: float, *, use_margin: bool = True,
                   tolerance_mm: float = 1e-6) -> bool:
        m = self.margin_mm if use_margin else 0.0
        tol = max(0.0, float(tolerance_mm))
        return (self.x_min + m - tol <= x <= self.x_max - m + tol
                and self.y_min + m - tol <= y <= self.y_max - m + tol)

    def to_dict(self) -> Dict[str, Any]:
        return {"x_min": self.x_min, "x_max": self.x_max,
                "y_min": self.y_min, "y_max": self.y_max,
                "z_min": self.z_min, "z_max": self.z_max,
                "draw_z": self.draw_z, "standoff_z": self.standoff_z,
                "clearance_z": self.clearance_z, "margin_mm": self.margin_mm}

    @classmethod
    def from_dict(cls, d: Optional[Dict[str, Any]]) -> "Workspace":
        d = d or {}
        return cls(_f(d, "x_min", 0.0), _f(d, "x_max", 600.0),
                   _f(d, "y_min", 0.0), _f(d, "y_max", 400.0),
                   _f(d, "z_min", -10.0), _f(d, "z_max", 300.0),
                   _f(d, "draw_z", 0.0), _f(d, "standoff_z", 5.0),
                   _f(d, "clearance_z", 25.0), _f(d, "margin_mm", 5.0))

    def validate(self, path: str = "workspace") -> List[ValidationIssue]:
        out: List[ValidationIssue] = []
        if self.width <= 0:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.x", "x_max must exceed x_min"))
        if self.height <= 0:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.y", "y_max must exceed y_min"))
        if not self.z_min <= self.draw_z <= self.z_max:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.draw_z",
                "draw plane is outside the Z envelope"))
        if self.standoff_z <= self.draw_z:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.standoff_z",
                "standoff must be above the draw plane"))
        if self.clearance_z <= self.standoff_z:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.clearance_z",
                "clearance must be above standoff"))
        if self.clearance_z > self.z_max:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.clearance_z",
                "clearance height is outside the Z envelope"))
        if self.standoff_z - self.draw_z > 15.0:
            out.append(ValidationIssue(
                Severity.WARN, f"{path}.standoff_z",
                f"{self.standoff_z - self.draw_z:.1f} mm of LIN approach is slow; "
                "2-5 mm is typical"))
        w, h = self.drawable_size
        if w <= 0 or h <= 0:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.margin_mm",
                "margin consumes the entire work area"))
        return out


@dataclass
class MotionLimits:
    """Ceilings the planner must not exceed, whatever the job or tool asks for.

    These exist so a mis-typed job setting cannot command the cell past what it
    was commissioned for. The planner clamps against these, it does not warn.
    """
    max_cp_velocity_ms: float = 2.0
    max_cp_accel_ms2: float = 10.0
    max_axis_velocity_pct: int = 100
    max_axis_accel_pct: int = 100

    # blending
    apo_cdis_mm: float = 0.5
    apo_cvel_pct: int = 100
    apo_cptp_pct: int = 50

    advance_run: int = 5          # $ADVANCE look-ahead, 0..5
    payload_kg: float = 0.5
    continuous_link_tolerance_mm: float = 0.01
    disable_cdis_below_contour_length_mm: float = 5.0
    minimum_cdis_move_length_mm: float = 0.0  # 0 derives 2 * $APO.CDIS

    def clamp_cp_velocity(self, v: float) -> float:
        return _clamp(v, 0.001, self.max_cp_velocity_ms)

    def clamp_cp_accel(self, a: float) -> float:
        return _clamp(a, 0.01, self.max_cp_accel_ms2)

    def clamp_axis_pct(self, pct: float) -> int:
        return int(round(_clamp(pct, AXIS_PCT_MIN, self.max_axis_velocity_pct)))

    def to_dict(self) -> Dict[str, Any]:
        return {"max_cp_velocity_ms": self.max_cp_velocity_ms,
                "max_cp_accel_ms2": self.max_cp_accel_ms2,
                "max_axis_velocity_pct": self.max_axis_velocity_pct,
                "max_axis_accel_pct": self.max_axis_accel_pct,
                "apo_cdis_mm": self.apo_cdis_mm,
                "apo_cvel_pct": self.apo_cvel_pct,
                "apo_cptp_pct": self.apo_cptp_pct,
                "advance_run": self.advance_run,
                "payload_kg": self.payload_kg,
                "continuous_link_tolerance_mm": self.continuous_link_tolerance_mm,
                "disable_cdis_below_contour_length_mm": self.disable_cdis_below_contour_length_mm,
                "minimum_cdis_move_length_mm": self.minimum_cdis_move_length_mm}

    @classmethod
    def from_dict(cls, d: Optional[Dict[str, Any]]) -> "MotionLimits":
        d = d or {}
        return cls(
            max_cp_velocity_ms=_f(d,"max_cp_velocity_ms",2.0), max_cp_accel_ms2=_f(d,"max_cp_accel_ms2",10.0),
            max_axis_velocity_pct=_i(d,"max_axis_velocity_pct",100), max_axis_accel_pct=_i(d,"max_axis_accel_pct",100),
            apo_cdis_mm=_f(d,"apo_cdis_mm",0.5), apo_cvel_pct=_i(d,"apo_cvel_pct",100), apo_cptp_pct=_i(d,"apo_cptp_pct",50),
            advance_run=_i(d,"advance_run",5), payload_kg=_f(d,"payload_kg",0.5),
            continuous_link_tolerance_mm=_f(d,"continuous_link_tolerance_mm",0.01),
            disable_cdis_below_contour_length_mm=_f(d,"disable_cdis_below_contour_length_mm",5.0),
            minimum_cdis_move_length_mm=_f(d,"minimum_cdis_move_length_mm",0.0))

    def validate(self, path: str = "motion_limits") -> List[ValidationIssue]:
        out: List[ValidationIssue] = []
        if not AXIS_PCT_MIN <= self.max_axis_velocity_pct <= AXIS_PCT_MAX:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.max_axis_velocity_pct",
                "$VEL_AXIS is INT percent 1..100"))
        if not AXIS_PCT_MIN <= self.max_axis_accel_pct <= AXIS_PCT_MAX:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.max_axis_accel_pct",
                "$ACC_AXIS is INT percent 1..100"))
        if not APO_PCT_MIN <= self.apo_cptp_pct <= APO_PCT_MAX:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.apo_cptp_pct", "$APO.CPTP is percent 1..100"))
        if not APO_PCT_MIN <= self.apo_cvel_pct <= APO_PCT_MAX:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.apo_cvel_pct", "$APO.CVEL is percent 1..100"))
        if not 0 <= self.advance_run <= 5:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.advance_run", "$ADVANCE must be 0..5"))
        if self.advance_run < 3:
            out.append(ValidationIssue(
                Severity.WARN, f"{path}.advance_run",
                "look-ahead below 3 will break blending on dense point clouds"))
        if self.apo_cdis_mm < 0:
            out.append(ValidationIssue(Severity.ERROR,f"{path}.apo_cdis_mm","$APO.CDIS cannot be negative"))
        if self.disable_cdis_below_contour_length_mm < 0:
            out.append(ValidationIssue(Severity.ERROR,f"{path}.disable_cdis_below_contour_length_mm","exact-stop contour threshold cannot be negative"))
        if self.minimum_cdis_move_length_mm < 0:
            out.append(ValidationIssue(Severity.ERROR,f"{path}.minimum_cdis_move_length_mm","minimum C_DIS move length cannot be negative"))
        if self.payload_kg <= 0:
            out.append(ValidationIssue(
                Severity.WARN, f"{path}.payload_kg",
                "zero payload lets the controller over-estimate available accel"))
        return out


class CodeTarget(str, Enum):
    KUKA_KRL = "kuka_krl"
    FANUC_LS = "fanuc_ls"          # registered when an emitter exists
    ABB_RAPID = "abb_rapid"
    GCODE = "gcode"


@dataclass
class ControllerConfig:
    """Output dialect and program-formatting options."""
    target: CodeTarget = CodeTarget.KUKA_KRL
    program_name: str = "LOGO"
    inline_literals: bool = True       # True -> self-contained .src, no .dat
    emit_folds: bool = True
    emit_status_turn: bool = False     # only enable with a *verified* S/T
    status: int = 2
    turn: int = 2
    use_bas_tool_base: bool = True     # BAS(#TOOL,n) also updates the pad display
    line_ending: str = "\r\n"          # KRC expects CRLF
    encoding: str = "cp1252"
    decimals: int = 3
    header_comment: str = ""
    curve_mode: str = "spline_blocks"
    curve_tolerance_mm: float = 0.05
    kss_version: str = "8.7.7n"

    def to_dict(self) -> Dict[str, Any]:
        return {"target": self.target.value, "program_name": self.program_name,
                "inline_literals": self.inline_literals,
                "emit_folds": self.emit_folds,
                "emit_status_turn": self.emit_status_turn,
                "status": self.status, "turn": self.turn,
                "use_bas_tool_base": self.use_bas_tool_base,
                "line_ending": self.line_ending, "encoding": self.encoding,
                "decimals": self.decimals, "header_comment": self.header_comment,
                "curve_mode": self.curve_mode,
                "curve_tolerance_mm": self.curve_tolerance_mm,
                "kss_version": self.kss_version}

    @classmethod
    def from_dict(cls, d: Optional[Dict[str, Any]],
                  default_kss_version: str = "8.7.7n") -> "ControllerConfig":
        d = d or {}
        try:
            tgt = CodeTarget(_s(d, "target", "kuka_krl"))
        except ValueError:
            tgt = CodeTarget.KUKA_KRL
        return cls(tgt, _s(d, "program_name", "LOGO"),
                   _b(d, "inline_literals", True),
                   _b(d, "emit_folds", True),
                   _b(d, "emit_status_turn", False),
                   _i(d, "status", 2), _i(d, "turn", 2),
                   _b(d, "use_bas_tool_base", True),
                   _s(d, "line_ending", "\r\n"),
                   _s(d, "encoding", "cp1252"),
                   _i(d, "decimals", 3),
                   _s(d, "header_comment", ""),
                   _s(d, "curve_mode", "spline_blocks"),
                   _f(d, "curve_tolerance_mm", 0.05),
                   _s(d, "kss_version", default_kss_version))

    def validate(self, path: str = "controller") -> List[ValidationIssue]:
        out: List[ValidationIssue] = []
        if not re.match(r"^[A-Za-z][A-Za-z0-9_]{0,23}$", self.program_name):
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.program_name",
                "must start with a letter and be <=24 alphanumeric/underscore chars"))
        if self.curve_mode not in {"spline_blocks", "auto", "linear_only"}:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.curve_mode",
                "must be spline_blocks, auto, or linear_only"))
        if not self.kss_version.strip():
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.kss_version",
                "must identify the target KUKA System Software version"))
        if not 0 <= self.status <= 7:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.status", "Status is 0..7"))
        if not 0 <= self.turn <= 63:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.turn", "Turn is 0..63"))
        if self.emit_status_turn:
            out.append(ValidationIssue(
                Severity.WARN, f"{path}.emit_status_turn",
                "S/T is being pinned; verify the real value on the pendant first"))
        if not self.use_bas_tool_base:
            out.append(ValidationIssue(
                Severity.WARN, f"{path}.use_bas_tool_base",
                "writing $TOOL/$BASE directly leaves the pad showing the old "
                "tool/base numbers"))
        if not 1 <= self.decimals <= 6:
            out.append(ValidationIssue(
                Severity.ERROR, f"{path}.decimals", "must be 1..6"))
        return out


# ===================================================================== #
# Machine profile                                                       #
# ===================================================================== #
@dataclass
class MachineProfile:
    """One complete cell definition."""
    name: str = "New Machine"
    description: str = ""
    robot_model: str = "KR C5 / generic 6-axis"
    schema_version: int = MACHINE_SCHEMA_VERSION

    workspace: Workspace = field(default_factory=Workspace)
    home: AxisPose = field(default_factory=AxisPose)
    park: Optional[AxisPose] = None
    motion_limits: MotionLimits = field(default_factory=MotionLimits)
    controller: ControllerConfig = field(default_factory=ControllerConfig)
    tool_library: ToolLibrary = field(default_factory=ToolLibrary)

    # Per-job geometry policy. This is deliberately not serialized in to_dict;
    # it belongs to the current imported job, not the reusable machine profile.
    primitive_fit_options: Any = field(default=None, repr=False, compare=False)

    created: str = ""
    modified: str = ""

    # ------------------------------------------------------------------ #
    def to_dict(self) -> Dict[str, Any]:
        return {
            "name": self.name, "description": self.description,
            "robot_model": self.robot_model,
            "schema_version": self.schema_version,
            "workspace": self.workspace.to_dict(),
            "home": self.home.to_dict(),
            "park": self.park.to_dict() if self.park else None,
            "motion_limits": self.motion_limits.to_dict(),
            "controller": self.controller.to_dict(),
            "tool_library": self.tool_library.to_dict(),
            "created": self.created, "modified": self.modified,
        }

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "MachineProfile":
        park = d.get("park")
        robot_model = _s(d, "robot_model", "KR C5 / generic 6-axis")
        # Existing KR C4 factory profiles predate the KSS version field and
        # target the KSS 8.6 controller generation. New generic profiles use
        # the user-reported KSS 8.7.7n target by default.
        default_kss = "8.6.x" if "KR C4" in robot_model.upper() else "8.7.7n"
        return cls(
            name=_s(d, "name", "Unnamed"),
            description=_s(d, "description", ""),
            robot_model=robot_model,
            schema_version=_i(d, "schema_version", 1),
            workspace=Workspace.from_dict(d.get("workspace")),
            home=AxisPose.from_dict(d.get("home")),
            park=AxisPose.from_dict(park) if park else None,
            motion_limits=MotionLimits.from_dict(d.get("motion_limits")),
            controller=ControllerConfig.from_dict(
                d.get("controller"), default_kss_version=default_kss),
            tool_library=ToolLibrary.from_dict(d.get("tool_library")),
            created=_s(d, "created", ""),
            modified=_s(d, "modified", ""),
        )

    def copy(self, new_name: str) -> "MachineProfile":
        p = MachineProfile.from_dict(json.loads(json.dumps(self.to_dict())))
        p.name = new_name
        p.created = _now()
        p.modified = p.created
        return p

    # ------------------------------------------------------------------ #
    def validate(self) -> List[ValidationIssue]:
        """Full profile check. Call before enabling export."""
        out: List[ValidationIssue] = []
        if not self.name.strip():
            out.append(ValidationIssue(Severity.ERROR, "name", "profile needs a name"))
        out.extend(self.workspace.validate())
        out.extend(self.home.validate("home"))
        if self.park:
            out.extend(self.park.validate("park"))
        out.extend(self.motion_limits.validate())
        out.extend(self.controller.validate())
        out.extend(self.tool_library.validate())

        if ("KR C4" in self.robot_model.upper() and
                self.controller.kss_version.strip().startswith("8.7")):
            out.append(ValidationIssue(
                Severity.WARN, "controller.kss_version",
                "KSS 8.7 is documented for KR C5; verify the controller family "
                "and exact software compatibility before offline validation."))

        # ---- cross-field checks: these are the ones that actually bite -- #
        tool = self.tool_library.active
        if tool is not None:
            ramp = tool.ramp_distance_mm
            if ramp > 50.0 and self.controller.curve_mode != "spline_blocks":
                out.append(ValidationIssue(
                    Severity.WARN, "tool_library.active",
                    f"accel ramp is {ramp:.0f} mm -- almost every segment will be "
                    "a triangular profile. Raise draw accel or lower draw speed."))
            lift = self.workspace.clearance_z - self.workspace.standoff_z
            if lift > 0 and ramp > lift:
                out.append(ValidationIssue(
                    Severity.WARN, "workspace.clearance_z",
                    f"the {lift:.0f} mm lift is shorter than the {ramp:.1f} mm ramp; "
                    "vertical moves will never reach commanded speed"))
            if tool.draw_speed_ms > self.motion_limits.max_cp_velocity_ms:
                out.append(ValidationIssue(
                    Severity.ERROR, "tool_library.active.draw_speed_ms",
                    "tool draw speed exceeds the cell CP velocity ceiling"))
            if (self.controller.curve_mode != "spline_blocks" and
                    self.motion_limits.apo_cdis_mm > 0.5 * ramp and ramp > 0):
                out.append(ValidationIssue(
                    Severity.WARN, "motion_limits.apo_cdis_mm",
                    "blend distance is large relative to typical segments; "
                    "blending will degrade toward exact stops"))
        return out

    @property
    def is_valid(self) -> bool:
        return not any(i.severity is Severity.ERROR for i in self.validate())


def _now() -> str:
    return _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ===================================================================== #
# Storage                                                               #
# ===================================================================== #
def config_root() -> Path:
    sysname = platform.system()
    if sysname == "Windows":
        base = Path(os.environ.get("APPDATA", Path.home() / "AppData/Roaming"))
    elif sysname == "Darwin":
        base = Path.home() / "Library/Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return base / APP_NAME


def machines_dir() -> Path:
    d = config_root() / "machines"
    d.mkdir(parents=True, exist_ok=True)
    return d


_SAFE = re.compile(r"[^A-Za-z0-9._ \-]")


def _slug(name: str) -> str:
    return _SAFE.sub("_", name).strip() or "profile"


class ProfileStore:
    """Save / load / duplicate / import / export machine profiles.

    Files are one JSON document per profile in ``machines_dir()``. The default
    profile name is recorded in ``_default.json`` beside them, so the choice
    survives profile renames and application upgrades.
    """

    DEFAULT_MARKER = "_default.json"

    def __init__(self, directory: Optional[Path] = None) -> None:
        self.dir = Path(directory) if directory else machines_dir()
        self.dir.mkdir(parents=True, exist_ok=True)

    # -- discovery ------------------------------------------------------ #
    def list_profiles(self) -> List[str]:
        names: List[str] = []
        for p in sorted(self.dir.glob("*.json")):
            if p.name == self.DEFAULT_MARKER:
                continue
            try:
                with p.open("r", encoding="utf-8") as fh:
                    names.append(str(json.load(fh).get("name") or p.stem))
            except Exception as exc:
                log.warning("unreadable profile %s: %s", p.name, exc)
        return names

    def path_for(self, name: str) -> Path:
        return self.dir / f"{_slug(name)}.json"

    def exists(self, name: str) -> bool:
        return self.path_for(name).exists()

    # -- CRUD ----------------------------------------------------------- #
    def save(self, profile: MachineProfile) -> Path:
        issues = [i for i in profile.validate() if i.severity is Severity.ERROR]
        if issues:
            raise ValueError("cannot save invalid profile:\n  "
                             + "\n  ".join(str(i) for i in issues))
        if not profile.created:
            profile.created = _now()
        profile.modified = _now()
        path = self.path_for(profile.name)
        tmp = path.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(profile.to_dict(), fh, indent=2)
        tmp.replace(path)                       # atomic; never truncate on crash
        log.info("saved machine profile '%s' -> %s", profile.name, path)
        return path

    def load(self, name: str) -> MachineProfile:
        path = self.path_for(name)
        if not path.exists():
            raise FileNotFoundError(f"no machine profile named '{name}'")
        with path.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        prof = MachineProfile.from_dict(data)
        if prof.schema_version < MACHINE_SCHEMA_VERSION:
            prof = self._migrate(prof)
        return prof

    def delete(self, name: str) -> None:
        self.path_for(name).unlink(missing_ok=True)
        if self.get_default_name() == name:
            self.set_default_name(next(iter(self.list_profiles()), ""))

    def duplicate(self, name: str, new_name: str) -> MachineProfile:
        prof = self.load(name).copy(new_name)
        self.save(prof)
        return prof

    def rename(self, name: str, new_name: str) -> MachineProfile:
        prof = self.load(name)
        was_default = self.get_default_name() == name
        old = self.path_for(name)
        prof.name = new_name
        self.save(prof)
        old.unlink(missing_ok=True)
        if was_default:
            self.set_default_name(new_name)
        return prof

    # -- interchange ---------------------------------------------------- #
    def export_profile(self, name: str, dest: Path) -> Path:
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.path_for(name), dest)
        return dest

    def import_profile(self, src: Path, *, rename_to: str = "",
                       overwrite: bool = False) -> MachineProfile:
        with Path(src).open("r", encoding="utf-8") as fh:
            prof = MachineProfile.from_dict(json.load(fh))
        if rename_to:
            prof.name = rename_to
        if self.exists(prof.name) and not overwrite:
            base, n = prof.name, 2
            while self.exists(f"{base} ({n})"):
                n += 1
            prof.name = f"{base} ({n})"
        if prof.schema_version < MACHINE_SCHEMA_VERSION:
            prof = self._migrate(prof)
        self.save(prof)
        return prof

    # -- default -------------------------------------------------------- #
    def get_default_name(self) -> str:
        p = self.dir / self.DEFAULT_MARKER
        if not p.exists():
            return ""
        try:
            with p.open("r", encoding="utf-8") as fh:
                return str(json.load(fh).get("default", ""))
        except Exception:
            return ""

    def set_default_name(self, name: str) -> None:
        with (self.dir / self.DEFAULT_MARKER).open("w", encoding="utf-8") as fh:
            json.dump({"default": name, "set": _now()}, fh, indent=2)

    def load_default(self) -> MachineProfile:
        """Startup entry point: default profile, else first, else seed factory set."""
        name = self.get_default_name()
        if name and self.exists(name):
            try:
                return self.load(name)
            except Exception as exc:
                log.error("default profile '%s' failed to load: %s", name, exc)
        existing = self.list_profiles()
        if existing:
            try:
                return self.load(existing[0])
            except Exception as exc:
                log.error("profile '%s' failed to load: %s", existing[0], exc)
        log.info("no machine profiles found; seeding factory defaults")
        seeded = self.seed_factory_profiles()
        return seeded[0]

    # -- factory content ------------------------------------------------ #
    def seed_factory_profiles(self) -> List[MachineProfile]:
        profiles = factory_profiles()
        for p in profiles:
            if not self.exists(p.name):
                self.save(p)
        if not self.get_default_name():
            self.set_default_name(profiles[0].name)
        return profiles

    # -- migration ------------------------------------------------------ #
    def _migrate(self, prof: MachineProfile) -> MachineProfile:
        """Bring an older profile up to the current schema.

        Add a branch per version bump. Migration is deliberately lenient --
        an old profile that loads with defaults beats an old profile that
        refuses to open.
        """
        v = prof.schema_version
        if v < 1:
            v = 1
        if v < 2:
            # Before schema v2, ``auto`` was the built-in path mode. This
            # release switches that built-in default to spline blocks, while
            # keeping ``auto`` selectable for users who need legacy output.
            if prof.controller.curve_mode == "auto":
                prof.controller.curve_mode = "spline_blocks"
            v = 2
        prof.schema_version = MACHINE_SCHEMA_VERSION
        log.info("migrated profile '%s' from schema v%s to v%s",
                 prof.name, v, MACHINE_SCHEMA_VERSION)
        return prof


# ===================================================================== #
# Factory profiles                                                      #
# ===================================================================== #
def _marker(tool_id: str, name: str, num: int, base: int, color: str,
            hexc: str, tip: float, speed: float) -> ToolDefinition:
    return ToolDefinition(
        tool_id=tool_id, name=name, tool_type=ToolType.MARKER,
        tool_number=num, base_number=base,
        tip_diameter_mm=tip, color_name=color, color_hex=hexc,
        draw_speed_ms=speed, draw_accel_ms2=2.5,
        plunge_speed_ms=0.03, retract_speed_ms=0.05)


def factory_profiles() -> List[MachineProfile]:
    """Four starting points covering the common cell shapes."""
    now = _now()

    # ---- Cell A: whiteboard, four-colour marker rack ------------------ #
    lib_a = ToolLibrary()
    lib_a.add(_marker("blk", "MARKER_BLACK", 3, 3, "black", "#000000", 2.0, 0.08))
    lib_a.add(_marker("red", "MARKER_RED", 4, 3, "red", "#d32f2f", 2.0, 0.08))
    lib_a.add(_marker("blu", "MARKER_BLUE", 5, 3, "blue", "#1976d2", 2.0, 0.08))
    lib_a.add(_marker("grn", "MARKER_GREEN", 6, 3, "green", "#388e3c", 2.0, 0.08))
    for t in lib_a:
        t.requires_tool_change = True
        t.change_pose = AxisPose(
            {"A1": 45.0, "A2": -90.0, "A3": 90.0, "A4": 0.0, "A5": 90.0, "A6": 0.0},
            label="marker rack")
    lib_a.active_tool_id = "blk"

    cell_a = MachineProfile(
        name="Robot Marker Cell A",
        description="Whiteboard cell, four-colour marker rack, KR C4.",
        robot_model="KUKA KR 6 R900 / KR C4",
        workspace=Workspace(0, 900, 0, 600, -10, 300,
                            draw_z=0.0, standoff_z=5.0, clearance_z=25.0,
                            margin_mm=10.0),
        motion_limits=MotionLimits(max_cp_velocity_ms=2.0, max_cp_accel_ms2=10.0,
                                   apo_cdis_mm=1.0, apo_cptp_pct=50, advance_run=5,
                                   payload_kg=0.5),
        controller=ControllerConfig(program_name="LOGO", inline_literals=True,
                                    kss_version="8.6.x"),
        tool_library=lib_a, created=now, modified=now)

    # ---- Cell B: single black marker, smaller board ------------------- #
    lib_b = ToolLibrary()
    lib_b.add(_marker("blk", "MARKER", 3, 3, "black", "#000000", 2.5, 0.10))
    lib_b.active_tool_id = "blk"

    cell_b = MachineProfile(
        name="Robot Marker Cell B",
        description="Single-marker teaching cell, no tool changer.",
        robot_model="KUKA KR 3 AGILUS / KR C4 compact",
        workspace=Workspace(0, 600, 0, 400, -10, 250,
                            draw_z=0.0, standoff_z=4.0, clearance_z=20.0,
                            margin_mm=5.0),
        motion_limits=MotionLimits(max_cp_velocity_ms=1.5, max_cp_accel_ms2=8.0,
                                   apo_cdis_mm=0.8, apo_cptp_pct=50, advance_run=5,
                                   payload_kg=0.4),
        controller=ControllerConfig(program_name="DRAW", inline_literals=True,
                                    kss_version="8.6.x"),
        tool_library=lib_b, created=now, modified=now)

    # ---- Large format plotter ----------------------------------------- #
    lib_l = ToolLibrary()
    lib_l.add(_marker("bold", "MARKER_BOLD", 2, 2, "black", "#000000", 8.0, 0.25))
    lib_l.add(_marker("fine", "PEN_FINE", 3, 2, "black", "#000000", 0.7, 0.12))
    lib_l.tools["fine"].tool_type = ToolType.PEN
    lib_l.tools["fine"].draw_accel_ms2 = 3.5
    lib_l.active_tool_id = "bold"

    plotter = MachineProfile(
        name="Large Format Plotter",
        description="Wall-scale plotting envelope; bold and fine tips.",
        robot_model="KUKA KR 16 R2010 / KR C4",
        workspace=Workspace(0, 2400, 0, 1200, -20, 600,
                            draw_z=0.0, standoff_z=8.0, clearance_z=60.0,
                            margin_mm=25.0),
        motion_limits=MotionLimits(max_cp_velocity_ms=2.0, max_cp_accel_ms2=6.0,
                                   apo_cdis_mm=3.0, apo_cptp_pct=70, advance_run=5,
                                   payload_kg=1.2),
        controller=ControllerConfig(program_name="PLOT", inline_literals=True,
                                    kss_version="8.6.x"),
        tool_library=lib_l, created=now, modified=now)

    # ---- Test cell: slow, conservative, everything checked ------------ #
    lib_t = ToolLibrary()
    lib_t.add(_marker("test", "TEST_PEN", 1, 1, "black", "#000000", 2.0, 0.03))
    lib_t.tools["test"].draw_accel_ms2 = 1.0
    lib_t.active_tool_id = "test"

    test = MachineProfile(
        name="Test Cell",
        description="Dry-run / commissioning profile. Deliberately slow.",
        robot_model="generic 6-axis",
        workspace=Workspace(0, 400, 0, 300, -5, 200,
                            draw_z=0.0, standoff_z=10.0, clearance_z=50.0,
                            margin_mm=20.0),
        motion_limits=MotionLimits(max_cp_velocity_ms=0.2, max_cp_accel_ms2=1.0,
                                   max_axis_velocity_pct=25, max_axis_accel_pct=25,
                                   apo_cdis_mm=0.5, apo_cptp_pct=20, advance_run=3,
                                   payload_kg=0.5),
        controller=ControllerConfig(program_name="TEST", inline_literals=True),
        tool_library=lib_t, created=now, modified=now)

    return [cell_a, cell_b, plotter, test]


__all__ = [
    "APP_NAME", "MACHINE_SCHEMA_VERSION", "AXIS_NAMES", "EXT_AXIS_NAMES",
    "Severity", "ValidationIssue", "AxisPose", "ToolOffset", "ToolType",
    "ToolDefinition", "ToolLibrary", "Workspace", "MotionLimits",
    "CodeTarget", "ControllerConfig", "MachineProfile", "ProfileStore",
    "config_root", "machines_dir", "factory_profiles",
]
