"""Single-tool and multi-tool mode behavior and machine-settings integration."""

import copy
import os
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from unittest.mock import patch

from export_engine import MotionPlanner, MoveKind, export
from geometry_engine import ContourInfo
from machine import MachineProfile, Severity, ToolLibrary, factory_profiles
from machine_ui import MachineSettingsDialog
from primitive_fitting import FittedPrimitive, PrimitiveKind
from toolpath_engine import OrderStrategy, ToolpathEngine, ToolpathOptions
from Vector_2_Robot import App


def line(index, y, color):
    points = [(20.0, y), (30.0, y)]
    return ContourInfo(index, points, length_mm=10.0, color=color,
                       primitives=[FittedPrimitive(PrimitiveKind.LINE, points)])


def destroy_if_present(window):
    try:
        if window.winfo_exists():
            window.destroy()
    except tk.TclError:
        pass


class ToolModeModelTests(unittest.TestCase):
    def setUp(self):
        self.profile = factory_profiles()[0]
        self.contours = [line(1, 20.0, "#000000"), line(2, 30.0, "#d32f2f")]
        self.options = ToolpathOptions(order_strategy=OrderStrategy.AS_IMPORTED,
                                       group_by_tool=False, rotate_closed_starts=False)

    def test_simple_routes_all_colors_to_active_tool_without_tool_changes(self):
        self.profile.tool_library.mode = "simple"
        path = ToolpathEngine().plan(self.contours, self.profile, self.options)
        self.assertEqual([stroke.tool_id for stroke in path.strokes], ["blk", "blk"])
        self.assertEqual(path.report.tool_changes, 0)
        self.assertFalse(any("No enabled tool matches" in warning for warning in path.report.warnings))
        moves = MotionPlanner().build(path, self.profile).moves
        self.assertFalse(any(move.kind is MoveKind.TOOL_CHANGE for move in moves))

    def test_advanced_restores_color_assignments_and_change_pose(self):
        library = self.profile.tool_library
        original = copy.deepcopy(library.to_dict())
        library.mode = "simple"
        saved = MachineProfile.from_dict(self.profile.to_dict())
        saved.tool_library.mode = "advanced"
        path = ToolpathEngine().plan(self.contours, saved, self.options)
        self.assertEqual([stroke.tool_id for stroke in path.strokes], ["blk", "red"])
        program = MotionPlanner().build(path, saved)
        changes = [move for move in program.moves
                   if move.kind is MoveKind.TOOL_CHANGE]
        self.assertEqual(len(changes), 1)
        self.assertEqual(changes[0].axis, original["tools"][1]["change_pose"]["values"])
        self.assertTrue(any("does not actuate a tool changer" in warning
                            for warning in program.warnings))
        self.assertTrue(any("does not actuate a tool changer" in warning
                            for warning in export(path, saved).warnings))
        self.assertEqual(saved.tool_library.to_dict(), original)

    def test_simple_rejects_stale_multitool_path_at_export(self):
        path = ToolpathEngine().plan(self.contours, self.profile, self.options)
        self.profile.tool_library.mode = "simple"
        with self.assertRaisesRegex(ValueError, "regenerate the toolpath"):
            MotionPlanner().build(path, self.profile)

    def test_advanced_rejects_nonfinite_tool_change_axes(self):
        self.profile.tool_library.get("red").change_pose.values["A1"] = float("nan")
        path = ToolpathEngine().plan(self.contours, self.profile, self.options)
        with self.assertRaisesRegex(ValueError, "axis value must be finite"):
            MotionPlanner().build(path, self.profile)

    def test_legacy_profiles_keep_advanced_behavior(self):
        data = self.profile.tool_library.to_dict()
        data.pop("mode")
        restored = ToolLibrary.from_dict(data)
        self.assertEqual(restored.mode, "advanced")
        self.assertEqual(restored.by_color("#d32f2f").tool_id, "red")

    def test_simple_requires_an_enabled_active_tool(self):
        library = self.profile.tool_library
        library.mode = "simple"
        library.get("blk").enabled = False
        self.assertTrue(any(issue.severity is Severity.ERROR and "selected tool" in issue.message
                            for issue in library.validate()))
        with self.assertRaisesRegex(ValueError, "enabled selected tool"):
            ToolpathEngine().plan(self.contours, self.profile, self.options)

    def test_simple_keeps_inactive_advanced_tools_without_requiring_their_pose(self):
        library = self.profile.tool_library
        library.get("red").change_pose = None
        library.mode = "simple"
        self.assertFalse(any(issue.severity is Severity.ERROR for issue in library.validate()))
        library.mode = "advanced"
        self.assertTrue(any(issue.severity is Severity.ERROR and "change_pose" in issue.field_path
                            for issue in library.validate()))


class ToolModeUiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        env = patch.dict(os.environ, {"APPDATA": self.temp.name, "XDG_CONFIG_HOME": self.temp.name})
        env.start()
        self.addCleanup(env.stop)
        self.app = App()
        self.addCleanup(self.app.destroy)
        self.dialog = MachineSettingsDialog(self.app, self.app.machine_store, self.app.machine)
        self.addCleanup(destroy_if_present, self.dialog)
        self.dialog.geometry("1040x640")
        self.tab = self.dialog.tool_tab
        self.tab.master.select(self.tab)
        self.dialog.update()

    def change_mode(self, mode):
        self.tab.mode_var.set(mode)
        self.tab._change_mode()
        self.dialog.update()

    def test_simple_shows_essential_fields_and_keeps_other_tools(self):
        original_count = len(self.tab.library)
        self.change_mode("simple")
        self.assertEqual(self.tab.library.mode, "simple")
        self.assertFalse(self.tab.left.winfo_ismapped())
        self.assertTrue(self.tab.simple_selector.winfo_ismapped())
        self.assertTrue(self.tab.editor.rows["tool_number"].widgets[0].winfo_ismapped())
        self.assertFalse(self.tab.editor.rows["color_hex"].widgets[0].winfo_ismapped())
        self.assertFalse(self.tab.editor.change_group.winfo_ismapped())
        self.assertEqual(len(self.tab.library), original_count)
        self.assertTrue(self.dialog.dirty)

    def test_switching_modes_commits_valid_edits_and_preserves_tool_definitions(self):
        other_before = self.tab.library.get("red").to_dict()
        self.change_mode("simple")
        self.tab.editor.rows["draw_speed_ms"].set("0.091")
        self.change_mode("advanced")
        self.assertEqual(self.tab.library.active.draw_speed_ms, 0.091)
        self.assertEqual(self.tab.library.get("red").to_dict(), other_before)
        self.assertTrue(self.tab.left.winfo_ismapped())
        self.assertTrue(self.tab.editor.rows["color_hex"].widgets[0].winfo_ismapped())

    def test_invalid_pending_edit_keeps_mode_and_input(self):
        self.tab.editor.rows["draw_speed_ms"].set("not-a-number")
        with patch("machine_ui.messagebox.showerror"):
            self.change_mode("simple")
        self.assertEqual(self.tab.library.mode, "advanced")
        self.assertEqual(self.tab.mode_var.get(), "advanced")
        self.assertEqual(self.tab.editor.rows["draw_speed_ms"].var.get(), "not-a-number")

    def test_change_pose_requires_taught_values_and_saves_them(self):
        self.tab.add_tool()
        tool = self.tab.editor.tool
        self.assertTrue(self.tab.editor.change_rows["A1"].control.instate(["disabled"]))
        self.tab.editor.rows["requires_tool_change"].set(True)
        self.assertFalse(self.tab.editor.change_rows["A1"].control.instate(["disabled"]))
        with patch("machine_ui.messagebox.showerror"):
            self.assertFalse(self.tab.editor.apply())
        self.assertIsNone(tool.change_pose)
        for index, (axis, row) in enumerate(self.tab.editor.change_rows.items()):
            row.set(index * 10)
        self.assertTrue(self.tab.editor.apply())
        self.assertEqual(tool.change_pose.values["A6"], 50.0)

    def test_description_wraps_in_a_narrow_window(self):
        self.dialog.geometry("800x600")
        self.dialog.update()
        self.assertLessEqual(int(self.tab.mode_description.cget("wraplength")), self.tab.winfo_width())
        self.change_mode("simple")
        self.assertTrue(self.tab.simple_tool_combo.winfo_ismapped())
        self.assertTrue(self.tab.editor.rows["tool_number"].widgets[0].winfo_ismapped())

    def test_simple_mode_and_selected_tool_survive_profile_save(self):
        self.change_mode("simple")
        selected = next(label for label, tool_id in self.tab._simple_tool_map.items() if tool_id == "red")
        self.tab.simple_tool_var.set(selected)
        self.tab._change_simple_tool()
        self.assertTrue(self.dialog.save())
        restored = self.app.machine_store.load(self.dialog.profile.name)
        self.assertEqual(restored.tool_library.mode, "simple")
        self.assertEqual(restored.tool_library.active_tool_id, "red")
        self.assertEqual(len(restored.tool_library), 4)

    def test_simple_does_not_select_a_disabled_tool(self):
        self.tab.library.get("red").enabled = False
        self.change_mode("simple")
        label = next(label for label, tool_id in self.tab._simple_tool_map.items() if tool_id == "red")
        self.tab.simple_tool_var.set(label)
        with patch("machine_ui.messagebox.showerror") as error:
            self.tab._change_simple_tool()
        error.assert_called_once()
        self.assertEqual(self.tab.library.active_tool_id, "blk")
        self.assertIn("blk", self.tab.simple_tool_var.get())

    def test_tools_menu_opens_tool_setup_directly(self):
        menubar = self.app.nametowidget(self.app.cget("menu"))
        menu = menubar.nametowidget(menubar.entrycget("Tools", "menu"))
        with patch.object(self.app, "open_machine_dialog") as open_dialog:
            menu.invoke("Tool setup...")
        open_dialog.assert_called_once_with(focus_tools=True)

    def test_saved_mode_rebuilds_the_plan_and_later_unsaved_edits_stay_in_dialog(self):
        self.dialog.destroy()
        self.app.auto_refresh.set(False)
        artwork = Path(self.temp.name) / "two_colors.svg"
        artwork.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" width="40mm" height="40mm" '
            'viewBox="0 0 40 40"><path d="M 5 5 L 25 5" fill="none" stroke="#000000"/>'
            '<path d="M 5 15 L 25 15" fill="none" stroke="#d32f2f"/></svg>',
            encoding="utf-8")
        self.app._stage_source(artwork)
        self.app.run_selected_import()
        self.app.continue_to_toolpath()
        self.assertTrue(self.app._generate_toolpath_now())
        self.assertEqual({stroke.tool_id for stroke in self.app.toolpath.strokes}, {"blk", "red"})
        self.app._goto_step(2)
        self.assertTrue(self.app.export_files)
        self.assertIn("does not actuate a tool changer", self.app.lbl_dynamics.cget("text"))
        self.app.open_machine_dialog(focus_tools=True)
        dialog = next(child for child in self.app.winfo_children()
                      if isinstance(child, MachineSettingsDialog))
        self.addCleanup(destroy_if_present, dialog)
        tab = dialog.tool_tab
        self.assertEqual(str(tab.master.select()), str(tab))
        tab.mode_var.set("simple")
        tab._change_mode()
        self.assertTrue(dialog.save())
        self.assertEqual(self.app.machine.tool_library.mode, "simple")
        self.assertIn("Simple", self.app.lbl_layers.cget("text"))
        self.assertIsNone(self.app.toolpath)
        self.assertFalse(self.app.export_files)
        self.app._run_pending_refresh()
        self.assertEqual({stroke.tool_id for stroke in self.app.toolpath.strokes}, {"blk"})
        self.assertIn("Simple", self.app.lbl_tool_mode.cget("text"))
        tab.mode_var.set("advanced")
        tab._change_mode()
        self.assertEqual(dialog.profile.tool_library.mode, "advanced")
        self.assertEqual(self.app.machine.tool_library.mode, "simple")


if __name__ == "__main__":
    unittest.main()
