"""Marker width follows the assigned tool and keeps valid export primitives."""
import unittest
from types import SimpleNamespace

from color_trace import ColoredContour
from config import Config
from geometry_engine import ContourInfo, polyline_length
from machine import factory_profiles
from primitive_fitting import FittedPrimitive, PrimitiveKind
from reconstruction import primitive_points, sampled_error
from toolpath_engine import OrderStrategy, ToolpathEngine, ToolpathOptions
from vector_io import origin_translation
from Vector_2_Robot import App


def contour(points, closed):
    return ContourInfo(index=1, points=points, closed=closed,
                       length_mm=polyline_length(points),
                       primitives=[FittedPrimitive(PrimitiveKind.LINE, [a, b])
                                   for a, b in zip(points, points[1:])])


class MarkerCompensationTests(unittest.TestCase):
    def setUp(self):
        self.profile = factory_profiles()[0]
        self.square = contour([(10, 10), (20, 10), (20, 20), (10, 20), (10, 10)], True)

    def plan(self, source, mode):
        return ToolpathEngine().plan([source], self.profile,
            ToolpathOptions(order_strategy=OrderStrategy.AS_IMPORTED,
                            marker_compensation=mode,
                            compensation_fit_tolerance_mm=0.05))

    def test_square_center_inside_outside(self):
        for mode, expected in (("center", (10, 10, 20, 20)),
                               ("inside", (11, 11, 19, 19)),
                               ("outside", (9, 9, 21, 21))):
            with self.subTest(mode=mode):
                path = self.plan(self.square, mode)
                self.assertEqual(len(path.strokes), 1)
                points = path.strokes[0].points
                bounds = (min(x for x, y in points), min(y for x, y in points),
                          max(x for x, y in points), max(y for x, y in points))
                for actual, target in zip(bounds, expected):
                    self.assertAlmostEqual(actual, target, places=5)
                primitives = path.strokes[0].contour.primitives
                self.assertLessEqual(sampled_error(points, primitive_points(primitives, 0.005), 0.025), 0.05)

    def test_open_stroke_stays_centered(self):
        line = contour([(0, 0), (10, 0)], False)
        self.assertEqual(self.plan(line, "inside").strokes[0].points, line.points)
        self.assertEqual(self.plan(line, "outside").strokes[0].points, line.points)

    def test_inside_and_outside_compensation_reverse_on_nested_hole(self):
        outer = contour([(0, 0), (20, 0), (20, 20), (0, 20), (0, 0)], True)
        hole = contour([(5, 5), (15, 5), (15, 15), (5, 15), (5, 5)], True)
        hole.index = 2
        outer.layer = hole.layer = "ink"
        outer.color = hole.color = "#000000"

        for mode, expected in (
                ("inside", {1: (1, 1, 19, 19), 2: (4, 4, 16, 16)}),
                ("outside", {1: (-1, -1, 21, 21), 2: (6, 6, 14, 14)})):
            with self.subTest(mode=mode):
                path = ToolpathEngine().plan(
                    [outer, hole], self.profile,
                    ToolpathOptions(order_strategy=OrderStrategy.AS_IMPORTED,
                                    marker_compensation=mode,
                                    compensation_fit_tolerance_mm=0.05))
                actual = {}
                for stroke in path.strokes:
                    points = stroke.points
                    actual[stroke.contour.index] = (
                        min(x for x, _ in points), min(y for _, y in points),
                        max(x for x, _ in points), max(y for _, y in points))
                for index, bounds in expected.items():
                    for value, target in zip(actual[index], bounds):
                        self.assertAlmostEqual(value, target, places=5)

    def test_origin_translation(self):
        bounds = (10, 20, 30, 40)
        self.assertEqual(origin_translation(bounds, "Center", (0, 0)), (-20, -30))
        self.assertEqual(origin_translation(bounds, "Keep file origin", (5, 5)), (0, 0))

    def test_origin_move_reuses_fitted_and_planned_geometry(self):
        cfg = Config()
        cfg["import.origin_anchor"] = "Center"
        source = ColoredContour(self.square.points, "#000000", "ink")
        fitted = contour(list(source), True)
        planned = self.plan(fitted, "center")
        result = SimpleNamespace(placement_shift=(-10, -10),
            unplaced_bounds=(0, 0, 20, 20), contours=[source],
            unplaced_artwork_bounds=(0, 0, 20, 20),
            unplaced_file_bounds=(0, 0, 20, 20),
            pixel_transform=(1, -1, 3, 4))
        updates = []
        app = SimpleNamespace(cfg=cfg, result=result, raw_contours=[source],
            contour_fit_contours=[],
            contour_infos=[fitted], toolpath=planned, export_files={},
            _overlay_cache="old", redraw_step1=lambda: updates.append("preview1"),
            redraw_step2=lambda: updates.append("preview2"),
            lbl_preview_state=SimpleNamespace(configure=lambda **kw: None),
            _status=lambda *args: None)
        App._reposition_existing(app)
        self.assertEqual(result.placement_shift, (-10, -10))
        self.assertEqual(app.raw_contours[0][0], (10, 10))
        self.assertEqual(fitted.primitives[0].start, (10, 10))
        self.assertEqual(planned.strokes[0].contour.primitives[0].start, (10, 10))
        self.assertEqual(updates, [])
        cfg["import.origin_anchor"] = "Bottom left"
        App._reposition_existing(app)
        self.assertEqual(result.placement_shift, (0, 0))
        self.assertEqual(app.raw_contours[0][0], (20, 20))
        self.assertEqual(fitted.primitives[0].start, (20, 20))
        self.assertEqual(planned.strokes[0].contour.primitives[0].start, (20, 20))
        self.assertEqual(result.pixel_transform, (1, -1, 13, 14))
        self.assertEqual(updates, ["preview1", "preview2"])


if __name__ == "__main__":
    unittest.main()
