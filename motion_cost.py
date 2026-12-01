"""Estimate accepted drawing cost using the current KUKA conversion rules.

This is a geometry-stage estimate: it counts emitted drawing motions and pose
targets for one contour. Travel/setup moves and complete program bytes depend
on the later toolpath/export stages and are intentionally not included.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from primitive_fitting import FittedPrimitive, PrimitiveKind
from reconstruction import primitive_points


@dataclass(frozen=True)
class MotionCostProfile:
    """Output settings that can change fit selection or feasibility."""

    target: str = "kuka_krl"
    curve_mode: str = "spline_blocks"
    curve_tolerance_mm: float = 0.05
    decimals: int = 3

    @classmethod
    def from_controller(cls, controller) -> "MotionCostProfile":
        target = getattr(controller, "target", "kuka_krl")
        target = getattr(target, "value", target)
        return cls(
            target=str(target),
            curve_mode=str(getattr(controller, "curve_mode", "spline_blocks")),
            curve_tolerance_mm=float(getattr(controller, "curve_tolerance_mm", 0.05)),
            decimals=int(getattr(controller, "decimals", 3)),
        )


def _rounded(point, decimals):
    return tuple(round(float(value), decimals) for value in point)


def estimate_drawing_cost(primitives: list[FittedPrimitive],
                          profile: MotionCostProfile | None = None,
                          maximum_spline_points: int = 12) -> dict:
    """Return profile-aware drawing motion/target counts and feasibility.

    The modes and expansion rules mirror ``MotionPlanner.build``. A CIRC has
    one motion and two pose targets (auxiliary and endpoint); each SPL waypoint
    after the span start is one motion/target. The estimator also applies the
    same rounded three-point arc validation used before export.
    """
    profile = profile or MotionCostProfile()
    result = {
        "drawing_motions": 0,
        "drawing_targets": 0,
        "spline_blocks": 0,
        "output_feasible": True,
        "output_issue": "",
        "output_profile": profile,
    }
    if not primitives:
        result.update(output_feasible=False, output_issue="empty primitive path")
        return result
    if profile.target != "kuka_krl":
        result.update(output_feasible=False,
                      output_issue=f"no production emitter for {profile.target}")
        return result
    if profile.curve_mode not in {"spline_blocks", "auto", "linear_only"}:
        result.update(output_feasible=False,
                      output_issue=f"unsupported curve mode {profile.curve_mode}")
        return result
    if (not math.isfinite(profile.curve_tolerance_mm) or
            profile.curve_tolerance_mm <= 0 or not 1 <= profile.decimals <= 6):
        result.update(output_feasible=False,
                      output_issue="invalid curve tolerance or coordinate precision")
        return result

    # MotionPlanner runs this preflight for all curve modes before conversion.
    try:
        from motion_validation import validate_primitives
        points = [primitives[0].start] + [primitive.end for primitive in primitives]
        validate_primitives(primitives, points, profile.decimals)
    except (ValueError, ArithmeticError) as exc:
        result.update(output_feasible=False, output_issue=str(exc))
        return result

    mode = profile.curve_mode
    tolerance = max(0.001, profile.curve_tolerance_mm)
    if mode == "linear_only":
        drawing = primitive_points(primitives, tolerance)
        count = max(0, len(drawing) - 1)
        result["drawing_motions"] = count
        result["drawing_targets"] = count
        return result

    if mode == "spline_blocks":
        for primitive in primitives:
            if primitive.kind is PrimitiveKind.LINE:
                result["drawing_motions"] += 1
                result["drawing_targets"] += 1
            elif primitive.kind is PrimitiveKind.ARC:
                result["drawing_motions"] += 1
                result["drawing_targets"] += 2
            elif primitive.kind is PrimitiveKind.SPLINE:
                if len(primitive.points) > maximum_spline_points:
                    result.update(output_feasible=False,
                                  output_issue=("SPL span has "
                                      f"{len(primitive.points)} points; configured limit is "
                                      f"{maximum_spline_points}"))
                    return result
                result["drawing_motions"] += len(primitive.points) - 1
                result["drawing_targets"] += len(primitive.points) - 1
            else:
                result.update(output_feasible=False,
                              output_issue=f"unsupported primitive kind {primitive.kind}")
                return result
        result["spline_blocks"] = 1 if result["drawing_motions"] else 0

        # MotionPlanner rejects SPL hops at or below 0.5 mm. Check the points
        # at the controller's configured output precision as well.
        previous = _rounded(primitives[0].start, profile.decimals)
        for primitive in primitives:
            if primitive.kind is PrimitiveKind.SPLINE:
                for point in primitive.points[1:]:
                    target = _rounded(point, profile.decimals)
                    if math.dist(previous, target) <= 0.5:
                        result.update(output_feasible=False,
                                      output_issue=("rounded SPL hop is 0.5 mm or shorter; "
                                                    "increase spacing or use LIN"))
                        return result
                    previous = target
            else:
                previous = _rounded(primitive.end, profile.decimals)
        return result

    # `auto` emits lines and arcs directly and expands only freeform spans to
    # LIN targets, matching MotionPlanner's current conversion path.
    for primitive in primitives:
        if primitive.kind is PrimitiveKind.LINE:
            result["drawing_motions"] += 1
            result["drawing_targets"] += 1
        elif primitive.kind is PrimitiveKind.ARC:
            result["drawing_motions"] += 1
            result["drawing_targets"] += 2
        elif primitive.kind is PrimitiveKind.SPLINE:
            count = max(0, len(primitive_points([primitive], tolerance)) - 1)
            result["drawing_motions"] += count
            result["drawing_targets"] += count
        else:
            result.update(output_feasible=False,
                          output_issue=f"unsupported primitive kind {primitive.kind}")
            return result
    return result
