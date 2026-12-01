"""Background regression checks for app-wide UI audit findings."""

import os
import tempfile
import threading
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk
from unittest.mock import patch

from PIL import Image, ImageDraw

from config import SCHEMA_BY_KEY
from Vector_2_Robot import App
from workflow_options import LOW_VECTOR


def descendants(widget):
    for child in widget.winfo_children():
        yield child
        yield from descendants(child)


class AppAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        environment = patch.dict(os.environ, {"APPDATA": self.temp.name, "XDG_CONFIG_HOME": self.temp.name})
        environment.start()
        self.addCleanup(environment.stop)
        self.app = App()
        self.addCleanup(self.app.destroy)
        self.app.geometry("1100x640")
        self.app.update()
        self.svg = Path(self.temp.name) / "sample.svg"
        self.svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="20mm" height="20mm" '
                            'viewBox="0 0 20 20"><path d="M 1 1 L 19 1 L 19 19 L 1 19 Z"/></svg>',
                            encoding="utf-8")

    def test_staged_raster_has_accurate_status_and_unclipped_width_label(self):
        image = Path(self.temp.name) / "art.png"
        Image.new("RGB", (100, 60), "black").save(image)
        self.app._stage_source(image)
        self.app.update()
        self.assertIn("staged", self.app.lbl_preview_state.cget("text").lower())
        label = next(widget for widget in descendants(self.app.settings1_tabs["Setup"])
                     if isinstance(widget, ttk.Label) and
                     widget.cget("text").startswith("Raster artwork width"))
        self.assertGreaterEqual(label.winfo_width(), label.winfo_reqwidth())

    def test_raster_processing_keeps_the_ui_event_loop_running(self):
        image = Image.new("RGB", (100, 100), "white")
        ImageDraw.Draw(image).rectangle((20, 20, 80, 80), fill="black")
        path = Path(self.temp.name) / "sample.png"
        image.save(path)
        app = self.app
        app._stage_source(path)
        ui_thread = threading.get_ident()
        tasks = []
        run_task = app._artwork_task

        def observe_task(title, description, function, *args):
            event = threading.Event()
            app.after(20, event.set)

            def work(*work_args):
                worker_thread = threading.get_ident()
                ui_serviced = event.wait(2.0)
                tasks.append((title, worker_thread, ui_serviced))
                return function(*work_args)

            return run_task(title, description, work, *args)

        with patch.object(app, "_artwork_task", side_effect=observe_task):
            app.run_selected_import()
            app.fit_selected_contours()
            app.fit_selected_geometry()

        self.assertTrue(app.geometry_fit_ready)
        self.assertEqual([task[0] for task in tasks],
                         ["Tracing image", "Fitting image contours", "Fitting geometry"])
        for _title, worker_thread, ui_serviced in tasks:
            self.assertNotEqual(worker_thread, ui_thread)
            self.assertTrue(ui_serviced, "Tk did not process events during background work")

    def test_toolpath_options_keep_fitted_artwork_and_approval(self):
        app = self.app
        app._stage_source(self.svg)
        app.workflow.set(LOW_VECTOR)
        app._on_workflow_changed()
        app.run_selected_import()
        app.fit_selected_geometry()
        app.continue_to_toolpath()
        app.update()
        self.assertEqual(app.current_step, 1)
        self.assertTrue(app._generate_toolpath_now())
        contours = list(app.contour_infos)
        app.var_fill.set(True)
        app._on_fill_toggled()
        self.assertEqual(app.current_step, 1)
        self.assertTrue(app.geometry_fit_ready)
        self.assertTrue(app.artwork_approved)
        self.assertEqual(app.contour_infos, contours)
        self.assertIsNone(app.toolpath)
        app._run_pending_refresh()
        self.assertIsNotNone(app.toolpath)

    def test_invalid_artwork_number_keeps_the_previous_setting(self):
        app = self.app
        app.cfg["image.width_mm"] = 80
        host = ttk.Frame(app.settings1_tabs["Setup"])
        host.pack(fill="x")
        app._field(host, SCHEMA_BY_KEY["image.width_mm"])
        app.update()
        entry = next(widget for widget in descendants(host) if isinstance(widget, ttk.Entry))
        entry.delete(0, "end")
        entry.insert(0, "not a number")
        entry.event_generate("<FocusOut>")
        self.assertEqual(app.cfg["image.width_mm"], 80)
        self.assertEqual(entry.get(), "80.0")
        self.assertIn("previous value kept", app.lbl_status.cget("text"))

    def test_encoding_error_writes_no_partial_krl_files(self):
        app = self.app
        app.machine.controller.encoding = "cp1252"
        app.export_files = {"first.src": "DEF FIRST()\nEND\n",
                            "second.src": "DEF SECOND()\n; emoji \U0001f600\nEND\n"}
        with patch("Vector_2_Robot.filedialog.askdirectory", return_value=self.temp.name), \
             patch("Vector_2_Robot.messagebox.showerror") as error:
            app.export()
        error.assert_called_once()
        self.assertFalse((Path(self.temp.name) / "first.src").exists())
        self.assertFalse((Path(self.temp.name) / "second.src").exists())

    def test_unsaved_close_can_be_cancelled(self):
        app = self.app
        app._stage_source(self.svg)
        with patch("Vector_2_Robot.messagebox.askyesnocancel", return_value=None) as confirm, \
             patch.object(app, "destroy") as destroy:
            app._close_app()
        confirm.assert_called_once()
        destroy.assert_not_called()

    def test_saved_unchanged_project_closes_without_prompt(self):
        app = self.app
        app._stage_source(self.svg)
        self.assertTrue(app._write_project(Path(self.temp.name) / "saved.v2krl"))
        with patch("Vector_2_Robot.messagebox.askyesnocancel") as confirm, \
             patch.object(app, "destroy") as destroy:
            app._close_app()
        confirm.assert_not_called()
        destroy.assert_called_once()

    def test_open_artwork_can_cancel_or_save_before_replacing(self):
        app = self.app
        app._stage_source(self.svg)
        other = Path(self.temp.name) / "other.svg"
        other.write_text(self.svg.read_text(encoding="utf-8"), encoding="utf-8")
        with patch("Vector_2_Robot.filedialog.askopenfilename", return_value=str(other)), \
             patch("Vector_2_Robot.messagebox.askyesnocancel", return_value=None):
            app.open_file()
        self.assertEqual(app.selected_source_path, self.svg)
        saved = Path(self.temp.name) / "before-changing.v2krl"
        with patch("Vector_2_Robot.filedialog.askopenfilename", return_value=str(other)), \
             patch("Vector_2_Robot.messagebox.askyesnocancel", return_value=True), \
             patch("Vector_2_Robot.filedialog.asksaveasfilename", return_value=str(saved)):
            app.open_file()
        self.assertTrue(saved.exists())
        self.assertEqual(app.selected_source_path, other)

    def test_changed_saved_project_requires_confirmation(self):
        app = self.app
        app._stage_source(self.svg)
        self.assertTrue(app._write_project(Path(self.temp.name) / "saved.v2krl"))
        app.cfg["import.unit_scale"] = 2.0
        with patch("Vector_2_Robot.messagebox.askyesnocancel", return_value=None) as confirm:
            self.assertFalse(app._confirm_project_replacement("closing the app"))
        confirm.assert_called_once()

    def test_uncommitted_entry_is_detected_and_saved_from_keyboard_focus(self):
        app = self.app
        app._stage_source(self.svg)
        path = Path(self.temp.name) / "saved.v2krl"
        self.assertTrue(app._write_project(path))
        variable = app._field_variables["import.unit_scale"]
        variable.set("2.0")
        with patch("Vector_2_Robot.messagebox.askyesnocancel", return_value=None) as confirm:
            self.assertFalse(app._confirm_project_replacement("closing the app"))
        confirm.assert_called_once()
        entry = next(widget for widget in descendants(app.settings1_tabs["Setup"])
                     if isinstance(widget, ttk.Entry) and widget.cget("textvariable") == str(variable))
        with patch.object(app, "focus_get", return_value=entry):
            self.assertTrue(app._write_project(path))
        self.assertEqual(app.cfg["import.unit_scale"], 2.0)
        self.assertEqual(app._project_fingerprint(), app._saved_project_fingerprint)

    def test_open_project_cancel_preserves_unsaved_artwork(self):
        app = self.app
        app._stage_source(self.svg)
        other = Path(self.temp.name) / "other.v2krl"
        with patch("Vector_2_Robot.filedialog.askopenfilename", return_value=str(other)), \
             patch("Vector_2_Robot.messagebox.askyesnocancel", return_value=None), \
             patch("Vector_2_Robot.read_project_file") as read:
            app.open_project()
        read.assert_not_called()
        self.assertEqual(app.selected_source_path, self.svg)

    def test_reopened_project_is_not_immediately_marked_unsaved(self):
        app = self.app
        app._stage_source(self.svg)
        app.run_selected_import()
        path = Path(self.temp.name) / "saved.v2krl"
        self.assertTrue(app._write_project(path))
        with patch("Vector_2_Robot.filedialog.askopenfilename", return_value=str(path)):
            app.open_project()
        if app._project_tempdir is not None:
            self.addCleanup(app._project_tempdir.cleanup)
        with patch("Vector_2_Robot.messagebox.askyesnocancel") as confirm:
            self.assertTrue(app._confirm_project_replacement("closing the app"))
        confirm.assert_not_called()


if __name__ == "__main__":
    unittest.main()
