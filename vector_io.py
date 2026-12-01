"""Unified vector geometry import.

Every reader returns sampled ``list[list[(x, y)]]`` contours and, when the
format supports it, exact source paths alongside them. One shared pipeline
handles normalization, scaling, fitting, and contour ordering; curves are
sampled only after their final millimeter transform when exact paths exist.

Optional dependencies are probed lazily so the app still runs with only the
formats the user actually has libraries for.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

Point2 = Tuple[float, float]
Contour = List[Point2]

MM_PER_IN = 25.4
MM_PER_PT = MM_PER_IN / 72.0


# ===================================================================== #
# Capability probing                                                    #
# ===================================================================== #
def _has(mod: str) -> bool:
    try:
        __import__(mod)
        return True
    except Exception:
        return False


def capabilities() -> Dict[str, bool]:
    """Which formats are usable in this environment."""
    from image_trace import available, RASTER_EXTENSIONS
    return {
        **{ext: available() for ext in RASTER_EXTENSIONS},
        ".svg": True,                       # built-in reader, no deps
        ".dxf": _has("ezdxf"),
        ".pdf": _has("fitz"),
        ".eps": _has("fitz") and _ghostscript_executable() is not None,
        ".ai": _has("fitz"),
    }


# ===================================================================== #
# Import settings                                                       #
# ===================================================================== #
@dataclass
class ImportSettings:
    curve_tolerance: float = 0.05   # mm, curve flattening chord error
    unit_scale: float = 1.0         # extra user scale
    flip_y: bool = True             # SVG/PDF y-down -> machine y-up
    fit_to: Optional[Tuple[float, float]] = None   # (w, h) mm bounding fit
    margin: float = 0.0             # mm inset when fitting
    fit_reference: str = "Legacy"
    origin_reference: str = "Legacy"
    origin_point: Point2 = (0.0, 0.0)
    origin_anchor: str = "Bottom left"
    origin_offset: Point2 = (0.0, 0.0)
    close_tolerance: float = 0.0   # mm, optional endpoint snap (changes source)
    min_contour_length: float = 0.0 # mm, preserve every imported contour by default
    optimize_order: bool = True     # nearest-neighbour travel reduction
    svg_color_merge_delta_e: float = 0.0  # CIE76; zero preserves exact SVG colors
    image_min_color_percent: float = 1.5
    image_mode: str = "Color layers"
    image_background: str = "Auto"
    image_palette_colors: int = 8
    image_include_colors: str = ""
    image_layer_trace_modes: str = "{}"
    image_centerline_min_spur_mm: float = 0.0
    image_width_mm: float = 100.0
    image_threshold: float = 128.0
    image_blur_px: float = 1.0
    image_smoothing_px: float = 0.20
    rotation_deg: float = 0.0       # artwork rotation around its center
    mirror_x: bool = False          # left/right mirror around artwork center
    mirror_y: bool = False          # up/down mirror around artwork center


@dataclass
class ImportResult:
    contours: List[Contour] = field(default_factory=list)
    # Exact source paths for supported SVG, DXF, and PDF geometry, normalized into
    # the same mm frame as contours. The current fitter still consumes
    # ``contours``; this record keeps source-curve provenance beside its
    # sampled outline.
    native_paths: List[object] = field(default_factory=list)
    source: str = ""
    fmt: str = ""
    pixel_transform: tuple = ()
    raw_point_count: int = 0
    placement_shift: Point2 = (0.0, 0.0)
    unplaced_bounds: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    unplaced_artwork_bounds: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    unplaced_file_bounds: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    warnings: List[str] = field(default_factory=list)

    @property
    def bounds(self) -> Tuple[float, float, float, float]:
        return bounds_of(self.contours)

    @property
    def size(self) -> Tuple[float, float]:
        x0, y0, x1, y1 = self.bounds
        return (x1 - x0, y1 - y0)


def affine_matrix(transform) -> Tuple[float, float, float, float, float, float]:
    """Return a six-value affine matrix from a legacy or full pixel transform.

    Four-value transforms are ``(scale_x, scale_y, offset_x, offset_y)``.
    Six-value transforms use the SVG convention ``(a, b, c, d, e, f)``.
    """
    if len(transform) == 4:
        sx, sy, tx, ty = transform
        return (sx, 0.0, 0.0, sy, tx, ty)
    if len(transform) == 6:
        return tuple(float(value) for value in transform)
    raise ValueError("Pixel transform must have four or six values")


def compose_affine(outer, inner):
    """Return the composition that applies ``inner`` first, then ``outer``."""
    a, b, c, d, e, f = affine_matrix(outer)
    g, h, i, j, k, ell = affine_matrix(inner)
    return (a * g + c * h, b * g + d * h,
            a * i + c * j, b * i + d * j,
            a * k + c * ell + e, b * k + d * ell + f)


def apply_affine(matrix, point):
    a, b, c, d, e, f = matrix
    x, y = point
    return (a * x + c * y + e, b * x + d * y + f)


def pack_pixel_transform(matrix):
    """Keep old axis-aligned registrations compact for existing callers."""
    a, b, c, d, e, f = matrix
    if abs(b) < 1e-12 and abs(c) < 1e-12:
        return (a, d, e, f)
    return (a, b, c, d, e, f)


def pixel_to_world(transform, u, v):
    a, b, c, d, e, f = affine_matrix(transform)
    return (a * u + c * v + e, b * u + d * v + f)


def world_to_pixel(transform, x, y):
    a, b, c, d, e, f = affine_matrix(transform)
    determinant = a * d - b * c
    if abs(determinant) < 1e-15:
        raise ValueError("Pixel transform is not invertible")
    x -= e
    y -= f
    return ((d * x - c * y) / determinant,
            (-b * x + a * y) / determinant)


def pixel_scale(transform) -> float:
    """Return uniform millimeters per source pixel for registered rasters."""
    a, b, c, d, _, _ = affine_matrix(transform)
    return math.sqrt(abs(a * d - b * c))


# ===================================================================== #
# Geometry helpers                                                      #
# ===================================================================== #
def bounds_of(contours: Sequence[Contour]) -> Tuple[float, float, float, float]:
    xs = [p[0] for c in contours for p in c]
    ys = [p[1] for c in contours for p in c]
    if not xs:
        return (0.0, 0.0, 0.0, 0.0)
    return (min(xs), min(ys), max(xs), max(ys))


def contour_length(c: Sequence[Point2]) -> float:
    return sum(math.dist(c[i], c[i + 1]) for i in range(len(c) - 1))


def flatten_cubic(p0: Point2, p1: Point2, p2: Point2, p3: Point2,
                  tol: float) -> List[Point2]:
    """Adaptive cubic Bezier flattening by control-point deviation."""
    d1 = abs(p1[0] - p0[0]) + abs(p1[1] - p0[1])
    d2 = abs(p2[0] - p3[0]) + abs(p2[1] - p3[1])
    n = max(2, min(64, int(math.sqrt((d1 + d2) / max(tol, 1e-6)) * 2)))
    out: List[Point2] = []
    for i in range(1, n + 1):
        t = i / n
        u = 1.0 - t
        out.append((
            u * u * u * p0[0] + 3 * u * u * t * p1[0]
            + 3 * u * t * t * p2[0] + t * t * t * p3[0],
            u * u * u * p0[1] + 3 * u * u * t * p1[1]
            + 3 * u * t * t * p2[1] + t * t * t * p3[1]))
    return out


def flatten_quadratic(p0: Point2, p1: Point2, p2: Point2,
                      tol: float) -> List[Point2]:
    c1 = (p0[0] + 2.0 / 3.0 * (p1[0] - p0[0]), p0[1] + 2.0 / 3.0 * (p1[1] - p0[1]))
    c2 = (p2[0] + 2.0 / 3.0 * (p1[0] - p2[0]), p2[1] + 2.0 / 3.0 * (p1[1] - p2[1]))
    return flatten_cubic(p0, c1, c2, p2, tol)


def flatten_arc(cx: float, cy: float, r: float, a0: float, a1: float,
                tol: float) -> List[Point2]:
    """Flatten a circular arc; angles in degrees, CCW from a0 to a1."""
    if r <= 0:
        return []
    sweep = math.radians((a1 - a0) % 360.0 or 360.0)
    # chord error = r*(1-cos(step/2)) -> solve for step
    step = 2.0 * math.acos(max(-1.0, min(1.0, 1.0 - tol / r))) if r > tol else sweep
    n = max(2, int(math.ceil(sweep / max(step, 1e-4))))
    a0r = math.radians(a0)
    return [(cx + r * math.cos(a0r + sweep * i / n),
             cy + r * math.sin(a0r + sweep * i / n)) for i in range(n + 1)]


def flatten_bulge(p0: Point2, p1: Point2, bulge: float,
                  tol: float) -> List[Point2]:
    """Flatten one DXF polyline bulge (tan of a quarter included angle)."""
    if abs(bulge) < 1e-12:
        return [p0, p1]
    chord = math.dist(p0, p1)
    if chord < 1e-12:
        return [p0]
    theta = 4.0 * math.atan(bulge)
    half = theta / 2.0
    radius = abs(chord / (2.0 * math.sin(half)))
    dx, dy = (p1[0] - p0[0]) / chord, (p1[1] - p0[1]) / chord
    offset = chord / (2.0 * math.tan(half))
    cx = (p0[0] + p1[0]) / 2.0 - dy * offset
    cy = (p0[1] + p1[1]) / 2.0 + dx * offset
    start = math.atan2(p0[1] - cy, p0[0] - cx)
    if radius <= tol:
        segments = 1
    else:
        step = 2.0 * math.acos(max(-1.0, min(1.0, 1.0 - tol / radius)))
        segments = max(1, int(math.ceil(abs(theta) / max(step, 1e-4))))
    return [(cx + radius * math.cos(start + theta * i / segments),
             cy + radius * math.sin(start + theta * i / segments))
            for i in range(segments + 1)]


def _sample_import_path(path, tolerance_mm: float) -> List[Point2]:
    """Sample curves at the final import tolerance while preserving source LIN edges."""
    from curve_model import LineCurve, sample_curve

    tolerance = max(float(tolerance_mm), 1e-6)
    points: List[Point2] = []
    for segment in path.segments:
        # Long source lines need only their original endpoints. Curved segments
        # are re-sampled after transforms so their error remains in millimeters.
        sampled = ([segment.start, segment.end]
                   if isinstance(segment, LineCurve)
                   else sample_curve(segment, tolerance, 2.0))
        points.extend(sampled if not points else sampled[1:])
    if path.closed and points and math.dist(points[0], points[-1]) > 1e-7:
        points.append(points[0])
    return points


def _reverse_import_path(path):
    """Reverse a retained source path to follow an optimized contour order."""
    from curve_model import (BSplineCurve, CircularArcCurve, CubicBezierCurve,
                             EllipticalArcCurve, LineCurve, PolylineCurve)

    reversed_segments = []
    for curve in reversed(path.segments):
        if isinstance(curve, LineCurve):
            reversed_segments.append(LineCurve(curve.end, curve.start))
        elif isinstance(curve, CircularArcCurve):
            reversed_segments.append(CircularArcCurve(
                curve.center, curve.radius,
                curve.start_angle + curve.sweep, -curve.sweep))
        elif isinstance(curve, EllipticalArcCurve):
            reversed_segments.append(EllipticalArcCurve(
                curve.center, curve.radius_x, curve.radius_y, curve.rotation,
                curve.start_angle + curve.sweep, -curve.sweep))
        elif isinstance(curve, CubicBezierCurve):
            reversed_segments.append(CubicBezierCurve(
                tuple(reversed(curve.control_points))))
        elif isinstance(curve, BSplineCurve):
            start, end = curve.knots[0], curve.knots[-1]
            reversed_segments.append(BSplineCurve(
                curve.degree,
                tuple(start + end - knot for knot in reversed(curve.knots)),
                tuple(reversed(curve.control_points)),
                tuple(reversed(curve.weights))))
        elif isinstance(curve, PolylineCurve):
            reversed_segments.append(PolylineCurve(
                tuple(reversed(curve.points)), curve.motion_hint))
        else:
            raise TypeError(f"unsupported source curve {type(curve).__name__}")
    return replace(path, segments=tuple(reversed_segments))


def _join_dxf_contours(contours, metadata, native_by_index, tolerance=0.01):
    """Join unambiguous same-layer/color DXF endpoints in normalized mm."""
    from collections import defaultdict
    from curve_model import LineCurve

    cells = defaultdict(list)
    eligible = set()
    for i, points in enumerate(contours):
        path = native_by_index.get(i)
        if not path or path.closed or len(points) < 2:
            continue
        eligible.add(i)
        for side, point in enumerate((points[0], points[-1])):
            cell = (math.floor(point[0] / tolerance), math.floor(point[1] / tolerance))
            cells[(metadata[i], cell)].append((i, side, point))

    neighbors = {}
    for i in eligible:
        for side, point in enumerate((contours[i][0], contours[i][-1])):
            cx, cy = math.floor(point[0] / tolerance), math.floor(point[1] / tolerance)
            matches = []
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    matches.extend((j, s) for j, s, p in cells.get((metadata[i], (cx + dx, cy + dy)), ())
                                   if j != i and math.dist(point, p) <= tolerance)
            neighbors[(i, side)] = matches
    # A junction is safe only if both ends have exactly one possible partner.
    links = {end: matches[0] for end, matches in neighbors.items()
             if len(matches) == 1 and neighbors.get(matches[0]) == [end]}
    used = set()
    result = []
    # Start open chains at a free endpoint; remaining components are loops.
    starts = sorted(eligible, key=lambda i: (all((i, s) in links for s in (0, 1)), i))
    for start in starts:
        if start in used:
            continue
        side = 0 if (start, 0) not in links else (1 if (start, 1) not in links else 0)
        start_side = side
        i = start
        points = []
        segments = []
        while i not in used:
            used.add(i)
            path = native_by_index[i]
            part = list(contours[i])
            if side == 1:
                path = _reverse_import_path(path)
                part.reverse()
            if points:
                gap = math.dist(points[-1], part[0])
                if gap > 1e-7:
                    segments.append(LineCurve(points[-1], part[0]))
                    points.append(part[0])
                points.extend(part[1:])
            else:
                points.extend(part)
            segments.extend(path.segments)
            next_end = links.get((i, 1 - side))
            if next_end is None or next_end[0] in used:
                break
            i, side = next_end
        # Only close if the final endpoint links to the starting endpoint.
        closed = next_end == (start, start_side)
        if closed and math.dist(points[-1], points[0]) > 1e-7:
            segments.append(LineCurve(points[-1], points[0]))
            points.append(points[0])
        elif closed:
            points[-1] = points[0]
        merged = replace(native_by_index[start], segments=tuple(segments), closed=closed)
        result.append((start, points, metadata[start], merged))
    for i in range(len(contours)):
        if i not in used:
            result.append((i, contours[i], metadata[i], native_by_index.get(i)))
    result.sort(key=lambda row: row[0])
    return ([row[1] for row in result], [row[2] for row in result],
            {i: row[3] for i, row in enumerate(result) if row[3] is not None})


def order_contours(contours: Sequence[Contour]) -> List[Contour]:
    """Greedy nearest-neighbour ordering to cut air-travel between strokes."""
    return [list(reversed(contours[index])) if reverse else list(contours[index])
            for index, reverse in _order_contour_indices(contours)]


def _order_contour_indices(contours: Sequence[Contour]) -> List[Tuple[int, bool]]:
    """Return the greedy contour order and any endpoint reversal decisions."""
    if not contours:
        return []
    remaining_indices = list(range(1, len(contours)))
    out = [(0, False)]
    while remaining_indices:
        current = contours[out[-1][0]]
        cx, cy = current[0] if out[-1][1] else current[-1]
        best_i, best_d, best_rev = 0, float("inf"), False
        for i, contour_index in enumerate(remaining_indices):
            c = contours[contour_index]
            ds = math.dist((cx, cy), c[0])
            de = math.dist((cx, cy), c[-1])
            if ds < best_d:
                best_i, best_d, best_rev = i, ds, False
            if de < best_d:
                best_i, best_d, best_rev = i, de, True
        out.append((remaining_indices.pop(best_i), best_rev))
    return out


# ===================================================================== #
# Format readers                                                        #
# ===================================================================== #
_NUM = re.compile(r"[-+]?[0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?")


def _svg_length_mm(v: Optional[str]) -> Optional[float]:
    if not v:
        return None
    m = _NUM.search(v)
    if not m:
        return None
    x = float(m.group())
    u = v[m.end():].strip().lower()
    return x * {"mm": 1.0, "cm": 10.0, "in": MM_PER_IN, "pt": MM_PER_PT,
                "pc": MM_PER_PT * 12.0, "": MM_PER_IN / 96.0,
                "px": MM_PER_IN / 96.0}.get(u, MM_PER_IN / 96.0)


def _parse_svg_path(d: str, tol: float) -> List[Contour]:
    """Parse an SVG path 'd' attribute into polylines."""
    toks = re.findall(r"([MmLlHhVvCcSsQqTtAaZz])|(-?[0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?)", d)
    items: List[float | str] = []
    for cmd, num in toks:
        items.append(cmd if cmd else float(num))

    contours: List[Contour] = []
    cur: Contour = []
    x = y = sx = sy = 0.0
    px = py = None            # previous cubic control (for S)
    qx = qy = None            # previous quad control (for T)
    i = 0
    op: str = ""

    def nums(k: int) -> List[float]:
        nonlocal i
        vals = [float(v) for v in items[i:i + k]]  # type: ignore[arg-type]
        i += k
        return vals

    while i < len(items):
        if isinstance(items[i], str):
            op = items[i]           # type: ignore[assignment]
            i += 1
            if op in "Zz":
                if cur:
                    if math.dist(cur[0], cur[-1]) > 1e-9:
                        cur.append(cur[0])
                    contours.append(cur)
                    cur = []
                x, y = sx, sy
                continue
        if i >= len(items):
            break
        rel = op.islower()
        o = op.upper()

        if o == "M":
            ax, ay = nums(2)
            x, y = (x + ax, y + ay) if rel else (ax, ay)
            if cur:
                contours.append(cur)
            cur = [(x, y)]
            sx, sy = x, y
            op = "l" if rel else "L"
        elif o == "L":
            ax, ay = nums(2)
            x, y = (x + ax, y + ay) if rel else (ax, ay)
            cur.append((x, y))
        elif o == "H":
            ax, = nums(1)
            x = x + ax if rel else ax
            cur.append((x, y))
        elif o == "V":
            ay, = nums(1)
            y = y + ay if rel else ay
            cur.append((x, y))
        elif o == "C":
            a = nums(6)
            c1 = (x + a[0], y + a[1]) if rel else (a[0], a[1])
            c2 = (x + a[2], y + a[3]) if rel else (a[2], a[3])
            e = (x + a[4], y + a[5]) if rel else (a[4], a[5])
            cur += flatten_cubic((x, y), c1, c2, e, tol)
            px, py = c2
            x, y = e
        elif o == "S":
            a = nums(4)
            px0 = x if px is None else px
            py0 = y if py is None else py
            c1 = (2 * x - px0, 2 * y - py0)
            c2 = (x + a[0], y + a[1]) if rel else (a[0], a[1])
            e = (x + a[2], y + a[3]) if rel else (a[2], a[3])
            cur += flatten_cubic((x, y), c1, c2, e, tol)
            px, py = c2
            x, y = e
        elif o == "Q":
            a = nums(4)
            c = (x + a[0], y + a[1]) if rel else (a[0], a[1])
            e = (x + a[2], y + a[3]) if rel else (a[2], a[3])
            cur += flatten_quadratic((x, y), c, e, tol)
            qx, qy = c
            x, y = e
        elif o == "T":
            a = nums(2)
            qx0 = x if qx is None else qx
            qy0 = y if qy is None else qy
            c = (2 * x - qx0, 2 * y - qy0)
            e = (x + a[0], y + a[1]) if rel else (a[0], a[1])
            cur += flatten_quadratic((x, y), c, e, tol)
            qx, qy = c
            x, y = e
        elif o == "A":
            a = nums(7)
            e = (x + a[5], y + a[6]) if rel else (a[5], a[6])
            cur += _svg_arc((x, y), a[0], a[1], a[2], bool(a[3]), bool(a[4]), e, tol)
            x, y = e
        else:
            i += 1
    if cur:
        contours.append(cur)
    return [c for c in contours if len(c) >= 2]


def _svg_arc(p0: Point2, rx: float, ry: float, rot: float, large: bool,
             sweep: bool, p1: Point2, tol: float) -> List[Point2]:
    """Endpoint-parameterised elliptical arc -> polyline (SVG spec F.6.5)."""
    if rx == 0 or ry == 0 or p0 == p1:
        return [p1]
    rx, ry = abs(rx), abs(ry)
    phi = math.radians(rot)
    cos_p, sin_p = math.cos(phi), math.sin(phi)
    dx2, dy2 = (p0[0] - p1[0]) / 2.0, (p0[1] - p1[1]) / 2.0
    x1p = cos_p * dx2 + sin_p * dy2
    y1p = -sin_p * dx2 + cos_p * dy2

    lam = (x1p * x1p) / (rx * rx) + (y1p * y1p) / (ry * ry)
    if lam > 1:
        s = math.sqrt(lam)
        rx, ry = rx * s, ry * s

    num = rx * rx * ry * ry - rx * rx * y1p * y1p - ry * ry * x1p * x1p
    den = rx * rx * y1p * y1p + ry * ry * x1p * x1p
    co = math.sqrt(max(0.0, num / den)) if den else 0.0
    if large == sweep:
        co = -co
    cxp = co * rx * y1p / ry
    cyp = -co * ry * x1p / rx
    cx = cos_p * cxp - sin_p * cyp + (p0[0] + p1[0]) / 2.0
    cy = sin_p * cxp + cos_p * cyp + (p0[1] + p1[1]) / 2.0

    def ang(ux: float, uy: float, vx: float, vy: float) -> float:
        d = math.hypot(ux, uy) * math.hypot(vx, vy)
        if d == 0:
            return 0.0
        a = math.acos(max(-1.0, min(1.0, (ux * vx + uy * vy) / d)))
        return -a if ux * vy - uy * vx < 0 else a

    t0 = ang(1, 0, (x1p - cxp) / rx, (y1p - cyp) / ry)
    dt = ang((x1p - cxp) / rx, (y1p - cyp) / ry,
             (-x1p - cxp) / rx, (-y1p - cyp) / ry)
    if not sweep and dt > 0:
        dt -= 2 * math.pi
    elif sweep and dt < 0:
        dt += 2 * math.pi

    r_eff = max(rx, ry)
    step = (2.0 * math.acos(max(-1.0, min(1.0, 1.0 - tol / r_eff)))
            if r_eff > tol else abs(dt))
    n = max(2, int(math.ceil(abs(dt) / max(step, 1e-4))))
    out: List[Point2] = []
    for i in range(1, n + 1):
        t = t0 + dt * i / n
        ex, ey = rx * math.cos(t), ry * math.sin(t)
        out.append((cos_p * ex - sin_p * ey + cx, sin_p * ex + cos_p * ey + cy))
    return out


def read_svg(path: Path, s: ImportSettings) -> Tuple[List[Contour], List[str]]:
    """SVG reader -- no external dependency, handles nested group transforms."""
    warn: List[str] = []
    warned_features = set()

    def warn_once(key: str, message: str) -> None:
        if key not in warned_features:
            warned_features.add(key)
            warn.append(message)

    tree = ET.parse(path)
    root = tree.getroot()
    ns = {"svg": "http://www.w3.org/2000/svg"}

    def tag(e) -> str:
        return e.tag.split("}")[-1]

    def parse_tf(v: str) -> Tuple[float, ...]:
        m = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        for name, args in re.findall(r"(\w+)\s*\(([^)]*)\)", v or ""):
            a = [float(x) for x in _NUM.findall(args)]
            if name == "translate":
                t = (1, 0, 0, 1, a[0], a[1] if len(a) > 1 else 0)
            elif name == "scale":
                sx = a[0]; sy = a[1] if len(a) > 1 else sx
                t = (sx, 0, 0, sy, 0, 0)
            elif name == "rotate":
                r = math.radians(a[0])
                cosine, sine = math.cos(r), math.sin(r)
                cx, cy = (a[1], a[2]) if len(a) > 2 else (0.0, 0.0)
                t = (cosine, sine, -sine, cosine,
                     cx - cosine * cx + sine * cy,
                     cy - sine * cx - cosine * cy)
            elif name == "skewX":
                t = (1, 0, math.tan(math.radians(a[0])), 1, 0, 0)
            elif name == "skewY":
                t = (1, math.tan(math.radians(a[0])), 0, 1, 0, 0)
            elif name == "matrix" and len(a) >= 6:
                t = tuple(a[:6])
            else:
                warn_once(f"transform:{name}",
                          f"Unsupported SVG transform '{name}' was ignored.")
                continue
            m = (m[0] * t[0] + m[2] * t[1], m[1] * t[0] + m[3] * t[1],
                 m[0] * t[2] + m[2] * t[3], m[1] * t[2] + m[3] * t[3],
                 m[0] * t[4] + m[2] * t[5] + m[4],
                 m[1] * t[4] + m[3] * t[5] + m[5])
        return m

    def apply(m: Tuple[float, ...], c: Contour) -> Contour:
        return [(m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5])
                for x, y in c]

    def declared_style(el) -> Dict[str, str]:
        # SVG presentation attributes are lower priority than declarations in
        # the inline style attribute. Only inherited properties used by import
        # are retained; CSS stylesheets are outside this lightweight reader.
        props = {}
        for name in ("fill", "stroke", "color", "display", "visibility"):
            value = el.get(name)
            if value is not None:
                props[name] = value.strip()
        for item in (el.get("style", "") or "").split(";"):
            if ":" not in item:
                continue
            name, value = item.split(":", 1)
            name, value = name.strip().lower(), value.strip()
            if name in ("fill", "stroke", "color", "display", "visibility"):
                props[name] = value
        return props

    def svg_color(value: str, styles: Dict[str, str]) -> str:
        value = (value or "").strip().lower()
        if value == "currentcolor":
            value = (styles.get("color") or "black").strip().lower()
        if value in ("", "none", "transparent") or value.startswith("url("):
            return ""
        if value.startswith("#"):
            digits = value[1:]
            if len(digits) == 3 and all(ch in "0123456789abcdef" for ch in digits):
                return "#" + "".join(ch * 2 for ch in digits)
            if len(digits) in (6, 8) and all(ch in "0123456789abcdef" for ch in digits):
                if len(digits) == 8 and digits[6:] == "00":
                    return ""
                return "#" + digits[:6]
            return value
        rgb = re.fullmatch(r"rgba?\(\s*([^)]*)\s*\)", value)
        if rgb:
            parts = [v.strip() for v in rgb.group(1).split(",")]
            if len(parts) in (3, 4):
                try:
                    channels = []
                    for part in parts[:3]:
                        channel = (float(part[:-1]) * 255.0 / 100.0
                                   if part.endswith("%") else float(part))
                        channels.append(max(0, min(255, int(round(channel)))))
                    if len(parts) == 4 and float(parts[3]) <= 0:
                        return ""
                    return "#" + "".join(f"{channel:02x}" for channel in channels)
                except ValueError:
                    pass
        common = {"black": "#000000", "white": "#ffffff",
                  "red": "#ff0000", "green": "#008000", "blue": "#0000ff",
                  "yellow": "#ffff00", "orange": "#ffa500", "purple": "#800080",
                  "gray": "#808080", "grey": "#808080", "cyan": "#00ffff",
                  "magenta": "#ff00ff"}
        return common.get(value, value)

    def effective_color(styles: Dict[str, str]) -> str:
        # An explicitly supplied fill is the semantic color for filled paths.
        # For stroke-only SVGs, use stroke instead of SVG's implicit black fill.
        fill = styles.get("fill")
        stroke = styles.get("stroke")
        if fill is not None and fill.strip().lower() not in ("none", "transparent"):
            return svg_color(fill, styles)
        if stroke is not None and stroke.strip().lower() not in ("none", "transparent"):
            return svg_color(stroke, styles)
        if fill is None:
            return "#000000"  # SVG default fill
        return ""

    # SVG viewBox origin is part of the source coordinate transform. The
    # lightweight reader still leaves viewport letterboxing to a warning below.
    scale = MM_PER_IN / 96.0
    root_matrix = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    w_mm = _svg_length_mm(root.get("width"))
    h_mm = _svg_length_mm(root.get("height"))
    vb = root.get("viewBox")
    if vb:
        nums = [float(x) for x in _NUM.findall(vb)]
        if len(nums) == 4 and nums[2] > 0 and nums[3] > 0:
            if nums[0] or nums[1]:
                root_matrix = (1.0, 0.0, 0.0, 1.0, -nums[0], -nums[1])
            if w_mm:
                scale = w_mm / nums[2]
            if (w_mm and h_mm and
                    abs((w_mm / h_mm) - (nums[2] / nums[3])) > 1e-6):
                warn_once(
                    "viewbox-viewport",
                    "SVG width/height do not match the viewBox aspect ratio; "
                    "viewBox-to-viewport scaling and alignment are not fully applied.")
        elif len(nums) != 4 or nums[2] <= 0 or nums[3] <= 0:
            warn_once("viewbox-invalid", "SVG viewBox is invalid; default 96 dpi sizing was used.")

    if vb and len(nums) == 4 and nums[2] > 0 and nums[3] > 0:
        s._file_bounds=(0.0, 0.0, nums[2]*scale, nums[3]*scale)
    elif w_mm and h_mm:
        s._file_bounds=(0.0, 0.0, w_mm, h_mm)

    # Surface CSS and paint-server dependencies even when they live inside
    # <defs>, which the geometry walk intentionally skips.
    for element in root.iter():
        if tag(element) == "style":
            warn_once("style", "SVG stylesheet rules are not applied; use inline styles or presentation attributes.")
        if element.get("class"):
            warn_once("class", "SVG CSS classes are not resolved during import.")
        inline_style = (element.get("style", "") or "").lower()
        for effect in ("clip-path", "mask", "filter"):
            if f"{effect}:" in inline_style:
                warn_once(
                    effect,
                    f"SVG {effect} effects are not applied to imported geometry.")

    from color_trace import ColoredContour
    from curve_model import (CircularArcCurve, CurvePath, EllipticalArcCurve,
                             LineCurve)
    from svg_native import parse_path_data, transform_path
    out: List[Contour] = []
    native_out = []
    inkscape = "{http://www.inkscape.org/namespaces/inkscape}"

    def walk(el, m: Tuple[float, ...], parent_style=None, parent_layer="") -> None:
        m = _compose(m, parse_tf(el.get("transform", "")))
        styles = dict(parent_style or {})
        styles.update(declared_style(el))
        if (styles.get("display", "").strip().lower() == "none" or
                styles.get("visibility", "").strip().lower() in ("hidden", "collapse")):
            warn_once(
                "hidden-content",
                "SVG content hidden by display or visibility settings was excluded from geometry.")
            return
        t = tag(el)
        if t in ("defs", "symbol", "clipPath", "mask", "pattern", "marker"):
            return
        if t == "use":
            warn_once("use", "SVG <use> references are not expanded during import.")
            return
        if t == "image":
            warn_once("image", "Embedded SVG images are not traced during vector import.")
            return
        if t == "style":
            warn_once("style", "SVG stylesheet rules are not applied; use inline styles or presentation attributes.")
            return
        if el.get("class"):
            warn_once("class", "SVG CSS classes are not resolved during import.")
        if any("url(" in str(styles.get(key, "")).lower()
               for key in ("fill", "stroke")):
            warn_once(
                "paint-server",
                "SVG gradient or pattern paint is not reproduced; geometry paths are imported without that paint.")
        if (styles.get("fill", "").strip().lower() not in ("", "none", "transparent") and
                styles.get("stroke", "").strip().lower() not in ("", "none", "transparent")):
            warn_once(
                "fill-and-stroke",
                "SVG elements with both fill and stroke are imported as one path; separate stroke appearance is not represented.")
        for attribute in ("clip-path", "mask", "filter"):
            if el.get(attribute):
                warn_once(
                    attribute,
                    f"SVG {attribute} effects are not applied to imported geometry.")
        layer = (el.get(inkscape + "label") or parent_layer).strip()
        if not layer and el.get(inkscape + "groupmode") == "layer":
            layer = (el.get("id") or "").strip()
        cs: List[Contour] = []
        if t == "path":
            cs = _parse_svg_path(el.get("d", ""), s.curve_tolerance / max(scale, 1e-9))
        elif t in ("polyline", "polygon"):
            n = [float(v) for v in _NUM.findall(el.get("points", ""))]
            c = list(zip(n[0::2], n[1::2]))
            if t == "polygon" and c:
                c.append(c[0])
            cs = [c] if len(c) >= 2 else []
        elif t == "line":
            cs = [[(float(el.get("x1", 0)), float(el.get("y1", 0))),
                   (float(el.get("x2", 0)), float(el.get("y2", 0)))]]
        elif t == "rect":
            x = float(el.get("x", 0)); y = float(el.get("y", 0))
            w = float(el.get("width", 0)); h = float(el.get("height", 0))
            if float(el.get("rx", 0) or 0) or float(el.get("ry", 0) or 0):
                warn_once("rounded-rect",
                          "Rounded SVG rectangles are imported with square corners.")
            cs = [[(x, y), (x + w, y), (x + w, y + h), (x, y + h), (x, y)]]
        elif t in ("circle", "ellipse"):
            cx = float(el.get("cx", 0)); cy = float(el.get("cy", 0))
            if t == "circle":
                rx = ry = float(el.get("r", 0))
            else:
                rx = float(el.get("rx", 0)); ry = float(el.get("ry", 0))
            tol = s.curve_tolerance / max(scale, 1e-9)
            r = max(rx, ry)
            n = max(8, int(2 * math.pi / max(
                2 * math.acos(max(-1.0, min(1.0, 1 - tol / r))), 1e-3))) if r else 8
            cs = [[(cx + rx * math.cos(2 * math.pi * i / n),
                    cy + ry * math.sin(2 * math.pi * i / n))
                   for i in range(n + 1)]]
        elif t == "text":
            warn.append("SVG <text> ignored -- convert text to paths/outlines.")

        color = effective_color(styles)
        native_shapes = []
        try:
            if t == "path":
                native_shapes = parse_path_data(el.get("d", ""))
            elif t in ("polyline", "polygon", "line", "rect"):
                for c in cs:
                    segs = tuple(LineCurve(a, b) for a, b in zip(c, c[1:]))
                    native_shapes.append(CurvePath(segs, closed=(t == "polygon" or t == "rect")))
            elif t in ("circle", "ellipse"):
                cx, cy = float(el.get("cx", 0)), float(el.get("cy", 0))
                if t == "circle":
                    radius = float(el.get("r", 0))
                    if radius > 0:
                        native_shapes = [CurvePath((CircularArcCurve((cx, cy), radius,
                                                                      0.0, 2.0 * math.pi),),
                                                    closed=True)]
                else:
                    rx, ry = float(el.get("rx", 0)), float(el.get("ry", 0))
                    if rx > 0 and ry > 0:
                        native_shapes = [CurvePath((EllipticalArcCurve((cx, cy), rx, ry,
                                                                         0.0, 0.0, 2.0 * math.pi),),
                                                    closed=True)]
        except (ValueError, TypeError, OverflowError) as exc:
            warn.append(f"SVG native-curve record skipped for <{t}>: {exc}")
            native_shapes = []
        for index, c in enumerate(cs):
            out.append(ColoredContour(apply(m, c), color, layer))
            if index < len(native_shapes):
                native = native_shapes[index]
                native = CurvePath(native.segments, native.closed, color=color, layer=layer)
                try:
                    native_out.append((len(out) - 1, transform_path(native, m)))
                except (ValueError, TypeError, OverflowError) as exc:
                    warn.append(f"SVG native-curve transform skipped for <{t}>: {exc}")
        for ch in el:
            walk(ch, m, styles, layer)

    walk(root, root_matrix)
    s._native_svg_scale = scale
    s._native_curve_paths = native_out
    return [ColoredContour([(x * scale, y * scale) for x, y in c],
                           getattr(c, "color", ""), getattr(c, "layer", ""))
            for c in out], warn


def _lab_from_hex(color: str):
    """Convert a normalized #RRGGBB value to CIELAB (D65)."""
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", color or ""):
        return None
    rgb = [int(color[index:index + 2], 16) / 255.0
           for index in (1, 3, 5)]
    linear = [value / 12.92 if value <= 0.04045 else
              ((value + 0.055) / 1.055) ** 2.4 for value in rgb]
    red, green, blue = linear
    x = (0.4124564 * red + 0.3575761 * green + 0.1804375 * blue) / 0.95047
    y = 0.2126729 * red + 0.7151522 * green + 0.0721750 * blue
    z = (0.0193339 * red + 0.1191920 * green + 0.9503041 * blue) / 1.08883

    def pivot(value):
        return value ** (1.0 / 3.0) if value > 0.008856451679 else \
            7.787037037 * value + 16.0 / 116.0

    fx, fy, fz = pivot(x), pivot(y), pivot(z)
    return 116.0 * fy - 16.0, 500.0 * (fx - fy), 200.0 * (fy - fz)


def _contour_area(points: Sequence[Point2]) -> float:
    return 0.5 * sum(a[0] * b[1] - b[0] * a[1]
                     for a, b in zip(points, points[1:]))


def _merge_svg_palette(contours, metadata, threshold_delta_e: float,
                       close_tolerance_mm: float):
    """Merge near-identical SVG colors to dominant colors within each layer.

    This is deliberately opt-in. Representative colors remain exact source
    colors, and each source color is compared only with an existing cluster
    anchor (no transitive chaining).
    """
    threshold = float(threshold_delta_e)
    if not math.isfinite(threshold) or threshold < 0:
        raise ValueError("SVG color merge ΔE must be finite and nonnegative")
    if threshold == 0:
        return {}, []

    weights = {}
    labs = {}
    for points, (color, layer) in zip(contours, metadata):
        lab = _lab_from_hex(color)
        if lab is None:
            continue
        key = (layer, color.lower())
        labs[key] = lab
        closed = (len(points) > 2 and
                  math.dist(points[0], points[-1]) <= max(close_tolerance_mm, 1e-7))
        area = abs(_contour_area(points)) if closed else 0.0
        weight = area if area > 1e-9 else contour_length(points)
        weights[key] = weights.get(key, 0.0) + max(weight, 1e-9)

    by_layer = {}
    for (layer, color), weight in weights.items():
        by_layer.setdefault(layer, []).append((color, weight))

    mapping = {}
    for layer, entries in by_layer.items():
        anchors = []
        for color, weight in sorted(entries, key=lambda item: (-item[1], item[0])):
            nearby = [(math.dist(labs[(layer, color)], labs[(layer, anchor)]), anchor)
                      for anchor in anchors]
            distance, anchor = min(nearby, default=(float("inf"), color))
            representative = anchor if distance <= threshold else color
            mapping[(layer, color)] = representative
            if representative == color:
                anchors.append(color)

    changes = [(layer, color, representative)
               for (layer, color), representative in sorted(mapping.items())
               if color != representative]
    warnings = []
    if changes:
        pairs = ", ".join(
            (f"layer '{layer}': " if layer else "") + f"{source} → {target}"
            for layer, source, target in changes)
        warnings.append(
            f"SVG palette merge (CIE76 ΔE ≤ {threshold:g}): "
            f"{len(changes)} color variant(s) mapped to "
            f"{len(set(target for _layer, _source, target in changes))} "
            f"representative(s): {pairs}. "
            "Review merged colors before assigning tools.")
    return mapping, warnings


def _compose(a: Tuple[float, ...], b: Tuple[float, ...]) -> Tuple[float, ...]:
    return (a[0] * b[0] + a[2] * b[1], a[1] * b[0] + a[3] * b[1],
            a[0] * b[2] + a[2] * b[3], a[1] * b[2] + a[3] * b[3],
            a[0] * b[4] + a[2] * b[5] + a[4], a[1] * b[4] + a[3] * b[5] + a[5])


def read_dxf(path: Path, s: ImportSettings) -> Tuple[List[Contour], List[str]]:
    """DXF reader via ezdxf, including block references."""
    import ezdxf
    from ezdxf import path as ezpath
    from color_trace import ColoredContour

    warn: List[str] = []
    readfile = getattr(ezdxf, "readfile", None)
    if readfile is None:
        raise RuntimeError("ezdxf is installed but does not export readfile()")
    doc = readfile(str(path))
    msp = doc.modelspace()
    out: List[Contour] = []
    s._dxf_unit_scale = 1.0
    insunits = int(doc.header.get("$INSUNITS", 0) or 0)
    if insunits:
        try:
            from ezdxf import units as dxf_units
            s._dxf_unit_scale = dxf_units.conversion_factor(insunits, dxf_units.MM)
            warn.append(
                f"DXF declares {dxf_units.unit_name(insunits)}; coordinates "
                "were converted to millimeters.")
        except (IndexError, TypeError, ValueError, ZeroDivisionError):
            warn.append(
                f"DXF $INSUNITS value {insunits} is unsupported; drawing units "
                "were left unchanged. Set the extra scale factor explicitly.")
    else:
        warn.append(
            "DXF has no physical $INSUNITS metadata; coordinates are treated "
            "as millimeters before the extra scale factor.")
    # Fallback entities that cannot be retained as native paths are flattened
    # here. Account for known unit conversion and user scale so their initial
    # chord error does not exceed the final millimeter tolerance.
    tol = s.curve_tolerance / max(s._dxf_unit_scale * s.unit_scale, 1e-9)
    layer_colors = _dxf_layer_colors(doc)

    for e in msp:
        t = e.dxftype()
        try:
            if t == "LINE":
                points = [(e.dxf.start.x, e.dxf.start.y),
                          (e.dxf.end.x, e.dxf.end.y)]
                out.append(_dxf_contour(e, points, _dxf_curve_path(e), layer_colors))
            elif t in ("LWPOLYLINE", "POLYLINE"):
                dx = getattr(e, "dxf", None)
                if t == "LWPOLYLINE":
                    records = list(getattr(
                        e, "get_points", lambda *_args, **_kwargs: [])("xyb"))
                    pts = [(p[0], p[1]) for p in records]
                    bulges = [p[2] if len(p) > 2 else 0.0 for p in records]
                else:
                    verts = list(getattr(e, "vertices", []))
                    pts = [(v.dxf.location.x, v.dxf.location.y) for v in verts]
                    bulges = [getattr(v.dxf, "bulge", 0.0) for v in verts]
                closed = getattr(e, "closed", False) or \
                    (dx is not None and dx.get("flags", 0) & 1)
                tilted_polyline = (
                    (t == "LWPOLYLINE" or
                     (t == "POLYLINE" and
                      not bool(getattr(e, "is_3d_polyline", False)))) and
                    not _dxf_xy_plane(e))
                if tilted_polyline:
                    warn.append(
                        f"DXF {t} is on a tilted plane; its source-local "
                        "XY coordinates are imported without the 3D plane transform.")
                if pts:
                    segments = len(pts) if closed else max(0, len(pts) - 1)
                    expanded: Contour = []
                    for i in range(segments):
                        j = (i + 1) % len(pts)
                        part = flatten_bulge(pts[i], pts[j], bulges[i], tol)
                        expanded.extend(part if not expanded else part[1:])
                    native = (None if tilted_polyline else
                              _dxf_polyline_curve_path(
                                  pts, bulges, closed, getattr(dx, "layer", "")))
                    if native is None and any(abs(float(value)) > 1e-12
                                               for value in bulges):
                        warn.append(
                            "DXF polyline bulge arcs could not be retained exactly; "
                            "imported as sampled points.")
                    out.append(_dxf_contour(e, expanded, native, layer_colors))
            elif t == "CIRCLE":
                c = e.dxf.center
                points = flatten_arc(c.x, c.y, e.dxf.radius, 0, 360, tol)
                native = _dxf_curve_path(e)
                if native is None:
                    if not _dxf_xy_plane(e):
                        warn.append(
                            "DXF CIRCLE is on a tilted plane; its source-local "
                            "XY coordinates are imported without the 3D plane transform.")
                    else:
                        warn.append("DXF CIRCLE could not be retained as an exact 2D curve; imported as points.")
                out.append(_dxf_contour(e, points, native, layer_colors))
            elif t == "ARC":
                c = e.dxf.center
                points = flatten_arc(c.x, c.y, e.dxf.radius,
                                     e.dxf.start_angle, e.dxf.end_angle, tol)
                native = _dxf_curve_path(e)
                if native is None:
                    if not _dxf_xy_plane(e):
                        warn.append(
                            "DXF ARC is on a tilted plane; its source-local XY "
                            "coordinates are imported without the 3D plane transform.")
                    else:
                        warn.append("DXF ARC could not be retained as an exact 2D curve; imported as points.")
                out.append(_dxf_contour(e, points, native, layer_colors))
            elif t in ("SPLINE", "ELLIPSE"):
                p = ezpath.make_path(e)
                points = [(v.x, v.y) for v in p.flattening(tol)]
                native = _dxf_curve_path(e)
                if native is None:
                    warn.append(
                        f"DXF {t} source curve could not be retained exactly; "
                        "imported as sampled points.")
                out.append(_dxf_contour(e, points, native, layer_colors))
            elif t == "INSERT":
                insert_layer = str(e.dxf.get("layer", "0"))
                insert_color = _dxf_color(e, layer_colors)
                for ve in getattr(e, "virtual_entities", lambda: [])():
                    sub, w = _dxf_entity(
                        ve, tol, layer_colors, insert_layer, insert_color)
                    out.extend(sub)
                    warn.extend(w)
            elif t in ("TEXT", "MTEXT"):
                warn.append(f"DXF {t} ignored -- explode text to geometry.")
            else:
                warn.append(f"DXF {t} entity ignored by the vector importer.")
        except Exception as exc:                      # keep importing
            warn.append(f"DXF {t} skipped: {exc}")

    out = [c for c in out if len(c) >= 2]
    # DXF coordinates are interpreted with the same user scale as their
    # sampled contours. Re-sample retained circular entities after sizing so
    # curve_tolerance remains a millimeter error even when the drawing is
    # enlarged during import.
    s._dxf_native_entries = [
        (index, contour.native_path)
        for index, contour in enumerate(out)
        if getattr(contour, "native_path", None) is not None]
    return out, warn


def _dxf_contour(e, points, native_path=None, layer_colors=None,
                 inherited_layer=None, inherited_color=None):
    from color_trace import ColoredContour
    layer = str(e.dxf.get("layer", ""))
    if layer == "0" and inherited_layer:
        layer = inherited_layer
    color = _dxf_color(e, layer_colors, inherited_color, layer)
    if native_path is not None and (
            native_path.layer != layer or native_path.color != color):
        native_path = replace(native_path, layer=layer, color=color)
    return ColoredContour(points, color, layer, native_path)


def _dxf_layer_colors(doc) -> dict:
    colors = {}
    for layer in doc.layers:
        try:
            name = str(layer.dxf.name)
            true_color = layer.dxf.get("true_color", None)
            if true_color is not None:
                value = int(true_color)
                if 0 <= value <= 0xFFFFFF:
                    colors[name] = f"#{(value >> 16) & 255:02x}{(value >> 8) & 255:02x}{value & 255:02x}"
                    continue
            aci = abs(int(layer.dxf.get("color", 7)))
            if 1 <= aci <= 255:
                from ezdxf.colors import aci2rgb
                red, green, blue = aci2rgb(aci)
                colors[name] = f"#{red:02x}{green:02x}{blue:02x}"
        except (TypeError, ValueError, OverflowError):
            continue
    return colors


def _dxf_color(e, layer_colors=None, inherited_color=None,
               effective_layer=None) -> str:
    """Read an entity's explicit DXF color when it has one."""
    try:
        true_color = e.dxf.get("true_color", None)
        if true_color is not None:
            value = int(true_color)
            if 0 <= value <= 0xFFFFFF:
                return f"#{(value >> 16) & 255:02x}{(value >> 8) & 255:02x}{value & 255:02x}"
        aci = int(e.dxf.get("color", 256))
        layer = effective_layer or str(e.dxf.get("layer", ""))
        if aci == 0:
            return inherited_color or (layer_colors or {}).get(layer, "")
        if aci == 256:
            return (layer_colors or {}).get(layer, "")
        if 1 <= aci <= 255:
            from ezdxf.colors import aci2rgb
            red, green, blue = aci2rgb(aci)
            return f"#{red:02x}{green:02x}{blue:02x}"
    except (TypeError, ValueError, OverflowError):
        pass
    return ""


def _dxf_xy_plane(e) -> bool:
    try:
        normal = tuple(e.dxf.get("extrusion", (0.0, 0.0, 1.0)))
        return (abs(normal[0]) <= 1e-9 and abs(normal[1]) <= 1e-9 and
                normal[2] >= 0.999999)
    except (AttributeError, TypeError, ValueError, IndexError):
        return True


def _dxf_polyline_curve_path(points, bulges, closed, layer=""):
    """Represent DXF polyline edges as exact lines and bulge arcs."""
    from curve_model import CircularArcCurve, CurvePath, LineCurve

    segments = []
    edge_count = len(points) if closed else max(0, len(points) - 1)
    for index in range(edge_count):
        start, end = points[index], points[(index + 1) % len(points)]
        bulge = float(bulges[index]) if index < len(bulges) else 0.0
        chord = math.dist(start, end)
        if abs(bulge) < 1e-12 or chord < 1e-12:
            if chord >= 1e-12:
                segments.append(LineCurve(start, end))
            continue
        sweep = 4.0 * math.atan(bulge)
        half = sweep / 2.0
        radius = abs(chord / (2.0 * math.sin(half)))
        dx, dy = (end[0] - start[0]) / chord, (end[1] - start[1]) / chord
        offset = chord / (2.0 * math.tan(half))
        center = ((start[0] + end[0]) / 2.0 - dy * offset,
                  (start[1] + end[1]) / 2.0 + dx * offset)
        angle = math.atan2(start[1] - center[1], start[0] - center[0])
        segments.append(CircularArcCurve(center, radius, angle, sweep))
    if not segments:
        return None
    try:
        return CurvePath(tuple(segments), closed=closed, layer=str(layer or ""))
    except (TypeError, ValueError):
        return None


def _dxf_curve_path(e):
    """Return an exact 2D source path for representable DXF entities."""
    from curve_model import (BSplineCurve, CircularArcCurve, CurvePath,
                             EllipticalArcCurve, LineCurve, curve_start,
                             curve_end)

    entity_type = e.dxftype()
    layer = str(getattr(e.dxf, "layer", ""))
    if entity_type == "LINE":
        return CurvePath((LineCurve((e.dxf.start.x, e.dxf.start.y),
                                    (e.dxf.end.x, e.dxf.end.y)),),
                         layer=layer)
    if entity_type == "CIRCLE":
        center = e.dxf.center
        normal = tuple(e.dxf.get("extrusion", (0.0, 0.0, 1.0)))
        if abs(normal[0]) > 1e-9 or abs(normal[1]) > 1e-9 or normal[2] < 0.999999:
            return None
        radius = float(e.dxf.radius)
        if radius <= 0:
            return None
        curve = CircularArcCurve((center.x, center.y), radius, 0.0,
                                 2.0 * math.pi)
        return CurvePath((curve,), closed=True, layer=layer)
    if entity_type == "ARC":
        center = e.dxf.center
        normal = tuple(e.dxf.get("extrusion", (0.0, 0.0, 1.0)))
        if abs(normal[0]) > 1e-9 or abs(normal[1]) > 1e-9 or normal[2] < 0.999999:
            return None
        radius = float(e.dxf.radius)
        start = math.radians(float(e.dxf.start_angle))
        sweep = math.radians((float(e.dxf.end_angle) -
                              float(e.dxf.start_angle)) % 360.0)
        if radius <= 0 or sweep <= 1e-12:
            return None
        curve = CircularArcCurve((center.x, center.y), radius, start, sweep)
        return CurvePath((curve,), closed=False, layer=layer)
    if entity_type == "ELLIPSE":
        center = e.dxf.center
        normal = tuple(e.dxf.get("extrusion", (0.0, 0.0, 1.0)))
        if abs(normal[0]) > 1e-9 or abs(normal[1]) > 1e-9 or normal[2] < 0.999999:
            return None
        major = e.dxf.major_axis
        radius_x = math.hypot(major.x, major.y)
        ratio = float(e.dxf.ratio)
        if radius_x <= 0 or abs(ratio) <= 1e-12:
            return None
        direction = 1.0 if ratio > 0 else -1.0
        start = float(e.dxf.start_param) * direction
        sweep = (float(e.dxf.end_param) - float(e.dxf.start_param)) * direction
        if abs(sweep) <= 1e-12:
            return None
        curve = EllipticalArcCurve(
            (center.x, center.y), radius_x, radius_x * abs(ratio),
            math.degrees(math.atan2(major.y, major.x)), start, sweep)
        closed = abs(abs(sweep) - 2.0 * math.pi) <= 1e-8
        try:
            return CurvePath((curve,), closed=closed, layer=layer)
        except ValueError:
            return None
    if entity_type == "SPLINE":
        try:
            normal = tuple(e.dxf.get("extrusion", (0.0, 0.0, 1.0)))
            if (abs(normal[0]) > 1e-9 or abs(normal[1]) > 1e-9 or
                    normal[2] < 0.999999):
                return None
            controls = tuple((point.x, point.y) for point in e.control_points)
            knots = tuple(float(value) for value in e.knots)
            weights = tuple(float(value) for value in e.weights)
            if not controls or not knots:
                return None
            curve = BSplineCurve(int(e.dxf.degree), knots, controls, weights)
            closed = bool(getattr(e, "closed", False))
            if closed and math.dist(curve_start(curve), curve_end(curve)) > 1e-7:
                return None
            return CurvePath((curve,), closed=closed, layer=layer)
        except (AttributeError, TypeError, ValueError, OverflowError):
            return None
    return None


def _dxf_entity(e, tol: float, layer_colors=None, inherited_layer=None,
                inherited_color=None) -> Tuple[List[Contour], List[str]]:
    """Single-entity fallback used when expanding INSERTs."""
    from ezdxf import path as ezpath
    t = e.dxftype()
    try:
        if t == "INSERT":
            contours, warnings = [], []
            insert_layer = str(e.dxf.get("layer", "0"))
            if insert_layer == "0" and inherited_layer:
                insert_layer = inherited_layer
            insert_color = _dxf_color(
                e, layer_colors, inherited_color, insert_layer)
            for virtual_entity in getattr(e, "virtual_entities", lambda: [])():
                sub, notes = _dxf_entity(
                    virtual_entity, tol, layer_colors,
                    insert_layer, insert_color)
                contours.extend(sub)
                warnings.extend(notes)
            return contours, warnings
        if t == "LINE":
            points = [(e.dxf.start.x, e.dxf.start.y),
                      (e.dxf.end.x, e.dxf.end.y)]
            return [_dxf_contour(e, points, _dxf_curve_path(e), layer_colors,
                                 inherited_layer, inherited_color)], []
        if t in ("LWPOLYLINE", "POLYLINE"):
            if t == "LWPOLYLINE":
                records = list(getattr(
                    e, "get_points", lambda *_a, **_k: [])("xyb"))
                points = [(p[0], p[1]) for p in records]
                bulges = [p[2] if len(p) > 2 else 0.0 for p in records]
            else:
                vertices = list(getattr(e, "vertices", []))
                points = [(v.dxf.location.x, v.dxf.location.y) for v in vertices]
                bulges = [getattr(v.dxf, "bulge", 0.0) for v in vertices]
            closed = bool(getattr(e, "closed", False) or
                          (getattr(e, "dxf", None) is not None and
                           e.dxf.get("flags", 0) & 1))
            notes = []
            tilted_polyline = (
                (t == "LWPOLYLINE" or
                 (t == "POLYLINE" and
                  not bool(getattr(e, "is_3d_polyline", False)))) and
                not _dxf_xy_plane(e))
            if tilted_polyline:
                notes.append(
                    f"DXF block {t} is on a tilted plane; its source-local "
                    "XY coordinates are imported without the 3D plane transform.")
            edge_count = len(points) if closed else max(0, len(points) - 1)
            expanded: Contour = []
            for index in range(edge_count):
                part = flatten_bulge(points[index], points[(index + 1) % len(points)],
                                     bulges[index], tol)
                expanded.extend(part if not expanded else part[1:])
            native = (None if tilted_polyline else
                      _dxf_polyline_curve_path(
                          points, bulges, closed, getattr(e.dxf, "layer", "")))
            if native is None and any(abs(float(value)) > 1e-12
                                      for value in bulges):
                notes.append(
                    "DXF block polyline bulge arcs could not be retained exactly; "
                    "imported as sampled points.")
            return [_dxf_contour(e, expanded, native, layer_colors,
                                 inherited_layer, inherited_color)], notes
        if t in ("ARC", "CIRCLE"):
            c = e.dxf.center
            if t == "CIRCLE":
                points = flatten_arc(c.x, c.y, e.dxf.radius, 0, 360, tol)
            else:
                points = flatten_arc(c.x, c.y, e.dxf.radius,
                                     e.dxf.start_angle, e.dxf.end_angle, tol)
            native = _dxf_curve_path(e)
            if native is not None:
                notes = []
            elif not _dxf_xy_plane(e):
                notes = [
                    f"DXF block {t} is on a tilted plane; its source-local XY "
                    "coordinates are imported without the 3D plane transform."]
            else:
                notes = [f"DXF {t} could not be retained as an exact 2D curve; imported as points."]
            return [_dxf_contour(e, points, native, layer_colors,
                                 inherited_layer, inherited_color)], notes
        p = ezpath.make_path(e)
        points = [(v.x, v.y) for v in p.flattening(tol)]
        native = _dxf_curve_path(e)
        notes = ([] if native is not None else
                 [f"DXF {t} source curve could not be retained exactly; "
                  "imported as sampled points."])
        return [_dxf_contour(e, points, native, layer_colors,
                             inherited_layer, inherited_color)], notes
    except Exception as exc:
        return [], [f"DXF {t} skipped: {exc}"]


def read_pdf_like(path: Path, s: ImportSettings) -> Tuple[List[Contour], List[str]]:
    """PDF / EPS / AI vector extraction via PyMuPDF.

    Modern .ai files are PDF-compatible so the same reader handles them.
    Legacy (pre-CS) .ai is genuinely PostScript and will not open -- the
    caller surfaces that as a clear error rather than silently producing
    nothing.
    """
    import fitz  # PyMuPDF

    warn: List[str] = []
    doc = fitz.open(str(path))
    if doc.page_count == 0:
        return [], ["document has no pages"]
    page = doc.load_page(0)
    s._file_bounds=(0.0, 0.0, page.rect.width*MM_PER_PT, page.rect.height*MM_PER_PT)
    if doc.page_count > 1:
        warn.append(f"{doc.page_count} pages found -- importing page 1 only.")
    if page.get_text("text").strip():
        warn.append("PDF text is not converted to geometry; outline text before importing.")
    if page.get_images(full=True):
        warn.append("Embedded PDF images are not traced during vector import.")

    from color_trace import ColoredContour
    from curve_model import CubicBezierCurve, CurvePath, LineCurve
    from svg_native import transform_path
    out: List[Contour] = []
    native_out = []
    tol = s.curve_tolerance / MM_PER_PT     # work in points, convert later

    def rgb_hex(value) -> str:
        if not isinstance(value, (tuple, list)) or len(value) < 3:
            return ""
        channels = [max(0, min(255, int(round(float(v) * 255.0))))
                    for v in value[:3]]
        return "#" + "".join(f"{v:02x}" for v in channels)

    def append_path(points, segments, closed, color):
        if len(points) < 2 or not segments:
            return
        path = CurvePath(tuple(segments), closed=closed, color=color)
        scaled = transform_path(path, (MM_PER_PT, 0.0, 0.0, MM_PER_PT,
                                       0.0, 0.0))
        contour = [(x * MM_PER_PT, y * MM_PER_PT) for x, y in points]
        index = len(out)
        out.append(ColoredContour(contour, color))
        native_out.append((index, scaled))

    for dr in page.get_drawings():
        cur: Contour = []
        segments = []
        color = rgb_hex(dr.get("color")) or rgb_hex(dr.get("fill"))

        def flush(closed=False):
            nonlocal cur, segments
            if len(cur) >= 2 and segments:
                if closed and math.dist(cur[0], cur[-1]) > 1e-9:
                    segments.append(LineCurve(cur[-1], cur[0]))
                    cur.append(cur[0])
                append_path(cur, segments, closed, color)
            cur, segments = [], []

        for it in dr["items"]:
            kind = it[0]
            if kind == "l":
                a, b = it[1], it[2]
                start, end = (a.x, a.y), (b.x, b.y)
                if cur and math.dist(cur[-1], start) > 1e-9:
                    flush()
                if not cur:
                    cur = [start]
                cur.append((b.x, b.y))
                segments.append(LineCurve(start, end))
            elif kind == "c":
                a, b, c, d = it[1], it[2], it[3], it[4]
                p0, p1, p2, p3 = ((a.x, a.y), (b.x, b.y),
                                  (c.x, c.y), (d.x, d.y))
                if cur and math.dist(cur[-1], p0) > 1e-9:
                    flush()
                if not cur:
                    cur = [p0]
                cur += flatten_cubic(p0, p1, p2, p3, tol)
                segments.append(CubicBezierCurve((p0, p1, p2, p3)))
            elif kind == "re":
                r = it[1]
                flush()
                points = [(r.x0, r.y0), (r.x1, r.y0),
                          (r.x1, r.y1), (r.x0, r.y1), (r.x0, r.y0)]
                append_path(points,
                            [LineCurve(a, b) for a, b in zip(points, points[1:])],
                            True, color)
            elif kind == "qu":
                q = it[1]
                flush()
                points = [(q.ul.x, q.ul.y), (q.ur.x, q.ur.y),
                          (q.lr.x, q.lr.y), (q.ll.x, q.ll.y),
                          (q.ul.x, q.ul.y)]
                append_path(points,
                            [LineCurve(a, b) for a, b in zip(points, points[1:])],
                            True, color)
            else:
                flush()
                warn.append(f"PDF drawing item {kind!r} skipped.")
        flush(bool(dr.get("closePath", False)))
    doc.close()
    s._native_curve_paths = native_out
    return [c for c in out if len(c) >= 2], warn


def _ghostscript_executable() -> Optional[str]:
    """Find Ghostscript, including standard Windows install folders."""
    for name in ("gswin64c.exe", "gswin32c.exe", "gs"):
        found = shutil.which(name)
        if found:
            return found
    if os.name == "nt":
        roots = (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"))
        for root in filter(None, roots):
            base = Path(root) / "gs"
            if base.is_dir():
                for executable in ("gswin64c.exe", "gswin32c.exe"):
                    candidates = sorted(base.glob(f"gs*/bin/{executable}"), reverse=True)
                    if candidates:
                        return str(candidates[0])
    return None


def read_eps(path: Path, s: ImportSettings) -> Tuple[List[Contour], List[str]]:
    """Convert PostScript EPS to a temporary vector PDF, then extract it."""
    ghostscript = _ghostscript_executable()
    if ghostscript is None:
        raise RuntimeError(
            "EPS is PostScript and cannot be opened directly by this reader. "
            "Install Ghostscript and restart Vector2KRL, or export the EPS as PDF or SVG.")
    with tempfile.TemporaryDirectory(prefix="vector2krl_eps_") as temp_dir:
        pdf_path = Path(temp_dir) / "converted.pdf"
        command = [
            ghostscript, "-dSAFER", "-dBATCH", "-dNOPAUSE", "-sDEVICE=pdfwrite",
            "-dEPSCrop", f"-sOutputFile={pdf_path}", "-f", str(path),
        ]
        try:
            completed = subprocess.run(command, capture_output=True, text=True,
                                       timeout=120, check=False)
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("Ghostscript timed out while converting the EPS file.") from exc
        if completed.returncode != 0 or not pdf_path.is_file():
            detail = (completed.stderr or completed.stdout or "").strip().splitlines()
            message = "Ghostscript could not convert this EPS file."
            if detail:
                message += "\n" + "\n".join(detail[-5:])
            raise RuntimeError(message)
        contours, warnings = read_pdf_like(pdf_path, s)
        warnings.insert(0, "EPS converted to vector PDF with Ghostscript for import.")
        return contours, warnings


READERS: Dict[str, Callable[[Path, ImportSettings],
                            Tuple[List[Contour], List[str]]]] = {
    ".svg": read_svg,
    ".dxf": read_dxf,
    ".pdf": read_pdf_like,
    ".eps": read_eps,
    ".ai": read_pdf_like,
}


# ===================================================================== #
# Shared normalization pipeline                                         #
# ===================================================================== #
from image_trace import RASTER_EXTENSIONS, read_image
READERS.update({ext: read_image for ext in RASTER_EXTENSIONS})

def import_file(path_like, settings: Optional[ImportSettings] = None) -> ImportResult:
    """Backward-compatible entry point for older callers expecting import_file()."""
    return load(path_like, settings)


def load(path_like, settings: Optional[ImportSettings] = None) -> ImportResult:
    """Read any supported vector file and normalize it into machine space."""
    s = settings or ImportSettings()
    if s.fit_to is not None:
        _validate_fit_box(s.fit_to, s.margin)
    p = Path(path_like)
    ext = p.suffix.lower()

    if ext not in READERS:
        raise ValueError(f"unsupported format '{ext}'; "
                         f"supported: {sorted(READERS)}")
    caps = capabilities()
    if not caps.get(ext, False):
        if ext == ".eps" and _ghostscript_executable() is None:
            raise RuntimeError(
                "EPS import needs Ghostscript to convert PostScript into vector PDF. "
                "Install Ghostscript and restart the app, or export this file as PDF or SVG.")
        need = {**{e: "Pillow, numpy, scipy, scikit-image" for e in RASTER_EXTENSIONS}, ".dxf": "ezdxf", ".pdf": "PyMuPDF",
                ".eps": "PyMuPDF and Ghostscript", ".ai": "PyMuPDF"}[ext]
        raise RuntimeError(f"reading {ext} requires {need}; install it first")

    s._pixel_transform=()
    s._native_curve_paths=[]
    s._dxf_native_entries=[]
    s._native_svg_scale=1.0
    s._dxf_unit_scale=1.0
    s._raster_fit_bounds=None
    s._file_bounds=None
    contours, warn = READERS[ext](p, s)
    reference_bounds=(getattr(s,"_raster_fit_bounds",None) or getattr(s,"_file_bounds",None))
    transform=getattr(s,"_pixel_transform",())
    pixel_matrix=affine_matrix(transform) if transform else None
    res = ImportResult(source=str(p), fmt=ext, warnings=list(warn))
    if ext in (".svg", ".pdf", ".eps", ".ai"):
        native_entries = list(getattr(s, "_native_curve_paths", ()))
    elif ext == ".dxf":
        native_entries = list(getattr(s, "_dxf_native_entries", ()))
    else:
        native_entries = []
    native_scale = getattr(s, "_native_svg_scale", 1.0) if ext == ".svg" else 1.0
    dxf_scale = getattr(s, "_dxf_unit_scale", 1.0) if ext == ".dxf" else 1.0
    native_scale = native_scale * dxf_scale
    native_matrix = (native_scale, 0.0, 0.0,
                     native_scale, 0.0, 0.0)
    metadata=[(getattr(c,"color",""),getattr(c,"layer","")) for c in contours]
    res.raw_point_count = sum(len(c) for c in contours)

    if not contours:
        res.warnings.append("no vector geometry found "
                            "(is the artwork text or a raster image?)")
        return res

    if dxf_scale != 1.0:
        contours = [[(x * dxf_scale, y * dxf_scale) for x, y in c]
                    for c in contours]

    if s.flip_y:
        y1 = (reference_bounds[3] if reference_bounds is not None
              else bounds_of(contours)[3])
        flip_matrix=(1.0,0.0,0.0,-1.0,0.0,y1)
        contours = [[apply_affine(flip_matrix, point) for point in c]
                    for c in contours]
        if reference_bounds is not None:
            reference_bounds=_transform_bounds(reference_bounds,flip_matrix)
        if native_entries:
            native_matrix = compose_affine(flip_matrix, native_matrix)
        if pixel_matrix:
            pixel_matrix=compose_affine(flip_matrix,pixel_matrix)

    if s.unit_scale != 1.0:
        k = s.unit_scale
        scale_matrix=(k,0.0,0.0,k,0.0,0.0)
        contours = [[apply_affine(scale_matrix, point) for point in c]
                    for c in contours]
        if reference_bounds is not None:
            reference_bounds=_transform_bounds(reference_bounds,scale_matrix)
        if native_entries:
            native_matrix = compose_affine(scale_matrix,native_matrix)
        if pixel_matrix:
            pixel_matrix=compose_affine(scale_matrix,pixel_matrix)

    rotation = float(s.rotation_deg)
    if not math.isfinite(rotation):
        raise ValueError("Artwork rotation must be finite")
    if s.mirror_x or s.mirror_y or abs(rotation) > 1e-12:
        x0,y0,x1,y1=(reference_bounds if reference_bounds is not None
                     else bounds_of(contours))
        cx,cy=(x0+x1)/2.0,(y0+y1)/2.0
        angle=math.radians(rotation)
        cosine,sine=math.cos(angle),math.sin(angle)
        mirror_x=-1.0 if s.mirror_x else 1.0
        mirror_y=-1.0 if s.mirror_y else 1.0
        orientation=(cosine*mirror_x,sine*mirror_x,
                     -sine*mirror_y,cosine*mirror_y,0.0,0.0)
        a,b,c,d,_,_=orientation
        orientation=(a,b,c,d,cx-a*cx-c*cy,cy-b*cx-d*cy)
        contours = [[apply_affine(orientation, point) for point in contour]
                    for contour in contours]
        if reference_bounds is not None:
            reference_bounds=_transform_bounds(reference_bounds,orientation)
        if native_entries:
            native_matrix=compose_affine(orientation,native_matrix)
        if pixel_matrix:
            pixel_matrix=compose_affine(orientation,pixel_matrix)

    fit_scale = 1.0
    if s.fit_to:
        x0, y0, x1, y1=(reference_bounds if reference_bounds is not None and (s.fit_reference == "File frame" or (s.fit_reference == "Legacy" and ext in RASTER_EXTENSIONS))
                        else bounds_of(contours))
        if x1 > x0 and y1 > y0:
            fit_scale = min((s.fit_to[0] - 2 * s.margin) / (x1 - x0),
                            (s.fit_to[1] - 2 * s.margin) / (y1 - y0))
            fit_matrix=(fit_scale,0.0,0.0,fit_scale,
                        -x0*fit_scale,-y0*fit_scale)
            contours=[[apply_affine(fit_matrix,point) for point in c]
                      for c in contours]
            if reference_bounds is not None:
                reference_bounds=_transform_bounds(reference_bounds,fit_matrix)
            if native_entries:
                native_matrix = compose_affine(fit_matrix,native_matrix)
            if pixel_matrix:
                pixel_matrix=compose_affine(fit_matrix,pixel_matrix)
    if (ext == ".dxf" and fit_scale > 1.0000001 and
            any("imported as sampled points" in message
                for message in res.warnings)):
        res.warnings.append(
            "Fit-to-box enlarged DXF fallback geometry that had already been "
            "flattened; its chord error may exceed the requested tolerance.")

    if native_entries:
        # Re-sample retained source curves in normalized millimeters. Source
        # transforms, unit_scale, and fit_to can enlarge an outline after the
        # reader's initial flattening and magnify its chord error.
        from color_trace import ColoredContour
        from svg_native import transform_path
        native_before_origin = {
            index: transform_path(path, native_matrix)
            for index, path in native_entries
            if 0 <= index < len(contours)}
        for index, path in native_before_origin.items():
            source = contours[index]
            sampled = _sample_import_path(path, s.curve_tolerance)
            contours[index] = ColoredContour(
                sampled, getattr(source, "color", ""),
                getattr(source, "layer", ""), getattr(source, "native_path", None))
        res.raw_point_count = sum(len(c) for c in contours)

    if contours:
        res.unplaced_artwork_bounds=bounds_of(contours)
        res.unplaced_file_bounds=(reference_bounds if reference_bounds is not None else res.unplaced_artwork_bounds)
        res.unplaced_bounds=(res.unplaced_file_bounds if (s.origin_reference == "File frame" or (s.origin_reference == "Legacy" and ext in RASTER_EXTENSIONS)) else res.unplaced_artwork_bounds)
        dx,dy=origin_translation(res.unplaced_bounds,s.origin_anchor,s.origin_offset,s.origin_point)
        res.placement_shift=(dx,dy)
        if dx or dy:
            shift_matrix=(1.0,0.0,0.0,1.0,dx,dy)
            contours=[[apply_affine(shift_matrix,point) for point in c]
                      for c in contours]
            if native_entries:
                native_matrix = compose_affine(shift_matrix,native_matrix)
            if pixel_matrix:
                pixel_matrix=compose_affine(shift_matrix,pixel_matrix)

    kept_indices = [index for index, c in enumerate(contours)
                    if contour_length(c) >= s.min_contour_length]
    filtered_count = len(contours) - len(kept_indices)
    if filtered_count:
        res.warnings.append(
            f"Import contour-length filter removed {filtered_count} contour(s) "
            f"shorter than {s.min_contour_length:g} mm.")
    kept=[(contours[index], metadata[index]) for index in kept_indices]
    contours=[c for c,m in kept]
    metadata=[m for c,m in kept]
    # ``contours`` are already normalized above. Apply the same normalization
    # matrix to source curves and retain only paths whose corresponding
    # sampled contour survived the importer length filter.
    native_by_index = {}
    if native_entries:
        from svg_native import transform_path
        native_by_index = {original_index: transform_path(path, native_matrix)
                           for original_index, path in native_entries
                           if original_index in kept_indices}
    if ext == ".dxf":
        indexed_paths = {i: native_by_index[original] for i, original in enumerate(kept_indices)
                         if original in native_by_index}
        before = len(contours)
        contours, metadata, native_by_index = _join_dxf_contours(contours, metadata, indexed_paths)
        kept_indices = list(range(len(contours)))
        if len(contours) < before:
            res.warnings.append(
                f"Joined {before} DXF entities into {len(contours)} contours at "
                "matching endpoints (maximum gap 0.01 mm).")
    if ext == ".svg":
        merge_delta_e = float(s.svg_color_merge_delta_e)
        if not math.isfinite(merge_delta_e) or merge_delta_e < 0:
            raise ValueError("SVG color merge ΔE must be finite and nonnegative")
    else:
        merge_delta_e = 0.0
    if ext == ".svg" and merge_delta_e > 0:
        palette_mapping, palette_warnings = _merge_svg_palette(
            contours, metadata, merge_delta_e,
            s.close_tolerance)
        if palette_mapping:
            metadata = [
                (palette_mapping.get((layer, color.lower()), color), layer)
                for color, layer in metadata]
            native_by_index = {
                index: replace(
                    path,
                    color=palette_mapping.get((path.layer, path.color.lower()),
                                              path.color))
                for index, path in native_by_index.items()}
        res.warnings.extend(palette_warnings)
    snapped_indices = {
        index for index, c in enumerate(contours)
        if len(c) > 2 and 0 < math.dist(c[0], c[-1]) <= s.close_tolerance}
    snapped_gaps = [math.dist(contours[index][0], contours[index][-1])
                    for index in snapped_indices]
    if snapped_indices:
        res.warnings.append(
            f"Loop-close tolerance changed {len(snapped_indices)} contour(s); "
            f"largest gap snapped was {max(snapped_gaps):g} mm. Exact source "
            "curves for those contours were discarded to match the edit.")
        for index in snapped_indices:
            native_by_index.pop(kept_indices[index], None)
    contours = [_snap_closed(c, s.close_tolerance) for c in contours]

    if s.optimize_order and not any(m[0] for m in metadata):
        order = _order_contour_indices(contours)
        for contour_index, reverse in order:
            original_index = kept_indices[contour_index]
            if reverse and original_index in native_by_index:
                native_by_index[original_index] = _reverse_import_path(
                    native_by_index[original_index])
        contours = [list(reversed(contours[index])) if reverse else contours[index]
                    for index, reverse in order]
        metadata = [metadata[index] for index, _reverse in order]
        kept_indices = [kept_indices[index] for index, _reverse in order]

    from color_trace import ColoredContour
    res.native_paths = [native_by_index[index] for index in kept_indices
                        if index in native_by_index]
    res.contours = [ColoredContour(c, *m, native_by_index.get(original_index))
                    for original_index, c, m in zip(kept_indices, contours, metadata)]
    res.pixel_transform=pack_pixel_transform(pixel_matrix) if pixel_matrix else ()
    if (ext in RASTER_EXTENSIONS and
            s.image_mode in ("Color layers","Color centerlines") and
            s.image_include_colors.strip()):
        chosen={v.strip().lower() for v in s.image_include_colors.split(',')}
        before = len(res.contours)
        res.contours=[c for c in res.contours if c.color in chosen]
        if len(res.contours) < before:
            res.warnings.append(
                f"Raster color selection excluded {before - len(res.contours)} "
                "contour(s); only the selected colors remain imported.")
        if not res.contours:res.warnings.append("No contours match selected hex colors")
    return res


def origin_translation(bounds, anchor, offset, point=(0.0, 0.0)):
    """Translation that puts a chosen bounding-box anchor at ``offset``."""
    if anchor == "Keep file origin":
        return (0.0,0.0)
    if anchor == "Selected point":
        return (offset[0] - point[0], offset[1] - point[1])
    x0,y0,x1,y1=bounds
    anchors={
        "Bottom left":(x0,y0),"Bottom center":((x0+x1)/2,y0),
        "Bottom right":(x1,y0),"Center left":(x0,(y0+y1)/2),
        "Center":((x0+x1)/2,(y0+y1)/2),
        "Center right":(x1,(y0+y1)/2),"Top left":(x0,y1),
        "Top center":((x0+x1)/2,y1),"Top right":(x1,y1)}
    ax,ay=anchors[anchor]
    return (offset[0]-ax,offset[1]-ay)


def _fit(contours: List[Contour], s: ImportSettings) -> List[Contour]:
    assert s.fit_to
    _validate_fit_box(s.fit_to, s.margin)
    tw, th = s.fit_to
    x0, y0, x1, y1 = bounds_of(contours)
    w, h = x1 - x0, y1 - y0
    if w <= 0 or h <= 0:
        return contours
    k = min((tw - 2 * s.margin) / w, (th - 2 * s.margin) / h)
    return [[((x - x0) * k, (y - y0) * k) for x, y in c] for c in contours]


def _transform_bounds(bounds: Tuple[float, float, float, float], matrix
                      ) -> Tuple[float, float, float, float]:
    x0,y0,x1,y1=bounds
    corners=[apply_affine(matrix,p) for p in
             ((x0,y0),(x0,y1),(x1,y0),(x1,y1))]
    return bounds_of([corners])


def _validate_fit_box(fit_to: Tuple[float, float], margin: float) -> None:
    """Reject fit boxes whose inset leaves no positive drawable area."""
    try:
        width, height = (float(value) for value in fit_to)
        inset = float(margin)
    except (TypeError, ValueError) as exc:
        raise ValueError("Fit width, height and margin must be finite numbers") from exc
    if not all(math.isfinite(value) for value in (width, height, inset)):
        raise ValueError("Fit width, height and margin must be finite numbers")
    if width <= 0 or height <= 0 or inset < 0:
        raise ValueError("Fit width and height must be positive; margin cannot be negative")
    if width - 2 * inset <= 0 or height - 2 * inset <= 0:
        raise ValueError("Fit margin must leave positive usable width and height")


def _snap_closed(c: Contour, tol: float) -> Contour:
    if len(c) > 2 and 0 < math.dist(c[0], c[-1]) <= tol:
        return c[:-1] + [c[0]]
    return c


def transform_preview_contours(contours: Sequence[Contour],
                               settings: ImportSettings,
                               source_scale: float = 1.0,
                               apply_import_filters: bool = True) -> List[Contour]:
    """Apply import-stage placement and orientation without tracing or fitting.

    Used by the staged-source preview so setup changes are visible before the
    full import workflow runs. Geometry fitting is deliberately not part of
    this transform.
    """
    transformed = [[(float(x) * source_scale, float(y) * source_scale)
                    for x, y in contour] for contour in contours]
    if not transformed:
        return []

    if settings.flip_y:
        _, _, _, y1 = bounds_of(transformed)
        flip = (1.0, 0.0, 0.0, -1.0, 0.0, y1)
        transformed = [[apply_affine(flip, point) for point in contour]
                       for contour in transformed]

    if settings.unit_scale != 1.0:
        scale = settings.unit_scale
        matrix = (scale, 0.0, 0.0, scale, 0.0, 0.0)
        transformed = [[apply_affine(matrix, point) for point in contour]
                       for contour in transformed]

    rotation = float(settings.rotation_deg)
    if not math.isfinite(rotation):
        raise ValueError("Artwork rotation must be finite")
    if settings.mirror_x or settings.mirror_y or abs(rotation) > 1e-12:
        x0, y0, x1, y1 = bounds_of(transformed)
        cx, cy = (x0 + x1) / 2.0, (y0 + y1) / 2.0
        angle = math.radians(rotation)
        cosine, sine = math.cos(angle), math.sin(angle)
        mirror_x = -1.0 if settings.mirror_x else 1.0
        mirror_y = -1.0 if settings.mirror_y else 1.0
        orientation = (cosine * mirror_x, sine * mirror_x,
                       -sine * mirror_y, cosine * mirror_y, 0.0, 0.0)
        a, b, c, d, _, _ = orientation
        orientation = (a, b, c, d,
                       cx - a * cx - c * cy,
                       cy - b * cx - d * cy)
        transformed = [[apply_affine(orientation, point) for point in contour]
                       for contour in transformed]

    if settings.fit_to:
        transformed = _fit(transformed, settings)

    x0, y0, x1, y1 = bounds_of(transformed)
    dx, dy = origin_translation((x0, y0, x1, y1), settings.origin_anchor,
                                settings.origin_offset, settings.origin_point)
    if dx or dy:
        shift = (1.0, 0.0, 0.0, 1.0, dx, dy)
        transformed = [[apply_affine(shift, point) for point in contour]
                       for contour in transformed]

    if apply_import_filters:
        transformed = [contour for contour in transformed
                       if contour_length(contour) >= settings.min_contour_length]
        transformed = [_snap_closed(contour, settings.close_tolerance)
                       for contour in transformed]
    return transformed
