"""Background checks for playback and calibration interaction."""

import os
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from calibration_ui import open_calibration_dialog
from Vector_2_Robot import App


def destroy_if_present(window):
    try:
        if window.winfo_exists():
            window.destroy()
    except tk.TclError:
        pass


class DownstreamUiTests(unittest.TestCase):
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

    def calibration_dialog(self):
        with patch.object(tk.Toplevel, "wait_visibility", lambda _window: None):
            dialog = open_calibration_dialog(self.app, self.app.machine)
        self.addCleanup(destroy_if_present, dialog)
        dialog.update()
        return dialog

    def test_tools_menu_opens_calibration_for_the_active_machine(self):
        menubar = self.app.nametowidget(self.app.cget("menu"))
        tools_menu = menubar.nametowidget(menubar.entrycget("Tools", "menu"))
        with patch("Vector_2_Robot.open_calibration_dialog") as open_dialog:
            tools_menu.invoke("Tool calibration...")
        open_dialog.assert_called_once_with(self.app, self.app.machine)

    def test_playback_surfaces_omitted_motion_warnings(self):
        playback = self.app.krl_sim
        playback.set_krl("PTP {X 0,Y 0,Z 0}\nLIN MISSING_TARGET\nLIN {X 10,Y 0,Z 0}\n")
        self.assertTrue(playback.sim.samples)
        self.assertTrue(any("LIN target" in text for text in playback.sim.warnings))
        self.assertFalse(playback.warning_button.instate(["disabled"]))
        self.assertIn("(1)", playback.warning_button.cget("text"))
        playback.show_warnings()
        popup = next(child for child in playback.winfo_children() if isinstance(child, tk.Toplevel))
        popup.update()
        details = next(child for frame in popup.winfo_children()
                       for child in frame.winfo_children() if isinstance(child, tk.Text))
        self.assertIn("MISSING", playback.text)
        self.assertIn("motion omitted", details.get("1.0", "end"))
        popup.destroy()

    def test_playback_stays_at_the_end_and_restarts(self):
        playback = self.app.krl_sim
        playback.set_krl("PTP {X 0,Y 0,Z 0}\nLIN {X 10,Y 0,Z 0}\n")
        playback.frame = len(playback.sim.samples) - 2
        playback._tick()
        self.assertEqual(playback.frame, len(playback.sim.samples) - 1)
        self.assertIsNone(playback.after_id)
        self.assertEqual(playback.btn.cget("text"), "Play")
        playback.toggle()
        self.assertEqual(playback.frame, 1)
        self.assertIsNotNone(playback.after_id)
        playback.pause()

    def test_reparsing_stops_the_previous_playback(self):
        playback = self.app.krl_sim
        playback.set_krl("PTP {X 0,Y 0,Z 0}\nLIN {X 10,Y 0,Z 0}\n")
        playback.toggle()
        self.assertIsNotNone(playback.after_id)
        playback.set_krl("PTP {X 0,Y 0,Z 0}\nLIN {X 5,Y 0,Z 0}\n")
        self.assertIsNone(playback.after_id)
        self.assertEqual(playback.btn.cget("text"), "Play")
        self.assertEqual(playback.frame, 0)

    def test_calibration_dialog_keeps_actions_visible_and_scrolls(self):
        dialog = self.calibration_dialog()
        dialog.geometry("520x420")
        dialog.update()
        self.assertTrue(dialog.generate_button.winfo_ismapped())
        self.assertLessEqual(dialog.generate_button.winfo_rooty() + dialog.generate_button.winfo_height(),
                             dialog.winfo_rooty() + dialog.winfo_height())
        panel = dialog.scrollable_form
        before = panel.canvas.yview()[0]
        panel.content.event_generate("<MouseWheel>", delta=-120)
        dialog.update()
        self.assertGreater(panel.canvas.yview()[0], before)

    def test_calibration_file_respects_controller_encoding_and_line_endings(self):
        self.app.machine.robot_model = "KUKA – audit"
        dialog = self.calibration_dialog()
        path = Path(self.temp.name) / "calibration.src"
        with patch("calibration_ui.filedialog.asksaveasfilename", return_value=str(path)), \
             patch("calibration_ui.messagebox.showinfo"):
            dialog.generate_button.invoke()
        data = path.read_bytes()
        self.assertIn("KUKA – audit", data.decode(self.app.machine.controller.encoding))
        self.assertIn(b"\r\n", data)
        self.assertNotIn(b"\r\r\n", data)

    def test_calibration_rejects_nonfinite_input_before_file_picker(self):
        dialog = self.calibration_dialog()
        dialog.calibration_fields["speed_min_ms"][0].set("nan")
        with patch("calibration_ui.filedialog.asksaveasfilename") as picker:
            dialog.generate_button.invoke()
        picker.assert_not_called()
        self.assertIn("finite", dialog.calibration_status.cget("text"))


if __name__ == "__main__":
    unittest.main()
