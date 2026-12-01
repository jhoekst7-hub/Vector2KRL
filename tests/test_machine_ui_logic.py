"""Machine-settings and scroll behavior checks that do not open a window."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from machine import Severity, factory_profiles
from machine_ui import FieldInputError, FieldRow, MachineSettingsDialog, ToolEditor, ToolLibraryTab
from scrollable_ui import ScrollableFrame


def field(label, kind, value):
    row = FieldRow.__new__(FieldRow)
    row.label = label
    row.kind = kind
    row.var = SimpleNamespace(get=lambda: value)
    return row


class MachineSettingsLogicTests(unittest.TestCase):
    def test_numeric_fields_reject_invalid_and_nonfinite_values(self):
        for value in ("", "abc", "nan", "inf", "-inf"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(FieldInputError, "Draw speed"):
                    field("Draw speed", "float", value).get()
        self.assertEqual(field("Tool number", "int", "3.0").get(), 3)
        with self.assertRaisesRegex(FieldInputError, "whole number"):
            field("Tool number", "int", "3.5").get()
        self.assertEqual(field("Offset", "float", "-2.5").get(), -2.5)

    def test_invalid_profile_field_does_not_partially_change_profile(self):
        profile = factory_profiles()[1]
        original = profile.to_dict()
        dialog = SimpleNamespace(profile=profile, rows={
            "name": field("Profile name", "str", "Changed"),
            "x_min": field("X min", "float", "invalid"),
        })
        with self.assertRaises(FieldInputError):
            MachineSettingsDialog._collect(dialog)
        self.assertEqual(profile.to_dict(), original)

    def test_validation_error_blocks_saving(self):
        store = Mock()
        dialog = SimpleNamespace(
            tool_tab=SimpleNamespace(apply_pending=Mock(return_value=True)),
            _collect=Mock(side_effect=FieldInputError("X min: enter a valid number")),
            val_list=Mock(), status=Mock(), store=store,
        )
        dialog._validate = lambda: MachineSettingsDialog._validate(dialog)
        issues = dialog._validate()
        self.assertEqual(issues[0].severity, Severity.ERROR)
        self.assertIn("X min", str(issues[0]))
        with patch("machine_ui.messagebox.showerror"):
            self.assertFalse(MachineSettingsDialog.save(dialog))
        store.save.assert_not_called()

    def test_valid_profile_edits_are_saved_after_pending_tool_changes(self):
        profile = factory_profiles()[1]
        values = {"name": profile.name, "robot_model": "Updated robot",
                  "description": profile.description}
        values.update(vars(profile.workspace))
        values.update({f"home_{axis}": value for axis, value in profile.home.values.items()})
        values.update(vars(profile.motion_limits))
        values.update(vars(profile.controller))
        values["target"] = profile.controller.target.value
        rows = {key: SimpleNamespace(get=lambda value=value: value)
                for key, value in values.items()}
        store = Mock()
        store.list_profiles.return_value = [profile.name]
        pending = Mock(return_value=True)
        dialog = SimpleNamespace(
            profile=profile, rows=rows, dirty=True, _loaded_profile_name=profile.name,
            tool_tab=SimpleNamespace(apply_pending=pending),
            val_list=Mock(), status=Mock(), store=store,
            profile_combo=Mock(), profile_var=Mock(), on_applied=Mock(),
        )
        dialog._collect = lambda: MachineSettingsDialog._collect(dialog)
        dialog._validate = lambda: MachineSettingsDialog._validate(dialog)
        self.assertTrue(MachineSettingsDialog.save(dialog))
        self.assertEqual(profile.robot_model, "Updated robot")
        store.save.assert_called_once_with(profile)
        dialog.on_applied.assert_called_once_with(profile)
        self.assertFalse(dialog.dirty)

    def test_save_does_not_overwrite_a_different_named_profile(self):
        profile = factory_profiles()[1]
        profile.name = "Existing profile"
        store = Mock()
        store.exists.return_value = True
        store.path_for.side_effect = lambda name: name.casefold()
        dialog = SimpleNamespace(profile=profile, _loaded_profile_name="Original profile",
                                 tool_tab=SimpleNamespace(apply_pending=lambda: True),
                                 _validate=lambda: [], store=store)
        with patch("machine_ui.messagebox.showerror"):
            self.assertFalse(MachineSettingsDialog.save(dialog))
        store.save.assert_not_called()

    def test_delete_uses_loaded_profile_even_after_name_was_edited(self):
        store = Mock()
        store.list_profiles.return_value = ["Original", "Another"]
        dialog = SimpleNamespace(profile=SimpleNamespace(name="Another"),
                                 _loaded_profile_name="Original", dirty=True,
                                 store=store)
        with patch("machine_ui.messagebox.askyesno", return_value=False) as confirm:
            MachineSettingsDialog.delete(dialog)
        self.assertIn("Original", confirm.call_args.args[1])
        store.delete.assert_not_called()

    def test_tool_edits_mark_pending_unless_fields_are_being_loaded(self):
        changed = Mock()
        editor = SimpleNamespace(_loading=True, tool=object(), pending=False,
                                 on_pending_change=changed)
        ToolEditor._field_changed(editor)
        self.assertFalse(editor.pending)
        changed.assert_not_called()
        editor._loading = False
        ToolEditor._field_changed(editor)
        self.assertTrue(editor.pending)
        changed.assert_called_once()

    def test_edits_are_dirty_but_loading_does_not_mark_dirty(self):
        dialog = SimpleNamespace(_loading_profile=True, _mark_dirty=Mock())
        MachineSettingsDialog._profile_field_changed(dialog)
        dialog._mark_dirty.assert_not_called()
        dialog._loading_profile = False
        MachineSettingsDialog._profile_field_changed(dialog)
        dialog._mark_dirty.assert_called_once()
        status = Mock()
        other = SimpleNamespace(dirty=False, status=status)
        MachineSettingsDialog._mark_dirty(other)
        self.assertTrue(other.dirty)
        self.assertIn("Unsaved", status.config.call_args.kwargs["text"])

    def test_close_keeps_unsaved_changes_when_user_declines(self):
        dialog = SimpleNamespace(dirty=True, destroy=Mock())
        with patch("machine_ui.messagebox.askyesno", return_value=False):
            MachineSettingsDialog._on_close(dialog)
        dialog.destroy.assert_not_called()

    def test_invalid_tool_edit_is_not_partially_applied(self):
        tool = factory_profiles()[1].tool_library.active
        original = tool.to_dict()
        editor = SimpleNamespace(tool=tool, pending=True, rows={
            "name": field("Name", "str", "Changed"),
            "tip_diameter_mm": field("Tip diameter", "float", "not a number"),
        })
        with patch("machine_ui.messagebox.showerror"):
            self.assertFalse(ToolEditor.apply(editor))
        self.assertEqual(tool.to_dict(), original)
        self.assertTrue(editor.pending)

    def test_invalid_pending_tool_stays_selected(self):
        old_tool = SimpleNamespace(tool_id="old")
        editor = SimpleNamespace(tool=old_tool, load=Mock())
        tree = Mock()
        tab = SimpleNamespace(library=Mock(), editor=editor, tree=tree,
                              _selected_id=lambda: "new", apply_pending=lambda: False)
        ToolLibraryTab._on_select(tab)
        tree.selection_set.assert_called_once_with("old")
        editor.load.assert_not_called()


class ScrollFocusLogicTests(unittest.TestCase):
    def test_focus_scrolls_horizontally_and_vertically(self):
        canvas = SimpleNamespace(
            winfo_ismapped=lambda: True, bbox=lambda _tag: (0, 0, 1000, 1000),
            winfo_rootx=lambda: 0, winfo_rooty=lambda: 0,
            winfo_width=lambda: 100, winfo_height=lambda: 100,
            canvasx=lambda _v: 0, canvasy=lambda _v: 0,
            xview_moveto=Mock(), yview_moveto=Mock(),
        )
        panel = SimpleNamespace(winfo_exists=lambda: True, canvas=canvas, horizontal=True)
        widget = SimpleNamespace(winfo_exists=lambda: True,
                                 winfo_rootx=lambda: 400, winfo_rooty=lambda: 300,
                                 winfo_width=lambda: 20, winfo_height=lambda: 20)
        ScrollableFrame._show_focused(panel, widget)
        canvas.xview_moveto.assert_called_once_with(0.32)
        canvas.yview_moveto.assert_called_once_with(0.22)


if __name__ == "__main__":
    unittest.main()
