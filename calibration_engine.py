"""Generate stand-alone KUKA KRL tool calibration coupons.

The coupon varies draw speed, hatch spacing, or both. Each sample is identified
by a KRL comment and laid out in a regular grid in the active machine base.
"""
import math
import re
from dataclasses import dataclass
from typing import List, Tuple
from machine import MachineProfile, Severity
from export_engine import KrlEmitter, MoveProgram, Move, MoveKind, Interp


@dataclass
class CalibrationOptions:
    mode: str = "Speed and fill grid"
    program_name: str = "TOOL_CAL"
    origin_x_mm: float = 20.0
    origin_y_mm: float = 20.0
    speed_min_ms: float = 0.02
    speed_max_ms: float = 0.12
    speed_count: int = 6
    spacing_min_mm: float = 0.5
    spacing_max_mm: float = 2.0
    spacing_count: int = 4
    sample_width_mm: float = 30.0
    sample_height_mm: float = 12.0
    sample_gap_mm: float = 8.0

    def validate(self) -> List[str]:
        out=[]
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,23}", self.program_name):
            out.append("Program name must start with a letter and contain at most 24 letters, digits, or underscores.")
        if self.mode not in ("Speed and fill grid", "Speed only", "Fill spacing only"):
            out.append("Choose a supported calibration mode.")
        numeric_fields = (
            "origin_x_mm", "origin_y_mm", "speed_min_ms", "speed_max_ms",
            "spacing_min_mm", "spacing_max_mm", "sample_width_mm",
            "sample_height_mm", "sample_gap_mm")
        for name in numeric_fields:
            try:
                finite = math.isfinite(getattr(self, name))
            except TypeError:
                finite = False
            if not finite:
                out.append(f"{name.replace('_', ' ')} must be a finite number.")
        if any("finite number" in message for message in out):
            return out
        if self.speed_min_ms <= 0 or self.speed_max_ms < self.speed_min_ms: out.append("Speed range must be positive and ordered low to high.")
        if self.spacing_min_mm <= 0 or self.spacing_max_mm < self.spacing_min_mm: out.append("Fill-spacing range must be positive and ordered low to high.")
        if not 1 <= self.speed_count <= 20 or not 1 <= self.spacing_count <= 20: out.append("Each sample count must be from 1 to 20.")
        if self.sample_width_mm <= 0 or self.sample_height_mm <= 0 or self.sample_gap_mm < 0: out.append("Sample dimensions must be positive and gap cannot be negative.")
        return out


def _values(lo: float, hi: float, count: int) -> List[float]:
    if count <= 1: return [lo]
    return [lo + (hi-lo)*i/(count-1) for i in range(count)]


def _pt(x,y,z,a,b,c) -> str:
    return f"{{X {x:.3f},Y {y:.3f},Z {z:.3f},A {a:.3f},B {b:.3f},C {c:.3f}}}"


def _stroke(lines: List[str], p0: Tuple[float,float], p1: Tuple[float,float], speed: float,
            z_clear: float, z_draw: float, ori, blend: float) -> None:
    """Emit one coupon stroke while keeping travel/plunge/retract profile-driven."""
    x0,y0=p0; x1,y1=p1
    lines += [
        f"  PTP {_pt(x0,y0,z_clear,ori.a,ori.b,ori.c)} C_PTP",
        "  $VEL.CP = V_PLUNGE",
        f"  LIN {_pt(x0,y0,z_draw,ori.a,ori.b,ori.c)} C_DIS",
        f"  V_DRAW = {speed:.4f}",
        "  $VEL.CP = V_DRAW        ; only the contact drawing speed varies",
        f"  LIN {_pt(x1,y1,z_draw,ori.a,ori.b,ori.c)} C_DIS",
        "  $VEL.CP = V_RETRACT",
        f"  LIN {_pt(x1,y1,z_clear,ori.a,ori.b,ori.c)} C_DIS",
    ]


def generate_calibration_krl(profile: MachineProfile, options: CalibrationOptions) -> str:
    errors=options.validate()
    if errors: raise ValueError("\n".join(errors))
    profile_errors=[str(issue) for issue in profile.validate()
                    if issue.severity is Severity.ERROR]
    if profile_errors:
        raise ValueError("Machine profile has errors:\n" + "\n".join(profile_errors))
    tool=profile.tool_library.active
    if tool is None: raise ValueError("The machine profile has no active tool.")
    if not tool.enabled: raise ValueError("The active tool is disabled. Choose an enabled tool first.")
    ws=profile.workspace; lim=profile.motion_limits; ori=tool.offset
    speeds=_values(options.speed_min_ms, options.speed_max_ms, options.speed_count)
    spacings=_values(options.spacing_min_mm, options.spacing_max_mm, options.spacing_count)
    mode=options.mode.lower()
    if mode.startswith("speed only"): spacings=[spacings[0]]
    elif mode.startswith("fill spacing only"): speeds=[tool.draw_speed_ms]
    width=(options.sample_width_mm+options.sample_gap_mm)*len(speeds)-options.sample_gap_mm
    height=(options.sample_height_mm+options.sample_gap_mm)*len(spacings)-options.sample_gap_mm
    if not (ws.contains_xy(options.origin_x_mm, options.origin_y_mm) and
            ws.contains_xy(options.origin_x_mm+width, options.origin_y_mm+height)):
        raise ValueError(f"Calibration coupon ({width:.1f} x {height:.1f} mm) does not fit the configured XY workspace and margin at this origin.")
    draw_z=ws.draw_z+tool.contact_z_offset_mm-tool.overtravel_mm
    if not math.isfinite(draw_z) or not ws.z_min <= draw_z <= ws.z_max:
        raise ValueError("The active tool's adjusted draw Z is outside the configured Z workspace.")
    if draw_z >= ws.standoff_z:
        raise ValueError("The active tool's adjusted draw Z must be below the standoff height.")
    if any(not math.isfinite(speed) or speed <= 0 for speed in speeds):
        raise ValueError("Calibration speeds must be positive and finite.")
    if max(speeds) > lim.max_cp_velocity_ms:
        raise ValueError(f"Maximum calibration speed exceeds the machine CP velocity limit of {lim.max_cp_velocity_ms:.4f} m/s.")
    blend=max(0.0,lim.apo_cdis_mm)
    # Build the prologue with the same KRL emitter helpers as normal programs.
    # This keeps the banner, declaration set, BASISTECH initialization, tool/base,
    # payload, speed variables, blending, and optional folds in one source of truth.
    emitter = KrlEmitter()
    ctl = profile.controller
    prog = MoveProgram(name=options.program_name)
    prog.meta["strokes"] = str(len(speeds) * len(spacings))
    prog.meta["draw_points"] = "calibration coupon"
    prog.meta["robot"] = profile.robot_model
    prog.meta["machine_profile"] = profile.name
    lines=[f"DEF {options.program_name}()"]
    lines.extend(emitter._header(prog, profile))
    lines.append("")
    lines.extend(emitter._declarations(profile))
    lines.append("")
    lines.extend(emitter._ini(profile))
    lines.append("")
    lines += [
        "  ; Calibration-specific setup. The declared V_DRAW variable is reused.",
        "  ; PTP, plunge, retract, acceleration, tool, base, payload, and blends",
        "  ; remain exactly as initialized by the selected machine profile.",
    ]
    if ctl.emit_folds:
        lines.append(";FOLD PTP HOME  Vel=100% DEFAULT ;%{PE}")
    lines += ["  FOR I = 1 TO 6", "    $VEL_AXIS[I] = V_TRAVEL", "  ENDFOR"]
    home_literal=emitter._axis_literal(dict(profile.home.values), ctl.decimals)
    lines.append(f"PTP {home_literal}   ; BCO run to safe HOME (axis literal)")
    if ctl.emit_folds:
        lines.append(";ENDFOLD")
    for r,spacing in enumerate(spacings):
        for c,speed in enumerate(speeds):
            x=options.origin_x_mm+c*(options.sample_width_mm+options.sample_gap_mm)
            y=options.origin_y_mm+r*(options.sample_height_mm+options.sample_gap_mm)
            lines += ["",f"  ; SAMPLE R{r+1} C{c+1}: SPEED={speed:.4f} m/s  FILL_SPACING={spacing:.3f} mm"]
            # outline gives edge/corner evidence at the same speed
            corners=[(x,y),(x+options.sample_width_mm,y),(x+options.sample_width_mm,y+options.sample_height_mm),(x,y+options.sample_height_mm),(x,y)]
            for a,b in zip(corners,corners[1:]): _stroke(lines,a,b,speed,ws.clearance_z,draw_z,ori,blend)
            # serpentine hatch; every line remains a separate pen-down stroke
            yy=y+spacing
            reverse=False
            while yy < y+options.sample_height_mm-1e-9:
                p0,p1=((x,yy),(x+options.sample_width_mm,yy))
                if reverse:p0,p1=p1,p0
                _stroke(lines,p0,p1,speed,ws.clearance_z,draw_z,ori,blend)
                reverse=not reverse; yy+=spacing
    lines.append("")
    if ctl.emit_folds:
        lines.append(";FOLD PTP HOME  Vel=100% DEFAULT ;%{PE}")
    lines += ["  FOR I = 1 TO 6", "    $VEL_AXIS[I] = V_TRAVEL", "  ENDFOR"]
    lines.append(f"PTP {home_literal}   ; return to safe HOME")
    if ctl.emit_folds:
        lines.append(";ENDFOLD")
    lines += ["", "END"]
    return ctl.line_ending.join(lines) + ctl.line_ending

__all__=["CalibrationOptions","generate_calibration_krl"]
