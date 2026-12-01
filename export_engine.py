"""Export engine -- motion IR plus a registry of controller emitters.

    Toolpath  ->  MoveProgram (machine-agnostic)  ->  Emitter  ->  text

Adding a controller means subclassing ``BaseEmitter`` and calling
``register_emitter``. Nothing in geometry, toolpath or UI code changes.

KRL correctness notes -- these were all real faults
----------------------------------------------------
* ``$VEL_AXIS[]`` / ``$ACC_AXIS[]`` are **INT PERCENT, 1..100**. Writing
  ``0.4`` means 0.4 % of axis maximum, which is the crawl.
* ``$VEL.PTP`` / ``$ACC.PTP`` **do not exist**. Referencing them is what
  produces error 2285 "component name expected". PTP dynamics come only from
  the axis arrays.
* ``$VEL.CP`` (m/s) and ``$ACC.CP`` (m/s^2) apply to Cartesian motions,
  including KSS CP spline blocks.
* ``BAS(#TOOL,n)`` / ``BAS(#BASE,n)`` set ``$TOOL``/``$BASE`` *and*
  ``$ACT_TOOL``/``$ACT_BASE``. Assigning ``$TOOL`` alone leaves the smartPAD
  status line showing the previous tool number -- which is exactly the
  "pad says 1 and 0 but it moves like 2 and 2" symptom.
* Local ``DECL`` statements must precede every executable statement.
"""

from __future__ import annotations

import datetime as _dt
import logging
import math
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Dict, List, Optional, Sequence, Tuple, Type

from geometry_engine import Point2, dist
from primitive_fitting import PrimitiveKind, fit_primitives
from reconstruction import primitive_points
from motion_validation import validate_primitives
from motion_cost import MotionCostProfile, estimate_drawing_cost
from machine import (
    AXIS_NAMES, CodeTarget, MachineProfile, ToolDefinition, ValidationIssue,
    Severity)
from toolpath_engine import Toolpath

log = logging.getLogger(__name__)


# ===================================================================== #
# Motion IR                                                             #
# ===================================================================== #
class MoveKind(str, Enum):
    TRAVEL = "travel"      # horizontal hop at clearance height
    LIFT = "lift"          # vertical raise/descend, standoff <-> clearance
    PLUNGE = "plunge"      # controlled approach onto the surface
    RETRACT = "retract"    # first controlled move off the surface
    DRAW = "draw"          # tool in contact
    HOME = "home"          # axis-space parking move
    TOOL_CHANGE = "tool_change"


class Interp(str, Enum):
    PTP = "PTP"
    LIN = "LIN"
    CIRC = "CIRC"
    SPL = "SPL"
    SLIN = "SLIN"
    SCIRC = "SCIRC"


class Blend(str, Enum):
    NONE = ""
    C_PTP = "C_PTP"
    C_DIS = "C_DIS"
    C_VEL = "C_VEL"


@dataclass
class Move:
    interp: Interp
    kind: MoveKind
    x: float = 0.0
    y: float = 0.0
    z: float = 0.0
    a: float = 0.0
    b: float = 180.0
    c: float = 0.0
    blend: Blend = Blend.NONE
    axis: Optional[Dict[str, float]] = None
    comment: str = ""
    status: Optional[int] = None
    turn: Optional[int] = None
    tool_id: str = ""
    aux_x: Optional[float] = None
    aux_y: Optional[float] = None
    aux_z: Optional[float] = None
    spline_block: int = 0

    @property
    def is_axis_move(self) -> bool:
        return self.axis is not None


@dataclass
class MoveStroke:
    index: int
    tool_id: str
    points: List[Point2]
    closed: bool = False


@dataclass
class MoveProgram:
    name: str
    moves: List[Move] = field(default_factory=list)
    strokes: List[MoveStroke] = field(default_factory=list)
    meta: Dict[str, str] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)

    @property
    def draw_point_count(self) -> int:
        return sum(len(s.points) for s in self.strokes)


# ===================================================================== #
# Toolpath -> IR                                                        #
# ===================================================================== #
class MotionPlanner:
    """Turns an ordered toolpath into moves using the v4 linking pattern.

        LIN  Z_draw -> Z_standoff        C_DIS   controlled peel-off
        PTP  Z_standoff -> Z_clearance   C_PTP  -.
        PTP  hop to next XY @ Z_clear    C_PTP   |- one blended joint motion
        PTP  Z_clearance -> Z_standoff   C_PTP  -'
        LIN  Z_standoff -> Z_draw        C_DIS   controlled touchdown

    The three PTP legs chain through ``C_PTP`` so the planner treats them as
    one continuous joint motion rather than three stop-start moves. Drawing
    moves use CP spline blocks by default; the legacy ``auto`` and
    ``linear_only`` modes retain conventional Cartesian output.
    """

    @staticmethod
    def _draw_blend(contour_length:float,move_length:float,profile:MachineProfile)->Blend:
        lim=profile.motion_limits;threshold=max(0.0,getattr(lim,"disable_cdis_below_contour_length_mm",5.0))
        if threshold>0.0 and contour_length<=threshold:return Blend.NONE
        configured=max(0.0,getattr(lim,"minimum_cdis_move_length_mm",0.0));safe=configured if configured>0.0 else 2.0*max(0.0,lim.apo_cdis_mm)
        return Blend.C_DIS if lim.apo_cdis_mm>0.0 and move_length>safe else Blend.NONE

    def build(self, toolpath: Toolpath, profile: MachineProfile) -> MoveProgram:
        ws = profile.workspace
        ctl = profile.controller
        errors=[str(i) for i in profile.validate() if i.severity is Severity.ERROR]
        if errors:raise ValueError("Invalid machine profile: " + "; ".join(errors))
        used_tools = {stroke.tool_id for stroke in toolpath.strokes}
        if (profile.tool_library.mode == "simple" and
                used_tools - {profile.tool_library.active_tool_id}):
            raise ValueError("Simple tool mode requires all strokes to use the selected tool; regenerate the toolpath")
        prog = MoveProgram(name=ctl.program_name)
        if len(used_tools) > 1:
            prog.warnings.append(
                "Multiple tools are planned. Generated KRL can move to a taught change pose and select "
                "TOOL_DATA, but it does not actuate a tool changer or pause for a manual swap. "
                "Integrate and validate the cell-specific change sequence.")

        prog.meta["strokes"] = str(len(toolpath.strokes))
        prog.meta["draw_points"] = str(toolpath.point_count)
        prog.meta["robot"] = profile.robot_model
        prog.meta["machine_profile"] = profile.name

        moves: List[Move] = []
        moves.append(Move(Interp.PTP, MoveKind.HOME,
                          axis=dict(profile.home.values),
                          comment="BCO run to safe HOME (axis literal)"))

        current_tool = ""
        next_spline_block = 0
        active_spline_block = 0
        n = len(toolpath.strokes)
        link_tol = max(0.0, getattr(profile.motion_limits, "continuous_link_tolerance_mm", 0.01))
        previous_end = None
        previous_tool = ""

        for si, stroke in enumerate(toolpath.strokes):
            tool = profile.tool_library.get(stroke.tool_id)
            if tool is None:
                raise ValueError("Unknown tool in accepted plan")
            ori = tool.offset
            draw_z = ws.draw_z + tool.contact_z_offset_mm - tool.overtravel_mm

            if tool.tool_id != current_tool:
                if tool.requires_tool_change and tool.change_pose and tool.tool_id != (profile.tool_library.active.tool_id if not current_tool else current_tool):
                    moves.append(Move(
                        Interp.PTP, MoveKind.TOOL_CHANGE,
                        axis=dict(tool.change_pose.values),
                        tool_id=tool.tool_id,
                        comment=f"tool change -> {tool.name}"))
                current_tool = tool.tool_id

            primitives=list(stroke.contour.primitives)
            if not primitives:
                raise ValueError(f"Stroke {si+1}: no accepted primitives; recalculate geometry")
            validate_primitives(primitives,stroke.points,ctl.decimals)
            sx, sy = stroke.points[0]
            ex, ey = stroke.points[-1]

            # Coincident contour endpoints belong to one continuous drawing block.
            connected_from_previous = (previous_end is not None and previous_tool == tool.tool_id and
                                       math.dist(previous_end, (sx, sy)) <= 1e-9)
            # ---- entry ---------------------------------------------- #
            if not connected_from_previous:
                first = (si == 0)
                moves.append(Move(Interp.PTP, MoveKind.TRAVEL, sx, sy, ws.clearance_z,
                    ori.a, ori.b, ori.c, Blend.C_PTP, tool_id=tool.tool_id,
                    status=ctl.status if (first and ctl.emit_status_turn) else None,
                    turn=ctl.turn if (first and ctl.emit_status_turn) else None,
                    comment=f"travel to drawing block at stroke {si + 1}/{n} @ Z{ws.clearance_z:g}"))
                moves.append(Move(Interp.PTP, MoveKind.LIFT, sx, sy, ws.standoff_z,
                    ori.a, ori.b, ori.c, Blend.C_PTP, tool_id=tool.tool_id,
                    comment=f"descend to standoff Z{ws.standoff_z:g}"))
                moves.append(Move(Interp.LIN, MoveKind.PLUNGE, sx, sy, draw_z,
                    ori.a, ori.b, ori.c, Blend.NONE, tool_id=tool.tool_id,
                    comment="plunge to surface (exact stop at contact)"))

            # ---- draw: refit after ordering/reversal ------------------ #
            contour_length=sum(dist(a,b) for a,b in zip(stroke.points,stroke.points[1:]));previous_xy=(sx,sy)
            curve_mode=getattr(ctl,"curve_mode","spline_blocks")
            drawing_move_start=len(moves)
            if curve_mode=="spline_blocks":
                if not connected_from_previous:
                    next_spline_block+=1
                    active_spline_block=next_spline_block
                spline_block=active_spline_block
                for primitive in primitives:
                    if primitive.kind is PrimitiveKind.LINE:
                        px,py=primitive.end
                        moves.append(Move(Interp.SLIN,MoveKind.DRAW,px,py,draw_z,
                            ori.a,ori.b,ori.c,Blend.NONE,tool_id=tool.tool_id,
                            comment="draw accepted straight spline segment",
                            spline_block=spline_block))
                        previous_xy=(px,py)
                    elif primitive.kind is PrimitiveKind.ARC:
                        ax,ay=primitive.auxiliary;px,py=primitive.end
                        moves.append(Move(Interp.SCIRC,MoveKind.DRAW,px,py,draw_z,
                            ori.a,ori.b,ori.c,Blend.NONE,tool_id=tool.tool_id,
                            comment="draw accepted circular spline segment",
                            aux_x=ax,aux_y=ay,aux_z=draw_z,
                            spline_block=spline_block))
                        previous_xy=(px,py)
                    elif primitive.kind is PrimitiveKind.SPLINE:
                        if len(primitive.points)<2:
                            raise ValueError("Accepted SPL primitive has fewer than two points")
                        for px,py in primitive.points[1:]:
                            if dist(previous_xy,(px,py))<=0.5:
                                raise ValueError("Accepted SPL segment is 0.5 mm or shorter; recalculate geometry with a larger SPL spacing")
                            moves.append(Move(Interp.SPL,MoveKind.DRAW,px,py,draw_z,
                                ori.a,ori.b,ori.c,Blend.NONE,tool_id=tool.tool_id,
                                comment="draw fitted freeform spline segment",
                                spline_block=spline_block))
                            previous_xy=(px,py)
                    else:
                        raise ValueError(f"Unsupported fitted primitive: {primitive.kind}")
            elif curve_mode=="linear_only":
                for px,py in primitive_points(primitives,max(0.001,ctl.curve_tolerance_mm))[1:]:
                    blend=Blend.NONE;moves.append(Move(Interp.LIN,MoveKind.DRAW,px,py,draw_z,ori.a,ori.b,ori.c,blend,tool_id=tool.tool_id));previous_xy=(px,py)
            else:
                for primitive in primitives:
                    if primitive.kind is PrimitiveKind.LINE:
                        px,py=primitive.end;blend=Blend.NONE;moves.append(Move(Interp.LIN,MoveKind.DRAW,px,py,draw_z,ori.a,ori.b,ori.c,blend,tool_id=tool.tool_id,comment="draw accepted line"));previous_xy=(px,py)
                    elif primitive.kind is PrimitiveKind.ARC:
                        ax,ay=primitive.auxiliary;px,py=primitive.end;length=sum(dist(a,b) for a,b in zip(primitive.points,primitive.points[1:]));blend=Blend.NONE;moves.append(Move(Interp.CIRC,MoveKind.DRAW,px,py,draw_z,ori.a,ori.b,ori.c,blend,tool_id=tool.tool_id,comment="draw accepted arc",aux_x=ax,aux_y=ay,aux_z=draw_z));previous_xy=(px,py)
                    elif primitive.kind is PrimitiveKind.SPLINE:
                        for px,py in primitive_points([primitive],max(0.001,ctl.curve_tolerance_mm))[1:]:
                            moves.append(Move(Interp.LIN,MoveKind.DRAW,px,py,draw_z,
                                ori.a,ori.b,ori.c,Blend.NONE,tool_id=tool.tool_id,
                                comment="linearized fitted spline fallback"))
                            previous_xy=(px,py)
            drawing_moves=moves[drawing_move_start:]
            max_spline_points=max((len(p.points) for p in primitives
                                   if p.kind is PrimitiveKind.SPLINE),default=12)
            estimated=estimate_drawing_cost(
                primitives,MotionCostProfile.from_controller(ctl),
                maximum_spline_points=max(12,max_spline_points))
            if not estimated["output_feasible"]:
                raise ValueError(f"Stroke {si+1}: {estimated['output_issue']}")
            actual_targets=sum(2 if move.aux_x is not None else 1
                               for move in drawing_moves)
            actual_blocks=len({move.spline_block for move in drawing_moves
                               if move.spline_block>0})
            if (len(drawing_moves)!=estimated["drawing_motions"] or
                    actual_targets!=estimated["drawing_targets"] or
                    actual_blocks!=estimated["spline_blocks"]):
                raise RuntimeError(
                    "Geometry output-cost estimate disagrees with production "
                    f"conversion for stroke {si+1}: estimated "
                    f"{estimated['drawing_motions']} motions/"
                    f"{estimated['drawing_targets']} targets/"
                    f"{estimated['spline_blocks']} blocks, emitted "
                    f"{len(drawing_moves)} motions/{actual_targets} targets/"
                    f"{actual_blocks} blocks")
            prog.strokes.append(MoveStroke(
                index=si + 1, tool_id=tool.tool_id,
                points=list(stroke.points), closed=stroke.contour.closed))

            # ---- exit ------------------------------------------------ #
            next_connected = False
            if si + 1 < n:
                nxt = toolpath.strokes[si + 1]
                if nxt.points and nxt.tool_id == tool.tool_id:
                    next_connected = math.dist((ex, ey), nxt.points[0]) <= 1e-9
            if not next_connected:
                moves.append(Move(Interp.LIN, MoveKind.RETRACT, ex, ey, ws.standoff_z,
                    ori.a, ori.b, ori.c, Blend.NONE, tool_id=tool.tool_id,
                    comment="raise off surface at end of drawing block (exact stop LIN)"))
                moves.append(Move(Interp.PTP, MoveKind.LIFT, ex, ey, ws.clearance_z,
                    ori.a, ori.b, ori.c, Blend.C_PTP, tool_id=tool.tool_id,
                    comment="raise to travel height at end of drawing block (PTP)"))
            previous_end = (ex, ey)
            previous_tool = tool.tool_id

        moves.append(Move(Interp.PTP, MoveKind.HOME,
                          axis=dict(profile.home.values),
                          comment="return to safe HOME"))
        for move in moves:
            if move.is_axis_move:
                continue
            z_values = [move.z]
            if move.aux_z is not None:
                z_values.append(move.aux_z)
            for z in z_values:
                if not ws.z_min <= z <= ws.z_max:
                    raise ValueError(
                        f"{move.kind.value.title()} Z={z:g} mm is outside the "
                        f"configured Z range [{ws.z_min:g}, {ws.z_max:g}] mm")
        prog.moves = moves
        return prog


# ===================================================================== #
# Dynamics analysis                                                     #
# ===================================================================== #
@dataclass
class DynamicsReport:
    ramp_distance_mm: float = 0.0
    segment_count: int = 0
    short_segments: int = 0
    median_segment_mm: float = 0.0
    min_segment_mm: float = 0.0
    suggested_draw_speed_ms: float = 0.0
    warnings: List[str] = field(default_factory=list)

    @property
    def short_fraction(self) -> float:
        return self.short_segments / self.segment_count if self.segment_count else 0.0


def analyse_dynamics(prog: MoveProgram, profile: MachineProfile) -> DynamicsReport:
    """Ramp distance ``v^2 / 2a`` versus actual segment lengths."""
    rep = DynamicsReport()
    tool = profile.tool_library.active
    if tool is None:
        return rep

    rep.ramp_distance_mm = tool.ramp_distance_mm

    segs: List[float] = []
    prev: Optional[Move] = None
    for m in prog.moves:
        if m.kind is MoveKind.DRAW and prev is not None and not prev.is_axis_move:
            segs.append(dist((prev.x, prev.y), (m.x, m.y)))
        prev = m
    if not segs:
        return rep

    s = sorted(segs)
    rep.segment_count = len(s)
    rep.min_segment_mm = s[0]
    rep.median_segment_mm = (s[len(s) // 2] if len(s) % 2
                             else 0.5 * (s[len(s) // 2 - 1] + s[len(s) // 2]))
    rep.short_segments = sum(1 for d in s if d < rep.ramp_distance_mm)
    rep.suggested_draw_speed_ms = math.sqrt(
        max(tool.draw_accel_ms2, 1e-9) * (rep.median_segment_mm / 1000.0))

    if rep.short_fraction > 0.5 and profile.controller.curve_mode != "spline_blocks":
        rep.warnings.append(
            f"{rep.short_segments}/{rep.segment_count} draw segments are shorter "
            f"than the {rep.ramp_distance_mm:.2f} mm accel ramp -- lower draw "
            f"speed to about {rep.suggested_draw_speed_ms:.3f} m/s or raise "
            f"$ACC.CP for a consistent feel")

    lim = profile.motion_limits
    if (profile.controller.curve_mode != "spline_blocks" and
            lim.apo_cdis_mm > 0.5 * rep.median_segment_mm):
        rep.warnings.append(
            f"$APO.CDIS ({lim.apo_cdis_mm:.2f} mm) exceeds half the median draw "
            f"segment ({rep.median_segment_mm:.2f} mm); distance blending will "
            "degrade toward exact stops.")
    return rep


# ===================================================================== #
# Emitter framework                                                     #
# ===================================================================== #
@dataclass
class ExportResult:
    files: Dict[str, str] = field(default_factory=dict)   # filename -> text
    warnings: List[str] = field(default_factory=list)
    dynamics: Optional[DynamicsReport] = None
    program: Optional[MoveProgram] = None

    @property
    def primary_name(self) -> str:
        return next(iter(self.files), "")

    @property
    def primary_text(self) -> str:
        return next(iter(self.files.values()), "")

    @property
    def line_count(self) -> int:
        return sum(t.count("\n") + 1 for t in self.files.values())


class BaseEmitter(ABC):
    """Contract every controller backend implements.

    Subclass, set ``target``/``display_name``/``extensions``, implement
    ``emit``, then ``register_emitter(YourEmitter)``.
    """

    target: CodeTarget = CodeTarget.KUKA_KRL
    display_name: str = "generic"
    extensions: Tuple[str, ...] = (".txt",)
    supports_inline_literals: bool = True
    supports_tool_change: bool = False

    @abstractmethod
    def emit(self, prog: MoveProgram, profile: MachineProfile) -> ExportResult:
        ...

    # -- shared formatting helpers ------------------------------------- #
    @staticmethod
    def fmt(v: float, decimals: int = 3) -> str:
        return f"{v:.{decimals}f}"

    def preflight(self, profile: MachineProfile) -> List[ValidationIssue]:
        return profile.validate()


_EMITTERS: Dict[CodeTarget, Type[BaseEmitter]] = {}


def register_emitter(cls: Type[BaseEmitter]) -> Type[BaseEmitter]:
    _EMITTERS[cls.target] = cls
    log.debug("registered emitter %s for %s", cls.__name__, cls.target.value)
    return cls


def get_emitter(target: CodeTarget) -> BaseEmitter:
    cls = _EMITTERS.get(target)
    if cls is None:
        raise KeyError(f"no emitter registered for '{target.value}'. "
                       f"Available: {[t.value for t in _EMITTERS]}")
    return cls()


def available_targets() -> List[CodeTarget]:
    return sorted(_EMITTERS.keys(), key=lambda t: t.value)


# ===================================================================== #
# KUKA KRL emitter                                                      #
# ===================================================================== #
@register_emitter
class KrlEmitter(BaseEmitter):
    """Emits the v4 self-contained ``.src`` (inline literals, no ``.dat``)."""

    target = CodeTarget.KUKA_KRL
    display_name = "KUKA KRL"
    extensions = (".src", ".dat")
    supports_inline_literals = True
    supports_tool_change = True

    # ------------------------------------------------------------------ #
    def emit(self, prog: MoveProgram, profile: MachineProfile) -> ExportResult:
        res = ExportResult()
        ctl = profile.controller
        dec = ctl.decimals
        L: List[str] = []

        res.dynamics = analyse_dynamics(prog, profile)
        res.warnings.extend(res.dynamics.warnings)
        for issue in self.preflight(profile):
            if issue.severity is not Severity.OK:
                res.warnings.append(str(issue))

        L.append(f"DEF {prog.name}()")
        L.extend(self._header(prog, profile))
        L.append("")
        L.extend(self._declarations(profile))
        L.append("")
        L.extend(self._ini(profile))
        L.append("")
        L.extend(self._body(prog, profile, dec))
        L.append("")
        L.append("END")

        text = ctl.line_ending.join(L) + ctl.line_ending
        res.files[f"{prog.name}.src"] = text
        return res

    # ------------------------------------------------------------------ #
    @staticmethod
    def _header(prog: MoveProgram, profile: MachineProfile) -> List[str]:
        tool = profile.tool_library.active
        stamp = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")
        bar = ";" + "=" * 60
        out = [bar,
               f"; Program : {prog.name}  (self-contained, no DAT required)",
               f"; Machine : {profile.name}  [{profile.robot_model}]",
               f"; KSS target: {profile.controller.kss_version}"]
        if tool:
            out.append(f"; Tool    : TOOL_DATA[{tool.tool_number}] ({tool.name})")
            out.append(f"; Base    : BASE_DATA[{tool.base_number}]")
        out.append(f"; Strokes : {len(prog.strokes)}  "
                   f"Points: {prog.draw_point_count}")
        ws = profile.workspace
        out.append(f"; Z planes: draw {ws.draw_z:g} / standoff {ws.standoff_z:g} "
                   f"/ clearance {ws.clearance_z:g} mm")
        out.append(f"; Created : {stamp}")
        if profile.controller.header_comment:
            out.append(f"; Note    : {profile.controller.header_comment}")
        out.append(bar)
        return out

    # ------------------------------------------------------------------ #
    @staticmethod
    def _declarations(profile: MachineProfile) -> List[str]:
        """Local DECLs must come before any executable statement."""
        folds = profile.controller.emit_folds
        out: List[str] = []
        if folds:
            out.append(";FOLD DECLARATIONS")
        out += [
            "  DECL INT I",
            "  DECL INT V_TRAVEL     ; %   PTP horizontal hop (axis percent)",
            "  DECL INT V_LIFT       ; %   PTP vertical raise/descend",
            "  DECL INT A_TRAVEL     ; %   PTP acceleration",
            "  DECL REAL V_DRAW      ; m/s LIN drawing",
            "  DECL REAL V_PLUNGE    ; m/s LIN approach onto surface",
            "  DECL REAL V_RETRACT   ; m/s LIN first move off surface",
        ]
        if folds:
            out.append(";ENDFOLD (DECLARATIONS)")
        return out

    # ------------------------------------------------------------------ #
    def _ini(self, profile: MachineProfile) -> List[str]:
        ctl = profile.controller
        lim = profile.motion_limits
        tool = profile.tool_library.active
        folds = ctl.emit_folds
        out: List[str] = []

        if folds:
            out.append(";FOLD INI")
            out.append("  ;FOLD BASISTECH INI")
        out.append("    GLOBAL INTERRUPT DECL 3 WHEN $STOPMESS==TRUE DO IR_STOPM()")
        out.append("    INTERRUPT ON 3")
        out.append("    BAS(#INITMOV, 0)          ; default vel/acc")
        if folds:
            out.append("  ;ENDFOLD (BASISTECH INI)")
            out.append("  ;FOLD USER INI")

        if tool:
            if ctl.use_bas_tool_base:
                out.append("    ; BAS(#TOOL/#BASE) sets $TOOL/$BASE AND "
                           "$ACT_TOOL/$ACT_BASE")
                out.append("    ; ($ACT_* is what the smartPAD status line shows)")
                out.append(f"    BAS(#TOOL, {tool.tool_number})"
                           f"          ; {tool.name}")
                out.append(f"    BAS(#BASE, {tool.base_number})")
            else:
                out.append(f"    $TOOL = TOOL_DATA[{tool.tool_number}]")
                out.append(f"    $BASE = BASE_DATA[{tool.base_number}]")
        out.append("    $IPO_MODE = #BASE")
        if lim.payload_kg > 0:
            out.append(f"    $LOAD.M = {lim.payload_kg:.3f}"
                       f"        ; kg -- honest payload = honest accel planning")
        out.append("")

        vt = lim.clamp_axis_pct(60)
        vl = lim.clamp_axis_pct(40)
        at = min(lim.max_axis_accel_pct, 100)
        out.append(f"    V_TRAVEL = {vt}"
                   f"              ; %   $VEL_AXIS is INT PERCENT 1..100")
        out.append(f"    V_LIFT   = {vl}"
                   f"              ; %   short vertical legs")
        out.append(f"    A_TRAVEL = {at}"
                   f"              ; %   $ACC_AXIS is INT PERCENT 1..100")

        if tool:
            out.append(f"    V_DRAW    = {lim.clamp_cp_velocity(tool.draw_speed_ms):.4f}"
                       f"        ; m/s")
            out.append(f"    V_PLUNGE  = {lim.clamp_cp_velocity(tool.plunge_speed_ms):.4f}"
                       f"        ; m/s")
            out.append(f"    V_RETRACT = {lim.clamp_cp_velocity(tool.retract_speed_ms):.4f}"
                       f"        ; m/s")
            out.append(f"    $ACC.CP   = {lim.clamp_cp_accel(tool.draw_accel_ms2):.3f}"
                       f"         ; m/s^2  ramp distance = v^2/2a "
                       f"= {tool.ramp_distance_mm:.2f} mm")
        out.append("")
        out.append("    FOR I = 1 TO 6")
        out.append("      $ACC_AXIS[I] = A_TRAVEL")
        out.append("    ENDFOR")
        out.append("")
        out.append(f"    $APO.CVEL = {lim.apo_cvel_pct}"
                   f"           ; %  velocity blend for the draw contour")
        out.append(f"    $APO.CDIS = {lim.apo_cdis_mm:.3f}"
                   f"        ; mm distance blend for plunge/retract")
        out.append(f"    $APO.CPTP = {lim.apo_cptp_pct}"
                   f"            ; %  joint blend chaining the PTP travel legs")
        out.append(f"    $ADVANCE  = {lim.advance_run}"
                   f"             ; look-ahead for dense point clouds")
        if folds:
            out.append("  ;ENDFOLD (USER INI)")
            out.append(";ENDFOLD (INI)")
        return out

    # ------------------------------------------------------------------ #
    def _body(self, prog: MoveProgram, profile: MachineProfile,
              dec: int) -> List[str]:
        ctl = profile.controller
        folds = ctl.emit_folds
        out: List[str] = []

        cur_axis_speed = ""
        cur_cp_speed = ""
        stroke_no = 0

        current_spline_block = 0
        spline_open = False
        selected_tool=profile.tool_library.active.tool_id if profile.tool_library.active else ""
        for m in prog.moves:
            if m.tool_id and m.tool_id != selected_tool and m.kind is not MoveKind.TOOL_CHANGE:
                if spline_open:
                    out.append("ENDSPLINE")
                    spline_open = False
                tool=profile.tool_library.get(m.tool_id)
                if tool:
                    if ctl.use_bas_tool_base:
                        out.extend([f"BAS(#TOOL, {tool.tool_number})",f"BAS(#BASE, {tool.base_number})"])
                    else:
                        out.extend([f"$TOOL = TOOL_DATA[{tool.tool_number}]",f"$BASE = BASE_DATA[{tool.base_number}]"])
                    lim=profile.motion_limits
                    out.extend([f"V_DRAW = {lim.clamp_cp_velocity(tool.draw_speed_ms):.4f}",
                                f"V_PLUNGE = {lim.clamp_cp_velocity(tool.plunge_speed_ms):.4f}",
                                f"V_RETRACT = {lim.clamp_cp_velocity(tool.retract_speed_ms):.4f}",
                                f"$ACC.CP = {lim.clamp_cp_accel(tool.draw_accel_ms2):.3f}"])
                    selected_tool=m.tool_id;cur_cp_speed=""
            spline_segment = (
                m.interp is Interp.SPL or
                (m.spline_block > 0 and
                 m.interp in (Interp.SLIN, Interp.SCIRC)))
            block_id = m.spline_block if m.spline_block else -1
            if spline_open and (not spline_segment or
                                block_id != current_spline_block):
                out.append("ENDSPLINE")
                spline_open = False
            if m.kind is MoveKind.HOME:
                if folds:
                    out.append(";FOLD PTP HOME  Vel=100% DEFAULT ;%{PE}")
                out.extend(self._set_axis_speed("V_TRAVEL"))
                cur_axis_speed = "V_TRAVEL"
                out.append(f"PTP {self._axis_literal(m.axis, dec)}"
                           f"   ; {m.comment}")
                if folds:
                    out.append(";ENDFOLD")
                out.append("")
                continue

            if m.kind is MoveKind.TOOL_CHANGE:
                out.append("")
                out.append(f";--- {m.comment} ---")
                out.extend(self._set_axis_speed("V_LIFT"))
                cur_axis_speed = "V_LIFT"
                out.append(f"PTP {self._axis_literal(m.axis, dec)}")
                tool = profile.tool_library.get(m.tool_id)
                if tool:
                    if ctl.use_bas_tool_base:
                        out.append(f"BAS(#TOOL, {tool.tool_number})"
                                   f"          ; {tool.name}")
                    if tool.change_dwell_s > 0:
                        out.append(f"WAIT SEC {tool.change_dwell_s:.1f}")
                out.append("")
                continue

            if m.kind is MoveKind.TRAVEL:
                stroke_no += 1
                st = next((s for s in prog.strokes if s.index == stroke_no), None)
                out.append("")
                if st:
                    out.append(f";--- stroke {stroke_no}/{len(prog.strokes)} "
                               f"({len(st.points)} pts, tool {st.tool_id}) ---")
                want = "V_TRAVEL"
            elif m.kind is MoveKind.LIFT:
                want = "V_LIFT"
            else:
                want = ""

            if want and want != cur_axis_speed:
                out.extend(self._set_axis_speed(want))
                cur_axis_speed = want

            # Close an active SPLINE block before emitting parameters or a
            # non-SPL motion. Assignments such as $VEL.CP are not spline segments.
            if spline_open and (not spline_segment or block_id != current_spline_block):
                out.append("ENDSPLINE")
                spline_open = False

            # Set speed only after any preceding spline block has been closed.
            if m.interp in (Interp.LIN, Interp.CIRC, Interp.SPL,
                            Interp.SLIN, Interp.SCIRC):
                want_cp = {
                    MoveKind.DRAW: "V_DRAW",
                    MoveKind.PLUNGE: "V_PLUNGE",
                    MoveKind.RETRACT: "V_RETRACT",
                }.get(m.kind, "V_DRAW")

                if spline_segment:
                    if spline_open and want_cp != cur_cp_speed:
                        raise ValueError("CP spline block segments must share one Cartesian speed")
                    if not spline_open:
                        out.append(f"SPLINE WITH $VEL.CP={want_cp}")
                        spline_open = True
                        current_spline_block = block_id
                        cur_cp_speed = want_cp
                elif want_cp != cur_cp_speed:
                    out.append(f"$VEL.CP = {want_cp}")
                    cur_cp_speed = want_cp

            # Open a new spline block immediately before its first SPL segment.
            out.append(self._motion_line(m, dec))
        if spline_open:
            out.append("ENDSPLINE")
        return out

    # ------------------------------------------------------------------ #
    @staticmethod
    def _set_axis_speed(var: str) -> List[str]:
        return ["FOR I = 1 TO 6", f"  $VEL_AXIS[I] = {var}", "ENDFOR"]

    @staticmethod
    def _axis_literal(axis: Optional[Dict[str, float]], dec: int) -> str:
        axis = axis or {}
        parts = [f"{a} {axis.get(a, 0.0):.{dec}f}" for a in AXIS_NAMES]
        return "{" + ",".join(parts) + "}"

    def _motion_line(self, m: Move, dec: int) -> str:
        parts = [f"X {m.x:.{dec}f}", f"Y {m.y:.{dec}f}", f"Z {m.z:.{dec}f}",
                 f"A {m.a:.{dec}f}", f"B {m.b:.{dec}f}", f"C {m.c:.{dec}f}"]
        if m.status is not None:
            parts.append(f"S {m.status}")
        if m.turn is not None:
            parts.append(f"T {m.turn}")
        end_literal = "{" + ",".join(parts) + "}"
        if m.interp in (Interp.CIRC, Interp.SCIRC):
            aux_parts = [f"X {m.aux_x:.{dec}f}", f"Y {m.aux_y:.{dec}f}",
                         f"Z {(m.aux_z if m.aux_z is not None else m.z):.{dec}f}",
                         f"A {m.a:.{dec}f}", f"B {m.b:.{dec}f}",
                         f"C {m.c:.{dec}f}"]
            aux = "{" + ",".join(aux_parts) + "}"
            command = "SCIRC" if m.interp is Interp.SCIRC else "CIRC"
            line = command + " " + aux + ", " + end_literal
        else:
            line = f"{m.interp.value} " + end_literal
        if m.interp not in (Interp.SPL, Interp.SLIN, Interp.SCIRC) and m.blend is not Blend.NONE:
            line += f" {m.blend.value}"
        if m.comment:
            line = f"{line:<72}; {m.comment}"
        return line


# ===================================================================== #
# Convenience facade                                                    #
# ===================================================================== #
def export(toolpath: Toolpath, profile: MachineProfile) -> ExportResult:
    """One call: toolpath -> IR -> controller text."""
    prog = MotionPlanner().build(toolpath, profile)
    emitter = get_emitter(profile.controller.target)
    result=emitter.emit(prog, profile)
    result.program = prog
    result.warnings.extend(prog.warnings)
    if profile.controller.curve_mode == "spline_blocks":
        result.warnings.append(
            f"Drawing uses KUKA CP spline blocks for KSS {profile.controller.kss_version}; "
            "KUKA may reduce speed at tight corners or some SLIN/SCIRC transitions. "
            "SPL geometry is only a fitted waypoint approximation, and the text preview is not a controller or collision emulator. "
            "Verify the path and speed in matching-version offline simulation.")
    else:
        result.warnings.append("Accepted draw primitives use exact stops; travel blending remains. Simulation is not a controller or collision emulator.")
    return result


__all__ = [
    "MoveKind", "Interp", "Blend", "Move", "MoveStroke", "MoveProgram",
    "MotionPlanner", "DynamicsReport", "analyse_dynamics",
    "ExportResult", "BaseEmitter", "register_emitter", "get_emitter",
    "available_targets", "KrlEmitter", "export",
]
