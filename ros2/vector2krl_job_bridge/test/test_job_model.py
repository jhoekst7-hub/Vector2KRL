import math
import unittest

from vector2krl_job_bridge.job_model import apply_placement, sample_curve, validate_job


def job_fixture():
    return {
        "schema_version": 2,
        "units": "mm",
        "frame_id": "artwork_xy",
        "coordinate_frame": {"id": "artwork_xy", "handedness": "right"},
        "placement_transform": {
            "parent_frame_id": None,
            "translation_mm": [0, 0, 0],
            "rotation_xyzw": [0, 0, 0, 1],
            "resolved": False,
        },
        "tools": [{"tool_id": "pen-red", "color": {"hex": "#ff0000"}}],
        "strokes": [{
            "order": 1,
            "motion_type": "contact_path",
            "contact_state": "engaged",
            "tool_id": "pen-red",
            "closed": False,
            "curve_path": {
                "schema_version": 1,
                "units": "mm",
                "frame_id": "artwork_xy",
                "closed": False,
                "segments": [{"kind": "line", "start": [0, 0], "end": [5, 0]}],
            },
            "fit_validation": {"measured_sampled_error_mm": 0, "error_budget_mm": 0.1},
        }],
    }


class AcceptedJobModelTests(unittest.TestCase):
    def test_valid_v2_job_returns_geometry_context(self):
        model = validate_job(job_fixture())
        self.assertEqual(model["frame_id"], "artwork_xy")
        self.assertEqual(model["tools"]["pen-red"]["color"]["hex"], "#ff0000")

    def test_rejects_unresolved_units_mismatch_and_undefined_tool(self):
        data = job_fixture()
        data["strokes"][0]["curve_path"]["units"] = "inch"
        with self.assertRaisesRegex(ValueError, "units/frame"):
            validate_job(data)
        data = job_fixture()
        data["strokes"][0]["tool_id"] = "missing"
        with self.assertRaisesRegex(ValueError, "undefined tool"):
            validate_job(data)

    def test_rejects_unresolved_placement_without_transform_fields(self):
        data = job_fixture()
        data["placement_transform"]["rotation_xyzw"] = [0, 0, 0, 2]
        with self.assertRaisesRegex(ValueError, "normalized"):
            validate_job(data)

    def test_line_sampling_obeys_max_spacing(self):
        points = sample_curve({"kind": "line", "start": [0, 0], "end": [5, 0]},
                              chord_error_mm=0.01, max_spacing_mm=2.0)
        self.assertEqual(points[0], (0.0, 0.0))
        self.assertEqual(points[-1], (5.0, 0.0))
        self.assertTrue(all(math.dist(a, b) <= 2.0 + 1e-9 for a, b in zip(points, points[1:])))

    def test_cubic_bspline_and_arc_endpoints(self):
        curves = [
            {"kind": "cubic_bezier", "control_points": [[0, 0], [1, 2], [4, 2], [5, 0]]},
            {"kind": "bspline", "degree": 2, "knots": [0, 0, 0, 1, 1, 1],
             "control_points": [[0, 0], [2, 3], [4, 0]], "weights": []},
            {"kind": "circular_arc", "center": [0, 0], "radius": 5,
             "start_angle_rad": 0, "sweep_rad": math.pi / 2},
            {"kind": "elliptical_arc", "center": [0, 0], "radius_x": 5,
             "radius_y": 2, "rotation_deg": 20, "start_angle_rad": 0,
             "sweep_rad": math.pi / 2},
        ]
        for curve in curves:
            with self.subTest(kind=curve["kind"]):
                points = sample_curve(curve, chord_error_mm=0.01, max_spacing_mm=1.0)
                self.assertGreater(len(points), 2)
                self.assertLess(math.dist(points[0], points[-1]), 10.0)
                self.assertTrue(all(math.dist(a, b) <= 1.0 + 1e-8 for a, b in zip(points, points[1:])))

    def test_rational_bspline_quarter_circle(self):
        curve = {"kind": "bspline", "degree": 2, "knots": [0, 0, 0, 1, 1, 1],
                 "control_points": [[1, 0], [1, 1], [0, 1]],
                 "weights": [1, math.sqrt(0.5), 1]}
        points = sample_curve(curve, chord_error_mm=0.001, max_spacing_mm=0.2)
        self.assertAlmostEqual(points[0][0], 1.0, places=9)
        self.assertAlmostEqual(points[0][1], 0.0, places=9)
        self.assertAlmostEqual(points[-1][0], 0.0, places=9)
        self.assertAlmostEqual(points[-1][1], 1.0, places=9)
        self.assertTrue(all(abs(math.hypot(x, y) - 1.0) < 1e-9 for x, y in points))

    def test_quaternion_placement_rotates_and_translates_mm_into_meters(self):
        result = apply_placement(10, 0, (100, 200, 300),
                                 (0, 0, math.sin(math.pi / 4), math.cos(math.pi / 4)))
        self.assertAlmostEqual(result[0], 0.1, places=9)
        self.assertAlmostEqual(result[1], 0.21, places=9)
        self.assertAlmostEqual(result[2], 0.3, places=9)


if __name__ == "__main__":
    unittest.main()
