"""Offline help, contextual controls, and publication packaging checks."""
import ast
import os
import tempfile
import tkinter as tk
import unittest
from pathlib import Path
from tkinter import ttk
from unittest.mock import patch

from config import SCHEMA_BY_KEY
from help_center import open_help
from help_content import TOPICS, markdown_guide
from machine_ui import FieldRow, MachineSettingsDialog
from tooltips import add_tooltip
from Vector_2_Robot import App

ROOT = Path(__file__).resolve().parents[1]


class HelpContentTests(unittest.TestCase):
    def test_guide_is_same_content_as_bundled_help(self):
        self.assertEqual((ROOT / "docs" / "USER_GUIDE.md").read_text(encoding="utf-8"),
                         markdown_guide())
        keys = {key for key, _title, _body in TOPICS}
        self.assertTrue({"artwork", "toolpath", "tools", "machine", "ocr", "export",
                         "playback", "calibration", "shortcuts", "troubleshooting"} <= keys)
        self.assertNotIn(chr(7), markdown_guide())

    def test_local_runtime_imports_are_in_the_package_manifest(self):
        manifest = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        module_list = manifest.partition("py-modules =")[2].split("]", 1)[0] + "]"
        declared = set(ast.literal_eval(module_list))
        local = {path.stem for path in ROOT.glob("*.py")}
        missing = []
        for module in declared:
            path = ROOT / (module + ".py")
            self.assertTrue(path.exists(), str(path))
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [name.name.split(".")[0] for name in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module:
                    names = [node.module.split(".")[0]]
                else:
                    continue
                missing.extend((module, name) for name in names if name in local and name not in declared)
        self.assertEqual(missing, [])


class HelpUiTests(unittest.TestCase):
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

    def test_setting_tooltip_replaces_paragraph_and_remains_keyboard_accessible(self):
        parent = ttk.Frame(self.app)
        parent.pack()
        setting = SCHEMA_BY_KEY["import.rotation_deg"]
        self.app._field(parent, setting)
        self.app.update()
        self.assertEqual(len(parent.winfo_children()), 1)
        caption, entry = parent.winfo_children()[0].winfo_children()
        self.assertEqual(caption._tooltip.text, setting.help)
        self.assertEqual(entry._tooltip.text, setting.help)
        entry.event_generate("<FocusIn>")
        self.assertIsNotNone(entry._tooltip.after_id)
        entry._tooltip.hide()
        entry._tooltip.show()
        self.app.update()
        self.assertIsNotNone(entry._tooltip.window)
        entry._tooltip.hide()
        self.assertIsNone(entry._tooltip.window)

    def test_machine_field_keeps_units_without_inline_help(self):
        parent = ttk.LabelFrame(self.app, text="Feeds and speeds")
        parent.pack()
        row = FieldRow(parent, 0, "Draw speed", 0.1, "float", "m/s", "Drawing feed.")
        self.assertEqual(len(row.widgets), 3)
        self.assertEqual(row.widgets[2].cget("text"), "m/s")
        self.assertEqual(row.control._tooltip.text, "Drawing feed.")

    def test_help_search_and_context(self):
        self.assertTrue(self.app.bind("<F1>"))
        self.app._show_help("tools")
        help_window = self.app._help_window
        self.assertEqual(help_window._selected_key, "tools")
        help_window.search_var.set("changer")
        self.app.update()
        self.assertIn("tools", [t[0] for t in help_window._visible_topics])
        help_window.search_var.set("nothing-will-match-this-phrase")
        self.assertIn("No matching topics", help_window.body.get("1.0", "end"))
        self.assertIs(open_help(self.app, "ocr"), help_window)
        self.assertEqual(help_window._selected_key, "ocr")
        help_window.close()

    def test_help_restores_modal_machine_dialog_grab(self):
        dialog = MachineSettingsDialog(self.app, self.app.machine_store, self.app.machine)
        self.addCleanup(lambda: dialog.winfo_exists() and dialog.destroy())
        dialog.notebook.select(dialog.tool_tab)
        dialog._show_help()
        help_window = dialog._help_window
        self.assertEqual(help_window._selected_key, "tools")
        self.assertEqual(help_window.grab_current(), help_window)
        help_window.close()
        self.assertEqual(dialog.grab_current(), dialog)


if __name__ == "__main__":
    unittest.main()
