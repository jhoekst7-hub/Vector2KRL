"""Import contract checks for SVG units, transforms, and layer colors."""
import tempfile
import unittest
from pathlib import Path

from vector_io import ImportSettings, load


class VectorImportTests(unittest.TestCase):
    def test_svg_palette_merge_is_opt_in_dominant_and_layer_scoped(self):
        svg = '''<svg xmlns="http://www.w3.org/2000/svg"
                    xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
                    width="100mm" height="100mm" viewBox="0 0 100 100">
          <g inkscape:groupmode="layer" inkscape:label="front">
            <path fill="#ff0000" d="M 0 0 L 80 0 L 80 80 L 0 80 Z"/>
            <path fill="#fa0000" d="M 1 1 L 11 1 L 11 11 L 1 11 Z"/>
            <path fill="#00ff00" d="M 15 15 L 25 15 L 25 25 L 15 25 Z"/>
          </g>
          <g inkscape:groupmode="layer" inkscape:label="accent">
            <path fill="#fa0000" d="M 30 30 L 40 30 L 40 40 L 30 40 Z"/>
          </g>
        </svg>'''
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            path = Path(tmp) / "palette.svg"
            path.write_text(svg, encoding="utf-8")
            settings = dict(
                flip_y=False, origin_anchor="Keep file origin",
                min_contour_length=0.0, close_tolerance=0.0,
                optimize_order=False)
            exact = load(path, ImportSettings(**settings))
            merged = load(path, ImportSettings(
                **settings, svg_color_merge_delta_e=5.0))

        self.assertEqual([c.color for c in exact.contours],
                         ["#ff0000", "#fa0000", "#00ff00", "#fa0000"])
        self.assertEqual([c.color for c in merged.contours],
                         ["#ff0000", "#ff0000", "#00ff00", "#fa0000"])
        self.assertEqual([path.color for path in merged.native_paths],
                         [c.color for c in merged.contours])
        self.assertTrue(any("#fa0000 → #ff0000" in warning
                            for warning in merged.warnings))

    def test_inherited_fill_and_inline_stroke_survive_normalization(self):
        svg = '''<svg xmlns="http://www.w3.org/2000/svg"
                    xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
                    width="100mm" height="100mm" viewBox="0 0 100 100">
          <g inkscape:groupmode="layer" inkscape:label="Orange artwork"
             style="fill: rgb(100%, 50%, 0%)">
            <path d="M 10 10 L 20 10"/>
            <path style="fill: none; stroke: #369"
                  d="M 10 20 L 20 20"/>
          </g>
        </svg>'''
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            path = Path(tmp) / "layers.svg"
            path.write_text(svg, encoding="utf-8")
            result = load(path, ImportSettings(
                flip_y=False, origin_anchor="Keep file origin",
                min_contour_length=0.0, close_tolerance=0.0,
                optimize_order=False))

        self.assertEqual(len(result.contours), 2)
        self.assertEqual([contour.color for contour in result.contours],
                         ["#ff8000", "#336699"])
        self.assertEqual([contour.layer for contour in result.contours],
                         ["Orange artwork", "Orange artwork"])
        self.assertEqual(result.contours[0][0], (10.0, 10.0))

    def test_inherited_group_fill_and_visibility(self):
        svg = '''<svg xmlns="http://www.w3.org/2000/svg"
                    width="100mm" height="100mm" viewBox="0 0 100 100">
          <g fill="#123abc">
            <path d="M 10 10 L 20 10"/>
            <path style="display:none" d="M 30 30 L 40 30"/>
          </g>
        </svg>'''
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            path = Path(tmp) / "hidden.svg"
            path.write_text(svg, encoding="utf-8")
            result = load(path, ImportSettings(
                flip_y=False, origin_anchor="Keep file origin",
                min_contour_length=0.0, close_tolerance=0.0,
                optimize_order=False))

        self.assertEqual(len(result.contours), 1)
        self.assertEqual(result.contours[0].color, "#123abc")

    def test_native_svg_curves_survive_import_and_normalization(self):
        from curve_model import CubicBezierCurve, LineCurve

        svg = '''<svg xmlns="http://www.w3.org/2000/svg"
                    width="100mm" height="100mm" viewBox="0 0 100 100">
          <g transform="translate(5 7)" fill="#f00">
            <path d="M 10 10 C 12 4 18 4 20 10 S 28 16 30 10 Z"/>
          </g>
        </svg>'''
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            path = Path(tmp) / "native.svg"
            path.write_text(svg, encoding="utf-8")
            result = load(path, ImportSettings(
                flip_y=False, origin_anchor="Keep file origin",
                min_contour_length=0.0, close_tolerance=0.0,
                optimize_order=False))

        self.assertEqual(len(result.contours), 1)
        self.assertEqual(len(result.native_paths), 1)
        native = result.native_paths[0]
        self.assertTrue(native.closed)
        self.assertEqual(native.color, "#ff0000")
        self.assertEqual(native.segments[0].__class__, CubicBezierCurve)
        self.assertEqual(native.segments[1].__class__, CubicBezierCurve)
        self.assertEqual(native.segments[2].__class__, LineCurve)
        self.assertEqual(native.segments[0].control_points[0], (15.0, 17.0))
        self.assertEqual(native.segments[0].control_points[1], (17.0, 11.0))

    def test_native_svg_circle_tracks_nonuniform_transform_as_ellipse(self):
        from curve_model import EllipticalArcCurve

        svg = '''<svg xmlns="http://www.w3.org/2000/svg"
                    width="100mm" height="100mm" viewBox="0 0 100 100">
          <g transform="scale(2 1)"><circle cx="10" cy="20" r="5"/></g>
        </svg>'''
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            path = Path(tmp) / "ellipse.svg"
            path.write_text(svg, encoding="utf-8")
            result = load(path, ImportSettings(
                flip_y=False, origin_anchor="Keep file origin",
                min_contour_length=0.0, close_tolerance=0.0,
                optimize_order=False))

        self.assertEqual(len(result.native_paths), 1)
        arc = result.native_paths[0].segments[0]
        self.assertIsInstance(arc, EllipticalArcCurve)
        self.assertAlmostEqual(arc.radius_x, 10.0)
        self.assertAlmostEqual(arc.radius_y, 5.0)

    def test_native_quadratic_smooth_and_endpoint_arc_match_flattened_import(self):
        from curve_model import sample_path
        from reconstruction import sampled_error

        svg = '''<svg xmlns="http://www.w3.org/2000/svg"
                    width="100mm" height="100mm" viewBox="0 0 100 100">
          <path fill="#123" d="M 10 20 q 5 -10 10 0 t 10 0 a 5 8 25 0 1 10 0 z"/>
        </svg>'''
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            path = Path(tmp) / "commands.svg"
            path.write_text(svg, encoding="utf-8")
            result = load(path, ImportSettings(
                curve_tolerance=0.01, flip_y=False,
                origin_anchor="Keep file origin", min_contour_length=0.0,
                close_tolerance=0.0, optimize_order=False))

        self.assertEqual(len(result.native_paths), 1)
        native = result.native_paths[0]
        self.assertEqual([segment.kind for segment in native.segments],
                         ["cubic_bezier", "cubic_bezier", "elliptical_arc", "line"])
        sampled = sample_path(native, max_chord_error_mm=0.005,
                              max_spacing_mm=0.5)
        self.assertLessEqual(sampled_error(list(result.contours[0]), sampled,
                                           step=0.01), 0.05)

    def test_native_paths_follow_y_flip_fit_and_origin_normalization(self):
        from curve_model import sample_path
        from reconstruction import sampled_error

        svg = '''<svg xmlns="http://www.w3.org/2000/svg"
                    width="100mm" height="100mm" viewBox="0 0 100 100">
          <g transform="rotate(13) scale(2 0.5)">
            <path d="M 10 10 C 10 30 30 30 30 10"/>
          </g>
        </svg>'''
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            path = Path(tmp) / "normalized.svg"
            path.write_text(svg, encoding="utf-8")
            result = load(path, ImportSettings(
                curve_tolerance=0.01, flip_y=True, fit_to=(60.0, 40.0),
                origin_anchor="Center", origin_offset=(20.0, 30.0),
                min_contour_length=0.0, close_tolerance=0.0,
                optimize_order=False))

        native = result.contours[0].native_path
        self.assertIsNotNone(native)
        sampled = sample_path(native, max_chord_error_mm=0.005,
                              max_spacing_mm=0.5)
        self.assertLessEqual(sampled_error(list(result.contours[0]), sampled,
                                           step=0.01), 0.05)
        x0, y0, x1, y1 = result.bounds
        self.assertAlmostEqual((x0 + x1) / 2, 20.0)
        self.assertAlmostEqual((y0 + y1) / 2, 30.0)

    def test_native_path_metadata_stays_attached_when_contours_are_reordered(self):
        svg = '''<svg xmlns="http://www.w3.org/2000/svg"
                    width="100mm" height="100mm" viewBox="0 0 100 100">
          <path fill="none" d="M 80 0 L 90 0"/>
          <path fill="none" d="M 10 10 L 20 10"/>
        </svg>'''
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            path = Path(tmp) / "ordered.svg"
            path.write_text(svg, encoding="utf-8")
            result = load(path, ImportSettings(
                flip_y=False, origin_anchor="Keep file origin",
                min_contour_length=0.0, close_tolerance=0.0,
                optimize_order=True))

        self.assertEqual(len(result.contours), 2)
        self.assertEqual(result.contours[0][0], (80.0, 0.0))
        self.assertEqual(result.contours[0].native_path.start, (80.0, 0.0))
        self.assertEqual(result.contours[1][0], (20.0, 10.0))
        self.assertEqual(result.contours[1].native_path.start,
                         result.contours[1][0])
        self.assertEqual(result.contours[1].native_path.end,
                         result.contours[1][-1])

    def test_centerline_image_mode_imports_open_graph_paths_in_mm(self):
        from PIL import Image, ImageDraw

        image = Image.new("L", (48, 32), 255)
        draw = ImageDraw.Draw(image)
        draw.line((5, 5, 5, 22), fill=0, width=3)
        draw.line((2, 22, 22, 22), fill=0, width=3)
        draw.line((34, 5, 34, 22), fill=0, width=3)
        with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parent) as tmp:
            path = Path(tmp) / "centerlines.png"
            image.save(path)
            result = load(path, ImportSettings(
                image_mode="Centerline", image_centerline_min_spur_mm=0.0,
                image_width_mm=100.0, image_threshold=128.0, image_blur_px=0.0,
                flip_y=False, origin_anchor="Keep file origin",
                min_contour_length=0.0, close_tolerance=0.0,
                optimize_order=False))

        self.assertGreaterEqual(len(result.contours), 4)
        self.assertTrue(result.pixel_transform)
        self.assertTrue(all(len(contour) >= 2 for contour in result.contours))
        self.assertTrue(all(contour[0] != contour[-1] for contour in result.contours))
        self.assertTrue(any("Centerline mode" in warning for warning in result.warnings))


if __name__ == "__main__":
    unittest.main()
