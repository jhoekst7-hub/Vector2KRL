"""Raster contour cleanup before robot-motion fitting.

This stage removes pixel-scale waviness from traced image boundaries while
keeping the fitted contour close to the imported trace. Robot primitive fitting
is a separate operation with its own error budget.
"""
from __future__ import annotations

import math


def _rdp(points, tolerance):
    """Small dependency-free Douglas–Peucker fallback for optional Shapely."""
    if len(points) <= 2:
        return list(points)
    keep={0,len(points)-1}
    pending=[(0,len(points)-1)]
    while pending:
        start,end=pending.pop()
        a=points[start];b=points[end]
        dx=b[0]-a[0];dy=b[1]-a[1]
        den=dx*dx+dy*dy
        best_distance=-1.0;best_index=None
        for index in range(start+1,end):
            px,py=points[index]
            if den<=1e-24:
                distance=math.hypot(px-a[0],py-a[1])
            else:
                t=max(0.0,min(1.0,((px-a[0])*dx+(py-a[1])*dy)/den))
                distance=math.hypot(px-(a[0]+t*dx),py-(a[1]+t*dy))
            if distance>best_distance:
                best_distance=distance;best_index=index
        if best_index is not None and best_distance>tolerance:
            keep.add(best_index)
            pending.extend(((start,best_index),(best_index,end)))
    return [points[index] for index in sorted(keep)]


def fit_image_contours(contours, max_shift_mm: float, window_mm: float):
    """Return smoothed raster contours and a compact stage report.

    Each candidate is checked against its imported contour. If simplification
    exceeds the configured shift, the smoother unsimplified path is tried; if
    that also exceeds the limit, the original contour is retained.
    """
    from color_trace import ColoredContour
    from reconstruction import sampled_error
    from shape_noise import reconstruct
    try:
        from shapely.geometry import LineString
    except ImportError:
        LineString=None

    shift = float(max_shift_mm)
    window = float(window_mm)
    if not math.isfinite(shift) or not math.isfinite(window) or shift < 0 or window <= 0:
        raise ValueError(
            "Contour-fit shift and window must be finite; shift must be nonnegative "
            "and window must be positive")

    output = []
    max_error = 0.0
    input_points = output_points = fallback_count = 0
    fallback_details = []
    if shift <= 0:
        return list(contours), dict(max_shift_mm=0.0, input_points=sum(map(len, contours)),
                                    output_points=sum(map(len, contours)),
                                    fallback_contours=0, fallback_details=[])

    simplify_tolerance = max(0.005, min(0.02, shift * 0.4))
    sample_step = max(0.002, min(0.01, shift * 0.25))
    for source in contours:
        points = list(source)
        source_index = len(output) + 1
        input_points += len(points)
        if (getattr(source, "layer", "") == "font replacement" or
                len(points) < 4):
            fitted = points
            error = 0.0
        else:
            smooth = reconstruct(points, (), shift, window)
            try:
                if LineString is None:
                    raise ImportError("Shapely is optional")
                simplified = list(LineString(smooth).simplify(
                    simplify_tolerance, preserve_topology=True).coords)
                if len(simplified) < 2:
                    simplified = smooth
            except ImportError:
                simplified = _rdp(smooth,simplify_tolerance)
            except Exception:
                simplified = _rdp(smooth,simplify_tolerance)
            simplified_error = sampled_error(points, simplified, sample_step,
                                             max_error=shift)
            error = simplified_error
            fitted = simplified
            if error > shift:
                error = sampled_error(points, smooth, sample_step,
                                      max_error=shift)
                fitted = smooth
            if error > shift:
                fallback_details.append(dict(
                    contour_index=source_index,
                    simplified_shift_mm=simplified_error,
                    smoothed_shift_mm=error,
                    reason="simplified and smoothed paths exceed maximum shift"))
                fitted = points
                error = 0.0
                fallback_count += 1
        output.append(ColoredContour(
            fitted, getattr(source, "color", ""), getattr(source, "layer", ""),
            getattr(source, "native_path", None),
            getattr(source, "trace_mode", "boundary")))
        output_points += len(fitted)
        max_error = max(max_error, error)
    return output, dict(max_shift_mm=max_error, input_points=input_points,
                        output_points=output_points,
                        fallback_contours=fallback_count,
                        fallback_details=fallback_details)
