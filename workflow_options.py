"""Source-specific import and geometry policies for the three artwork workflows."""

import math
from config import build_geometry_options, build_import_settings
from geometry_engine import ContourInfo, GeometryEngine, GeometryReport, polyline_length, signed_area
from primitive_fitting import FittedPrimitive, PrimitiveFitOptions, PrimitiveKind, fit_primitives
from reconstruction import primitive_points, sampled_error
from text_geometry import FONT_REPLACEMENT_LAYER

HIGH_VECTOR = "High quality vector"
LOW_VECTOR = "Low quality vector"
IMAGE = "Image"
WORKFLOWS = (HIGH_VECTOR, LOW_VECTOR, IMAGE)


HIGH_VECTOR_ERROR_MM = 0.01


def _repair_source_fit(points, primitives):
    """Replace only inaccurate fitted spans with their original source edges."""
    repaired = []
    cursor = 0
    replaced = 0
    positions = {point: index for index, point in enumerate(points)}
    for primitive in primitives:
        if cursor >= len(points) - 1 or primitive.start != points[cursor]:
            return None, 0
        end = positions.get(primitive.end)
        if end is not None and end <= cursor:
            end = None
        if end is None:
            return None, 0
        source_span = points[cursor:end + 1]
        local_error = (0.0 if primitive.kind is PrimitiveKind.LINE and len(source_span) == 2
                       else sampled_error(
                           source_span, primitive_points([primitive], HIGH_VECTOR_ERROR_MM / 8),
                           HIGH_VECTOR_ERROR_MM / 2, max_error=HIGH_VECTOR_ERROR_MM))
        if local_error > HIGH_VECTOR_ERROR_MM:
            repaired.extend(FittedPrimitive(PrimitiveKind.LINE, [a, b], 0.0)
                            for a, b in zip(source_span, source_span[1:]))
            replaced += 1
        else:
            repaired.append(primitive)
        cursor = end
    return (repaired, replaced) if cursor == len(points) - 1 else (None, 0)


def _exact_vector_path(native, options):
    from dataclasses import replace
    from curve_model import CircularArcCurve, LineCurve, sample_curve, to_fitted_primitive
    if not native or not any(isinstance(c, (LineCurve, CircularArcCurve)) for c in native.segments):
        return []
    primitives = []
    for curve in native.segments:
        if isinstance(curve, LineCurve):
            if curve.start != curve.end:
                primitives.append(to_fitted_primitive(curve))
        elif isinstance(curve, CircularArcCurve):
            pieces = max(1, math.ceil(abs(curve.sweep) / math.pi))
            sweep = curve.sweep / pieces
            for i in range(pieces):
                part = replace(curve, start_angle=curve.start_angle + i * sweep, sweep=sweep)
                primitives.append(to_fitted_primitive(part))
        else:
            points = sample_curve(curve, max_chord_error_mm=HIGH_VECTOR_ERROR_MM / 4)
            primitives.extend(fit_primitives(points, options=options))
    return primitives


def direct_vector_geometry(contours, output_profile=None):
    """Fit source circular runs; retain the imported contour as the reference."""
    from motion_cost import MotionCostProfile, estimate_drawing_cost
    output_profile = output_profile or MotionCostProfile()
    report = GeometryReport(
        input_contours=len(contours), input_points=sum(len(c) for c in contours))
    result = []
    for index, raw in enumerate(contours, 1):
        points = list(raw)
        if len(points) < 2:
            raise ValueError(f"Vector contour {index} has fewer than two points")
        closed = len(points) > 2 and points[0] == points[-1]
        fit_options = PrimitiveFitOptions(
            generate_arcs=True, generate_lines=True, generate_splines=False,
            spline_policy="linearize", max_deviation_mm=HIGH_VECTOR_ERROR_MM,
            line_tolerance_mm=HIGH_VECTOR_ERROR_MM / 2,
            arc_tolerance_mm=HIGH_VECTOR_ERROR_MM / 2,
            minimum_line_length_mm=0.0,
            minimum_arc_length_mm=0.02,
            minimum_arc_sweep_deg=1.0,
            minimum_radius_mm=0.001,
            preserve_corners=True, force_corner_lines=True)
        exact = _exact_vector_path(getattr(raw, "native_path", None), fit_options)
        if exact and (not estimate_drawing_cost(exact, output_profile)["output_feasible"]
                      or math.dist(exact[0].start, points[0]) > 1e-7
                      or math.dist(exact[-1].end, points[-1]) > 1e-7):
            exact = []
        primitives = exact or fit_primitives(points, options=fit_options)
        if not primitives:
            raise ValueError(f"Vector contour {index} produced no robot motion")
        measured = sampled_error(points,
                                 primitive_points(primitives, HIGH_VECTOR_ERROR_MM / 8),
                                 HIGH_VECTOR_ERROR_MM / 2, max_error=HIGH_VECTOR_ERROR_MM)
        selection = "native lines and circles" if exact else "source arc fit"
        if exact and measured > HIGH_VECTOR_ERROR_MM:
            primitives = fit_primitives(points, options=fit_options)
            measured = sampled_error(points, primitive_points(primitives, HIGH_VECTOR_ERROR_MM / 8),
                                     HIGH_VECTOR_ERROR_MM / 2, max_error=HIGH_VECTOR_ERROR_MM)
            selection = "source arc fit"
        fallback = measured > HIGH_VECTOR_ERROR_MM
        if fallback:
            repaired, count = _repair_source_fit(points, primitives)
            if repaired is not None and count:
                repaired_error = sampled_error(
                    points, primitive_points(repaired, HIGH_VECTOR_ERROR_MM / 8),
                    HIGH_VECTOR_ERROR_MM / 2, max_error=HIGH_VECTOR_ERROR_MM)
                if repaired_error <= HIGH_VECTOR_ERROR_MM:
                    primitives = repaired
                    measured = repaired_error
                    report.warnings.append(
                        f"Contour {index}: {count} inaccurate fitted span(s) restored as source LIN edges")
                    fallback = False
                    selection = "source arc fit with LIN repair"
        if fallback:
            primitives = [FittedPrimitive(PrimitiveKind.LINE, [a, b], 0.0)
                          for a, b in zip(points, points[1:])]
            report.warnings.append(
                f"Contour {index}: curved fit exceeded {HIGH_VECTOR_ERROR_MM:g} mm; source LIN segments retained")
            measured = 0.0
            selection = "source LIN fallback"
        output_cost = estimate_drawing_cost(primitives, output_profile)
        if not output_cost["output_feasible"]:
            primitives = [FittedPrimitive(PrimitiveKind.LINE, [a, b], 0.0)
                          for a, b in zip(points, points[1:])]
            report.warnings.append(
                f"Contour {index}: {output_cost['output_issue']}; source LIN segments retained")
            measured = 0.0
            fallback = True
            selection = "source LIN output fallback"
        result.append(ContourInfo(
            index=index, points=points, closed=closed,
            length_mm=polyline_length(points),
            area_mm2=abs(signed_area(points)) if closed else 0.0,
            original_point_count=len(points),
            primitives=primitives, measured_error_mm=measured,
            error_budget_mm=HIGH_VECTOR_ERROR_MM,
            reconstruction_fallback=fallback,
            fit_selection=selection,
            color=getattr(raw, "color", ""), layer=getattr(raw, "layer", ""),
            imported_points=tuple(raw), source_curve_path=getattr(raw, "native_path", None)))
    report.output_contours = len(result)
    report.output_points = report.input_points
    report.closed_loops = sum(c.closed for c in result)
    GeometryEngine._collect_segment_stats(result, report)
    return result, report


def image_geometry_with_text(contours, options, output_profile=None):
    """Use image repair for traced pixels and close source fitting for approved text."""
    traced = [c for c in contours if getattr(c, "layer", "") != FONT_REPLACEMENT_LAYER]
    lettering = [c for c in contours if getattr(c, "layer", "") == FONT_REPLACEMENT_LAYER]
    if traced:
        result, report = GeometryEngine().process(
            traced, options, output_profile=output_profile)
    else:
        result, report = [], GeometryReport()
    if lettering:
        text_result, text_report = direct_vector_geometry(
            lettering, output_profile)
        result.extend(text_result)
        report.warnings.extend(text_report.warnings)
        report.closed_loops += text_report.closed_loops
        report.input_points += text_report.input_points
        report.output_points += text_report.output_points
    for index, info in enumerate(result, 1):
        info.index = index
    report.input_contours = len(contours)
    report.output_contours = len(result)
    GeometryEngine._collect_segment_stats(result, report)
    return result, report


def import_settings(cfg, workflow):
    settings = build_import_settings(cfg)
    # Travel order belongs to the toolpath stage, after colors/tools are known.
    settings.optimize_order = False
    if workflow == HIGH_VECTOR:
        # Flatten source curves finely and retain even short supplied paths.
        # The 0.01 mm motion budget does not benefit from 0.001 mm source
        # flattening; 0.0025 mm leaves room for fitting and cuts dense paths.
        settings.curve_tolerance = min(settings.curve_tolerance, 0.0025)
        settings.min_contour_length = 0.0
        settings.close_tolerance = 0.0
        settings.optimize_order = False
    return settings


def geometry_options(cfg, workflow, budget):
    if workflow == HIGH_VECTOR:
        raise ValueError("High quality vector uses direct_vector_geometry")
    options = build_geometry_options(cfg)
    options.allocate_vector_detail = workflow == LOW_VECTOR
    options.image_join_aware = workflow == IMAGE
    if cfg["geo.workflow"] == "Preserve source":
        options.enable_smoothing = False
        options.enable_resample = False
        options.min_point_spacing_mm = 0.0
    options.total_error_mm = budget
    options.validate_total_error = True
    options.primitive_fit_tolerance_mm = budget
    options.line_tolerance_mm = min(options.line_tolerance_mm, budget)
    options.arc_tolerance_mm = min(options.arc_tolerance_mm, budget)
    options.spline_tolerance_mm = min(options.spline_tolerance_mm, budget)
    return options
