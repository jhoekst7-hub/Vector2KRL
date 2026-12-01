"""Small dependency-free SVG path reader for exact native curve retention.

The regular importer remains the compatibility path and still creates the
polylines consumed by the current fitter. This module records SVG path
segments beside those polylines so later fitting/export stages can compare
source curves without reconstructing them from a flattened approximation.
Only SVG path geometry and the basic line/shape elements are represented;
CSS stylesheets and SVG text layout remain the importer's responsibility.
"""
from __future__ import annotations

import math
import re
from typing import List, Sequence, Tuple

from curve_model import (BSplineCurve, CircularArcCurve, Curve, CurvePath,
                         CubicBezierCurve, EllipticalArcCurve, LineCurve,
                         PolylineCurve)

Point = Tuple[float, float]
Affine = Tuple[float, float, float, float, float, float]
_TOKENS = re.compile(r"([MmLlHhVvCcSsQqTtAaZz])|([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)")


def _add(a: Point, b: Point) -> Point:
    return a[0] + b[0], a[1] + b[1]


def _sub(a: Point, b: Point) -> Point:
    return a[0] - b[0], a[1] - b[1]


def _scale(a: Point, k: float) -> Point:
    return a[0] * k, a[1] * k


def _quadratic_as_cubic(p0: Point, control: Point, p1: Point) -> CubicBezierCurve:
    return CubicBezierCurve((p0,
                             _add(p0, _scale(_sub(control, p0), 2.0 / 3.0)),
                             _add(p1, _scale(_sub(control, p1), 2.0 / 3.0)),
                             p1))


def _svg_arc(p0: Point, rx: float, ry: float, rotation_deg: float,
             large: bool, sweep: bool, p1: Point) -> Curve:
    """Convert SVG endpoint arc parameters to the center-angle form."""
    if abs(rx) <= 1e-14 or abs(ry) <= 1e-14 or math.dist(p0, p1) <= 1e-14:
        return LineCurve(p0, p1)
    rx, ry = abs(rx), abs(ry)
    phi = math.radians(rotation_deg)
    cp, sp = math.cos(phi), math.sin(phi)
    dx, dy = (p0[0] - p1[0]) / 2.0, (p0[1] - p1[1]) / 2.0
    xp, yp = cp * dx + sp * dy, -sp * dx + cp * dy
    lam = xp * xp / (rx * rx) + yp * yp / (ry * ry)
    if lam > 1.0:
        factor = math.sqrt(lam)
        rx, ry = rx * factor, ry * factor
    numerator = rx * rx * ry * ry - rx * rx * yp * yp - ry * ry * xp * xp
    denominator = rx * rx * yp * yp + ry * ry * xp * xp
    factor = math.sqrt(max(0.0, numerator / denominator)) if denominator else 0.0
    if large == sweep:
        factor = -factor
    cxp = factor * rx * yp / ry
    cyp = -factor * ry * xp / rx
    cx = cp * cxp - sp * cyp + (p0[0] + p1[0]) / 2.0
    cy = sp * cxp + cp * cyp + (p0[1] + p1[1]) / 2.0

    def angle(ux, uy, vx, vy):
        return math.atan2(ux * vy - uy * vx, ux * vx + uy * vy)

    ux, uy = (xp - cxp) / rx, (yp - cyp) / ry
    vx, vy = (-xp - cxp) / rx, (-yp - cyp) / ry
    start = angle(1.0, 0.0, ux, uy)
    delta = angle(ux, uy, vx, vy)
    if sweep and delta < 0:
        delta += 2.0 * math.pi
    elif not sweep and delta > 0:
        delta -= 2.0 * math.pi
    return EllipticalArcCurve((cx, cy), rx, ry, rotation_deg, start, delta)


def parse_path_data(data: str) -> List[CurvePath]:
    """Parse all subpaths in an SVG ``d`` attribute without flattening curves."""
    tokens = [command if command else float(number)
              for command, number in _TOKENS.findall(data or "")]
    paths: List[CurvePath] = []
    segments: List[Curve] = []
    x = y = sx = sy = 0.0
    previous_cubic = previous_quad = None
    command = ""
    i = 0
    closed = False

    def flush():
        nonlocal segments, closed
        if segments:
            paths.append(CurvePath(tuple(segments), closed=closed))
        segments = []
        closed = False

    def values(count):
        nonlocal i
        if i + count > len(tokens) or any(isinstance(v, str) for v in tokens[i:i + count]):
            raise ValueError(f"malformed SVG path data near token {i}")
        result = [float(v) for v in tokens[i:i + count]]
        i += count
        return result

    while i < len(tokens):
        if isinstance(tokens[i], str):
            command = tokens[i]
            i += 1
            if command in "Zz":
                if segments:
                    if math.dist((x, y), (sx, sy)) > 1e-12:
                        segments.append(LineCurve((x, y), (sx, sy)))
                    x, y = sx, sy
                    closed = True
                    flush()
                previous_cubic = previous_quad = None
                continue
        if not command:
            raise ValueError("SVG path data must begin with a command")
        relative = command.islower()
        op = command.upper()
        old = (x, y)
        if op == "M":
            a, b = values(2)
            nx, ny = (x + a, y + b) if relative else (a, b)
            flush()
            x, y = sx, sy = nx, ny
            command = "l" if relative else "L"
            previous_cubic = previous_quad = None
            continue
        if not segments and op != "L":
            # A path can contain an explicit move with no drawable segment.
            if op not in ("H", "V", "C", "S", "Q", "T", "A"):
                raise ValueError(f"unsupported SVG path command {command!r}")
        if op == "L":
            a, b = values(2)
            x, y = (x + a, y + b) if relative else (a, b)
            segments.append(LineCurve(old, (x, y)))
            previous_cubic = previous_quad = None
        elif op == "H":
            (a,) = values(1)
            x = x + a if relative else a
            segments.append(LineCurve(old, (x, y)))
            previous_cubic = previous_quad = None
        elif op == "V":
            (b,) = values(1)
            y = y + b if relative else b
            segments.append(LineCurve(old, (x, y)))
            previous_cubic = previous_quad = None
        elif op == "C":
            a = values(6)
            c1 = (x + a[0], y + a[1]) if relative else (a[0], a[1])
            c2 = (x + a[2], y + a[3]) if relative else (a[2], a[3])
            x, y = (x + a[4], y + a[5]) if relative else (a[4], a[5])
            segments.append(CubicBezierCurve((old, c1, c2, (x, y))))
            previous_cubic, previous_quad = c2, None
        elif op == "S":
            a = values(4)
            c1 = ((2 * x - previous_cubic[0], 2 * y - previous_cubic[1])
                  if previous_cubic is not None else old)
            c2 = (x + a[0], y + a[1]) if relative else (a[0], a[1])
            x, y = (x + a[2], y + a[3]) if relative else (a[2], a[3])
            segments.append(CubicBezierCurve((old, c1, c2, (x, y))))
            previous_cubic, previous_quad = c2, None
        elif op == "Q":
            a = values(4)
            control = (x + a[0], y + a[1]) if relative else (a[0], a[1])
            x, y = (x + a[2], y + a[3]) if relative else (a[2], a[3])
            segments.append(_quadratic_as_cubic(old, control, (x, y)))
            previous_quad, previous_cubic = control, None
        elif op == "T":
            a = values(2)
            control = ((2 * x - previous_quad[0], 2 * y - previous_quad[1])
                       if previous_quad is not None else old)
            x, y = (x + a[0], y + a[1]) if relative else (a[0], a[1])
            segments.append(_quadratic_as_cubic(old, control, (x, y)))
            previous_quad, previous_cubic = control, None
        elif op == "A":
            a = values(7)
            x, y = (x + a[5], y + a[6]) if relative else (a[5], a[6])
            segments.append(_svg_arc(old, a[0], a[1], a[2], bool(a[3]), bool(a[4]), (x, y)))
            previous_cubic = previous_quad = None
        else:
            raise ValueError(f"unsupported SVG path command {command!r}")
    flush()
    return paths


def _apply(m: Affine, p: Point) -> Point:
    return m[0] * p[0] + m[2] * p[1] + m[4], m[1] * p[0] + m[3] * p[1] + m[5]


def _transformed_arc(curve: Curve, m: Affine) -> Curve:
    if isinstance(curve, CircularArcCurve):
        center = curve.center
        rx = ry = curve.radius
        rotation = 0.0
        start, sweep = curve.start_angle, curve.sweep
    elif isinstance(curve, EllipticalArcCurve):
        center = curve.center
        rx, ry = curve.radius_x, curve.radius_y
        rotation = math.radians(curve.rotation)
        start, sweep = curve.start_angle, curve.sweep
    else:
        raise TypeError(type(curve).__name__)

    cp, sp = math.cos(rotation), math.sin(rotation)
    # B = affine_linear * R(rotation) * diag(rx, ry).
    b00 = (m[0] * cp + m[2] * sp) * rx
    b10 = (m[1] * cp + m[3] * sp) * rx
    b01 = (-m[0] * sp + m[2] * cp) * ry
    b11 = (-m[1] * sp + m[3] * cp) * ry
    c00, c01 = b00 * b00 + b01 * b01, b00 * b10 + b01 * b11
    c11 = b10 * b10 + b11 * b11
    disc = math.hypot(c00 - c11, 2.0 * c01)
    major2, minor2 = max(0.0, (c00 + c11 + disc) / 2.0), max(0.0, (c00 + c11 - disc) / 2.0)
    major, minor = math.sqrt(major2), math.sqrt(minor2)
    center_out = _apply(m, center)
    if minor <= max(major, 1.0) * 1e-12:
        # A singular transform collapses the ellipse; retain a safe sampled
        # polyline instead of manufacturing an invalid arc.
        from curve_model import evaluate_curve
        source = curve
        return PolylineCurve(tuple(_apply(m, evaluate_curve(source, i / 64.0))
                                   for i in range(65)))
    axis_angle = 0.5 * math.atan2(2.0 * c01, c00 - c11)
    ca, sa = math.cos(axis_angle), math.sin(axis_angle)
    point = (center[0] + rx * math.cos(start) * cp - ry * math.sin(start) * sp,
             center[1] + rx * math.cos(start) * sp + ry * math.sin(start) * cp)
    point_out = _apply(m, point)
    dx, dy = point_out[0] - center_out[0], point_out[1] - center_out[1]
    local_x = (ca * dx + sa * dy) / major
    local_y = (-sa * dx + ca * dy) / minor
    start_out = math.atan2(local_y, local_x)
    determinant = m[0] * m[3] - m[1] * m[2]
    sweep_out = sweep if determinant >= 0 else -sweep
    if abs(major - minor) <= max(major, 1.0) * 1e-10:
        return CircularArcCurve(center_out, (major + minor) / 2.0,
                                start_out, sweep_out)
    return EllipticalArcCurve(center_out, major, minor,
                              math.degrees(axis_angle), start_out, sweep_out)


def transform_path(path: CurvePath, matrix: Affine) -> CurvePath:
    """Apply a 2D affine transform while retaining exact curve types."""
    output = []
    for curve in path.segments:
        if isinstance(curve, LineCurve):
            output.append(LineCurve(_apply(matrix, curve.start), _apply(matrix, curve.end)))
        elif isinstance(curve, CubicBezierCurve):
            output.append(CubicBezierCurve(tuple(_apply(matrix, p) for p in curve.control_points)))
        elif isinstance(curve, BSplineCurve):
            output.append(BSplineCurve(
                curve.degree, curve.knots,
                tuple(_apply(matrix, p) for p in curve.control_points),
                curve.weights))
        elif isinstance(curve, (CircularArcCurve, EllipticalArcCurve)):
            output.append(_transformed_arc(curve, matrix))
        elif isinstance(curve, PolylineCurve):
            output.append(PolylineCurve(tuple(_apply(matrix, p) for p in curve.points), curve.motion_hint))
        else:
            raise TypeError(f"unsupported SVG source curve {type(curve).__name__}")
    return CurvePath(tuple(output), closed=path.closed, units=path.units,
                     frame_id=path.frame_id, color=path.color, layer=path.layer)


def compose(a: Affine, b: Affine) -> Affine:
    """Return a∘b: apply b, then a."""
    return (a[0] * b[0] + a[2] * b[1], a[1] * b[0] + a[3] * b[1],
            a[0] * b[2] + a[2] * b[3], a[1] * b[2] + a[3] * b[3],
            a[0] * b[4] + a[2] * b[5] + a[4],
            a[1] * b[4] + a[3] * b[5] + a[5])

