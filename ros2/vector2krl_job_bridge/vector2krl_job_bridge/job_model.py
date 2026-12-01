"""Small, dependency-free reader for the accepted-job-v2 preview contract.

The desktop app's ``accepted_plan.validate_plan`` remains authoritative. This
module checks the safety-relevant subset needed to visualize a saved job and
samples its portable 2D curve types without importing the desktop UI/runtime.
"""
from __future__ import annotations

import json
import math
from pathlib import Path


def _finite(value, label):
    if isinstance(value, bool):
        raise ValueError(f"{label} must be a finite number")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a finite number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{label} must be a finite number")
    return number


def _point(value, label):
    if not isinstance(value, list) or len(value) != 2:
        raise ValueError(f"{label} must contain two coordinates")
    return (_finite(value[0], f"{label}[0]"),
            _finite(value[1], f"{label}[1]"))


def _distance(a, b):
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _validate_curve(curve):
    if not isinstance(curve, dict):
        raise ValueError("curve segment must be an object")
    kind = curve.get("kind")
    if kind == "line":
        return _point(curve.get("start"), "line.start"), _point(curve.get("end"), "line.end")
    if kind in ("circular_arc", "elliptical_arc"):
        center = _point(curve.get("center"), f"{kind}.center")
        sweep = _finite(curve.get("sweep_rad"), f"{kind}.sweep_rad")
        start = _finite(curve.get("start_angle_rad"), f"{kind}.start_angle_rad")
        if sweep == 0:
            raise ValueError(f"{kind} sweep must be nonzero")
        if kind == "circular_arc":
            rx = ry = _finite(curve.get("radius"), "circular_arc.radius")
            rotation = 0.0
        else:
            rx = _finite(curve.get("radius_x"), "elliptical_arc.radius_x")
            ry = _finite(curve.get("radius_y"), "elliptical_arc.radius_y")
            rotation = math.radians(_finite(curve.get("rotation_deg"), "elliptical_arc.rotation_deg"))
        if rx <= 0 or ry <= 0:
            raise ValueError(f"{kind} radii must be positive")

        def evaluate(t):
            angle = start + sweep * t
            x, y = rx * math.cos(angle), ry * math.sin(angle)
            c, s = math.cos(rotation), math.sin(rotation)
            return center[0] + c * x - s * y, center[1] + s * x + c * y
        return evaluate(0.0), evaluate(1.0)
    if kind == "cubic_bezier":
        raw = curve.get("control_points")
        if not isinstance(raw, list) or len(raw) != 4:
            raise ValueError("cubic_bezier needs four control points")
        p = [_point(v, "cubic_bezier.control_points") for v in raw]

        def evaluate(t):
            u = 1.0 - t
            b = (u*u*u, 3*u*u*t, 3*u*t*t, t*t*t)
            return tuple(sum(p[i][axis] * b[i] for i in range(4)) for axis in (0, 1))
        return p[0], p[-1]
    if kind == "bspline":
        degree = curve.get("degree")
        if isinstance(degree, bool) or not isinstance(degree, int):
            raise ValueError("bspline.degree must be an integer")
        raw_points, raw_knots = curve.get("control_points"), curve.get("knots")
        if not isinstance(raw_points, list) or len(raw_points) < 2:
            raise ValueError("bspline needs at least two control points")
        if degree < 1 or degree >= len(raw_points):
            raise ValueError("bspline degree is outside its control point range")
        points = [_point(v, "bspline.control_points") for v in raw_points]
        if not isinstance(raw_knots, list) or len(raw_knots) != len(points) + degree + 1:
            raise ValueError("bspline knot count must equal controls + degree + 1")
        knots = [_finite(v, "bspline.knots") for v in raw_knots]
        if knots != sorted(knots) or not knots[degree] < knots[len(points)]:
            raise ValueError("bspline knots must be sorted with a positive domain")
        raw_weights = curve.get("weights", [])
        if not isinstance(raw_weights, list) or raw_weights and len(raw_weights) != len(points):
            raise ValueError("bspline weights must be empty or match control points")
        weights = [_finite(v, "bspline.weights") for v in raw_weights] if raw_weights else [1.0] * len(points)
        if any(weight <= 0 for weight in weights):
            raise ValueError("bspline weights must be positive")

        def evaluate(t):
            n = len(points) - 1
            u = knots[degree] + min(1.0, max(0.0, t)) * (knots[n + 1] - knots[degree])
            if t >= 1.0:
                span = n
            else:
                lo, hi = degree, n + 1
                while lo < hi:
                    mid = (lo + hi) // 2
                    if u < knots[mid]:
                        hi = mid
                    else:
                        lo = mid + 1
                span = max(degree, min(n, lo - 1))
            work = []
            for index in range(span - degree, span + 1):
                w = weights[index]
                work.append([points[index][0] * w, points[index][1] * w, w])
            for r in range(1, degree + 1):
                for j in range(degree, r - 1, -1):
                    index = span - degree + j
                    den = knots[index + degree - r + 1] - knots[index]
                    alpha = 0.0 if den == 0 else (u - knots[index]) / den
                    work[j] = [((1 - alpha) * work[j - 1][axis] + alpha * work[j][axis])
                               for axis in range(3)]
            x, y, w = work[degree]
            return x / w, y / w
        return evaluate(0.0), evaluate(1.0)
    if kind == "polyline":
        raw = curve.get("points")
        if not isinstance(raw, list) or len(raw) < 2:
            raise ValueError("polyline needs at least two points")
        points = [_point(v, "polyline.points") for v in raw]
        return points[0], points[-1]
    raise ValueError(f"unsupported curve kind: {kind!r}")


def validate_job(job):
    """Validate accepted-job-v2 fields consumed by the preview bridge."""
    if not isinstance(job, dict) or job.get("schema_version") != 2:
        raise ValueError("job schema_version must be 2")
    if job.get("units") != "mm":
        raise ValueError("job coordinates must use millimeters")
    frame = job.get("coordinate_frame")
    frame_id = job.get("frame_id")
    if not isinstance(frame, dict) or not isinstance(frame.get("id"), str) or not frame["id"]:
        raise ValueError("coordinate_frame.id is required")
    if frame.get("handedness") != "right" or frame_id != frame["id"]:
        raise ValueError("job frame identity or handedness is invalid")
    placement = job.get("placement_transform")
    if not isinstance(placement, dict) or not isinstance(placement.get("resolved"), bool):
        raise ValueError("placement_transform.resolved is required")
    translation, rotation = placement.get("translation_mm"), placement.get("rotation_xyzw")
    if not isinstance(translation, list) or len(translation) != 3:
        raise ValueError("placement translation_mm must contain three values")
    if not isinstance(rotation, list) or len(rotation) != 4:
        raise ValueError("placement rotation_xyzw must contain four values")
    translation = tuple(_finite(v, "placement translation") for v in translation)
    rotation = tuple(_finite(v, "placement quaternion") for v in rotation)
    norm = math.sqrt(sum(v * v for v in rotation))
    if abs(norm - 1.0) > 1e-6:
        raise ValueError("placement quaternion must be normalized")
    parent_frame = placement.get("parent_frame_id")
    if placement["resolved"] and (not isinstance(parent_frame, str) or not parent_frame):
        raise ValueError("resolved placement requires parent_frame_id")

    tools = job.get("tools")
    if not isinstance(tools, list):
        raise ValueError("tools must be a list")
    tool_by_id = {}
    for tool in tools:
        if not isinstance(tool, dict) or not isinstance(tool.get("tool_id"), str) or not tool["tool_id"]:
            raise ValueError("each tool needs a tool_id")
        if tool["tool_id"] in tool_by_id:
            raise ValueError("tool_id values must be unique")
        tool_by_id[tool["tool_id"]] = tool

    strokes = job.get("strokes")
    if not isinstance(strokes, list):
        raise ValueError("strokes must be a list")
    prior_order = 0
    for stroke in strokes:
        if not isinstance(stroke, dict):
            raise ValueError("each stroke must be an object")
        order = stroke.get("order")
        if isinstance(order, bool) or not isinstance(order, int) or order <= prior_order:
            raise ValueError("stroke order must be strictly increasing")
        prior_order = order
        if stroke.get("motion_type") != "contact_path" or stroke.get("contact_state") != "engaged":
            raise ValueError("preview supports engaged contact_path strokes only")
        if stroke.get("tool_id") not in tool_by_id:
            raise ValueError("stroke references an undefined tool_id")
        path = stroke.get("curve_path")
        if not isinstance(path, dict) or path.get("schema_version") != 1:
            raise ValueError("stroke curve_path schema_version must be 1")
        if path.get("units") != "mm" or path.get("frame_id") != frame_id:
            raise ValueError("stroke curve_path units/frame do not match job")
        segments = path.get("segments")
        if not isinstance(segments, list):
            raise ValueError("curve_path.segments must be a list")
        endpoints = [_validate_curve(segment) for segment in segments]
        if any(_distance(a[1], b[0]) > 1e-6 for a, b in zip(endpoints, endpoints[1:])):
            raise ValueError("curve_path segments are discontinuous")
        closed = path.get("closed", False)
        stroke_closed = stroke.get("closed", False)
        if not isinstance(closed, bool) or not isinstance(stroke_closed, bool):
            raise ValueError("closed flags must be boolean")
        if stroke_closed != closed:
            raise ValueError("stroke closed flag does not match curve_path")
        if closed and endpoints and _distance(endpoints[0][0], endpoints[-1][1]) > 1e-6:
            raise ValueError("closed curve_path does not end at its start")
        fit = stroke.get("fit_validation")
        if not isinstance(fit, dict):
            raise ValueError("stroke fit_validation is required")
        error = fit.get("measured_sampled_error_mm")
        budget = fit.get("error_budget_mm")
        if error is not None and _finite(error, "fit error") < 0:
            raise ValueError("fit error cannot be negative")
        if budget is not None and _finite(budget, "fit error budget") <= 0:
            raise ValueError("fit error budget must be positive")
        if error is not None and budget is not None and float(error) > float(budget) + 1e-9:
            raise ValueError("stroke exceeds its fit error budget")

    return {"frame_id": frame_id, "placement": placement,
            "translation_mm": translation, "rotation_xyzw": rotation,
            "parent_frame_id": parent_frame, "tools": tool_by_id,
            "strokes": strokes}


def load_job(path):
    """Read and validate a JSON accepted-job-v2 document."""
    job = json.loads(Path(path).read_text(encoding="utf-8"))
    return validate_job(job)


def _point_to_segment_distance(point, start, end):
    dx, dy = end[0] - start[0], end[1] - start[1]
    den = dx * dx + dy * dy
    if den <= 1e-24:
        return _distance(point, start)
    t = min(1.0, max(0.0, ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / den))
    return math.hypot(point[0] - start[0] - t * dx, point[1] - start[1] - t * dy)


def sample_curve(curve, chord_error_mm=0.01, max_spacing_mm=2.0, max_depth=24):
    """Sample one v2 curve with chord-error probes and a maximum node spacing."""
    error = _finite(chord_error_mm, "chord error")
    spacing = _finite(max_spacing_mm, "maximum spacing")
    if error <= 0 or spacing <= 0:
        raise ValueError("chord error and maximum spacing must be positive")
    start, end = _validate_curve(curve)
    kind = curve["kind"]
    if kind == "polyline":
        points = [_point(p, "polyline.points") for p in curve["points"]]
        sampled = [points[0]]
        for a, b in zip(points, points[1:]):
            count = max(1, int(math.ceil(_distance(a, b) / spacing)))
            sampled.extend((a[0] + (b[0] - a[0]) * i / count,
                            a[1] + (b[1] - a[1]) * i / count)
                           for i in range(1, count + 1))
        return sampled

    # Rebuild the evaluator after structural validation; all inputs are finite.
    # _validate_curve returns endpoint values; the evaluator constructors below
    # share the same formulas so this file remains dependency-free.
    if kind == "line":
        a, b = start, end
        evaluate = lambda t: (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t)
    elif kind in ("circular_arc", "elliptical_arc"):
        cx, cy = _point(curve["center"], "arc.center")
        rx = ry = float(curve["radius"]) if kind == "circular_arc" else float(curve["radius_x"])
        if kind == "elliptical_arc":
            ry = float(curve["radius_y"])
        rotation = math.radians(float(curve.get("rotation_deg", 0.0)))
        angle, sweep = float(curve["start_angle_rad"]), float(curve["sweep_rad"])
        c, s = math.cos(rotation), math.sin(rotation)

        def evaluate(t):
            theta = angle + sweep * t
            x, y = rx * math.cos(theta), ry * math.sin(theta)
            return cx + c*x - s*y, cy + s*x + c*y
    elif kind == "cubic_bezier":
        p = [_point(v, "cubic_bezier.control_points") for v in curve["control_points"]]

        def evaluate(t):
            u = 1.0 - t
            b = (u*u*u, 3*u*u*t, 3*u*t*t, t*t*t)
            return tuple(sum(p[i][axis] * b[i] for i in range(4)) for axis in (0, 1))
    else:  # B-spline
        degree = curve["degree"]
        knots = [float(v) for v in curve["knots"]]
        controls = [_point(v, "bspline.control_points") for v in curve["control_points"]]
        weights = [float(v) for v in curve.get("weights", [])] or [1.0] * len(controls)
        n = len(controls) - 1

        def evaluate(t):
            u = knots[degree] + min(1.0, max(0.0, t)) * (knots[n + 1] - knots[degree])
            if t >= 1.0:
                span = n
            else:
                lo, hi = degree, n + 1
                while lo < hi:
                    mid = (lo + hi) // 2
                    if u < knots[mid]:
                        hi = mid
                    else:
                        lo = mid + 1
                span = max(degree, min(n, lo - 1))
            work = [[controls[i][0] * weights[i], controls[i][1] * weights[i], weights[i]]
                    for i in range(span - degree, span + 1)]
            for r in range(1, degree + 1):
                for j in range(degree, r - 1, -1):
                    index = span - degree + j
                    den = knots[index + degree - r + 1] - knots[index]
                    alpha = 0.0 if den == 0 else (u - knots[index]) / den
                    work[j] = [(1-alpha) * work[j-1][axis] + alpha * work[j][axis]
                               for axis in range(3)]
            x, y, w = work[degree]
            return x / w, y / w

    output = [evaluate(0.0)]

    def subdivide(t0, p0, t1, p1, depth):
        span = t1 - t0
        probes = [evaluate(t0 + span * fraction)
                  for fraction in (0.125, 0.25, 0.375, 0.5, 0.625, 0.75, 0.875)]
        deviation = max(_point_to_segment_distance(p, p0, p1) for p in probes)
        if deviation <= error and _distance(p0, p1) <= spacing:
            output.append(p1)
            return
        if depth >= max_depth:
            raise ValueError("curve sampling did not meet chord-error/spacing limits")
        tm = (t0 + t1) * 0.5
        pm = evaluate(tm)
        subdivide(t0, p0, tm, pm, depth + 1)
        subdivide(tm, pm, t1, p1, depth + 1)

    subdivide(0.0, output[0], 1.0, evaluate(1.0), 0)
    return output


def sample_path(path, chord_error_mm=0.01, max_spacing_mm=2.0):
    if not isinstance(path, dict) or not isinstance(path.get("segments"), list):
        raise ValueError("curve_path.segments must be a list")
    points = []
    for curve in path["segments"]:
        sampled = sample_curve(curve, chord_error_mm, max_spacing_mm)
        points.extend(sampled if not points else sampled[1:])
    return points


def apply_placement(x_mm, y_mm, translation_mm, rotation_xyzw):
    """Transform local (x,y,0) by xyzw quaternion and mm translation."""
    x, y = _finite(x_mm, "x"), _finite(y_mm, "y")
    qx, qy, qz, qw = (_finite(v, "quaternion") for v in rotation_xyzw)
    # q * v * conjugate(q), specialized to v=(x,y,0).
    tx = 2.0 * (qy * 0.0 - qz * y)
    ty = 2.0 * (qz * x - qx * 0.0)
    tz = 2.0 * (qx * y - qy * x)
    rx = x + qw * tx + (qy * tz - qz * ty)
    ry = y + qw * ty + (qz * tx - qx * tz)
    rz = 0.0 + qw * tz + (qx * ty - qy * tx)
    dx, dy, dz = (_finite(v, "translation") for v in translation_mm)
    return ((rx + dx) / 1000.0, (ry + dy) / 1000.0, (rz + dz) / 1000.0)

