"""Regression tests for visible workflow actions and scrollable desktop forms."""

import os
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from Vector_2_Robot import App
from machine_ui import MachineSettingsDialog
from workflow_options import IMAGE, LOW_VECTOR


class DesktopWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.environment = patch.dict(os.environ, {"APPDATA": self.temp.name,
                                                   "XDG_CONFIG_HOME": self.temp.name})
        self.environment.start()
        self.addCleanup(self.environment.stop)
        try:
            self.app = App()
        except tk.TclError as exc:
            self.skipTest(f"Desktop display unavailable: {exc}")
        self.addCleanup(self.app.destroy)
        self.app.geometry("1100x640")
        self.app.update()
        self.svg = Path(self.temp.name) / "sample.svg"
        self.svg.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="20mm" height="20mm" '
            'viewBox="0 0 20 20"><path d="M 1 1 L 19 1 L 19 19 L 1 19 Z"/></svg>',
            encoding="utf-8")

    def test_run_and_rerun_remain_visible_and_invalidate_later_work(self):
        app = self.app
        app._stage_source(self.svg)
        app.update()
        self.assertTrue(app.btn_run_import.winfo_ismapped())
        self.assertIn("Run:", app.btn_run_import.cget("text"))
        app.btn_run_import.invoke()
        app.update()
        self.assertEqual(app.source_stage_index, 1)
        self.assertTrue(app.btn_continue_toolpath.winfo_ismapped())
        self.assertTrue(app.btn_run_import.winfo_ismapped())
        self.assertIn("Run again:", app.btn_run_import.cget("text"))
        app.toolpath = object()
        app.export_files = {"stale.src": "stale"}
        app.artwork_approved = True
        app.btn_run_import.invoke()
        app.update()
        self.assertIsNone(app.toolpath)
        self.assertFalse(app.export_files)
        self.assertFalse(app.artwork_approved)
        self.assertTrue(app.btn_run_import.winfo_ismapped())

    def test_failed_rerun_returns_to_import_and_keeps_retry_visible(self):
        app = self.app
        app._stage_source(self.svg)
        app.run_selected_import()
        with patch.object(app, "_load", return_value=False):
            app.run_selected_import()
        app.update()
        self.assertEqual(app.source_stage_index, 0)
        self.assertTrue(app.processing_pending)
        self.assertTrue(app.btn_run_import.winfo_ismapped())
        self.assertFalse(app.btn_run_import.instate(["disabled"]))

    def test_cleanup_vector_keeps_run_and_fit_actions_available(self):
        app = self.app
        app._stage_source(self.svg)
        app.workflow.set(LOW_VECTOR)
        app._on_workflow_changed()
        app.btn_run_import.invoke()
        app.update()
        self.assertEqual(app.source_stage_index, 1)
        self.assertTrue(app.btn_fit_geometry.winfo_ismapped())
        self.assertTrue(app.btn_run_import.winfo_ismapped())
        app.btn_fit_geometry.invoke()
        app.update()
        self.assertTrue(app.geometry_fit_ready)
        self.assertTrue(app.btn_continue_toolpath.winfo_ismapped())
        self.assertTrue(app.btn_run_import.winfo_ismapped())

    def test_raster_stages_keep_run_and_next_action_available(self):
        image = Image.new("RGB", (100, 100), "white")
        ImageDraw.Draw(image).rectangle((20, 20, 80, 80), fill="black")
        path = Path(self.temp.name) / "sample.png"
        image.save(path)
        app = self.app
        app._stage_source(path)
        self.assertEqual(app.workflow.get(), IMAGE)
        app.btn_run_import.invoke()
        app.update()
        self.assertEqual(app.source_stage_index, 1)
        self.assertTrue(app.btn_fit_contours.winfo_ismapped())
        self.assertTrue(app.btn_run_import.winfo_ismapped())
        app.btn_fit_contours.invoke()
        app.update()
        self.assertEqual(app.source_stage_index, 2)
        self.assertTrue(app.btn_fit_geometry.winfo_ismapped())
        self.assertTrue(app.btn_run_import.winfo_ismapped())
        app.btn_fit_geometry.invoke()
        app.update()
        self.assertTrue(app.geometry_fit_ready)
        self.assertTrue(app.btn_continue_toolpath.winfo_ismapped())
        self.assertTrue(app.btn_run_import.winfo_ismapped())

    def test_job_presets_are_available_from_the_menu(self):
        app = self.app
        app.cfg["import.unit_scale"] = 1.25
        with patch("Vector_2_Robot.simpledialog.askstring", return_value="Audit preset"):
            app.save_job_profile()
        self.assertIn("Audit preset", app.job_profiles.list())
        app.cfg["import.unit_scale"] = 2.0
        app.job_profile_menu.invoke("Audit preset")
        self.assertEqual(app.cfg["import.unit_scale"], 1.25)
        self.assertEqual(app.job_profile_var.get(), "Audit preset")

    def test_direct_vector_project_can_be_saved_and_reopened(self):
        app = self.app
        app._stage_source(self.svg)
        app.run_selected_import()
        path = Path(self.temp.name) / "test-project.v2krl"
        self.assertTrue(app._write_project(path))
        self.assertTrue(path.exists())
        with patch("Vector_2_Robot.filedialog.askopenfilename", return_value=str(path)):
            app.open_project()
        if app._project_tempdir is not None:
            self.addCleanup(app._project_tempdir.cleanup)
        self.assertEqual(app.project_path, path)
        self.assertTrue(app.geometry_fit_ready)
        self.assertFalse(app.processing_pending)

    def test_export_action_moves_to_robot_screen_when_ready(self):
        app = self.app
        self.assertTrue(app.export_button.instate(["disabled"]))
        self.assertEqual(app.file_menu.entrycget(app.file_export_index, "state"), "disabled")
        app._stage_source(self.svg)
        app.run_selected_import()
        app.continue_to_toolpath()
        self.assertTrue(app._generate_toolpath_now())
        app._goto_step(2)
        app.update()
        self.assertTrue(app.export_button.winfo_ismapped())
        self.assertFalse(app.export_button.instate(["disabled"]))
        self.assertEqual(app.file_menu.entrycget(app.file_export_index, "state"), "normal")

    def test_ocr_does_not_start_a_pending_import(self):
        app = self.app
        app._stage_source(self.svg)
        with patch.object(app, "run_selected_import") as run, \
             patch("Vector_2_Robot.messagebox.showinfo") as info:
            app.open_ocr_tool()
        run.assert_not_called()
        info.assert_called_once()
        self.assertTrue(app.processing_pending)

    def test_ocr_wraps_at_minimum_size_and_disables_empty_undo(self):
        app = self.app
        app.geometry("1100x640")
        app._stage_source(self.svg)
        app.run_selected_import()
        app.open_ocr_tool()
        window = app.ocr_window
        app.update()
        self.assertTrue(window.undo_last_button.instate(["disabled"]))
        self.assertTrue(window.undo_all_button.instate(["disabled"]))
        self.assertLessEqual(int(window.feedback.cget("wraplength")),
                             window.feedback.master.winfo_width())
        self.assertTrue(window.panel.lines.cget("yscrollcommand"))
        self.assertTrue(window.panel.list.cget("yscrollcommand"))
        window.panel.set_status("A long preview result: " + "review the fitted lettering. " * 7)
        window.update()
        button = window.panel.approve_button
        self.assertTrue(button.winfo_ismapped())
        self.assertLessEqual(button.winfo_rooty() + button.winfo_height(),
                             window.winfo_rooty() + window.winfo_height())
        app.text_overrides.append({})
        window.panel.set_status("One replacement")
        self.assertFalse(window.undo_last_button.instate(["disabled"]))
        app.text_overrides.clear()

    def test_ocr_can_undo_only_the_last_approved_region(self):
        from font_rebuild import installed_fonts, outlines
        fonts = installed_fonts()
        if not fonts:
            self.skipTest("No local TTF or OTF font available")
        font = next((p for p in fonts if p.name.lower() == "arial.ttf"), fonts[0])
        loops = (outlines("HI", font, 0, (1, 1, 31, 19)) +
                 outlines("BYE", font, 0, (55, 1, 98, 19)))
        paths = " ".join("M " + " L ".join(f"{x},{y}" for x, y in loop) + " Z"
                         for loop in loops)
        path = Path(self.temp.name) / "two-words.svg"
        path.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="100mm" '
                        f'height="20mm" viewBox="0 0 100 20"><path d="{paths}"/></svg>',
                        encoding="utf-8")
        app = self.app
        app._stage_source(path)
        app.run_selected_import()
        app.open_ocr_tool()
        panel = app.text_panel
        width, height = panel.source_image().size
        split = width // 2
        for region, word in ((f"0,0,{split},{height}", "HI"),
                             (f"{split},0,{width-split},{height}", "BYE")):
            panel.region.set(region)
            panel.text.set(word)
            panel.match(paths=[font])
            self.assertTrue(panel.preview_loops)
            self.assertFalse(panel.approve_button.instate(["disabled"]))
            panel.approve()
        self.assertEqual(len(app.text_overrides), 2)
        first = app.text_overrides[0]
        panel.undo_last()
        self.assertEqual(app.text_overrides, [first])
        panel.undo()
        self.assertEqual(app.text_overrides, [])

    def test_artwork_and_toolpath_forms_respond_to_wheel(self):
        app = self.app
        # A short display makes each form overflow; at 640 px some toolpath
        # controls fit entirely and there is nothing for the wheel to scroll.
        app.minsize(600, 300)
        app.geometry("1100x340")
        panel = app.settings1_scrolls["Setup"]
        app.update()
        before = panel.canvas.yview()[0]
        panel.content.event_generate("<MouseWheel>", delta=-120)
        app.update()
        self.assertGreater(panel.canvas.yview()[0], before)

        app._stage_source(self.svg)
        app.run_selected_import()
        app.continue_to_toolpath()
        app.update()
        options = app.toolpath_options_scroll
        before = options.canvas.yview()[0]
        options.content.event_generate("<MouseWheel>", delta=-120)
        app.update()
        self.assertGreater(options.canvas.yview()[0], before)
        app.contours_scroll.master.select(app.contours_scroll)
        app.update()
        contours = app.contours_scroll
        before = contours.canvas.yview()[0]
        contours.content.event_generate("<MouseWheel>", delta=-120)
        app.update()
        self.assertGreater(contours.canvas.yview()[0], before)

    def test_machine_forms_scroll_and_actions_stay_visible(self):
        dialog = MachineSettingsDialog(self.app, self.app.machine_store, self.app.machine)
        self.addCleanup(dialog.destroy)
        # Compact tooltips let these forms fit at taller sizes; force overflow
        # here so the test continues to exercise actual scrolling.
        dialog.geometry("1040x400")
        dialog.update()
        panel = dialog.scrollable_tabs["Motion limits"]
        panel.master.select(panel)
        dialog.update()
        before = panel.canvas.yview()[0]
        panel.content.event_generate("<MouseWheel>", delta=-120)
        dialog.update()
        self.assertGreater(panel.canvas.yview()[0], before)
        panel.master.select(dialog.tool_tab)
        dialog.update()
        tool_panel = dialog.tool_tab.editor_scroll
        before = tool_panel.canvas.yview()[0]
        tool_panel.content.event_generate("<MouseWheel>", delta=-120)
        dialog.update()
        self.assertGreater(tool_panel.canvas.yview()[0], before)
        self.assertTrue(dialog.status.winfo_ismapped())

    def test_machine_profile_invalid_input_and_dirty_tracking(self):
        dialog = MachineSettingsDialog(self.app, self.app.machine_store, self.app.machine)
        self.addCleanup(dialog.destroy)
        dialog.update()
        stored_path = self.app.machine_store.path_for(dialog.profile.name)
        before = stored_path.read_bytes()
        field = dialog.rows["x_min"].var
        original = field.get()
        field.set("not a number")
        self.assertTrue(dialog.dirty)
        with patch("machine_ui.messagebox.showerror"):
            self.assertFalse(dialog.save())
        self.assertEqual(stored_path.read_bytes(), before)
        field.set(original)
        dialog.rows["robot_model"].var.set("UI audit test model")
        with patch("machine_ui.messagebox.showerror"):
            self.assertTrue(dialog.save())
        self.assertEqual(self.app.machine_store.load(dialog.profile.name).robot_model,
                         "UI audit test model")
        self.assertFalse(dialog.dirty)

    def test_switching_tools_applies_edits_and_rejects_invalid_input(self):
        dialog = MachineSettingsDialog(self.app, self.app.machine_store, self.app.machine)
        self.addCleanup(dialog.destroy)
        dialog.update()
        tab = dialog.tool_tab
        old = tab.editor.tool.tool_id
        tab.add_tool()
        dialog.update()
        new = tab.editor.tool.tool_id
        self.assertNotEqual(old, new)
        tab.editor.rows["name"].var.set("Edited test tool")
        tab.tree.selection_set(old)
        dialog.update()
        self.assertEqual(tab.library.get(new).name, "Edited test tool")
        self.assertEqual(tab.editor.tool.tool_id, old)
        self.assertTrue(dialog.dirty)
        tab.tree.selection_set(new)
        dialog.update()
        tab.editor.rows["tip_diameter_mm"].var.set("invalid")
        with patch("machine_ui.messagebox.showerror"):
            tab.tree.selection_set(old)
            dialog.update()
        self.assertEqual(tab.editor.tool.tool_id, new)
        self.assertEqual(tab.tree.selection(), (new,))
        self.assertTrue(tab.editor.pending)


if __name__ == "__main__":
    unittest.main()
