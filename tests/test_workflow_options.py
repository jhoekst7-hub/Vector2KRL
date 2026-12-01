"""Regression checks for the three artwork workflow policies."""

import unittest
import math
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from config import Config
from curve_quality import quality
from geometry_engine import GeometryEngine
from reconstruction import sampled_error
from workflow_options import HIGH_VECTOR, IMAGE, LOW_VECTOR, direct_vector_geometry, geometry_options, import_settings
from primitive_fitting import FittedPrimitive, PrimitiveKind
from motion_validation import validate_primitives
from color_trace import ColoredContour
from toolpath_engine import OrderStrategy, ToolpathEngine, ToolpathOptions
import vector_io


class WorkflowOptionsTests(unittest.TestCase):
    def setUp(self):
        self.cfg = Config()

    def test_high_vector_retains_supplied_contour(self):
        source = [(0, 0), (0.003, 0), (0.006, 0.002), (0.01, 0.0)]
        contours, report = direct_vector_geometry([source])
        self.assertEqual(contours[0].points, source)
        self.assertEqual(report.input_points, report.output_points)
        self.assertLessEqual(contours[0].measured_error_mm, 0.01)
        self.assertTrue(all(p.kind in (PrimitiveKind.LINE, PrimitiveKind.ARC)
                            for p in contours[0].primitives))
        imported = import_settings(self.cfg, HIGH_VECTOR)
        self.assertEqual(imported.curve_tolerance, 0.0025)
        self.assertEqual(imported.min_contour_length, 0)

    def test_high_vector_repairs_only_inaccurate_span(self):
        points = [(math.cos(i * math.pi / 40), math.sin(i * math.pi / 40))
                  for i in range(41)]
        accurate_arc = FittedPrimitive(
            PrimitiveKind.ARC, points[:21], center=(0, 0), radius=1,
            aux_point=(math.cos(math.pi / 4), math.sin(math.pi / 4)))
        inaccurate_line = FittedPrimitive(PrimitiveKind.LINE,
                                           [points[20], points[-1]])
        with patch("workflow_options.fit_primitives",
                   return_value=[accurate_arc, inaccurate_line]):
            fitted, _ = direct_vector_geometry([points])
        self.assertEqual(fitted[0].primitives[0].kind, PrimitiveKind.ARC)
        self.assertEqual(fitted[0].fit_selection, "source arc fit with LIN repair")
        self.assertFalse(fitted[0].reconstruction_fallback)
        self.assertLessEqual(fitted[0].measured_error_mm, 0.01)

    def test_low_vector_keeps_configured_repair_workflow(self):
        self.cfg["geo.workflow"] = "Repair noisy boundaries"
        self.cfg["geo.enable_smoothing"] = True
        options = geometry_options(self.cfg, LOW_VECTOR, 0.075)
        self.assertTrue(options.enable_reduction)
        self.assertTrue(options.enable_smoothing)
        self.assertTrue(options.auto_fit)
        self.assertFalse(options.image_join_aware)
        contours, _ = GeometryEngine().process(
            [[(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)]], options)
        self.assertEqual(len(contours), 1)

    def test_image_keeps_image_import_settings(self):
        self.cfg["image.mode"] = "Monochrome"
        self.assertEqual(import_settings(self.cfg, IMAGE).image_mode, "Monochrome")
        self.assertTrue(geometry_options(self.cfg, IMAGE, 0.075).enable_reduction)
        self.assertTrue(geometry_options(self.cfg, IMAGE, 0.075).image_join_aware)

    def test_image_fit_prefers_stable_complexity_with_smooth_joins(self):
        source = [(0.0, 0.0)]
        heading = 0.0
        for index in range(1, 201):
            radius = 8.0 if index < 95 else 18.0
            heading += 0.1 / radius
            x = source[-1][0] + 0.1 * math.cos(heading)
            y = source[-1][1] + 0.1 * math.sin(heading)
            noise = 0.025 * math.sin(index * 1.3)
            source.append((x - noise * math.sin(heading),
                           y + noise * math.cos(heading)))
        fitted, _ = GeometryEngine().process(
            [source], geometry_options(self.cfg, IMAGE, 0.075))
        contour = fitted[0]
        # The join-aware candidate is allowed to compete, but it must not win
        # by turning raster noise into a much larger arc sequence.
        self.assertLessEqual(len(contour.primitives), 3)
        self.assertLessEqual(quality(contour.primitives)["max_tangent_deg"], 3.0)
        self.assertLessEqual(contour.measured_error_mm, 0.075)
        self.assertFalse(contour.reconstruction_fallback)
        validate_primitives(contour.primitives, contour.points, 3)

    def test_image_fit_keeps_an_intentional_corner(self):
        source = [(i * 0.2, 0.0) for i in range(21)]
        source.extend((4.0, i * 0.2) for i in range(1, 21))
        fitted, _ = GeometryEngine().process(
            [source], geometry_options(self.cfg, IMAGE, 0.075))
        contour = fitted[0]
        self.assertIn((4.0, 0.0), contour.corner_points)
        self.assertTrue(any(p.end == (4.0, 0.0) for p in contour.primitives))
        self.assertTrue(any(p.start == (4.0, 0.0) for p in contour.primitives))

    def test_sampled_error_without_numpy(self):
        line = [(0, 0), (2, 0)]
        self.assertEqual(sampled_error(line, line, 0.25), 0.0)
        self.assertAlmostEqual(sampled_error(line, [(0, 1), (2, 1)], 0.25), 1.0)
        self.assertTrue(math.isinf(sampled_error(line, [], 0.25)))

    def test_direct_vector_toolpath_preserves_source_order(self):
        colors = ("#ff0000", "#0000ff", "#ff0000")
        raw = [ColoredContour([(i * 3, 0), (i * 3 + 2, 0)], color)
               for i, color in enumerate(colors)]
        contours, _ = direct_vector_geometry(raw)
        red = SimpleNamespace(tool_id="red", enabled=True, ramp_distance_mm=0,
                              draw_accel_ms2=1)
        blue = SimpleNamespace(tool_id="blue", enabled=True, ramp_distance_mm=0,
                               draw_accel_ms2=1)
        library = SimpleNamespace(
            mode="advanced", active=red, tools={"red": red, "blue": blue},
            by_color=lambda color: red if color == colors[0] else blue)
        profile = SimpleNamespace(
            tool_library=library,
            workspace=SimpleNamespace(clearance_z=10, standoff_z=0))
        options = ToolpathOptions(order_strategy=OrderStrategy.AS_IMPORTED,
                                  allow_reverse=False, rotate_closed_starts=False,
                                  group_by_tool=False)
        plan = ToolpathEngine().plan(contours, profile, options)
        self.assertEqual([stroke.contour.index for stroke in plan.strokes], [1, 2, 3])
        self.assertEqual([stroke.tool_id for stroke in plan.strokes],
                         ["red", "blue", "red"])
        self.assertEqual([stroke.points for stroke in plan.strokes],
                         [list(contour) for contour in raw])

    def test_svg_elements_fit_circular_runs_without_changing_source(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "art.svg"
            path.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="20mm" '
                            'height="20mm" viewBox="0 0 20 20">'
                            '<path d="M 0 0 L 10 0 L 10 10"/>'
                            '<circle cx="10" cy="10" r="5"/></svg>',
                            encoding="utf-8")
            imported = vector_io.load(path, import_settings(self.cfg, HIGH_VECTOR))
        direct, report = direct_vector_geometry(imported.contours)
        self.assertEqual(len(direct), len(imported.contours))
        self.assertEqual(report.input_points, report.output_points)
        self.assertEqual([c.points for c in direct], list(map(list, imported.contours)))
        self.assertTrue(any(p.kind is PrimitiveKind.ARC for c in direct for p in c.primitives))
        self.assertTrue(all(c.measured_error_mm <= 0.01 for c in direct))

    def test_circular_portion_of_svg_spline_fits_arc(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "spline.svg"
            path.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="20mm" '
                            'height="20mm" viewBox="0 0 20 20">'
                            '<path d="M 10 0 C 10 5.52285 5.52285 10 0 10"/>'
                            '</svg>', encoding="utf-8")
            imported = vector_io.load(path, import_settings(self.cfg, HIGH_VECTOR))
        fitted, _ = direct_vector_geometry(imported.contours)
        self.assertEqual(fitted[0].points, list(imported.contours[0]))
        self.assertTrue(any(p.kind is PrimitiveKind.ARC for p in fitted[0].primitives))
        self.assertLessEqual(fitted[0].measured_error_mm, 0.01)
        validate_primitives(fitted[0].primitives, fitted[0].points, 3)


if __name__ == "__main__":
    unittest.main()
