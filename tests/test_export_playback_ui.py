"""End-to-end regression checks for the export and playback workflow."""

import os
import tempfile
import unittest
from pathlib import Path
from tkinter import ttk
from types import SimpleNamespace
from unittest.mock import patch

from Vector_2_Robot import App


class ExportPlaybackUiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = patch.dict(os.environ, {"APPDATA": self.temp.name, "XDG_CONFIG_HOME": self.temp.name})
        env.start()
        self.addCleanup(env.stop)
        self.app = App()
        self.addCleanup(self.app.destroy)
        self.app.geometry("1100x640")
        self.app.update()

    def prepare_toolpath(self):
        artwork = Path(self.temp.name) / "simple.svg"
        artwork.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="20mm" height="20mm" '
            'viewBox="0 0 20 20"><path d="M 1 1 L 19 1 L 19 19 L 1 19 Z"/></svg>',
            encoding="utf-8")
        app = self.app
        app._stage_source(artwork)
        app.run_selected_import()
        app.continue_to_toolpath()
        self.assertTrue(app._generate_toolpath_now())
        app._goto_step(2)
        app.update()

    def prepare_playback(self, text):
        app = self.app
        app.toolpath = object()
        app.export_files = {"GENERATED.src": text}
        app._sync_workspace_steps()
        app._goto_step(3)
        app.update()
        return app.krl_sim

    def test_code_preview_selects_generated_files_and_is_read_only(self):
        app = self.app
        app.export_files = {"JOB.src": "DEF JOB()\nEND\n", "JOB.dat": "DEFDAT JOB\nENDDAT\n"}
        app._refresh_generated_files()
        self.assertEqual(app.code_file_var.get(), "JOB.src")
        self.assertEqual(app.txt.cget("state"), "disabled")
        app.code_file_var.set("JOB.dat")
        app._show_generated_file()
        self.assertIn("DEFDAT JOB", app.txt.get("1.0", "end"))
        self.assertEqual(app.txt.cget("state"), "disabled")
        self.assertIn("2 lines", app.lbl_code.cget("text"))

    def test_tool_list_scrolls_when_more_than_four_tools_are_used(self):
        self.prepare_toolpath()
        app = self.app
        app.toolpath = SimpleNamespace(strokes=[SimpleNamespace(tool_id=f"tool_{index}")
                                                for index in range(7)])
        app._refresh_tool_usage()
        app.update()
        self.assertEqual(len(app.tree_tools.get_children()), 7)
        self.assertEqual(int(app.tree_tools.cget("height")), 4)
        self.assertTrue(any(isinstance(widget, ttk.Scrollbar)
                            for widget in app.tree_tools.master.winfo_children()))
        app.tree_tools.yview_moveto(1)
        self.assertGreater(app.tree_tools.yview()[0], 0)

    def test_export_applies_name_in_field_without_extra_click(self):
        self.prepare_toolpath()
        app = self.app
        app.var_program_name.set("new_name")
        with patch("Vector_2_Robot.filedialog.askdirectory", return_value=self.temp.name), \
             patch("Vector_2_Robot.messagebox.showinfo"):
            app.export()
        output = Path(self.temp.name) / "NEW_NAME.src"
        self.assertTrue(output.exists())
        self.assertIn("DEF NEW_NAME()", output.read_text(encoding=app.machine.controller.encoding))

    def test_invalid_name_stops_export_before_folder_picker(self):
        app = self.app
        app.var_program_name.set("not a valid name")
        with patch("Vector_2_Robot.filedialog.askdirectory") as picker, \
             patch("Vector_2_Robot.messagebox.showerror") as error:
            app.export()
        picker.assert_not_called()
        error.assert_called_once()

    def test_external_playback_is_preserved_until_generated_is_selected(self):
        generated = "PTP {X 0,Y 0,Z 0}\nLIN {X 8,Y 0,Z 0}\n"
        external = "PTP {X 1,Y 0,Z 0}\nLIN {X 3,Y 0,Z 0}\n"
        playback = self.prepare_playback(generated)
        playback.set_krl(external, name="external.src", source_kind="external")
        self.app._refresh_step4()
        self.assertEqual(playback.text, external)
        self.assertEqual(playback.source_kind, "external")
        self.app.simulate_generated()
        self.assertEqual(playback.text, generated)
        self.assertEqual(playback.source_kind, "generated")
        self.assertIn("GENERATED.src", playback.source_name_label.cget("text"))

    def test_playback_draws_move_boundaries_and_reuses_scene(self):
        playback = self.prepare_playback(
            "PTP {X 0,Y 0,Z 0}\nLIN {X 1,Y 0,Z 0}\nLIN {X 2,Y 0,Z 0}\n")
        self.app.update()
        pending = playback.canvas.find_withtag("pending")
        self.assertEqual(len(pending), 2)
        first = playback.canvas.coords(pending[0])
        second = playback.canvas.coords(pending[1])
        self.assertEqual(first[-2:], second[:2])
        playback.frame = 1
        playback.draw()
        playback.frame = len(playback.sim.samples) - 1
        playback.draw()
        self.assertEqual(playback.canvas.find_withtag("pending"), pending)
        self.assertEqual(len(playback.canvas.find_withtag("completed")), 2)
        playback.frame = 0
        playback.draw()
        for item in playback.canvas.find_withtag("completed"):
            self.assertEqual(playback.canvas.itemcget(item, "state"), "hidden")

    def test_playback_hide_code_zoom_pan_and_fit(self):
        playback = self.prepare_playback("PTP {X 0,Y 0,Z 0}\nLIN {X 10,Y 0,Z 0}\n")
        playback.toggle_code()
        self.assertFalse(playback._show_code)
        self.assertEqual(playback.code_button.cget("text"), "Show code")
        playback.toggle_code()
        self.assertTrue(playback._show_code)
        playback._zoom_by(1.25)
        playback._pan_by(30, -20)
        self.assertGreater(playback.zoom, 1.0)
        self.assertEqual((playback.pan_x, playback.pan_y), (30, -20))
        playback.fit_view()
        self.assertEqual((playback.zoom, playback.pan_x, playback.pan_y), (1.0, 0.0, 0.0))

    def test_scrubbing_pauses_playback(self):
        playback = self.prepare_playback("PTP {X 0,Y 0,Z 0}\nLIN {X 10,Y 0,Z 0}\n")
        playback.toggle()
        self.assertIsNotNone(playback.after_id)
        playback.scale.event_generate("<ButtonPress-1>", x=10, y=4)
        self.assertIsNone(playback.after_id)
        self.assertEqual(playback.btn.cget("text"), "Play")


if __name__ == "__main__":
    unittest.main()
