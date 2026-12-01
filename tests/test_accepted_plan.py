"""Accepted job v2 validation and legacy migration checks."""
import tempfile
import unittest
from pathlib import Path
import sys
from types import SimpleNamespace as NS

from accepted_plan import build_plan, migrate_plan, read_plan, validate_plan, write_plan
from curve_model import BSplineCurve, CubicBezierCurve, CurvePath, path_from_dict
from geometry_engine import ContourInfo
from primitive_fitting import FittedPrimitive, PrimitiveKind

_bridge_root = Path(__file__).resolve().parents[1] / "ros2" / "vector2krl_job_bridge"
if str(_bridge_root) not in sys.path:
    sys.path.insert(0, str(_bridge_root))
from vector2krl_job_bridge.job_model import load_job, sample_path


def _toolpath():
    primitive = FittedPrimitive(PrimitiveKind.LINE, [(0.0, 0.0), (10.0, 0.0)])
    contour = ContourInfo(
        index=1, points=[(0.0, 0.0), (10.0, 0.0)],
        primitives=[primitive], fit_selection="current",
        measured_error_mm=0.02, error_budget_mm=0.075)
    tool = NS(
        name="Blue marker", tool_type=NS(value="marker"),
        tip_diameter_mm=1.0, color_name="blue", color_hex="#0000ff",
        draw_speed_ms=0.08, draw_accel_ms2=2.5,
        plunge_speed_ms=0.03, plunge_accel_ms2=1.0,
        retract_speed_ms=0.05, retract_accel_ms2=1.5,
        contact_z_offset_mm=0.0, overtravel_mm=0.0)
    stroke = NS(order=1, contour=contour, tool_id="blue_marker",
                reversed_=False, start_rotated=False, travel_in_mm=0.0)
    assignment = NS(tool_id="blue_marker", tool=tool)
    report = NS(stroke_count=1, draw_length_mm=10.0, travel_length_mm=0.0,
                travel_before_mm=0.0, tool_changes=0,
                tools_used=["blue_marker"], warnings=[])
    return NS(assignments=[assignment], strokes=[stroke], report=report)


class AcceptedPlanTests(unittest.TestCase):
    def test_v2_round_trip_keeps_tool_process_and_unresolved_cell_frame(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "accepted.json"
            written = write_plan(_toolpath(), path)
            loaded = read_plan(path)

        self.assertEqual(written["schema_version"], 2)
        self.assertEqual(loaded["coordinate_frame"]["id"], "artwork_xy")
        self.assertFalse(loaded["placement_transform"]["resolved"])
        self.assertFalse(loaded["orientation_policy"]["resolved"])
        self.assertEqual(loaded["tools"][0]["process"]["draw_speed_mm_s"], 80.0)
        self.assertEqual(loaded["strokes"][0]["fit_validation"]["error_budget_mm"], 0.075)
        self.assertEqual(loaded["strokes"][0]["curve_path"]["segments"][0]["kind"], "line")

    def test_v1_migration_marks_missing_robot_and_tool_metadata_unresolved(self):
        current = build_plan(_toolpath())
        stroke = current["strokes"][0]
        legacy = {
            "schema_version": 1,
            "units": "mm",
            "frame_id": "artwork_xy",
            "strokes": [{
                "order": stroke["order"], "tool_id": stroke["tool_id"],
                "color": stroke["color"], "layer": stroke["layer"],
                "closed": stroke["closed"],
                "curve_path": stroke["curve_path"],
                "source_curve_path": stroke["source_curve_path"],
                "fit_selection": "current", "fit_trials": [],
                "sampled_error_mm": 0.02,
                "original_line_fallback": False,
                "primitives": stroke["primitives"],
            }],
        }
        migrated = migrate_plan(legacy)
        self.assertEqual(migrated["schema_version"], 2)
        self.assertEqual(migrated["migration"]["from_schema_version"], 1)
        self.assertFalse(migrated["placement_transform"]["resolved"])
        self.assertFalse(migrated["tools"][0]["metadata_available"])
        self.assertIsNone(migrated["strokes"][0]["fit_validation"]["error_budget_mm"])

    def test_invalid_placement_quaternion_is_rejected(self):
        document = build_plan(_toolpath())
        document["placement_transform"]["rotation_xyzw"] = [0.0, 0.0, 0.0, 2.0]
        with self.assertRaisesRegex(ValueError, "unit quaternion"):
            validate_plan(document)

    def test_resolved_placement_requires_parent_frame_and_negative_contact_offset_is_valid(self):
        toolpath = _toolpath()
        toolpath.assignments[0].tool.contact_z_offset_mm = -1.0
        document = build_plan(toolpath)
        self.assertEqual(document["tools"][0]["process"]["contact_z_offset_mm"], -1.0)
        document["placement_transform"]["resolved"] = True
        with self.assertRaisesRegex(ValueError, "requires parent_frame_id"):
            validate_plan(document)

    def test_summary_must_match_stroke_count(self):
        document = build_plan(_toolpath())
        document["toolpath_summary"]["stroke_count"] = 2
        with self.assertRaisesRegex(ValueError, "stroke_count must match"):
            validate_plan(document)

    def test_accepted_job_round_trip_preserves_cubic_and_bspline_source_segments(self):
        toolpath = _toolpath()
        toolpath.strokes[0].contour.source_curve_path = CurvePath(segments=(
            CubicBezierCurve(((0.0, 0.0), (1.5, 0.0), (3.5, 0.0), (5.0, 0.0))),
            BSplineCurve(3, (0.0, 0.0, 0.0, 0.0, 1.0, 1.0, 1.0, 1.0),
                         ((5.0, 0.0), (6.5, 0.0), (8.5, 0.0), (10.0, 0.0))),
        ), frame_id="artwork_xy")
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "accepted.json"
            write_plan(toolpath, path)
            loaded = read_plan(path)

        source = path_from_dict(loaded["strokes"][0]["source_curve_path"])
        self.assertEqual([segment.kind for segment in source.segments],
                         ["cubic_bezier", "bspline"])
        self.assertAlmostEqual(source.start[0], 0.0)
        self.assertAlmostEqual(source.end[0], 10.0)

    def test_ros_consumer_reads_desktop_accepted_job_output(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "accepted.json"
            write_plan(_toolpath(), path)
            consumed = load_job(path)

        self.assertEqual(consumed["frame_id"], "artwork_xy")
        points = sample_path(consumed["strokes"][0]["curve_path"],
                             chord_error_mm=0.01, max_spacing_mm=2.0)
        self.assertEqual(points[0], (0.0, 0.0))
        self.assertEqual(points[-1], (10.0, 0.0))
        self.assertEqual(consumed["tools"]["blue_marker"]["color"]["hex"], "#0000ff")


if __name__ == "__main__":
    unittest.main()
