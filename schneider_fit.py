"""Independent adaptive cubic Bézier fitting for benchmark comparison.

This module implements the method described by Philip J. Schneider in
"An Algorithm for Automatically Fitting Digitized Curves" (Graphics Gems,
1990). It is deliberately separate from the production fitter: callers must
check the resulting continuous curves and any controller waypoint
approximation against their own millimeter error budget.
"""
from __future__ import annotations

import math
from typing import Iterable, List, Sequence, Tuple

import numpy as np

from curve_model import CubicBezierCurve

Point = Tuple[float, float]


def _unit(vector: np.ndarray, fallback: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vector))
    if norm <= 1e-14:
        norm = float(np.linalg.norm(fallback))
        if norm <= 1e-14:
            return np.asarray((1.0, 0.0))
        return fallback / norm
    return vector / norm


def _bezier(points: np.ndarray, parameters: np.ndarray,
            left: np.ndarray, right: np.ndarray) -> np.ndarray:
    """Least-squares cubic controls with fixed endpoints and endpoint tangents."""
    p0, p3 = points[0], points[-1]
    one_minus = 1.0 - parameters
    b1 = 3.0 * one_minus**2 * parameters
    b2 = 3.0 * one_minus * parameters**2
    base = (one_minus**3)[:, None] * p0 + (3.0 * one_minus**2 * parameters)[:, None] * p0
    base += (3.0 * one_minus * parameters**2)[:, None] * p3 + (parameters**3)[:, None] * p3
    a1 = b1[:, None] * left[None, :]
    a2 = b2[:, None] * right[None, :]
    c00 = float(np.sum(a1 * a1))
    c01 = float(np.sum(a1 * a2))
    c11 = float(np.sum(a2 * a2))
    residual = points - base
    x0 = float(np.sum(a1 * residual))
    x1 = float(np.sum(a2 * residual))
    determinant = c00 * c11 - c01 * c01
    chord = float(np.linalg.norm(p3 - p0))
    epsilon = max(1e-9, 1e-6 * chord)
    if abs(determinant) <= 1e-18:
        alpha_left = alpha_right = 0.0
    else:
        alpha_left = (x0 * c11 - x1 * c01) / determinant
        alpha_right = (c00 * x1 - c01 * x0) / determinant
    if alpha_left <= epsilon or alpha_right <= epsilon:
        alpha_left = alpha_right = chord / 3.0
    return np.asarray((p0, p0 + left * alpha_left,
                       p3 + right * alpha_right, p3), dtype=float)


def _evaluate(controls: np.ndarray, u: np.ndarray) -> np.ndarray:
    v = 1.0 - u
    return (v**3)[:, None] * controls[0] + (3.0 * v**2 * u)[:, None] * controls[1] + \
        (3.0 * v * u**2)[:, None] * controls[2] + (u**3)[:, None] * controls[3]


def _derivatives(controls: np.ndarray, u: float):
    v = 1.0 - u
    first = 3.0 * (v*v*(controls[1]-controls[0]) +
                    2.0*v*u*(controls[2]-controls[1]) +
                    u*u*(controls[3]-controls[2]))
    second = 6.0 * (v*(controls[2]-2*controls[1]+controls[0]) +
                    u*(controls[3]-2*controls[2]+controls[1]))
    return first, second


def _reparameterize(points: np.ndarray, controls: np.ndarray,
                    parameters: np.ndarray) -> np.ndarray:
    result = parameters.copy()
    for i in range(1, len(points)-1):
        q = float(result[i])
        value = _evaluate(controls, np.asarray([q]))[0]
        first, second = _derivatives(controls, q)
        delta = value - points[i]
        denominator = float(np.dot(first, first) + np.dot(delta, second))
        if abs(denominator) > 1e-14:
            result[i] = min(1.0, max(0.0, q - float(np.dot(delta, first)) / denominator))
    result[0], result[-1] = 0.0, 1.0
    return result


def _fit_recursive(points: np.ndarray, left: np.ndarray, right: np.ndarray,
                   tolerance_sq: float, depth: int, output: list) -> None:
    if len(points) < 2:
        return
    if len(points) == 2:
        distance = float(np.linalg.norm(points[1] - points[0])) / 3.0
        controls = np.asarray((points[0], points[0] + left * distance,
                               points[1] + right * distance, points[1]))
        output.append(controls)
        return

    segment_lengths = np.linalg.norm(np.diff(points, axis=0), axis=1)
    parameters = np.r_[0.0, np.cumsum(segment_lengths)]
    if parameters[-1] <= 1e-14:
        return
    parameters /= parameters[-1]
    controls = _bezier(points, parameters, left, right)
    residual = _evaluate(controls, parameters) - points
    errors_sq = np.einsum("ij,ij->i", residual, residual)
    split = int(np.argmax(errors_sq))
    error_sq = float(errors_sq[split])
    if error_sq <= tolerance_sq:
        output.append(controls)
        return

    # Newton reparameterization helps smooth spans converge before splitting.
    if error_sq <= 16.0 * tolerance_sq:
        for _ in range(5):
            updated = _reparameterize(points, controls, parameters)
            if np.any(np.diff(updated) <= 1e-8):
                break
            parameters = updated
            controls = _bezier(points, parameters, left, right)
            residual = _evaluate(controls, parameters) - points
            errors_sq = np.einsum("ij,ij->i", residual, residual)
            split = int(np.argmax(errors_sq))
            error_sq = float(errors_sq[split])
            if error_sq <= tolerance_sq:
                output.append(controls)
                return

    if depth >= 32 or len(points) < 4:
        # Preserve the requested fit budget by splitting into exact line-like
        # cubics rather than returning an over-budget approximation.
        for a, b in zip(points, points[1:]):
            delta = b - a
            output.append(np.asarray((a, a + delta / 3.0,
                                      a + 2.0 * delta / 3.0, b)))
        return
    split = min(len(points) - 2, max(1, split))
    center = _unit(points[split - 1] - points[split + 1],
                   points[split - 1] - points[split])
    _fit_recursive(points[:split+1], left, center, tolerance_sq, depth+1, output)
    _fit_recursive(points[split:], -center, right, tolerance_sq, depth+1, output)


def fit_polyline(points: Sequence[Point], max_error_mm: float,
                 protected_corner_indices: Iterable[int] = ()) -> List[CubicBezierCurve]:
    """Fit one or more cubic curves, splitting at caller-protected corners.

    ``max_error_mm`` is used as a point-to-curve fitting target. Consumers
    should still validate the returned curves in both directions and validate
    the final controller representation independently.
    """
    tolerance = float(max_error_mm)
    if not math.isfinite(tolerance) or tolerance <= 0:
        raise ValueError("max_error_mm must be positive and finite")
    clean = []
    for point in points:
        p = (float(point[0]), float(point[1]))
        if not clean or math.dist(clean[-1], p) > 1e-12:
            clean.append(p)
    if len(clean) < 2:
        raise ValueError("at least two distinct points are required")
    corners = sorted({int(i) for i in protected_corner_indices if 0 < int(i) < len(clean)-1})
    bounds = [0] + corners + [len(clean)-1]
    fitted = []
    for start, end in zip(bounds, bounds[1:]):
        span = np.asarray(clean[start:end+1], dtype=float)
        if len(span) < 2:
            continue
        left = _unit(span[1] - span[0], span[-1] - span[0])
        right = _unit(span[-2] - span[-1], span[0] - span[-1])
        output = []
        _fit_recursive(span, left, right, tolerance*tolerance, 0, output)
        for controls in output:
            fitted.append(CubicBezierCurve(tuple(tuple(map(float, p)) for p in controls)))
    return fitted

