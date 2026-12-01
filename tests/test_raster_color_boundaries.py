"""Color-interface coverage and path-fragmentation regressions."""
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from color_trace import ColoredContour, _deduplicate_shared_boundaries
from subpixel_edges import palette_coverage
from vector_io import ImportSettings, load


class RasterColorBoundaryTests(unittest.TestCase):
    def test_antialias_uses_local_pair_instead_of_unrelated_gray(self):
        centers = np.array([[0, 0, 0], [248, 123, 1], [88, 88, 88]])
        fraction = np.linspace(0, 1, 81)
        rgb = np.tile(fraction[None, :, None] * centers[1], (15, 1, 1))
        labels = np.argmin(np.sum(
            (rgb[:, :, None, :] - centers[None, None, :, :])**2, axis=-1), axis=-1)
        # Broad flat interiors support black/orange at their interface; gray
        # belongs elsewhere in the palette, not between these source colors.
        labels[:, :40] = 0
        labels[:, 40:] = 1
        alpha = np.full(labels.shape, 255)
        amounts = [palette_coverage(rgb, alpha, centers, i, labels) for i in range(3)]
        np.testing.assert_allclose(sum(amounts), 1, atol=1e-12)
        np.testing.assert_allclose(amounts[2], 0, atol=1e-12)
        np.testing.assert_allclose(amounts[1][:, 38:43], rgb[:, 38:43, 0]/248)

    def test_multicolor_coverage_has_no_unassigned_pixel_gaps(self):
        centers = np.array([[0, 0, 0], [255, 130, 0], [88, 88, 88]])
        rng = np.random.default_rng(18)
        rgb = rng.integers(0, 256, size=(24, 32, 3))
        labels = np.argmin(np.sum(
            (rgb[:, :, None, :] - centers[None, None, :, :])**2, axis=-1), axis=-1)
        alpha = rng.integers(0, 256, size=labels.shape)
        amounts = [palette_coverage(rgb, alpha, centers, i, labels) for i in range(3)]
        np.testing.assert_allclose(sum(amounts), alpha/255, atol=1e-12)

    def test_thin_third_color_is_not_replaced_by_its_neighbors(self):
        centers = np.array([[0, 0, 0], [255, 130, 0], [88, 88, 88]])
        labels = np.zeros((20, 25), dtype=int)
        labels[:, 13:] = 1
        labels[:, 12] = 2
        rgb = centers[labels]
        alpha = np.full(labels.shape, 255)
        amounts = [palette_coverage(rgb, alpha, centers, i, labels) for i in range(3)]
        np.testing.assert_allclose(amounts[2][:, 12], 1)
        np.testing.assert_allclose(sum(amounts), 1)

    def test_shared_sample_offsets_do_not_leave_tiny_strokes(self):
        first = ColoredContour([(2, 3), (3, 3), (4, 3), (5, 3)], '#000000')
        other = ColoredContour([(2.05, 3.1), (3.05, 3.1), (4.05, 3.1)], '#ff8200')
        result, removed = _deduplicate_shared_boundaries([first, other])
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0], first)
        self.assertGreater(removed, 0)

    def test_nearby_distinct_edges_survive_source_label_check(self):
        labels = np.zeros((12, 12), dtype=int)
        labels[:, 8:] = 1
        first = ColoredContour([(3, 4), (6, 4)], '#000000')
        other = ColoredContour([(3, 4.2), (6, 4.2)], '#ff8200')
        result, removed = _deduplicate_shared_boundaries(
            [first, other], labels=labels,
            label_ids={'#000000': 0, '#ff8200': 1})
        self.assertEqual(result, [first, other])
        self.assertEqual(removed, 0)

    def test_jpeg_layers_keep_holes_without_hundreds_of_fragments(self):
        image = Image.new('RGB', (256, 256), 'white')
        draw = ImageDraw.Draw(image)
        draw.ellipse((15, 15, 240, 240), fill='#585858')
        draw.ellipse((24, 24, 231, 231), fill='black')
        draw.ellipse((60, 60, 196, 196), fill='#f87b01')
        draw.ellipse((105, 105, 150, 150), fill='black')
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as folder:
            path = Path(folder) / 'layers.jpg'
            image.save(path, quality=85)
            result = load(path, ImportSettings(
                image_blur_px=1, close_tolerance=0, min_contour_length=0,
                optimize_order=False, origin_anchor='Keep file origin'))
        self.assertLess(len(result.contours), 25)
        # One exterior, plus the black/gray, orange/black, and hole interfaces.
        closed = [c for c in result.contours if len(c)>10 and c[0]==c[-1]]
        self.assertEqual(len(closed), 4)
        self.assertTrue(any(c.color == '#000000' for c in closed))


if __name__ == '__main__':
    unittest.main()
