"""Coordinate, marker-trace and large-program playback regression checks."""

import os
import tempfile
import threading
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk
from unittest.mock import patch

from PIL import ImageColor

from machine import ToolDefinition
from export_engine import ExportResult
from krl_parser import KrlSample
from krl_preview import RasterPlayback, generated_trace_metadata, preview_ink_color
from Vector_2_Robot import App


class MarkerRasterTests(unittest.TestCase):
    def test_dark_theme_inverts_rgb_for_display_only(self):
        self.assertEqual(preview_ink_color("#000000", True), "#ffffff")
        self.assertEqual(preview_ink_color("#ffffff", True), "#000000")
        self.assertEqual(preview_ink_color("#cc0000", True), "#33ffff")
        self.assertEqual(preview_ink_color("#cc0000", False), "#cc0000")
        samples = [KrlSample((0, 0, 0), "PTP", 1, 100),
                   KrlSample((10, 0, 0), "LIN", 2, 100)]
        marker = {"purpose": "DRAW", "width_mm": 1, "color": "#cc0000"}
        renderer = RasterPlayback(samples, [(10, 20), (60, 20)], [None, marker],
                    {"PTP": True, "LIN": True}, 100, 60, 5, {}, {},
                    show_motion=False, show_trace=True, margin=0, invert_ink=True)
        _, ink = renderer.advance(1)
        self.assertEqual(ink.getpixel((35, 20))[:3], ImageColor.getrgb("#33ffff"))
        self.assertEqual(marker["color"], "#cc0000")

    def test_ink_width_colors_travel_and_backwards_scrubbing(self):
        samples = [KrlSample((0, 0, 0), "PTP", 1, 100),
                   KrlSample((6, 0, 0), "LIN", 2, 100),
                   KrlSample((10, 0, 5), "PTP", 3, 100),
                   KrlSample((16, 0, 0), "LIN", 4, 100)]
        red = {"purpose": "DRAW", "width_mm": 2.0, "color": "#cc0000"}
        blue = {"purpose": "DRAW", "width_mm": 4.0, "color": "#0000cc"}
        meta = [None, red, {"purpose": "TRAVEL"}, blue]
        renderer = RasterPlayback(samples, [(20, 60), (80, 60), (120, 60), (180, 60)],
                    meta, {"PTP": True, "LIN": True}, 220, 120, 10,
                    {"PTP": "#aaaaaa", "LIN": "#aaaaaa"},
                    {"PTP": "#555555", "LIN": "#555555"},
                    show_motion=True, show_trace=True, margin=0)
        _, first = renderer.advance(1)
        self.assertEqual(first.getpixel((50, 60))[:3], ImageColor.getrgb("#cc0000"))
        self.assertGreater(first.getpixel((50, 69))[3], 0)
        self.assertEqual(first.getpixel((50, 72))[3], 0)
        _, completed = renderer.advance(3)
        self.assertEqual(completed.getpixel((150, 60))[:3], ImageColor.getrgb("#0000cc"))
        self.assertGreater(completed.getpixel((150, 78))[3], 0)
        self.assertEqual(completed.getpixel((95, 60))[3], 0, "Travel must not leave ink")
        _, reset = renderer.advance(0)
        self.assertEqual(reset.getpixel((50, 60))[3], 0)
        _, replayed = renderer.advance(3)
        self.assertEqual(replayed.getpixel((150, 60))[:3], ImageColor.getrgb("#0000cc"))

    def test_display_filters_do_not_remove_actual_ink(self):
        samples = [KrlSample((0, 0, 0), "PTP", 1, 100),
                   KrlSample((10, 0, 0), "LIN", 2, 100)]
        meta = [None, {"purpose": "DRAW", "width_mm": 1, "color": "#121212"}]
        renderer = RasterPlayback(samples, [(10, 20), (60, 20)], meta,
                    {"PTP": False, "LIN": False}, 100, 60, 5, {}, {},
                    show_motion=True, show_trace=True, margin=0)
        motion, ink = renderer.advance(1)
        self.assertIsNone(motion)
        self.assertEqual(renderer.motion_output.getpixel((35, 20))[3], 0)
        self.assertGreater(ink.getpixel((35, 20))[3], 0)

    def test_composite_displays_and_clears_the_ink_over_reference_grid(self):
        samples = [KrlSample((0, 0, 0), "PTP", 1, 100),
                   KrlSample((10, 0, 0), "LIN", 2, 100)]
        metadata = [None, {"purpose": "DRAW", "width_mm": 1, "color": "#cc0000"}]
        renderer = RasterPlayback(samples, [(10, 20), (60, 20)], metadata,
                    {"PTP": True, "LIN": True}, 100, 60, 5, {}, {},
                    show_motion=False, show_trace=True, margin=0,
                    background_color="#ffffff",
                    reference_lines=[([35, 0, 35, 60], "#888888", 1)])
        renderer.advance(1)
        self.assertEqual(renderer.composite.getpixel((35, 20)), ImageColor.getrgb("#cc0000"))
        renderer.advance(0)
        self.assertEqual(renderer.composite.getpixel((35, 20)), ImageColor.getrgb("#888888"))


class KrlPlaybackWorkspaceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        environment = patch.dict(os.environ, {"APPDATA": self.temp.name,
                                               "XDG_CONFIG_HOME": self.temp.name})
        environment.start()
        self.addCleanup(environment.stop)
        self.app = App()
        self.addCleanup(self.app.destroy)
        self.app.geometry("1100x640")
        self.app.update()

    def _make_generated_program(self, curve_mode="spline_blocks"):
        svg = Path(self.temp.name) / "drawing.svg"
        svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="20mm" height="20mm" '
                       'viewBox="0 0 20 20"><path d="M 1 1 L 19 1"/>'
                       '<path d="M 1 10 L 19 10"/></svg>', encoding="utf-8")
        app = self.app
        app._stage_source(svg)
        app.run_selected_import()
        app.continue_to_toolpath()
        app.machine.controller.curve_mode = curve_mode
        self.assertTrue(app._generate_toolpath_now())
        app._emit_code()
        self.assertTrue(app.export_files)
        self.assertTrue(app._generated_trace_metadata)
        return app

    def test_generated_marker_trace_uses_configured_tool_and_pen_down_moves(self):
        app = self._make_generated_program()
        tool = app.machine.tool_library.active
        app.simulate_generated()
        viewer = app.krl_sim
        self.assertTrue(viewer._trace_available)
        self.assertTrue(viewer.show_trace.get())
        self.assertTrue(viewer.show_motion.get())
        self.assertTrue(viewer._paper_view)
        drawn = [meta for meta in viewer._sample_metadata if meta and meta["purpose"] == "DRAW"]
        self.assertTrue(drawn)
        self.assertTrue(all(meta["width_mm"] == tool.tip_diameter_mm for meta in drawn))
        self.assertTrue(all(meta["color"].lower() == tool.color_hex.lower() for meta in drawn))
        self.assertTrue(any(meta and meta["purpose"] == "TRAVEL" for meta in viewer._sample_metadata))
        viewer.frame = len(viewer.sim.samples) - 1
        viewer.draw()
        self.assertGreater(viewer._raster_scene.trace.getbbox()[2], 0)

    def test_preview_tracks_theme_and_keeps_current_trace_on_theme_change(self):
        app = self._make_generated_program()
        app.simulate_generated()
        app.update()
        viewer = app.krl_sim
        viewer.frame = len(viewer.sim.samples) - 1
        style = ttk.Style(app)
        original = style.lookup("TFrame", "background")
        try:
            style.configure("TFrame", background="#f3f4f2")
            viewer.draw()
            self.assertEqual(viewer.canvas.cget("background"), "#f3f4f2")
            self.assertFalse(viewer._dark_theme)
            self.assertFalse(viewer._raster_scene.invert_ink)
            self.assertIn("tool colors", viewer.trace_status.cget("text"))
            metadata_color = next(meta["color"] for meta in viewer._sample_metadata
                                  if meta and meta["purpose"] == "DRAW")
            self.assertEqual(metadata_color, app.machine.tool_library.active.color_hex)
            self.assertIsNotNone(viewer._raster_scene.trace.getbbox())

            style.configure("TFrame", background="#242932")
            viewer.event_generate("<<ThemeChanged>>")
            app.update()
            self.assertEqual(viewer.canvas.cget("background"), "#242932")
            self.assertTrue(viewer._dark_theme)
            self.assertTrue(viewer._raster_scene.invert_ink)
            self.assertIn("colors inverted", viewer.trace_status.cget("text"))
            self.assertEqual(viewer.frame, len(viewer.sim.samples) - 1)
            self.assertIsNotNone(viewer._raster_scene.trace.getbbox())
            self.assertEqual(metadata_color, app.machine.tool_library.active.color_hex)
        finally:
            style.configure("TFrame", background=original)

    def test_linear_only_draw_moves_get_metadata_without_krl_comments(self):
        app = self._make_generated_program("linear_only")
        app.simulate_generated()
        viewer = app.krl_sim
        self.assertTrue(any(sample.purpose == "UNKNOWN" and meta and meta["purpose"] == "DRAW"
                            for sample, meta in zip(viewer.sim.samples, viewer._sample_metadata)))
        self.assertTrue(viewer._trace_available)

    def test_generated_trace_tracks_each_assigned_tools_color_and_width(self):
        app = self._make_generated_program()
        library = app.machine.tool_library
        library.mode = "advanced"
        library.add(ToolDefinition(tool_id="test_red", name="RED", tool_number=14,
                                   base_number=3, color_name="red", color_hex="#cc0000",
                                   tip_diameter_mm=1.0))
        library.add(ToolDefinition(tool_id="test_blue", name="BLUE", tool_number=15,
                                   base_number=3, color_name="blue", color_hex="#0000cc",
                                   tip_diameter_mm=3.0))
        self.assertGreaterEqual(len(app.contour_infos), 2)
        app.contour_infos[0].color = "#cc0000"
        app.contour_infos[1].color = "#0000cc"
        self.assertTrue(app._generate_toolpath_now())
        app._emit_code()
        app.simulate_generated()
        drawn = [meta for meta in app.krl_sim._sample_metadata
                 if meta and meta["purpose"] == "DRAW"]
        self.assertIn(("test_red", 1.0, "#cc0000"),
                      {(m["tool_id"], m["width_mm"], m["color"]) for m in drawn})
        self.assertIn(("test_blue", 3.0, "#0000cc"),
                      {(m["tool_id"], m["width_mm"], m["color"]) for m in drawn})
        library.get("test_blue").base_number = 4
        app._emit_code()
        app.simulate_generated()
        self.assertTrue(app.krl_sim._multiple_trace_bases)
        self.assertFalse(app.krl_sim._trace_available)
        self.assertIn("Multiple BASE", app.krl_sim.trace_status.cget("text"))

    def test_external_krl_does_not_invent_a_marker_trace(self):
        viewer = self.app.krl_sim
        viewer.set_krl("PTP {X 0,Y 0,Z 0}\nLIN {X 10,Y 0,Z 0}\n", source_kind="external")
        self.assertFalse(viewer._trace_available)
        self.assertFalse(viewer.show_trace.get())
        self.assertTrue(viewer.trace_control.instate(["disabled"]))
        self.assertTrue(viewer.show_motion.get())
        viewer.set_krl("$BASE = BASE_DATA[1]\nPTP {X 0,Y 0,Z 0}\n"
                       "$BASE = BASE_DATA[2]\nLIN {X 10,Y 0,Z 0}\n", source_kind="external")
        self.assertTrue(viewer._multiple_trace_bases)
        self.assertIn("Multiple BASE", viewer.trace_status.cget("text"))

    def test_grid_origin_and_axes_follow_the_selected_projection(self):
        app = self.app
        app.toolpath = object()
        text = "PTP {X 10,Y 20,Z 30}\nLIN {X 20,Y 30,Z 40}\n"
        app.export_files = {"JOB.src": text}
        app._sync_workspace_steps()
        app._goto_step(3)
        app.update()
        viewer = app.krl_sim
        for projection in ("XY", "XZ", "YZ"):
            viewer.view.set(projection)
            viewer.center_origin()
            self.assertTrue(viewer.canvas.find_withtag("reference_origin"))
            x, y = viewer._transform()((0, 0))
            self.assertAlmostEqual(x, viewer.canvas.winfo_width() / 2)
            self.assertAlmostEqual(y, viewer.canvas.winfo_height() / 2)
            labels = [viewer.canvas.itemcget(item, "text")
                      for item in viewer.canvas.find_withtag("reference_axis")
                      if viewer.canvas.type(item) == "text"]
            self.assertIn(projection[0], labels)
            self.assertIn(projection[1], labels)
        viewer.show_grid.set(False)
        viewer._preview_layers_changed()
        self.assertFalse(viewer.canvas.find_withtag("reference_grid"))
        self.assertTrue(viewer.canvas.find_withtag("reference_origin"))

    def test_pausing_catches_source_highlight_up_to_current_motion(self):
        viewer = self.app.krl_sim
        viewer.set_krl("PTP {X 0,Y 0,Z 0}\nLIN {X 1,Y 0,Z 0}\n"
                       "LIN {X 2,Y 0,Z 0}\n", source_kind="external")
        viewer.toggle()
        viewer.frame = len(viewer.sim.samples) - 1
        viewer.draw()
        viewer.pause()
        line = viewer.sim.samples[viewer.frame].source_line
        self.assertEqual(str(viewer.source.tag_ranges("active")[0]), f"{line}.0")

    def test_large_program_advances_multiple_samples_per_tick(self):
        viewer = self.app.krl_sim
        program = "PTP {X 0,Y 0,Z 0}\n" + "".join(
            f"LIN {{X {index},Y 0,Z 0}}\n" for index in range(1, 2201))
        viewer.set_krl(program, source_kind="external")
        self.assertGreater(len(viewer.sim.samples), 2000)
        self.assertIsNotNone(viewer._raster_scene)
        viewer._tick()
        self.assertGreater(viewer.frame, 1)
        self.assertIsNotNone(viewer.after_id)
        first_step = viewer.frame
        viewer.pause()
        viewer.frame = 0
        viewer.speed.set(4.0)
        viewer._tick()
        self.assertGreaterEqual(viewer.frame, 4 * first_step - 1)
        viewer.pause()

    def test_large_code_preview_batches_text_and_preserves_highlighting(self):
        app = self.app
        lines = ["; comment", "LIN {X 1,Y 2,Z 3}", "$VEL.CP = 0.1", "END"] * 500
        source = "\n".join(lines) + "\n"
        app.export_files = {"LARGE.src": source}
        app.code_file_var.set("LARGE.src")
        with patch.object(app.txt, "insert", wraps=app.txt.insert) as insert:
            app._show_generated_file()
        self.assertEqual(app.txt.get("1.0", "end-1c"), source)
        self.assertLessEqual(insert.call_count, 8)
        self.assertIn("cmt", app.txt.tag_names("1.0"))
        self.assertIn("mov", app.txt.tag_names("2.0"))
        self.assertIn("sys", app.txt.tag_names("3.0"))

    def test_large_export_keeps_processing_ui_events(self):
        app = self.app
        app.toolpath = type("Plan", (), {"strokes": [
            type("Stroke", (), {"contour": type("Shape", (), {"primitives": [None] * 1200})()})()
        ]})()
        event = threading.Event()
        app.after(20, event.set)
        ui_thread = threading.get_ident()
        seen = []

        def generate(_toolpath, _profile):
            seen.append((threading.get_ident(), event.wait(2)))
            return ExportResult(files={"TEST.src": "DEF TEST()\nEND\n"})

        with patch("Vector_2_Robot._run_export", side_effect=generate):
            app._emit_code()
        self.assertTrue(seen[0][1], "Tk event loop stalled during large KRL generation")
        self.assertNotEqual(seen[0][0], ui_thread)

    def test_mismatched_program_metadata_is_rejected(self):
        app = self._make_generated_program()
        self.assertIsNone(generated_trace_metadata("LIN {X 0,Y 0,Z 0}",
                          object(), app.machine))


if __name__ == "__main__":
    unittest.main()
