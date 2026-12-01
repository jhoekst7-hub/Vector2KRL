"""Geometry engine -- everything between "points came out of a file" and
"points are ready to become motion".

This module has no knowledge of file formats and no knowledge of robots. It
takes polylines in millimetres and returns better polylines in millimetres,
plus a report describing what it changed and why.

Pipeline order matters and is not arbitrary
-------------------------------------------
1. ``clean``      drop NaNs, collapse duplicate points, close near-loops
2. ``despeckle``  discard contours below the tool tip size (they cannot print)
3. ``corners``    mark angles that must survive reduction
4. ``reduce``     RDP, but never removing a protected corner
5. ``spacing``    enforce a minimum step so no segment is sub-cycle
6. ``arcs``       optional: refit smooth runs as true arcs/circles

Reduction before corner detection would let RDP delete the very vertices that
define the shape at exactly the tolerance where it matters most. Spacing
before reduction would waste the reduction budget on points that are about to
disappear anyway.

The ``ramp-distance`` idea
--------------------------
A Cartesian move needs ``v^2 / 2a`` metres to reach commanded speed. Any
segment shorter than that runs a triangular profile and never gets there,
which is what "some moves look fine, others crawl" actually is. The engine
does not fix that (it is a speed setting, not a geometry problem) but
``GeometryReport.segment_stats`` gives the numbers needed to diagnose it.
"""

from __future__ import annotations

from reconstruction import smooth_locked, transform_spans, primitive_points, sampled_error
from copy import deepcopy
from functools import lru_cache
import logging
import math
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Iterable, List, Optional, Sequence, Tuple
from primitive_fitting import FittedPrimitive, PrimitiveFitOptions, detect_corner_indices, fit_primitives
from motion_cost import MotionCostProfile, estimate_drawing_cost

log = logging.getLogger(__name__)

Point2 = Tuple[float, float]
Contour = List[Point2]

MM_PER_IN = 25.4
MM_PER_PT = MM_PER_IN / 72.0
MM_PER_PX_96 = MM_PER_IN / 96.0


# ===================================================================== #
# Units                                                                 #
# ===================================================================== #
class Unit(str, Enum):
    MM = "mm"
    CM = "cm"
    M = "m"
    INCH = "in"
    POINT = "pt"
    PIXEL_96 = "px"
    UNITLESS = "unitless"


UNIT_TO_MM: Dict[Unit, float] = {
    Unit.MM: 1.0,
    Unit.CM: 10.0,
    Unit.M: 1000.0,
    Unit.INCH: MM_PER_IN,
    Unit.POINT: MM_PER_PT,
    Unit.PIXEL_96: MM_PER_PX_96,
    Unit.UNITLESS: 1.0,
}


@dataclass
class UnitResolution:
    """How source coordinates were interpreted, and how confident that is.

    A file that declares no physical size is the single most common cause of
    artwork arriving at the wrong scale. When ``declared`` is False the caller
    must surface this to the operator rather than silently proceeding.
    """
    unit: Unit = Unit.MM
    scale_to_mm: float = 1.0
    declared: bool = True
    note: str = ""

    @property
    def is_confident(self) -> bool:
        return self.declared and self.unit is not Unit.UNITLESS


# ===================================================================== #
# Options                                                               #
# ===================================================================== #
@dataclass
class GeometryOptions:
    """Every knob the engine exposes. Defaults suit a 2 mm marker tip."""

    # cleanup
    duplicate_tolerance_mm: float = 0.005
    close_tolerance_mm: float = 0.0       # optional source-changing endpoint snap
    min_contour_length_mm: float = 0.0    # preserve all contour lengths by default
    min_contour_points: int = 2
    drop_zero_area_loops: bool = True

    # reduction
    enable_reduction: bool = True
    reduction_tolerance_mm: float = 0.01  # RDP chord error
    preserve_corners: bool = True
    corner_angle_deg: float = 35.0        # turn sharper than this is a corner

    # spacing
    min_point_spacing_mm: float = 0.0
    enable_resample: bool = False
    resample_step_mm: float = 1.0

    # always-active LINE / ARC / SPLINE classification
    primitive_fit_tolerance_mm: float = 0.075
    generate_arcs: bool = True
    generate_lines: bool = True
    generate_splines: bool = True
    spline_policy: str = "KUKA SPL"
    corner_neighborhood_mm: float = 1.5
    force_corner_lines: bool = True
    line_tolerance_mm: float = 0.02
    minimum_line_length_mm: float = 0.5
    line_merge_angle_deg: float = 0.5
    minimum_arc_length_mm: float = 0.5
    minimum_radius_mm: float = 0.5
    maximum_radius_mm: float = 1e6
    spline_tolerance_mm: float = 0.05
    minimum_spline_length_mm: float = 2.0
    maximum_spline_spacing_mm: float = 2.0
    maximum_spline_points: int = 12
    image_join_aware: bool = False
    contour_fit_applied: bool = False
    allocate_vector_detail: bool = False

    def primitive_options(self) -> PrimitiveFitOptions:
        policy={"Linearized LIN approximation":"linearize","KUKA SPL":"kuka_spl","Reject residual geometry":"reject"}.get(self.spline_policy,"linearize")
        line_tolerance = self.line_tolerance_mm
        arc_bow_multiplier = 1.0
        if self.image_join_aware and self.edge_noise_enabled:
            # Raster edges contain quantization and antialiasing wiggles that
            # are smaller than the explicit edge-noise allowance.  Treating
            # those wiggles as circular motion makes the result sensitive to
            # tiny changes in threshold, zoom, or palette classification.
            line_tolerance = min(
                self.primitive_fit_tolerance_mm,
                max(self.line_tolerance_mm, 2.0 * max(0.0, self.edge_noise_mm)),
            )
            arc_bow_multiplier = max(
                1.0,
                min(10.0, 2.0 * max(0.0, self.edge_noise_mm) /
                    max(line_tolerance, 1e-6)),
            )
        return PrimitiveFitOptions(generate_arcs=self.generate_arcs,generate_lines=self.generate_lines,generate_splines=self.generate_splines,
          max_deviation_mm=self.primitive_fit_tolerance_mm,preserve_corners=self.preserve_corners,corner_angle_deg=self.corner_angle_deg,
          corner_neighborhood_mm=self.corner_neighborhood_mm,force_corner_lines=self.force_corner_lines,line_tolerance_mm=line_tolerance,
          minimum_line_length_mm=self.minimum_line_length_mm,line_merge_angle_deg=self.line_merge_angle_deg,arc_tolerance_mm=min(self.arc_tolerance_mm,self.primitive_fit_tolerance_mm),
          minimum_arc_length_mm=self.minimum_arc_length_mm,minimum_arc_sweep_deg=self.arc_min_sweep_deg,minimum_radius_mm=self.minimum_radius_mm,
          maximum_radius_mm=self.maximum_radius_mm,spline_tolerance_mm=self.spline_tolerance_mm,minimum_spline_length_mm=self.minimum_spline_length_mm,
          maximum_spline_spacing_mm=self.maximum_spline_spacing_mm,maximum_spline_points=self.maximum_spline_points,spline_policy=policy,
          arc_minimum_bow_multiplier=arc_bow_multiplier,
          join_aware=self.image_join_aware)

    # legacy arc metadata
    enable_arc_detection: bool = False
    arc_tolerance_mm: float = 0.05
    arc_min_points: int = 5
    arc_min_sweep_deg: float = 5.0
    circle_close_tolerance_mm: float = 0.1

    # smoothing (applied before reduction when enabled)
    prefer_smooth_fit: bool = True
    edge_noise_enabled: bool = True
    edge_noise_mm: float = 0.025
    edge_window_mm: float = 0.4
    auto_fit: bool = True
    total_error_mm: float = 0.075
    validate_total_error: bool = True
    enable_smoothing: bool = False
    smoothing_passes: int = 1
    smoothing_strength: float = 0.25      # 0..0.5 Laplacian weight

    def validate(self) -> List[str]:
        errs: List[str] = []
        if not math.isfinite(self.edge_noise_mm) or self.edge_noise_mm < 0:
            errs.append("edge_noise_mm must be finite and >= 0")
        if not math.isfinite(self.edge_window_mm) or self.edge_window_mm <= 0:
            errs.append("edge_window_mm must be finite and > 0")
        if self.reduction_tolerance_mm < 0:
            errs.append("reduction_tolerance_mm must be >= 0")
        if self.min_point_spacing_mm < 0:
            errs.append("min_point_spacing_mm must be >= 0")
        if self.resample_step_mm <= 0:
            errs.append("resample_step_mm must be > 0")
        if not 0.0 <= self.smoothing_strength <= 0.5:
            errs.append("smoothing_strength must be 0..0.5")
        if self.arc_min_points < 3:
            errs.append("arc_min_points must be >= 3")
        if self.min_point_spacing_mm > 0 and \
                self.reduction_tolerance_mm > self.min_point_spacing_mm * 4:
            errs.append("reduction tolerance is very large relative to point "
                        "spacing; shapes may visibly flatten")
        return errs


# ===================================================================== #
# Results                                                               #
# ===================================================================== #
@dataclass
class ArcFit:
    """A run of points that is better described as an arc."""
    start_index: int
    end_index: int
    cx: float
    cy: float
    radius: float
    start_angle: float      # degrees
    end_angle: float        # degrees
    ccw: bool
    max_error: float
    is_full_circle: bool = False

    @property
    def sweep_deg(self) -> float:
        s = (self.end_angle - self.start_angle) % 360.0
        if not self.ccw:
            s = 360.0 - s
        return 360.0 if self.is_full_circle else s


@dataclass
class ContourInfo:
    """Per-contour metadata the UI and planner both need."""
    index: int
    points: Contour
    closed: bool = False
    length_mm: float = 0.0
    area_mm2: float = 0.0
    original_point_count: int = 0
    arcs: List[ArcFit] = field(default_factory=list)
    primitives: List[FittedPrimitive] = field(default_factory=list)
    corner_points: List[Point2] = field(default_factory=list)
    fit_selection: str = "manual"
    fit_trials: list = field(default_factory=list)
    measured_error_mm: float = 0.0
    error_budget_mm: Optional[float] = None
    reconstruction_fallback: bool = False
    layer: str = ""
    color: str = ""
    # Optional exact source geometry carried from a native SVG import. The
    # fitter's ``points`` remain the accepted approximation reference.
    source_curve_path: object = None
    imported_points: tuple = ()
    is_hatch_fill: bool = False

    @property
    def point_count(self) -> int:
        return len(self.points)

    @property
    def reduction_pct(self) -> float:
        if self.original_point_count <= 0:
            return 0.0
        return 100.0 * (1.0 - self.point_count / self.original_point_count)

    @property
    def start(self) -> Point2:
        return self.points[0]

    @property
    def end(self) -> Point2:
        return self.points[-1]


@dataclass
class SegmentStats:
    count: int = 0
    total_mm: float = 0.0
    min_mm: float = 0.0
    median_mm: float = 0.0
    mean_mm: float = 0.0
    max_mm: float = 0.0

    def short_fraction(self, threshold_mm: float) -> float:
        """Not computable from summary stats alone -- see ``GeometryReport``."""
        return 0.0


@dataclass
class GeometryReport:
    """What the engine did. Every stage reports, so nothing is silent."""
    input_contours: int = 0
    output_contours: int = 0
    input_points: int = 0
    output_points: int = 0
    dropped_specks: int = 0
    closed_loops: int = 0
    duplicates_removed: int = 0
    corners_protected: int = 0
    arcs_detected: int = 0
    circles_detected: int = 0
    segment_stats: SegmentStats = field(default_factory=SegmentStats)
    segment_lengths: List[float] = field(default_factory=list)
    unit_resolution: UnitResolution = field(default_factory=UnitResolution)
    warnings: List[str] = field(default_factory=list)

    @property
    def reduction_pct(self) -> float:
        if self.input_points <= 0:
            return 0.0
        return 100.0 * (1.0 - self.output_points / self.input_points)

    def segments_shorter_than(self, threshold_mm: float) -> int:
        return sum(1 for s in self.segment_lengths if s < threshold_mm)

    def summary(self) -> str:
        s = self.segment_stats
        return (f"{self.output_contours} contours, {self.output_points} pts "
                f"(from {self.input_points}, -{self.reduction_pct:.0f}%), "
                f"median segment {s.median_mm:.2f} mm")


# ===================================================================== #
# Primitive helpers                                                     #
# ===================================================================== #
def dist(a: Point2, b: Point2) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def polyline_length(pts: Sequence[Point2]) -> float:
    return sum(dist(pts[i], pts[i + 1]) for i in range(len(pts) - 1))


def signed_area(pts: Sequence[Point2]) -> float:
    """Shoelace area; positive = counter-clockwise."""
    if len(pts) < 3:
        return 0.0
    a = 0.0
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        a += x0 * y1 - x1 * y0
    x0, y0 = pts[-1]
    x1, y1 = pts[0]
    a += x0 * y1 - x1 * y0
    return a * 0.5


def bounds_of(contours: Iterable[Sequence[Point2]]) -> Tuple[float, float, float, float]:
    xs: List[float] = []
    ys: List[float] = []
    for c in contours:
        for x, y in c:
            xs.append(x)
            ys.append(y)
    if not xs:
        return (0.0, 0.0, 0.0, 0.0)
    return (min(xs), min(ys), max(xs), max(ys))


def turn_angle_deg(a: Point2, b: Point2, c: Point2) -> float:
    """Interior turn at ``b``. 0 = straight through, 180 = full reversal."""
    v1 = (b[0] - a[0], b[1] - a[1])
    v2 = (c[0] - b[0], c[1] - b[1])
    n1 = math.hypot(*v1)
    n2 = math.hypot(*v2)
    if n1 < 1e-12 or n2 < 1e-12:
        return 0.0
    cosv = (v1[0] * v2[0] + v1[1] * v2[1]) / (n1 * n2)
    return math.degrees(math.acos(max(-1.0, min(1.0, cosv))))


# ===================================================================== #
# Stage 1: cleanup                                                      #
# ===================================================================== #
def remove_duplicates(pts: Sequence[Point2], tol: float) -> Tuple[Contour, int]:
    if len(pts) < 2:
        return list(pts), 0
    out: Contour = [pts[0]]
    removed = 0
    for p in pts[1:]:
        if dist(p, out[-1]) > tol:
            out.append(p)
        else:
            removed += 1
    return out, removed


def snap_closed(pts: Contour, tol: float) -> Tuple[Contour, bool]:
    """If the endpoints are within ``tol``, make the loop exact."""
    if len(pts) < 3:
        return pts, False
    d = dist(pts[0], pts[-1])
    if d <= tol:
        if d > 0:
            pts = pts[:-1] + [pts[0]]
        return pts, True
    return pts, False


# ===================================================================== #
# Stage 3: corner detection                                             #
# ===================================================================== #
def find_corners(pts: Sequence[Point2], angle_deg: float) -> List[int]:
    """Indices whose turn exceeds ``angle_deg``. Endpoints always included."""
    if len(pts) < 3:
        return list(range(len(pts)))
    corners = [0]
    for i in range(1, len(pts) - 1):
        if turn_angle_deg(pts[i - 1], pts[i], pts[i + 1]) >= angle_deg:
            corners.append(i)
    corners.append(len(pts) - 1)
    return corners


# ===================================================================== #
# Stage 4: reduction                                                    #
# ===================================================================== #
def rdp_indices(pts: Sequence[Point2], eps: float) -> List[int]:
    """Ramer-Douglas-Peucker returning kept indices. Iterative; no recursion limit."""
    n = len(pts)
    if eps <= 0 or n < 3:
        return list(range(n))

    keep = [False] * n
    keep[0] = keep[n - 1] = True
    stack: List[Tuple[int, int]] = [(0, n - 1)]

    while stack:
        i0, i1 = stack.pop()
        if i1 <= i0 + 1:
            continue
        x0, y0 = pts[i0]
        x1, y1 = pts[i1]
        dx, dy = x1 - x0, y1 - y0
        seg = math.hypot(dx, dy)

        best_d, best_i = -1.0, -1
        for i in range(i0 + 1, i1):
            px, py = pts[i]
            if seg < 1e-12:
                d = math.hypot(px - x0, py - y0)
            else:
                d = abs(dy * (px - x0) - dx * (py - y0)) / seg
            if d > best_d:
                best_d, best_i = d, i

        if best_d > eps and best_i > 0:
            keep[best_i] = True
            stack.append((i0, best_i))
            stack.append((best_i, i1))

    return [i for i, k in enumerate(keep) if k]


def reduce_contour(pts: Sequence[Point2], eps: float,
                   protected: Optional[Sequence[int]] = None) -> Contour:
    """RDP that is not permitted to delete a protected index.

    Implemented by reducing each span *between* protected indices separately,
    which is both correct and faster than reducing globally then re-inserting.
    """
    if eps <= 0 or len(pts) < 3:
        return list(pts)
    if not protected:
        return [pts[i] for i in rdp_indices(pts, eps)]

    anchors = sorted(set(list(protected) + [0, len(pts) - 1]))
    out: Contour = []
    for a, b in zip(anchors[:-1], anchors[1:]):
        span = pts[a:b + 1]
        idx = rdp_indices(span, eps)
        chunk = [span[i] for i in idx]
        out.extend(chunk if not out else chunk[1:])
    return out


def enforce_spacing(pts: Sequence[Point2], min_step: float) -> Contour:
    """Drop points closer than ``min_step``, always keeping both endpoints."""
    if min_step <= 0 or len(pts) < 3:
        return list(pts)
    out: Contour = [pts[0]]
    for p in pts[1:-1]:
        if dist(p, out[-1]) >= min_step:
            out.append(p)
    if dist(pts[-1], out[-1]) < 1e-12 and len(out) > 1:
        out[-1] = pts[-1]
    else:
        out.append(pts[-1])
    return out


def resample(pts: Sequence[Point2], step: float) -> Contour:
    """Uniform arc-length resampling. Useful for consistent-feed drawing."""
    if step <= 0 or len(pts) < 2:
        return list(pts)
    out: Contour = [pts[0]]
    carry = 0.0
    for i in range(len(pts) - 1):
        a, b = pts[i], pts[i + 1]
        seg = dist(a, b)
        if seg < 1e-12:
            continue
        t = (step - carry) / seg
        while t <= 1.0:
            out.append((a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t))
            t += step / seg
        carry = (carry + seg) % step
    if dist(out[-1], pts[-1]) > 1e-9:
        out.append(pts[-1])
    return out


def smooth(pts: Sequence[Point2], strength: float, passes: int,
           closed: bool = False) -> Contour:
    """Laplacian smoothing that pins the endpoints of open contours."""
    return smooth_locked(pts, strength, passes, closed)


# ===================================================================== #
# Stage 6: circle / arc fitting                                         #
# ===================================================================== #
def fit_circle(pts: Sequence[Point2]) -> Optional[Tuple[float, float, float, float]]:
    """Algebraic (Kasa) circle fit. Returns ``(cx, cy, r, max_error)``.

    Kasa is chosen over a geometric fit because it is closed-form, needs no
    iteration, and for the near-circular runs we test here the bias is far
    below the marker line width.
    """
    n = len(pts)
    if n < 3:
        return None
    mx = sum(p[0] for p in pts) / n
    my = sum(p[1] for p in pts) / n

    suu = suv = svv = suuu = svvv = suvv = svuu = 0.0
    for x, y in pts:
        u, v = x - mx, y - my
        uu, vv = u * u, v * v
        suu += uu
        svv += vv
        suv += u * v
        suuu += uu * u
        svvv += vv * v
        suvv += u * vv
        svuu += v * uu

    det = 2.0 * (suu * svv - suv * suv)
    if abs(det) < 1e-12:
        return None

    uc = (svv * (suuu + suvv) - suv * (svvv + svuu)) / det
    vc = (suu * (svvv + svuu) - suv * (suuu + suvv)) / det
    cx, cy = uc + mx, vc + my
    r = sum(math.hypot(x - cx, y - cy) for x, y in pts) / n
    err = max(abs(math.hypot(x - cx, y - cy) - r) for x, y in pts)
    return cx, cy, r, err


def _angle_deg(cx: float, cy: float, p: Point2) -> float:
    return math.degrees(math.atan2(p[1] - cy, p[0] - cx)) % 360.0


def detect_arcs(pts: Sequence[Point2], opts: GeometryOptions) -> List[ArcFit]:
    """Greedy longest-run arc detection.

    Walks forward extending a candidate run while a circle still fits within
    ``arc_tolerance_mm``. Runs shorter than ``arc_min_points`` or sweeping less
    than ``arc_min_sweep_deg`` are rejected -- a three-point "arc" is just a
    corner and refitting it gains nothing.
    """
    n = len(pts)
    fits: List[ArcFit] = []
    if n < opts.arc_min_points:
        return fits

    i = 0
    while i < n - opts.arc_min_points + 1:
        best: Optional[ArcFit] = None
        j = i + opts.arc_min_points - 1
        while j < n:
            fit = fit_circle(pts[i:j + 1])
            if fit is None or fit[3] > opts.arc_tolerance_mm:
                break
            cx, cy, r, err = fit
            if r <= 0 or r > 1e6:
                break
            a0 = _angle_deg(cx, cy, pts[i])
            a1 = _angle_deg(cx, cy, pts[j])
            mid = _angle_deg(cx, cy, pts[(i + j) // 2])
            ccw = ((mid - a0) % 360.0) < ((a1 - a0) % 360.0)
            sweep = ((a1 - a0) % 360.0) if ccw else ((a0 - a1) % 360.0)
            if sweep >= opts.arc_min_sweep_deg:
                closed = dist(pts[i], pts[j]) <= opts.circle_close_tolerance_mm
                best = ArcFit(i, j, cx, cy, r, a0, a1, ccw, err,
                              is_full_circle=closed and (j - i) >= 8)
            j += 1
        if best is not None:
            fits.append(best)
            i = best.end_index
        else:
            i += 1
    return fits


def _fitted_arc_points(arc: ArcFit, tolerance: float,
                       original_count: int) -> Contour:
    """Return a compact polyline for a fitted arc within the error budget."""
    sweep = math.radians(arc.sweep_deg)
    if not arc.ccw:
        sweep = -sweep
    if arc.radius <= tolerance:
        segments = 1
    else:
        step = 2.0 * math.acos(max(-1.0, min(1.0,
                                      1.0 - tolerance / arc.radius)))
        segments = max(1, int(math.ceil(abs(sweep) / max(step, 1e-4))))
    segments = max(2, segments) if arc.is_full_circle else segments
    if segments + 1 >= original_count:
        return []

    start = math.radians(arc.start_angle)
    points = [(arc.cx + arc.radius * math.cos(start + sweep * i / segments),
               arc.cy + arc.radius * math.sin(start + sweep * i / segments))
              for i in range(segments + 1)]
    return points


def compact_arcs(pts: Sequence[Point2], arcs: Sequence[ArcFit],
                 tolerance: float) -> Contour:
    """Replace recognized arc runs with fewer tolerance-controlled points."""
    out: Contour = []
    cursor = 0
    for arc in arcs:
        if arc.start_index < cursor or arc.end_index >= len(pts):
            continue
        replacement = _fitted_arc_points(arc, tolerance,
                                         arc.end_index - arc.start_index + 1)
        if not replacement:
            continue
        out.extend(pts[cursor:arc.start_index])
        out.extend(replacement)
        cursor = arc.end_index + 1
    out.extend(pts[cursor:])
    return out or list(pts)


# ===================================================================== #
# The engine                                                            #
# ===================================================================== #

def reduce_between_fixed_corners(pts: Sequence[Point2], eps: float, corners: Sequence[int]) -> Tuple[Contour, List[int]]:
    """RDP each corner-bounded interval and return remapped fixed indexes."""
    if len(pts)<2:return list(pts),[]
    bounds=sorted(set([0]+[i for i in corners if 0<i<len(pts)-1]+[len(pts)-1]))
    out:Contour=[];mapped=[]
    for segment_no,(a,b) in enumerate(zip(bounds,bounds[1:])):
        reduced=reduce_contour(pts[a:b+1],eps)
        # Both interval endpoints are fixed corners/bounds. Keep the joining
        # endpoint exactly once and record its final index.
        if segment_no:
            reduced=reduced[1:]
        out.extend(reduced)
        if b != bounds[-1]:
            mapped.append(len(out)-1)
    return out,mapped

@lru_cache(maxsize=1024)
def _cached_vector_contour(points, settings, index, profile, file_span):
    options = GeometryOptions(**dict(settings))
    changes = GeometryReport()
    result = GeometryEngine()._process_one(points, options, changes, index, profile, file_span)
    return result, changes


class GeometryEngine:
    """Stateless processor. One instance may be reused across jobs.

    Interface contract (see ARCHITECTURE.md):
        ``process(contours, options) -> (List[ContourInfo], GeometryReport)``

    Input contours are millimetres. Output contours are millimetres. Nothing
    else about the caller is assumed.
    """

    def __init__(self, options: Optional[GeometryOptions] = None) -> None:
        self.options = options or GeometryOptions()

    # ------------------------------------------------------------------ #
    def process(self, contours: Sequence[Sequence[Point2]],
                options: Optional[GeometryOptions] = None,
                unit_resolution: Optional[UnitResolution] = None,
                output_profile: Optional[MotionCostProfile] = None,
                ) -> Tuple[List[ContourInfo], GeometryReport]:
        opts = options or self.options
        output_profile = output_profile or MotionCostProfile()
        rep = GeometryReport(unit_resolution=unit_resolution or UnitResolution())

        for msg in opts.validate():
            rep.warnings.append(f"options: {msg}")

        if not rep.unit_resolution.is_confident:
            rep.warnings.append(
                "source file declared no physical units -- scale is a guess. "
                "Verify the imported size before running.")

        rep.input_contours = len(contours)
        rep.input_points = sum(len(c) for c in contours)

        out: List[ContourInfo] = []
        file_span = 0.0
        if opts.allocate_vector_detail and opts.auto_fit and opts.validate_total_error:
            boxes = []
            for path in contours:
                finite = [(x, y) for x, y in path if math.isfinite(x) and math.isfinite(y)]
                if finite:
                    xs, ys = zip(*finite)
                    boxes.append((min(xs), min(ys), max(xs), max(ys)))
            if boxes:
                file_span = math.hypot(max(b[2] for b in boxes) - min(b[0] for b in boxes),
                                       max(b[3] for b in boxes) - min(b[1] for b in boxes))
        settings = tuple(vars(opts).items())
        for raw in contours:
            if opts.allocate_vector_detail and opts.auto_fit:
                cached, changes = _cached_vector_contour(
                    tuple((x, y) for x, y in raw), settings, len(out)+1, output_profile, file_span)
                # The UI may reverse primitives and edit contour metadata.
                info = deepcopy(cached)
                for counter in ("duplicates_removed", "dropped_specks", "closed_loops",
                                "corners_protected", "arcs_detected", "circles_detected"):
                    setattr(rep, counter, getattr(rep, counter) + getattr(changes, counter))
                rep.warnings.extend(changes.warnings)
            else:
                info = self._process_one(raw, opts, rep, len(out)+1, output_profile, file_span)
            if info is not None:
                info.imported_points = tuple(raw)
                info.color=getattr(raw,"color","")
                info.layer=getattr(raw,"layer","")
                info.source_curve_path=getattr(raw,"native_path",None)
                out.append(info)

        rep.output_contours = len(out)
        rep.output_points = sum(c.point_count for c in out)
        if rep.dropped_specks:
            rep.warnings.append(
                f"Geometry cleanup removed {rep.dropped_specks} contour(s); "
                "review the contour-length and zero-area cleanup settings.")
        if rep.duplicates_removed:
            rep.warnings.append(
                f"Geometry cleanup removed {rep.duplicates_removed} consecutive "
                "near-duplicate point(s).")
        if rep.output_points < rep.input_points:
            rep.warnings.append(
                f"Geometry processing reduced the contour data by "
                f"{rep.input_points - rep.output_points} point(s); original "
                "imported contours remain available for refitting.")
        self._collect_segment_stats(out, rep)
        self._sanity_check(out, rep, opts)
        return out, rep

    # ------------------------------------------------------------------ #
    def _process_one(self, raw: Sequence[Point2], opts: GeometryOptions,
                     rep: GeometryReport, index: int,
                     output_profile: MotionCostProfile, file_span: float = 0.0) -> Optional[ContourInfo]:
        original_n = len(raw)

        pts = [(float(x), float(y)) for x, y in raw
               if math.isfinite(x) and math.isfinite(y)]
        if len(pts) < 2:
            return None

        pts, dup = remove_duplicates(pts, opts.duplicate_tolerance_mm)
        rep.duplicates_removed += dup
        if len(pts) < opts.min_contour_points:
            rep.dropped_specks += 1
            return None

        pts, closed = snap_closed(pts, opts.close_tolerance_mm)
        if closed:
            rep.closed_loops += 1

        length = polyline_length(pts)
        if length < opts.min_contour_length_mm:
            rep.dropped_specks += 1
            return None

        area = abs(signed_area(pts)) if closed else 0.0
        if closed and opts.drop_zero_area_loops and area < 1e-9:
            rep.dropped_specks += 1
            return None

        reference = list(pts)
        fixed_corners = sorted(detect_corner_indices(pts, opts.primitive_options())) if opts.preserve_corners else []
        if closed and opts.preserve_corners and len(pts)>3:
            if turn_angle_deg(pts[-2],pts[0],pts[1]) >= opts.corner_angle_deg:
                fixed_corners = sorted(set(fixed_corners + [0]))
        rep.corners_protected += len(fixed_corners)
        if opts.enable_smoothing:
            pts = smooth_locked(pts, opts.smoothing_strength, opts.smoothing_passes, closed, fixed_corners)
        if opts.enable_reduction:
            pts, fixed_corners = reduce_between_fixed_corners(pts, opts.reduction_tolerance_mm, fixed_corners)
        if opts.enable_resample:
            pts, fixed_corners = transform_spans(pts, fixed_corners, lambda span: resample(span, opts.resample_step_mm))
        elif opts.min_point_spacing_mm > 0:
            pts, fixed_corners = transform_spans(pts, fixed_corners, lambda span: enforce_spacing(span, opts.min_point_spacing_mm))
        if closed:
            pts[-1] = pts[0]
        corner_points = [pts[i] for i in fixed_corners if 0 <= i < len(pts)]

        if len(pts) < 2:
            rep.dropped_specks += 1
            return None

        arcs: List[ArcFit] = []
        if opts.enable_arc_detection:
            arcs = detect_arcs(pts, opts)
            rep.arcs_detected += len(arcs)
            rep.circles_detected += sum(1 for a in arcs if a.is_full_circle)

        primitive_options = opts.primitive_options()
        if opts.image_join_aware and opts.auto_fit:
            from dataclasses import replace
            primitive_options = replace(primitive_options, join_aware=False)
        primitives = fit_primitives(pts, options=primitive_options, fixed_corner_indices=fixed_corners)
        measured = 0.0
        selection = "manual"
        already_validated=False
        trials = []
        if opts.auto_fit and opts.validate_total_error:
            from adaptive_fit import choose_fit
            chosen,trials=choose_fit(reference,primitives,opts,output_profile)
            if chosen:
                primitives,measured,selection=chosen
                already_validated=True
                if selection != "current":
                    pts=reference
                    corner_points=[pts[i] for i in sorted(detect_corner_indices(pts,opts.primitive_options()))] if opts.preserve_corners else []
        if file_span and already_validated:
            # 2A/P is a characteristic width for closed outlines. For an open
            # path use its bounding diagonal. Neither depends on sampling density.
            xs, ys = zip(*reference)
            span = math.hypot(max(xs) - min(xs), max(ys) - min(ys))
            width = 2 * area / length if closed else span
            budget = opts.total_error_mm
            target = max(budget / 3, min(budget, 0.03 * width))
            small_detail = span <= 0.15 * file_span and width > 0
            retry = small_detail and measured > target
            if retry:
                from dataclasses import replace
                detail_opts = replace(opts, total_error_mm=target,
                                      primitive_fit_tolerance_mm=min(target, opts.primitive_fit_tolerance_mm))
                # Match primitive endpoints in travel order. Only replace spans
                # anchored to the source; smoothed, off-source endpoints stay put.
                from bisect import bisect_right
                from curve_quality import quality
                positions = {}
                for k, point in enumerate(reference):
                    positions.setdefault(point, []).append(k)
                cursor = 0
                worst = None
                for slot, primitive in enumerate(primitives):
                    if primitive.start != reference[cursor]:
                        break
                    ends = positions.get(primitive.end, ())
                    pos = bisect_right(ends, cursor)
                    if pos == len(ends):
                        break
                    end = ends[pos]
                    if end > cursor + 1:
                        section = reference[cursor:end+1]
                        local_error = sampled_error(section, primitive_points([primitive], budget/8), budget/2)
                        if local_error > target and (worst is None or local_error > worst[0]):
                            worst = (local_error, slot, section)
                    cursor = end
                if worst:
                    _, slot, section = worst
                    local, _ = choose_fit(section, [primitives[slot]], detail_opts, output_profile)
                    if local:
                        proposal = primitives[:slot] + local[0] + primitives[slot+1:]
                        cost = estimate_drawing_cost(proposal, output_profile, opts.maximum_spline_points)
                        original = next(row for row in trials if row["candidate"] == selection)
                        error = sampled_error(reference, primitive_points(proposal, budget/8),
                                              budget/2, max_error=budget)
                        locked = [reference[k] for k in sorted(detect_corner_indices(
                            reference, opts.primitive_options()))] if opts.preserve_corners else []
                        joins = quality(proposal, locked, closed)
                        old_ends = {p.start for p in primitives} | {primitives[-1].end}
                        new_ends = {p.start for p in proposal} | {proposal[-1].end}
                        preserves_corners = (old_ends.intersection(locked) <= new_ends)
                        accepted = (preserves_corners and cost["output_feasible"] and error < measured * .8
                                    and cost["drawing_motions"] <= original["drawing_motions"] * 1.2
                                    and cost["drawing_targets"] <= original["drawing_targets"] * 1.2
                                    and joins["smoothness_cost"] <= original["smoothness_cost"] + 1e-9
                                    and joins["max_tangent_deg"] <= original["max_tangent_deg"] + 1e-9)
                        label = "local detail"
                        trials.append(dict(original, candidate=label, error_mm=error,
                                           accepted=accepted, primitives=len(proposal),
                                           arcs=sum(p.kind.value=="arc" for p in proposal),
                                           **joins))
                        for key in ("output_feasible","output_issue","drawing_motions",
                                    "drawing_targets","spline_blocks"):
                            trials[-1][key] = cost[key]
                        if accepted:
                            primitives, measured, selection = proposal, error, label
                            pts, corner_points = reference, locked
            for row in trials:
                row.update(file_span_mm=file_span, contour_span_mm=span,
                           characteristic_width_mm=width, detail_target_mm=target,
                           detail_search=retry)
        fallback = False
        if opts.validate_total_error:
            if not math.isfinite(opts.total_error_mm) or opts.total_error_mm <= 0:
                raise ValueError("Shared total error must be positive and finite")
            if not already_validated:
                candidate = primitive_points(primitives, opts.total_error_mm / 8)
                measured = sampled_error(reference, candidate, opts.total_error_mm / 2)
            if measured > opts.total_error_mm:
                from primitive_fitting import PrimitiveKind
                # Fail closed to original boundary segments, not another unvalidated fit.
                pts = reference
                primitives = [FittedPrimitive(PrimitiveKind.LINE,[a,b],0.0) for a,b in zip(pts,pts[1:])]
                fixed_corners = sorted(detect_corner_indices(pts,opts.primitive_options())) if opts.preserve_corners else []
                corner_points = [pts[i] for i in fixed_corners]
                rep.warnings.append(f"Contour {index}: sampled reconstruction error {measured:.4f} mm exceeds {opts.total_error_mm:.4f} mm; original LINE segments retained")
                measured = 0.0
                fallback = True
        output_cost=estimate_drawing_cost(primitives,output_profile,
                                          opts.maximum_spline_points)
        if not output_cost["output_feasible"]:
            from primitive_fitting import PrimitiveKind
            pts=reference
            primitives=[FittedPrimitive(PrimitiveKind.LINE,[a,b],0.0)
                        for a,b in zip(pts,pts[1:])]
            fixed_corners=sorted(detect_corner_indices(
                pts,opts.primitive_options())) if opts.preserve_corners else []
            corner_points=[pts[i] for i in fixed_corners]
            measured=0.0
            selection="source LIN output fallback"
            fallback=True
            rep.warnings.append(
                f"Contour {index}: {output_cost['output_issue']}; original LINE segments retained")
        area = abs(signed_area(pts)) if closed else 0.0
        return ContourInfo(
            index=index, points=pts, closed=closed,
            length_mm=polyline_length(pts), area_mm2=area,
            original_point_count=original_n, arcs=arcs, corner_points=corner_points,
            primitives=primitives, fit_selection=selection, fit_trials=trials,
            measured_error_mm=measured, error_budget_mm=opts.total_error_mm,
            reconstruction_fallback=fallback)

    # ------------------------------------------------------------------ #
    @staticmethod
    def _collect_segment_stats(contours: Sequence[ContourInfo],
                               rep: GeometryReport) -> None:
        lens: List[float] = []
        for c in contours:
            for i in range(len(c.points) - 1):
                lens.append(dist(c.points[i], c.points[i + 1]))
        rep.segment_lengths = lens
        if not lens:
            return
        s = sorted(lens)
        n = len(s)
        rep.segment_stats = SegmentStats(
            count=n, total_mm=sum(s), min_mm=s[0], max_mm=s[-1],
            mean_mm=sum(s) / n,
            median_mm=s[n // 2] if n % 2 else 0.5 * (s[n // 2 - 1] + s[n // 2]))

    # ------------------------------------------------------------------ #
    @staticmethod
    def _sanity_check(contours: Sequence[ContourInfo], rep: GeometryReport,
                      opts: GeometryOptions) -> None:
        """Catch the failure modes that otherwise show up only on the robot."""
        if not contours:
            rep.warnings.append("no drawable contours survived processing")
            return

        x0, y0, x1, y1 = bounds_of(c.points for c in contours)
        w, h = x1 - x0, y1 - y0
        if max(w, h) < 20.0:
            rep.warnings.append(
                f"artwork is only {w:.1f} x {h:.1f} mm. If that is not intended, "
                "the source file's units were not resolved correctly.")
        if max(w, h) > 5000.0:
            rep.warnings.append(
                f"artwork is {w:.0f} x {h:.0f} mm -- larger than any plausible "
                "work area; check the unit scale.")

        if rep.reduction_pct > 90.0:
            rep.warnings.append(
                f"point reduction removed {rep.reduction_pct:.0f}% of points. "
                "That usually means the source is far denser than the geometry "
                "needs, or the artwork is scaled too small.")

        s = rep.segment_stats
        if s.count and s.median_mm < 0.15:
            rep.warnings.append(
                f"median segment is {s.median_mm:.3f} mm -- below one "
                "interpolation cycle at typical draw speeds. Increase "
                "min_point_spacing_mm or scale the artwork up.")


__all__ = [
    "Point2", "Contour", "Unit", "UNIT_TO_MM", "UnitResolution",
    "GeometryOptions", "ArcFit", "ContourInfo", "SegmentStats",
    "GeometryReport", "GeometryEngine",
    "dist", "polyline_length", "signed_area", "bounds_of", "turn_angle_deg",
    "remove_duplicates", "snap_closed", "find_corners", "rdp_indices",
    "reduce_contour", "enforce_spacing", "resample", "smooth",
    "fit_circle", "detect_arcs",
]
