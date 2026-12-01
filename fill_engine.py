"""Even-odd hatch filling for closed or endpoint-connected 2D contours."""
from __future__ import annotations
import math
from typing import List, Sequence, Tuple
from geometry_engine import ContourInfo, polyline_length
from primitive_fitting import fit_primitives
from reconstruction import primitive_points

Point2 = Tuple[float, float]


def _dedupe(points: Sequence[Point2], tolerance: float = 1e-10) -> List[Point2]:
    out: List[Point2] = []
    for x, y in points:
        p = (float(x), float(y))
        if not out or math.dist(out[-1], p) > tolerance:
            out.append(p)
    return out


def _polygon(points: Sequence[Point2]) -> List[Point2]:
    out = _dedupe(points)
    if len(out) > 1 and math.dist(out[0], out[-1]) <= 1e-9:
        out.pop()
    return out


def _closed_rings(contours: Sequence[ContourInfo], tolerance_mm: float) -> List[List[Point2]]:
    """Return explicit closed contours plus loops stitched from open fragments."""
    tol = max(1e-9, float(tolerance_mm))
    rings: List[List[Point2]] = []
    fragments: List[List[Point2]] = []
    for contour in contours:
        pts = _dedupe(primitive_points(contour.primitives,0.005) if contour.primitives else contour.points)
        if len(pts) < 2:
            continue
        if contour.closed or math.dist(pts[0], pts[-1]) <= tol:
            ring = _polygon(pts)
            if len(ring) >= 3:
                rings.append(ring)
        else:
            fragments.append(pts)

    while fragments:
        chain = fragments.pop(0)
        while fragments and math.dist(chain[0], chain[-1]) > tol:
            match = None
            for i, frag in enumerate(fragments):
                if math.dist(chain[-1], frag[0]) <= tol:
                    match = (i, frag[1:], False); break
                if math.dist(chain[-1], frag[-1]) <= tol:
                    match = (i, list(reversed(frag[:-1])), False); break
                if math.dist(chain[0], frag[-1]) <= tol:
                    match = (i, frag[:-1], True); break
                if math.dist(chain[0], frag[0]) <= tol:
                    match = (i, list(reversed(frag[1:])), True); break
            if match is None:
                break
            i, addition, prepend = match
            fragments.pop(i)
            chain = addition + chain if prepend else chain + addition
        if len(chain) >= 4 and math.dist(chain[0], chain[-1]) <= tol:
            ring = _polygon(chain)
            if len(ring) >= 3:
                rings.append(ring)
    return rings


def hatch_fill(contours: Sequence[ContourInfo], spacing_mm: float = 2.0,
               angle_deg: float = 0.0, inset_mm: float = 0.0,
               crosshatch: bool = False, alternate: bool = True,
               min_segment_mm: float = 0.5,
               fit_tolerance_mm: float = 0.05,
               join_tolerance_mm: float = 0.05) -> List[ContourInfo]:
    """Create open hatch strokes with a compound even-odd fill rule.

    Visual boundaries split into multiple endpoint-connected contours are
    stitched before filling. Nested rings remain holes.
    """
    spacing = float(spacing_mm)
    angle_value = float(angle_deg)
    if not math.isfinite(spacing) or spacing <= 0:
        raise ValueError("Fill line spacing must be greater than zero.")
    if not math.isfinite(angle_value):
        raise ValueError("Fill angle must be a finite number.")
    inset = max(0.0, float(inset_mm))
    minimum = max(0.0, float(min_segment_mm))
    rings = _closed_rings(contours, join_tolerance_mm)
    if not rings:
        return []

    result: List[ContourInfo] = []
    angles = [angle_value] + ([angle_value + 90.0] if crosshatch else [])
    for pass_no, angle in enumerate(angles, 1):
        a = math.radians(angle)
        ca, sa = math.cos(a), math.sin(a)
        def rot(p: Point2) -> Point2:
            return (p[0]*ca + p[1]*sa, -p[0]*sa + p[1]*ca)
        def inv(p: Point2) -> Point2:
            return (p[0]*ca - p[1]*sa, p[0]*sa + p[1]*ca)
        rotated = [[rot(p) for p in ring] for ring in rings]
        ys = [p[1] for ring in rotated for p in ring]
        y, ymax, row = min(ys) + spacing*0.5, max(ys), 0
        while y <= ymax + 1e-9:
            xs: List[float] = []
            for ring in rotated:
                for p, q in zip(ring, ring[1:] + ring[:1]):
                    if (p[1] <= y < q[1]) or (q[1] <= y < p[1]):
                        xs.append(p[0] + (y-p[1])*(q[0]-p[0])/(q[1]-p[1]))
            xs.sort()
            for i in range(0, len(xs)-1, 2):
                x0, x1 = xs[i] + inset, xs[i+1] - inset
                if x1 - x0 < minimum:
                    continue
                p0, p1 = inv((x0, y)), inv((x1, y))
                if alternate and row % 2:
                    p0, p1 = p1, p0
                pts = [p0, p1]
                result.append(ContourInfo(
                    index=len(result), points=pts, closed=False,
                    length_mm=polyline_length(pts), area_mm2=0.0,
                    original_point_count=2, arcs=[], corner_points=[],
                    primitives=fit_primitives(pts, tolerance=fit_tolerance_mm),
                    error_budget_mm=fit_tolerance_mm,
                    layer=f"FILL_{pass_no}", color="", is_hatch_fill=True))
            y += spacing
            row += 1
    return result


__all__ = ["hatch_fill"]
