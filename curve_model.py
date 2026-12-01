"""Controller-neutral evaluable 2D curves and paths in millimeters.

KUKA SPL targets are kept explicitly as polyline waypoints with a controller
hint. They are not mislabeled as a portable B-spline. This module is the
interchange and evaluation layer; controller exporters remain responsible for
converting accepted curves to their own motion primitives.
"""
from __future__ import annotations

import bisect
import math
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple, Union

Point2 = Tuple[float, float]


def _point(value) -> Point2:
    if len(value) != 2:
        raise ValueError("2D curve points must have two coordinates")
    result = (float(value[0]), float(value[1]))
    if not all(math.isfinite(v) for v in result):
        raise ValueError("curve coordinates must be finite")
    return result


def _distance(a: Point2, b: Point2) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


@dataclass(frozen=True)
class LineCurve:
    start: Point2
    end: Point2
    kind: str = "line"

    def __post_init__(self):
        object.__setattr__(self, "start", _point(self.start))
        object.__setattr__(self, "end", _point(self.end))


@dataclass(frozen=True)
class CircularArcCurve:
    center: Point2
    radius: float
    start_angle: float
    sweep: float
    kind: str = "circular_arc"

    def __post_init__(self):
        object.__setattr__(self, "center", _point(self.center))
        for name in ("radius", "start_angle", "sweep"):
            value = float(getattr(self, name))
            if not math.isfinite(value):
                raise ValueError(f"{name} must be finite")
            object.__setattr__(self, name, value)
        if self.radius <= 0 or self.sweep == 0:
            raise ValueError("circular arcs need positive radius and nonzero sweep")


@dataclass(frozen=True)
class EllipticalArcCurve:
    center: Point2
    radius_x: float
    radius_y: float
    rotation: float
    start_angle: float
    sweep: float
    kind: str = "elliptical_arc"

    def __post_init__(self):
        object.__setattr__(self, "center", _point(self.center))
        for name in ("radius_x", "radius_y", "rotation", "start_angle", "sweep"):
            value = float(getattr(self, name))
            if not math.isfinite(value):
                raise ValueError(f"{name} must be finite")
            object.__setattr__(self, name, value)
        if self.radius_x <= 0 or self.radius_y <= 0 or self.sweep == 0:
            raise ValueError("elliptical arcs need positive radii and nonzero sweep")


@dataclass(frozen=True)
class CubicBezierCurve:
    control_points: Tuple[Point2, Point2, Point2, Point2]
    kind: str = "cubic_bezier"

    def __post_init__(self):
        points = tuple(_point(p) for p in self.control_points)
        if len(points) != 4:
            raise ValueError("cubic Bézier curves require four control points")
        object.__setattr__(self, "control_points", points)


@dataclass(frozen=True)
class BSplineCurve:
    degree: int
    knots: Tuple[float, ...]
    control_points: Tuple[Point2, ...]
    weights: Tuple[float, ...] = ()
    kind: str = "bspline"

    def __post_init__(self):
        degree = int(self.degree)
        knots = tuple(float(v) for v in self.knots)
        controls = tuple(_point(p) for p in self.control_points)
        weights = tuple(float(v) for v in self.weights)
        if degree < 1 or degree >= len(controls):
            raise ValueError("B-spline degree must be in [1, control point count)")
        if len(knots) != len(controls) + degree + 1:
            raise ValueError("B-spline knot count must equal controls + degree + 1")
        if not all(math.isfinite(v) for v in knots) or tuple(sorted(knots)) != knots:
            raise ValueError("B-spline knots must be finite and nondecreasing")
        if not knots[degree] < knots[len(controls)]:
            raise ValueError("B-spline parameter domain must have positive length")
        if weights and len(weights) != len(controls):
            raise ValueError("rational B-spline needs one weight per control point")
        if weights and (not all(math.isfinite(v) and v > 0 for v in weights)):
            raise ValueError("rational B-spline weights must be finite and positive")
        object.__setattr__(self, "degree", degree)
        object.__setattr__(self, "knots", knots)
        object.__setattr__(self, "control_points", controls)
        object.__setattr__(self, "weights", weights)


@dataclass(frozen=True)
class PolylineCurve:
    points: Tuple[Point2, ...]
    motion_hint: str = ""
    kind: str = "polyline"

    def __post_init__(self):
        points = tuple(_point(p) for p in self.points)
        if len(points) < 2:
            raise ValueError("polyline curves need at least two points")
        object.__setattr__(self, "points", points)


Curve = Union[LineCurve, CircularArcCurve, EllipticalArcCurve,
              CubicBezierCurve, BSplineCurve, PolylineCurve]


@dataclass(frozen=True)
class CurvePath:
    segments: Tuple[Curve, ...]
    closed: bool = False
    units: str = "mm"
    frame_id: str = "artwork_xy"
    color: str = ""
    layer: str = ""
    schema_version: int = 1

    def __post_init__(self):
        segments = tuple(self.segments)
        if self.units != "mm":
            raise ValueError("CurvePath coordinates must be in millimeters")
        if not self.frame_id:
            raise ValueError("CurvePath frame_id is required")
        if int(self.schema_version) != 1:
            raise ValueError("unsupported CurvePath schema version")
        if any(not isinstance(segment, (LineCurve, CircularArcCurve,
                                        EllipticalArcCurve, CubicBezierCurve,
                                        BSplineCurve, PolylineCurve))
               for segment in segments):
            raise TypeError("CurvePath contains an unsupported segment")
        object.__setattr__(self, "segments", segments)
        object.__setattr__(self, "closed", bool(self.closed))
        if self.closed and segments:
            start = curve_start(segments[0])
            end = curve_end(segments[-1])
            if _distance(start, end) > 1e-7:
                raise ValueError("closed CurvePath must end at its start point")

    @property
    def start(self) -> Optional[Point2]:
        return curve_start(self.segments[0]) if self.segments else None

    @property
    def end(self) -> Optional[Point2]:
        return curve_end(self.segments[-1]) if self.segments else None

    def is_continuous(self, tolerance_mm: float = 1e-7) -> bool:
        return all(_distance(curve_end(a), curve_start(b)) <= tolerance_mm
                   for a, b in zip(self.segments, self.segments[1:]))

    def to_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "units": self.units,
            "frame_id": self.frame_id,
            "closed": self.closed,
            "color": self.color,
            "layer": self.layer,
            "segments": [curve_to_dict(segment) for segment in self.segments],
        }


def _arc_point(center: Point2, rx: float, ry: float, rotation: float,
               angle: float) -> Point2:
    phi = math.radians(rotation)
    c, s = math.cos(phi), math.sin(phi)
    x, y = rx * math.cos(angle), ry * math.sin(angle)
    return center[0] + c * x - s * y, center[1] + s * x + c * y


def curve_start(curve: Curve) -> Point2:
    return evaluate_curve(curve, 0.0)


def curve_end(curve: Curve) -> Point2:
    return evaluate_curve(curve, 1.0)


def _bspline_value(curve: BSplineCurve, t: float) -> Point2:
    degree, knots, controls, weights = (curve.degree, curve.knots,
                                        curve.control_points, curve.weights)
    n = len(controls) - 1
    u = knots[degree] + min(1.0, max(0.0, t)) * (knots[n + 1] - knots[degree])
    if t >= 1.0:
        span = n
    else:
        span = max(degree, min(n, bisect.bisect_right(knots, u) - 1))
    points = []
    for j in range(degree + 1):
        index = span - degree + j
        weight = weights[index] if weights else 1.0
        points.append([controls[index][0] * weight,
                       controls[index][1] * weight, weight])
    for r in range(1, degree + 1):
        for j in range(degree, r - 1, -1):
            index = span - degree + j
            denominator = knots[index + degree - r + 1] - knots[index]
            alpha = 0.0 if denominator == 0 else (u - knots[index]) / denominator
            points[j] = [(1.0 - alpha) * points[j - 1][k] + alpha * points[j][k]
                         for k in range(3)]
    xw, yw, w = points[degree]
    return xw / w, yw / w


def evaluate_curve(curve: Curve, t: float) -> Point2:
    t = min(1.0, max(0.0, float(t)))
    if isinstance(curve, LineCurve):
        return (curve.start[0] + (curve.end[0] - curve.start[0]) * t,
                curve.start[1] + (curve.end[1] - curve.start[1]) * t)
    if isinstance(curve, CircularArcCurve):
        angle = curve.start_angle + curve.sweep * t
        return (curve.center[0] + curve.radius * math.cos(angle),
                curve.center[1] + curve.radius * math.sin(angle))
    if isinstance(curve, EllipticalArcCurve):
        return _arc_point(curve.center, curve.radius_x, curve.radius_y,
                          curve.rotation,
                          curve.start_angle + curve.sweep * t)
    if isinstance(curve, CubicBezierCurve):
        p0, p1, p2, p3 = curve.control_points
        u = 1.0 - t
        return (u**3*p0[0] + 3*u*u*t*p1[0] + 3*u*t*t*p2[0] + t**3*p3[0],
                u**3*p0[1] + 3*u*u*t*p1[1] + 3*u*t*t*p2[1] + t**3*p3[1])
    if isinstance(curve, BSplineCurve):
        return _bspline_value(curve, t)
    if isinstance(curve, PolylineCurve):
        lengths = [_distance(a, b) for a, b in zip(curve.points, curve.points[1:])]
        total = sum(lengths)
        if total <= 0:
            return curve.points[0]
        remaining = total * t
        for index, (a, b) in enumerate(zip(curve.points, curve.points[1:])):
            if remaining <= lengths[index] or index == len(lengths) - 1:
                fraction = 0.0 if lengths[index] == 0 else remaining / lengths[index]
                fraction = min(1.0, max(0.0, fraction))
                return (a[0] + (b[0] - a[0]) * fraction,
                        a[1] + (b[1] - a[1]) * fraction)
            remaining -= lengths[index]
    raise TypeError(f"unsupported curve type: {type(curve).__name__}")


def _distance_to_chord(point: Point2, a: Point2, b: Point2) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    den = dx * dx + dy * dy
    if den <= 1e-24:
        return _distance(point, a)
    t = min(1.0, max(0.0, ((point[0] - a[0]) * dx +
                          (point[1] - a[1]) * dy) / den))
    return math.hypot(point[0] - a[0] - t * dx,
                      point[1] - a[1] - t * dy)


def sample_curve(curve: Curve, max_chord_error_mm: float = 0.01,
                 max_spacing_mm: float = 2.0, max_depth: int = 24) -> List[Point2]:
    """Approximate a curve with bounded sampled chord error and node spacing."""
    tolerance = float(max_chord_error_mm)
    spacing = float(max_spacing_mm)
    if not math.isfinite(tolerance) or tolerance <= 0:
        raise ValueError("chord error must be positive and finite")
    if not math.isfinite(spacing) or spacing <= 0:
        raise ValueError("node spacing must be positive and finite")
    if isinstance(curve, PolylineCurve):
        result = [curve.points[0]]
        for a, b in zip(curve.points, curve.points[1:]):
            count = max(1, int(math.ceil(_distance(a, b) / spacing)))
            result.extend((a[0] + (b[0] - a[0]) * i / count,
                           a[1] + (b[1] - a[1]) * i / count)
                          for i in range(1, count + 1))
        return result
    if isinstance(curve, LineCurve):
        count = max(1, int(math.ceil(_distance(curve.start, curve.end) / spacing)))
        return [(curve.start[0] + (curve.end[0] - curve.start[0]) * i / count,
                 curve.start[1] + (curve.end[1] - curve.start[1]) * i / count)
                for i in range(count + 1)]
    if isinstance(curve, (CircularArcCurve, EllipticalArcCurve)):
        if isinstance(curve, CircularArcCurve):
            radius = curve.radius
        else:
            radius = max(curve.radius_x, curve.radius_y)
        angle_tolerance = (2.0 * math.acos(max(-1.0, min(1.0,
                            1.0 - tolerance / radius))) if radius > tolerance else math.pi)
        max_step = min(angle_tolerance, spacing / radius)
        count = max(1, int(math.ceil(abs(curve.sweep) / max(max_step, 1e-9)))
                    if radius > 0 else 1)
        return [evaluate_curve(curve, i / count) for i in range(count + 1)]

    result = [evaluate_curve(curve, 0.0)]

    def subdivide(t0, p0, t1, p1, depth):
        span = t1 - t0
        probes = [evaluate_curve(curve, t0 + span * fraction)
                  for fraction in (0.125, 0.25, 0.375, 0.5, 0.625, 0.75, 0.875)]
        error = max(_distance_to_chord(p, p0, p1) for p in probes)
        if error <= tolerance and _distance(p0, p1) <= spacing:
            result.append(p1)
            return
        if depth >= max_depth:
            raise ValueError("curve sampling did not meet chord-error/spacing limits")
        tm = (t0 + t1) / 2.0
        pm = evaluate_curve(curve, tm)
        subdivide(t0, p0, tm, pm, depth + 1)
        subdivide(tm, pm, t1, p1, depth + 1)

    subdivide(0.0, result[0], 1.0, evaluate_curve(curve, 1.0), 0)
    return result


def sample_path(path: CurvePath, max_chord_error_mm: float = 0.01,
                max_spacing_mm: float = 2.0) -> List[Point2]:
    points: List[Point2] = []
    for segment in path.segments:
        sampled = sample_curve(segment, max_chord_error_mm, max_spacing_mm)
        points.extend(sampled if not points else sampled[1:])
    return points


def curve_to_dict(curve: Curve) -> dict:
    if isinstance(curve, LineCurve):
        return {"kind": curve.kind, "start": list(curve.start), "end": list(curve.end)}
    if isinstance(curve, CircularArcCurve):
        return {"kind": curve.kind, "center": list(curve.center),
                "radius": curve.radius, "start_angle_rad": curve.start_angle,
                "sweep_rad": curve.sweep}
    if isinstance(curve, EllipticalArcCurve):
        return {"kind": curve.kind, "center": list(curve.center),
                "radius_x": curve.radius_x, "radius_y": curve.radius_y,
                "rotation_deg": curve.rotation, "start_angle_rad": curve.start_angle,
                "sweep_rad": curve.sweep}
    if isinstance(curve, CubicBezierCurve):
        return {"kind": curve.kind, "control_points": [list(p) for p in curve.control_points]}
    if isinstance(curve, BSplineCurve):
        return {"kind": curve.kind, "degree": curve.degree,
                "knots": list(curve.knots),
                "control_points": [list(p) for p in curve.control_points],
                "weights": list(curve.weights)}
    if isinstance(curve, PolylineCurve):
        return {"kind": curve.kind, "points": [list(p) for p in curve.points],
                "motion_hint": curve.motion_hint}
    raise TypeError(f"unsupported curve type: {type(curve).__name__}")


def curve_from_dict(data: dict) -> Curve:
    kind = data.get("kind")
    if kind == "line":
        return LineCurve(tuple(data["start"]), tuple(data["end"]))
    if kind == "circular_arc":
        return CircularArcCurve(tuple(data["center"]), data["radius"],
                                data["start_angle_rad"], data["sweep_rad"])
    if kind == "elliptical_arc":
        return EllipticalArcCurve(tuple(data["center"]), data["radius_x"],
                                  data["radius_y"], data["rotation_deg"],
                                  data["start_angle_rad"], data["sweep_rad"])
    if kind == "cubic_bezier":
        return CubicBezierCurve(tuple(tuple(p) for p in data["control_points"]))
    if kind == "bspline":
        return BSplineCurve(data["degree"], tuple(data["knots"]),
                            tuple(tuple(p) for p in data["control_points"]),
                            tuple(data.get("weights", ())))
    if kind == "polyline":
        return PolylineCurve(tuple(tuple(p) for p in data["points"]),
                             data.get("motion_hint", ""))
    raise ValueError(f"unknown curve kind: {kind!r}")


def path_from_dict(data: dict) -> CurvePath:
    if int(data.get("schema_version", 0)) != 1:
        raise ValueError("unsupported CurvePath schema version")
    return CurvePath(
        segments=tuple(curve_from_dict(segment) for segment in data.get("segments", ())),
        closed=bool(data.get("closed", False)), units=data.get("units", ""),
        frame_id=data.get("frame_id", ""), color=data.get("color", ""),
        layer=data.get("layer", ""), schema_version=1)


def from_fitted_primitive(primitive) -> Curve:
    """Translate the current fitted-primitive representation without loss."""
    kind = getattr(primitive.kind, "value", primitive.kind)
    if kind == "line":
        return LineCurve(primitive.start, primitive.end)
    if kind == "arc":
        if primitive.center is None:
            raise ValueError("fitted arc is missing its center")
        from curve_quality import actual_circle
        cx, cy, radius, _ccw, start, sweep = actual_circle(primitive)
        return CircularArcCurve((cx, cy), radius, start, sweep)
    if kind == "spline":
        return PolylineCurve(tuple(primitive.points), "kuka_spline_waypoints")
    raise ValueError(f"unsupported fitted primitive kind: {kind!r}")


def path_from_fitted_primitives(primitives, closed: bool = False, color: str = "",
                                layer: str = "", frame_id: str = "artwork_xy") -> CurvePath:
    curves = tuple(from_fitted_primitive(primitive) for primitive in primitives)
    if closed and curves and _distance(curve_start(curves[0]), curve_end(curves[-1])) > 1e-7:
        # Imported fitted contours sometimes omit an explicit closing primitive.
        curves += (LineCurve(curve_end(curves[-1]), curve_start(curves[0])),)
    return CurvePath(curves, closed=closed, color=color, layer=layer, frame_id=frame_id)


def to_fitted_primitive(curve: Curve, chord_tolerance_mm: float = 0.01,
                        max_spacing_mm: float = 2.0, max_points: int = 12):
    """Convert a portable segment to the current KRL-oriented fit primitive."""
    from primitive_fitting import FittedPrimitive, PrimitiveKind
    if isinstance(curve, LineCurve):
        return FittedPrimitive(PrimitiveKind.LINE, [curve.start, curve.end], 0.0)
    if isinstance(curve, CircularArcCurve):
        if abs(curve.sweep) > math.pi + 1e-8:
            raise ValueError("split circular arcs longer than 180 degrees before KRL conversion")
        start, middle, end = (evaluate_curve(curve, t) for t in (0.0, 0.5, 1.0))
        return FittedPrimitive(PrimitiveKind.ARC, [start, middle, end],
                               0.0, curve.center, curve.radius,
                               curve.sweep > 0, middle)
    if isinstance(curve, PolylineCurve) and curve.motion_hint != "kuka_spline_waypoints":
        if len(curve.points) != 2:
            raise ValueError("generic polyline needs one fitted primitive per segment")
        return FittedPrimitive(PrimitiveKind.LINE,
                               [curve.points[0], curve.points[1]], 0.0)
    sampled = sample_curve(curve, chord_tolerance_mm, max_spacing_mm)
    if len(sampled) > max_points:
        raise ValueError(f"curve needs {len(sampled)} SPL targets; limit is {max_points}")
    return FittedPrimitive(PrimitiveKind.SPLINE, sampled, chord_tolerance_mm)
