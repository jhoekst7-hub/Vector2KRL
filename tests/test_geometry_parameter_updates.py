"""Regression coverage for geometry parameter audit follow-up fixes."""
import math
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw

from config import Config, SCHEMA_BY_KEY
from toolpath_engine import filter_contours_by_size
from vector_io import ImportSettings, load


class GeometryParameterUpdateTests(unittest.TestCase):
    def test_dead_geometry_schema_entries_are_removed_and_fill_setting_migrates(self):
        for key in ("import.optimize_order", "geo.generate_lines",
                    "geo.enable_arc_detection", "geo.circle_close_tolerance_mm",
                    "geo.primitive_fit_tolerance_mm"):
            self.assertNotIn(key, SCHEMA_BY_KEY)

        legacy = Config(values={"geo.primitive_fit_tolerance_mm": 0.23})
        self.assertEqual(legacy["toolpath.fill_fit_tolerance_mm"], 0.23)
        current = Config.from_dict(legacy.to_dict())
        self.assertEqual(current["toolpath.fill_fit_tolerance_mm"], 0.23)

    def test_fit_margin_must_leave_positive_area(self):
        cfg = Config()
        cfg["import.fit_enabled"] = True
        cfg["import.fit_width_mm"] = 20
        cfg["import.fit_height_mm"] = 10
        cfg["import.margin_mm"] = 5
        self.assertTrue(any("positive usable width and height" in error
                            for error in cfg.validate()))

        with self.assertRaisesRegex(ValueError, "positive usable"):
            load("unused.svg", ImportSettings(fit_to=(20, 10), margin=5))

    def test_contour_fit_validates_window_even_when_shift_is_zero(self):
        from contour_fit import fit_image_contours
        from color_trace import ColoredContour

        with self.assertRaisesRegex(ValueError, "window must be positive"):
            fit_image_contours([], 0, 0)
        with self.assertRaisesRegex(ValueError, "shift must be nonnegative"):
            fit_image_contours([], -0.1, 0.8)

        points = []
        for index in range(241):
            angle = 2 * math.pi * index / 240
            radius = 10 + 0.03 * math.sin(5 * angle)
            points.append((radius * math.cos(angle), radius * math.sin(angle)))
        points[-1] = points[0]
        fitted, report = fit_image_contours(
            [ColoredContour(points)], 0.05, 0.8)
        self.assertEqual(list(fitted[0]), points)
        self.assertEqual(report["fallback_contours"], 1)
        detail = report["fallback_details"][0]
        self.assertEqual(detail["contour_index"], 1)
        self.assertGreater(detail["simplified_shift_mm"], 0.05)
        self.assertGreater(detail["smoothed_shift_mm"], 0.05)

    def test_physical_contour_size_filter_is_inclusive(self):
        from geometry_engine import ContourInfo

        small = ContourInfo(index=1, points=[(0, 0), (5, 0)], closed=False,
                            length_mm=5)
        medium = ContourInfo(index=2, points=[(0, 0), (10, 8)], closed=False,
                             length_mm=10)
        large = ContourInfo(index=3, points=[(0, 0), (15, 0)], closed=False,
                            length_mm=15)
        self.assertEqual(filter_contours_by_size(
            [small, medium, large], 5, 10), [small, medium])

    def test_color_selection_and_centerline_keep_full_art_registration(self):
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as folder:
            path = Path(folder) / "layers.png"
            image = Image.new("RGB", (80, 40), "white")
            draw = ImageDraw.Draw(image)
            draw.rectangle((10, 10, 29, 29), fill="#ff0000")
            draw.rectangle((50, 10, 69, 29), fill="#0000ff")
            image.save(path)

            common = dict(
                image_mode="Color layers", image_background="Auto",
                image_width_mm=100, image_blur_px=0,
                flip_y=False, fit_to=(160, 90), margin=4,
                origin_anchor="Keep file origin", min_contour_length=0,
                close_tolerance=0, optimize_order=False)
            full = load(path, ImportSettings(**common))
            red = load(path, ImportSettings(
                **common, image_include_colors="#ff0000"))
            unfit_common = {**common, "fit_to": None}
            unfit_full = load(path, ImportSettings(**unfit_common))
            unfit_red = load(path, ImportSettings(
                **unfit_common, image_include_colors="#ff0000"))
            mixed_trace = load(path, ImportSettings(
                **common, image_layer_trace_modes='{"#ff0000":"Centerline"}'))

        full_red = [list(c) for c in full.contours if c.color == "#ff0000"]
        selected_red = [list(c) for c in red.contours if c.color == "#ff0000"]
        self.assertEqual(selected_red, full_red)
        self.assertEqual(red.unplaced_bounds, full.unplaced_bounds)
        self.assertEqual(red.pixel_transform, full.pixel_transform)
        self.assertEqual([list(c) for c in unfit_red.contours],
                         [list(c) for c in unfit_full.contours
                          if c.color == "#ff0000"])
        self.assertEqual(unfit_red.unplaced_bounds, unfit_full.unplaced_bounds)
        self.assertEqual(unfit_red.pixel_transform, unfit_full.pixel_transform)
        self.assertEqual(mixed_trace.unplaced_bounds, full.unplaced_bounds)
        self.assertEqual(mixed_trace.pixel_transform, full.pixel_transform)


if __name__ == "__main__":
    unittest.main()
