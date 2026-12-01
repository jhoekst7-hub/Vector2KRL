"""Independent, sampled artwork-to-fit diagnostics in artwork millimetres."""
import numpy as np
import shapely
from curve_model import sample_path
from reconstruction import primitive_points


def _worst(a, b, spacing):
    samples = shapely.get_coordinates(shapely.segmentize(a, spacing))
    points = shapely.points(samples)
    # Index individual segments so large source paths avoid a full scan per sample.
    coords = shapely.get_coordinates(b)
    tree = shapely.STRtree(shapely.linestrings(np.stack((coords[:-1], coords[1:]), axis=1)))
    indices, distances = tree.query_nearest(points, all_matches=False, return_distance=True)
    slot = int(distances.argmax())
    point = points[indices[0, slot]]
    segment = tree.geometries[indices[1, slot]]
    pair = shapely.get_coordinates(shapely.shortest_line(point, segment))
    return float(distances[slot]), pair.tolist()


def inspect_contour(contour, imported):
    tolerance = contour.error_budget_mm or 0.05
    chord = min(0.002, tolerance / 12)
    spacing = min(0.05, tolerance / 2)
    native = contour.source_curve_path
    reference = sample_path(native, chord, spacing * 4) if native else imported
    source = shapely.LineString(reference)
    fitted = shapely.LineString(primitive_points(contour.primitives, chord))
    forward = _worst(source, fitted, spacing)
    reverse = _worst(fitted, source, spacing)
    error, pair = forward if forward[0] >= reverse[0] else (reverse[0], reverse[1][::-1])
    import_error = None
    if native:
        flat = shapely.LineString(imported)
        import_error = max(_worst(source, flat, spacing)[0], _worst(flat, source, spacing)[0])
    return dict(index=contour.index, error=error, import_error=import_error,
                source=reference, fitted=shapely.get_coordinates(fitted).tolist(),
                pair=pair, fallback=contour.reconstruction_fallback, budget=tolerance)
