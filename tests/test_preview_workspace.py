"""Interaction and rendering regressions for the artwork and toolpath views."""

import os
import tempfile
import tkinter as tk
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import ImageColor, ImageTk

from fill_engine import hatch_fill
from geometry_engine import ContourInfo
from primitive_fitting import FittedPrimitive, PrimitiveKind
from toolpath_engine import (OrderStrategy, PlannedStroke, Toolpath, ToolpathEngine,
                             ToolpathOptions)
from Vector_2_Robot import App, COL_DRAW


def line(start, end):
    return FittedPrimitive(PrimitiveKind.LINE, [start, end])


def contour(index, start, end):
    return ContourInfo(index=index, points=[start, end],
                       primitives=[line(start, end)])


class PreviewWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        environment = patch.dict(os.environ, {"APPDATA": self.temp.name,
                                               "XDG_CONFIG_HOME": self.temp.name})
        environment.start()
        self.addCleanup(environment.stop)
        try:
            self.app = App()
        except tk.TclError as exc:
            self.skipTest(f"Desktop display unavailable: {exc}")
        self.addCleanup(self.app.destroy)
        self.app.geometry("1100x640")
        self.app.update()

    def test_adjacent_lines_batch_without_bridging_gaps_or_hidden_types(self):
        app = self.app
        c = app.canvas1
        c.delete("all")
        points = [line((0, 0), (1, 0)), line((1, 0), (2, 0)),
                  FittedPrimitive(PrimitiveKind.SPLINE, [(2, 0), (3, 1), (4, 0)]),
                  line((4, 0), (5, 0)), line((10, 0), (11, 0))]
        app._draw_primitive_runs(c, points, app.geo_show_types, tags=("runs",))
        self.assertEqual(len(c.find_withtag("runs")), 4)
        first = c.coords(c.find_withtag("runs")[0])
        self.assertEqual(len(first), 6)
        app.geo_show_types["SPL"].set(False)
        c.delete("runs")
        app._draw_primitive_runs(c, points, app.geo_show_types, tags=("runs",))
        self.assertEqual(len(c.find_withtag("runs")), 3)

    def test_pan_moves_existing_items_and_redraws_once_on_release(self):
        app, c = self.app, self.app.canvas1
        c.delete("all")
        item = c.create_line(30, 40, 50, 40)
        redraw = Mock()
        event = lambda x, y: SimpleNamespace(x=x, y=y, widget=c)
        old_ox, old_oy = app.ox, app.oy
        app._press(event(50, 50))
        drag = app._drag(redraw)
        drag(event(60, 55))
        drag(event(65, 58))
        redraw.assert_not_called()
        self.assertEqual(c.coords(item), [45.0, 48.0, 65.0, 48.0])
        self.assertEqual((app.ox, app.oy), (old_ox + 15, old_oy + 8))
        app._release_canvas(event(65, 58), redraw)
        redraw.assert_called_once()

    def test_dense_geometry_uses_a_clipped_bitmap_with_the_correct_color(self):
        app, c = self.app, self.app.canvas1
        primitive = line((0, 0), (10, 0))
        app.contour_infos = [ContourInfo(index=1, points=primitive.points,
                                         primitives=[primitive] * 1200)]
        app.ox, app.oy, app.zoom = 100, 200, 5
        c.delete("all")
        original = ImageTk.PhotoImage
        with patch("PIL.ImageTk.PhotoImage", wraps=original) as create_photo:
            app._draw_geometry_primitives(c)
        self.assertEqual(len(c.find_withtag("preview_geometry_raster")), 1)
        bitmap = create_photo.call_args.args[0]
        self.assertEqual(bitmap.getpixel((128 + 125, 128 + 200)),
                         (*ImageColor.getrgb(COL_DRAW), 255))
        self.assertEqual(bitmap.getpixel((128 + 125, 128 + 220))[3], 0)
        app.geo_show_types["LIN"].set(False)
        c.delete("all")
        with patch("PIL.ImageTk.PhotoImage", wraps=original) as create_photo:
            app._draw_geometry_primitives(c)
        self.assertEqual(create_photo.call_args.args[0].getpixel((253, 328))[3], 0)

    def test_long_raster_pan_requests_a_refresh_before_the_margin_is_exhausted(self):
        app, c = self.app, self.app.canvas1
        c.delete("all")
        c.create_line(0, 0, 10, 10, tags=("preview_raster",))
        redraw = Mock()
        event = lambda x, y: SimpleNamespace(x=x, y=y, widget=c)
        app._press(event(0, 0))
        drag = app._drag(redraw)
        drag(event(50, 0))
        redraw.assert_not_called()
        drag(event(100, 0))
        redraw.assert_called_once()
        app._release_canvas(event(100, 0), redraw)
        self.assertEqual(redraw.call_count, 2)

    def test_zoom_preserves_pointer_position_and_coalesces_redraw(self):
        app, c = self.app, self.app.canvas1
        redraw = Mock()
        px, py = 120, 130
        before = app._to_world(px, py)
        for _ in range(3):
            app._zoom_at(1.15, px, py, redraw, c)
        after = app._to_world(px, py)
        self.assertAlmostEqual(before[0], after[0])
        self.assertAlmostEqual(before[1], after[1])
        redraw.assert_not_called()
        finished = tk.BooleanVar(value=False)
        app.after(120, lambda: finished.set(True))
        app.wait_variable(finished)
        redraw.assert_called_once()

    def test_zoom_out_remains_possible_after_fitting_very_large_artwork(self):
        app = self.app
        app.raw_contours = [[(0, 0), (10000, 10000)]]
        app.fit_view()
        zoom = app.zoom
        self.assertLess(zoom, 0.2)
        app._zoom_at(1 / 1.15, 100, 100, Mock(), app.canvas1)
        self.assertLess(app.zoom, zoom)

    def test_toolpath_markers_respect_connected_strokes_and_filters(self):
        app, c = self.app, self.app.canvas2
        shapes = [contour(1, (0, 0), (10, 0)),
                  contour(2, (10, 0), (20, 0)),
                  contour(3, (30, 0), (40, 0)),
                  contour(4, (40, 0), (50, 0))]
        app.contour_infos = shapes
        app.enabled = [True] * len(shapes)
        app.toolpath = Toolpath(strokes=[PlannedStroke(i + 1, shape,
                                  "pen2" if i == 3 else "pen1")
                                  for i, shape in enumerate(shapes)])
        for name in ("vertical", "arrows", "starts", "order"):
            app.show[name].set(True)
        c.delete("all")
        app._draw_program(c)
        self.assertEqual(len(c.find_withtag("preview_plunge")), 3)
        self.assertEqual(len(c.find_withtag("preview_retract")), 3)
        self.assertEqual(len(c.find_withtag("preview_start")), 4)
        self.assertEqual(len(c.find_withtag("preview_order")), 4)
        self.assertEqual(len(c.find_withtag("preview_direction")), 4)
        # Tool changes can visit an axis-space pose, so no direct XY link is claimed.
        self.assertEqual(len(c.find_withtag("preview_travel")), 1)
        app.preview_move_filters["PTP"].set(False)
        app.preview_move_filters["LIN"].set(False)
        c.delete("all")
        app._draw_program(c)
        self.assertFalse(c.find_withtag("preview_travel"))
        self.assertFalse(c.find_withtag("preview_direction"))
        self.assertFalse(c.find_withtag("preview_contour_0"))

    def test_clicking_a_plotted_contour_selects_the_corresponding_table_row(self):
        app, c = self.app, self.app.canvas2
        app.contour_infos = [contour(1, (0, 0), (10, 0)),
                             contour(2, (0, 10), (10, 10))]
        app.raw_contours = [shape.points for shape in app.contour_infos]
        app.enabled = [True, True]
        app.ox, app.oy, app.zoom = 100, 200, 4
        app._refresh_tree(preserve_selection=False)
        app.preview_mode.set("fitted")
        app.redraw_step2()
        x, y = app._to_screen(5, 10)
        app._select_preview_contour(SimpleNamespace(widget=c, x=x, y=y))
        self.assertEqual(app.tree.selection(), ("1",))
        self.assertEqual(app.selected, 1)

    def test_dense_bitmap_toolpath_remains_selectable(self):
        app, c = self.app, self.app.canvas2
        app.result = object()
        app.geometry_fit_ready = app.artwork_approved = True
        app._sync_workspace_steps()
        app._goto_step(1)
        app.update()
        shapes = [contour(1, (0, 0), (10, 0)),
                  contour(2, (0, 10), (10, 10))]
        for shape in shapes:
            shape.primitives *= 600
        app.contour_infos = shapes
        app.raw_contours = [shape.points for shape in shapes]
        app.enabled = [True, True]
        app.ox, app.oy, app.zoom = 100, 200, 4
        app._refresh_tree(preserve_selection=False)
        app.preview_mode.set("fitted")
        app.redraw_step2()
        self.assertTrue(c.find_withtag("preview_geometry_raster"))
        self.assertTrue(app._preview_pick_runs)
        x, y = app._to_screen(5, 10)
        app._select_preview_contour(SimpleNamespace(widget=c, x=x, y=y))
        self.assertEqual(app.tree.selection(), ("1",))
        self.assertEqual(app.selected, 1)

    def test_hatch_strokes_cannot_select_a_different_source_contour(self):
        app, c = self.app, self.app.canvas2
        rectangle = ContourInfo(index=1, closed=True,
            points=[(0, 0), (10, 0), (10, 10), (0, 10), (0, 0)])
        fills = hatch_fill([rectangle], spacing_mm=3)
        self.assertTrue(fills and all(fill.is_hatch_fill for fill in fills))
        # Reuse a source index deliberately: fill indices are independent.
        fills[0].index = rectangle.index
        planned = ToolpathEngine().plan([fills[0]], app.machine,
                    ToolpathOptions(order_strategy=OrderStrategy.AS_IMPORTED))
        self.assertTrue(planned.strokes[0].contour.is_hatch_fill)
        app.contour_infos = [rectangle]
        app.enabled = [True]
        app.toolpath = planned
        c.delete("all")
        app._draw_program(c)
        self.assertFalse(c.find_withtag("preview_contour_0"))

    def test_zoom_to_selection_uses_compensated_toolpath_when_available(self):
        app = self.app
        source = contour(1, (0, 0), (10, 0))
        compensated = contour(1, (100, 80), (110, 80))
        app.contour_infos = [source]
        app.raw_contours = [source.points]
        app.enabled = [True]
        app.selected = 0
        app.toolpath = Toolpath(strokes=[PlannedStroke(1, compensated, "pen1")])
        app.preview_mode.set("toolpath")
        app.current_step = 1
        app._fit_selected_contour()
        x, y = app._to_screen(105, 80)
        self.assertAlmostEqual(x, app.canvas1.winfo_width() / 2, delta=2)
        self.assertAlmostEqual(y, app.canvas1.winfo_height() / 2, delta=2)


if __name__ == "__main__":
    unittest.main()
