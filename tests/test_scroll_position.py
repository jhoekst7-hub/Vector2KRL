"""Keep the user's place when settings or OCR views update."""
import os
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

from Vector_2_Robot import App
from scrollable_ui import ScrollableFrame
from workflow_options import LOW_VECTOR


def find_variable_control(parent, variable):
    for child in parent.winfo_children():
        for option in ("textvariable", "variable"):
            try:
                if child.cget(option) == str(variable):
                    return child
            except tk.TclError:
                pass
        found = find_variable_control(child, variable)
        if found is not None:
            return found
    return None


class DelayedFocusTests(unittest.TestCase):
    def test_old_focus_event_does_not_scroll_to_a_previous_control(self):
        previous = object()
        current = object()
        panel = SimpleNamespace(focus_get=lambda: current, _show_focused=Mock())
        ScrollableFrame._show_current_focus(panel, previous)
        panel._show_focused.assert_not_called()
        ScrollableFrame._show_current_focus(panel, current)
        panel._show_focused.assert_called_once_with(current)


class ScrollPositionTests(unittest.TestCase):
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
        image = Image.new("RGB", (100, 100), "white")
        draw = ImageDraw.Draw(image)
        draw.rectangle((10, 10, 35, 90), fill="red")
        draw.rectangle((45, 10, 65, 90), fill="blue")
        self.path = Path(self.temp.name) / "colors.png"
        image.save(self.path)

    def stage_image(self):
        self.app._stage_source(self.path)
        self.app.update()
        return self.app.settings1_scrolls["Setup"]

    def test_same_artwork_stage_does_not_unmount_its_panel(self):
        panel = self.stage_image()
        events = []
        panel.bind("<Unmap>", lambda event: events.append(event.widget), add="+")
        self.app._show_source_stage(0)
        self.app.update()
        self.assertNotIn(panel, events)

    def test_selecting_a_color_keeps_the_scroll_position(self):
        panel = self.stage_image()
        panel.canvas.yview_moveto(0.55)
        self.app.update()
        before = panel.canvas.canvasy(0)
        self.assertGreater(before, 0)
        color, value = next(iter(self.app._color_choice_vars.items()))
        value.set(False)
        self.app._toggle_source_color(color, value)
        self.app.update()
        self.assertAlmostEqual(panel.canvas.canvasy(0), before, delta=2)

    def test_user_scroll_wins_over_a_pending_view_restore(self):
        panel = self.stage_image()
        panel.canvas.yview_moveto(0.25)
        self.app.update()
        panel.restore_view((0, 0))
        panel._on_wheel(SimpleNamespace(widget=panel.content, num=None, delta=-120))
        scrolled_to = panel.canvas.canvasy(0)
        self.app.update()
        self.assertGreater(scrolled_to, 0)
        self.assertAlmostEqual(panel.canvas.canvasy(0), scrolled_to, delta=1)

    def test_rebuilt_setting_stays_in_the_same_visible_position(self):
        panel = self.stage_image()
        var = self.app._field_variables["image.mode"]
        control = find_variable_control(panel.content, var)
        self.assertIsNotNone(control)
        self.app.update()
        target_y = control.winfo_rooty() - panel.canvas.winfo_rooty() + panel.canvas.canvasy(0)
        bounds = panel.canvas.bbox("all")
        panel.canvas.yview_moveto(max(0.0, (target_y - 150) / (bounds[3] - bounds[1])))
        self.app.update()
        before = control.winfo_rooty() - panel.canvas.winfo_rooty()
        self.assertGreater(before, 0)
        self.assertLess(before, panel.canvas.winfo_height())
        control.set("Monochrome")
        control.event_generate("<<ComboboxSelected>>")
        self.app.update()
        replacement = find_variable_control(panel.content, self.app._field_variables["image.mode"])
        self.assertIsNotNone(replacement)
        after = replacement.winfo_rooty() - panel.canvas.winfo_rooty()
        self.assertAlmostEqual(after, before, delta=3)

    def test_rebuilt_control_can_restore_keyboard_focus(self):
        panel = self.stage_image()
        control = find_variable_control(panel.content, self.app._field_variables["image.mode"])
        self.assertIsNotNone(control)
        target_y = control.winfo_rooty() - panel.canvas.winfo_rooty() + panel.canvas.canvasy(0)
        bounds = panel.canvas.bbox("all")
        panel.canvas.yview_moveto(max(0.0, (target_y - 150) / (bounds[3] - bounds[1])))
        self.app.update()
        with patch.object(self.app, "focus_get", side_effect=lambda: control if control.winfo_exists() else None), \
             patch.object(type(control), "focus_set", autospec=True) as focus_set:
            control.set("Monochrome")
            control.event_generate("<<ComboboxSelected>>")
            self.app.update()
        replacement = find_variable_control(panel.content, self.app._field_variables["image.mode"])
        self.assertIsNot(control, replacement)
        self.assertTrue(any(call.args[0] is replacement for call in focus_set.call_args_list))

    def test_geometry_fit_option_keeps_its_place_after_rebuild(self):
        artwork = Path(self.temp.name) / "sample.svg"
        artwork.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="20mm" '
                           'height="20mm"><path d="M1 1L18 1L18 18Z"/></svg>', encoding="utf-8")
        self.app._stage_source(artwork)
        self.app.workflow.set(LOW_VECTOR)
        self.app._on_workflow_changed()
        self.app.run_selected_import()
        self.app.update()
        panel = self.app.settings1_scrolls["Fitting"]
        control = find_variable_control(panel.content, self.app._field_variables["geo.generate_arcs"])
        self.assertIsNotNone(control)
        target_y = control.winfo_rooty() - panel.canvas.winfo_rooty() + panel.canvas.canvasy(0)
        bounds = panel.canvas.bbox("all")
        panel.canvas.yview_moveto(max(0.0, (target_y - 150) / (bounds[3] - bounds[1])))
        self.app.update()
        before = control.winfo_rooty() - panel.canvas.winfo_rooty()
        control.invoke()
        self.app.update()
        replacement = find_variable_control(panel.content, self.app._field_variables["geo.generate_arcs"])
        self.assertIsNotNone(replacement)
        after = replacement.winfo_rooty() - panel.canvas.winfo_rooty()
        self.assertAlmostEqual(after, before, delta=3)

    def test_ocr_tabs_remember_their_individual_scroll_positions(self):
        artwork = Path(self.temp.name) / "letters.svg"
        artwork.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="20mm" '
                           'height="20mm"><path d="M1 1L18 1L18 18Z"/></svg>', encoding="utf-8")
        self.app._stage_source(artwork)
        self.app.run_selected_import()
        self.app.open_ocr_tool()
        self.app.update()
        window = self.app.ocr_window
        canvas = window.controls_scroll.canvas
        pages = window.panel.pages
        canvas.yview_moveto(0.4)
        self.app.update()
        read_pos = canvas.canvasy(0)
        self.assertGreater(read_pos, 0)
        pages.select(window.panel.style_page)
        self.app.update()
        canvas.yview_moveto(0.7)
        self.app.update()
        style_pos = canvas.canvasy(0)
        pages.select(window.panel.read_page)
        self.app.update()
        self.assertAlmostEqual(canvas.canvasy(0), read_pos, delta=2)
        pages.select(window.panel.style_page)
        self.app.update()
        self.assertAlmostEqual(canvas.canvasy(0), style_pos, delta=2)


if __name__ == "__main__":
    unittest.main()
