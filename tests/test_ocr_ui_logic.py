"""OCR replacement undo checks without opening a window."""

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from text_region_ui import TextRegionPanel, TextRegionWindow


class OcrUndoTests(unittest.TestCase):
    def make_panel(self, reimport):
        app = SimpleNamespace(text_overrides=[{"id": 1}, {"id": 2}],
                              _reimport=reimport)
        return SimpleNamespace(app=app, clear_preview=Mock(), set_status=Mock())

    def test_undo_last_keeps_the_earlier_replacement(self):
        panel = self.make_panel(Mock(return_value=True))
        TextRegionPanel._undo_replacements(panel, all_replacements=False)
        self.assertEqual(panel.app.text_overrides, [{"id": 1}])
        self.assertIn("1 approved region remains", panel.set_status.call_args.args[0])

    def test_failed_undo_restores_the_replacement_list(self):
        panel = self.make_panel(Mock(side_effect=[False, True]))
        with self.assertRaisesRegex(ValueError, "Previous replacements were restored"):
            TextRegionPanel._undo_replacements(panel, all_replacements=True)
        self.assertEqual(panel.app.text_overrides, [{"id": 1}, {"id": 2}])
        self.assertEqual(panel.app._reimport.call_count, 2)

    def test_undo_all_requires_confirmation_for_multiple_regions(self):
        window = SimpleNamespace(app=SimpleNamespace(text_overrides=[1, 2]),
                                 panel=SimpleNamespace(run=Mock(), undo=Mock()))
        with patch("text_region_ui.messagebox.askyesno", return_value=False):
            TextRegionWindow._undo_all(window)
        window.panel.run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
