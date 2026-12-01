"""Controller-neutral curve evaluation, sampling, and interchange checks."""
import json
import unittest

from curve_model import (
    BSplineCurve, CubicBezierCurve, CurvePath, EllipticalArcCurve,
    LineCurve, PolylineCurve, evaluate_curve, path_from_dict,
    path_from_fitted_primitives, sample_curve, sample_path,
    to_fitted_primitive,
)
from primitive_fitting import FittedPrimitive, PrimitiveKind


class CurveModelTests(unittest.TestCase):
    def test_cubic_and_equivalent_bspline_evaluate_identically(self):
        controls = ((0, 0), (1, 2), (3, 2), (4, 0))
        cubic = CubicBezierCurve(controls)
        spline = BSplineCurve(3, (0, 0, 0, 0, 1, 1, 1, 1), controls)
        for t in (0.0, 0.1, 0.25, 0.5, 0.9, 1.0):
            actual = evaluate_curve(spline, t)
            expected = evaluate_curve(cubic, t)
            self.assertAlmostEqual(actual[0], expected[0], places=10)
            self.assertAlmostEqual(actual[1], expected[1], places=10)

    def test_adaptive_sampling_respects_spacing_and_endpoints(self):
        curve = CubicBezierCurve(((0, 0), (0, 5), (5, 5), (5, 0)))
        points = sample_curve(curve, max_chord_error_mm=0.02,
                              max_spacing_mm=0.5)
        self.assertEqual(points[0], (0.0, 0.0))
        self.assertEqual(points[-1], (5.0, 0.0))
        self.assertTrue(all(((b[0]-a[0])**2 + (b[1]-a[1])**2)**0.5 <= 0.500001
                            for a, b in zip(points, points[1:])))

    def test_path_serialization_keeps_frame_layers_and_curve_data(self):
        path = CurvePath(
            segments=(LineCurve((0, 0), (2, 0)),
                      EllipticalArcCurve((2, 1), 2, 1, 0, -1.5707963267948966,
                                         1.5707963267948966)),
            color="#123abc", layer="engrave", frame_id="cell_base")
        round_trip = path_from_dict(json.loads(json.dumps(path.to_dict())))
        self.assertEqual(round_trip, path)
        self.assertEqual(round_trip.frame_id, "cell_base")
        self.assertEqual(round_trip.color, "#123abc")
        self.assertTrue(round_trip.is_continuous())
        self.assertEqual(sample_path(round_trip, 0.01, 0.25)[0], (0.0, 0.0))

    def test_fitted_spline_is_marked_as_controller_waypoints(self):
        primitives = [
            FittedPrimitive(PrimitiveKind.LINE, [(0, 0), (1, 0)]),
            FittedPrimitive(PrimitiveKind.SPLINE, [(1, 0), (1.5, 0.2), (2, 0)]),
            FittedPrimitive(PrimitiveKind.LINE, [(2, 0), (3, 0)]),
        ]
        path = path_from_fitted_primitives(primitives, color="#ff0000", layer="red")
        spline = path.segments[1]
        self.assertIsInstance(spline, PolylineCurve)
        self.assertEqual(spline.motion_hint, "kuka_spline_waypoints")
        self.assertIsInstance(to_fitted_primitive(spline, max_spacing_mm=1.0),
                              FittedPrimitive)
        self.assertTrue(path.is_continuous())


if __name__ == "__main__":
    unittest.main()
