"""Content fitting and origin placement regression checks."""
import tempfile
import unittest
from pathlib import Path

from vector_io import ImportSettings, load, origin_translation


class OriginPlacementTests(unittest.TestCase):
    def test_bordered_svg_fit_and_origin_reference(self):
        svg = '<svg xmlns="http://www.w3.org/2000/svg" width="100mm" height="100mm" viewBox="0 0 100 100"><path d="M 30 40 L 70 40 L 70 60 L 30 60 Z"/></svg>'
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "border.svg"
            path.write_text(svg, encoding="utf-8")
            settings = dict(flip_y=False, fit_to=(100, 100), origin_anchor="Bottom left", optimize_order=False)
            content = load(path, ImportSettings(**settings, fit_reference="Artwork bounds", origin_reference="Artwork bounds"))
            frame = load(path, ImportSettings(**settings, fit_reference="File frame", origin_reference="File frame"))
        for value, expected in zip(content.bounds, (0, 0, 100, 50)):
            self.assertAlmostEqual(value, expected)
        for value, expected in zip(frame.bounds, (30, 40, 70, 60)):
            self.assertAlmostEqual(value, expected)

    def test_selected_point_with_offset(self):
        self.assertEqual(origin_translation((0, 0, 10, 10), "Selected point", (2, 3), (7, 11)), (-5, -8))

if __name__ == "__main__":
    unittest.main()
