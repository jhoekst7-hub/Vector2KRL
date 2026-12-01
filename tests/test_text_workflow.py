"""End-to-end OCR approval and high-quality text contour checks."""

import tempfile
import tkinter as tk
import unittest
from pathlib import Path

from PIL import Image

import vector_io
from config import Config, build_import_settings
from font_rebuild import detect_lines, installed_fonts, match_fonts, outlines, recognize, rendered_mask
from primitive_fitting import PrimitiveKind
from text_geometry import FONT_REPLACEMENT_LAYER, apply_overrides
from workflow_options import IMAGE, geometry_options, image_geometry_with_text


class TextWorkflowTests(unittest.TestCase):
    def require_ocr(self):
        from font_rebuild import _tesseract
        try:
            _tesseract()
        except (ImportError, RuntimeError) as exc:
            self.skipTest(f"Optional OCR dependency unavailable: {exc}")

    @classmethod
    def setUpClass(cls):
        fonts = installed_fonts()
        if not fonts:
            raise unittest.SkipTest("No local TTF/OTF font available")
        cls.font = next((font for font in fonts if font.name.lower() == "dejavusans.ttf"), fonts[0])

    def test_ocr_font_approval_and_high_quality_geometry(self):
        self.require_ocr()
        word = "ENGINEERING"
        mask = rendered_mask(word, self.font)
        image = Image.new("RGB", (mask.width + 40, mask.height + 40), "#ff8200")
        image.paste("white", (20, 20), mask)
        self.assertIn(word, recognize(image))
        detected = detect_lines(image)
        self.assertTrue(detected)
        line = next((line for line in detected if word in line["text"]), None)
        self.assertIsNotNone(line, detected)
        x, y, w, h = line["region"]
        region = (x, y, x + w, y + h)
        candidates = match_fonts(image.crop(region), word, paths=[self.font])
        self.assertGreater(candidates[0]["score"], 0.8)
        candidate = candidates[0]
        a, b, c, d = candidate["box"]
        loops = outlines(word, candidate["font"], candidate["tracking"],
                         (x + a, y + b, x + c, y + d))
        self.assertTrue(loops)

        cfg = Config()
        cfg["image.mode"] = "Color layers"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "word.png"
            image.save(path)
            imported = vector_io.load(path, build_import_settings(cfg))
        proposal = dict(region=region, loops=loops, color="#ffffff")
        replaced = apply_overrides(imported.contours, imported.pixel_transform, [proposal])
        font_contours = [contour for contour in replaced
                         if contour.layer == FONT_REPLACEMENT_LAYER]
        self.assertEqual(len(font_contours), len(loops))
        processed, report = image_geometry_with_text(
            replaced, geometry_options(cfg, IMAGE, 0.075))
        fitted_text = [contour for contour in processed
                       if contour.layer == FONT_REPLACEMENT_LAYER]
        self.assertEqual(len(fitted_text), len(loops))
        self.assertTrue(all(contour.measured_error_mm <= 0.01 for contour in fitted_text))
        self.assertTrue(all(primitive.kind in (PrimitiveKind.LINE, PrimitiveKind.ARC)
                            for contour in fitted_text for primitive in contour.primitives))
        self.assertEqual(report.input_contours, len(replaced))

    def test_transparent_white_small_print(self):
        self.require_ocr()
        mask=rendered_mask("ROBOT VECTORS",self.font).resize((160,16))
        image=Image.new("RGBA",(180,36))
        image.paste("white",(10,10),mask)
        self.assertEqual(recognize(image),"ROBOT VECTORS")

    def test_styled_curved_geometry_and_readback(self):
        from PIL import ImageChops, ImageDraw
        self.require_ocr()
        word="ENGINEERING"
        for sweep in (-60,60):
            loops=outlines(word,self.font,3,(10,10,610,155),bold=True,
                           italic=True,underline=False,bend=sweep)
            mask=Image.new("1",(620,165))
            for loop in loops:
                self.assertEqual(loop[0],loop[-1])
                ring=Image.new("1",mask.size)
                ImageDraw.Draw(ring).polygon(loop,fill=1)
                mask=ImageChops.logical_xor(mask,ring)
            self.assertEqual(recognize(mask,bend=sweep),word)
            self.assertTrue(match_fonts(mask,word,paths=[self.font],bend=sweep))
        decorated=outlines(word,self.font,3,(10,10,610,155),bold=True,
                           italic=True,underline=True,strike=True,bend=60)
        self.assertNotEqual(decorated,loops)
        self.assertTrue(all(loop[0]==loop[-1] for loop in decorated))

    def test_replacement_keeps_contours_outside_region(self):
        from color_trace import ColoredContour
        inside = ColoredContour([(1, 1), (3, 1), (3, 3), (1, 1)], "#ffffff")
        outside = ColoredContour([(20, 20), (22, 20), (22, 22), (20, 20)], "#ff0000")
        proposal = dict(region=(0, 0, 10, 10),
                        loops=[[(2, 2), (4, 2), (4, 4), (2, 2)]], color="#ffffff")
        replaced = apply_overrides([inside, outside], (1, 1, 0, 0), [proposal])
        self.assertIs(replaced[0], outside)
        self.assertEqual(replaced[1].layer, FONT_REPLACEMENT_LAYER)

    def test_vector_ocr_registration_and_holes(self):
        from color_trace import ColoredContour
        from text_geometry import render_vector_text_source
        outer = ColoredContour([(10, 20), (30, 20), (30, 40), (10, 40), (10, 20)], "#000000")
        inner = ColoredContour([(15, 25), (25, 25), (25, 35), (15, 35), (15, 25)], "#000000")
        image, transform = render_vector_text_source([outer, inner], max_side=400)
        for point, expected in [((12, 22), (0, 0, 0)), ((20, 30), (255, 255, 255))]:
            pixel = vector_io.world_to_pixel(transform, *point)
            self.assertEqual(image.getpixel(tuple(map(round, pixel))), expected)
            restored = vector_io.pixel_to_world(transform, *pixel)
            self.assertAlmostEqual(restored[0], point[0])
            self.assertAlmostEqual(restored[1], point[1])

    def test_vector_ocr_reads_font_outlines(self):
        self.require_ocr()
        from text_geometry import render_vector_text_source
        loops = outlines("ENGINEERING", self.font, 0, (0, 0, 120, 15))
        image, transform = render_vector_text_source([[(x, -y) for x, y in loop] for loop in loops])
        self.assertIn("ENGINEERING", recognize(image))
        self.assertTrue(detect_lines(image))

    def test_desktop_vector_replacement_both_workflows(self):
        from Vector_2_Robot import App
        from workflow_options import HIGH_VECTOR, LOW_VECTOR
        loops = outlines("HI", self.font, 0, (0, 0, 40, 15))
        paths = " ".join("M " + " L ".join(f"{x},{y}" for x, y in loop) + " Z" for loop in loops)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "letters.svg"
            path.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 40 15"><path d="{paths}"/></svg>', encoding="utf-8")
            app = App()
            app.withdraw()
            try:
                for workflow in (HIGH_VECTOR, LOW_VECTOR):
                    app.workflow.set(workflow)
                    app._on_workflow_changed()
                    self.assertTrue(app._load(path))
                    app.processing_pending = False
                    app.open_ocr_tool()
                    panel = app.text_panel
                    panel.whole_image()
                    panel.text.set("HI")
                    panel.match(paths=[self.font])
                    self.assertTrue(panel.preview_loops)
                    self.assertTrue(panel.fitted_preview_loops)
                    app.update_idletasks()
                    window=app.ocr_window
                    for mode in ("raw","processed","fitted"):
                        app.geometry_preview_mode.set(mode)
                        app.redraw_step1()
                        self.assertTrue(app.canvas1.find_withtag("ocr_replacement"))
                    removed = panel.removed_count
                    self.assertGreater(removed, 0)
                    before = len(app.raw_contours)
                    added = len(panel.preview_loops)
                    app.toolpath = object()
                    app.export_files = {"old.src": "stale"}
                    panel.approve()
                    self.assertTrue(app.text_overrides)
                    self.assertEqual(len(app.raw_contours), before-removed+added)
                    self.assertIsNone(app.toolpath)
                    self.assertFalse(app.export_files)
                    self.assertTrue(app.geometry_fit_ready)
                    lettering = [c for c in app.contour_infos if c.layer == FONT_REPLACEMENT_LAYER]
                    self.assertTrue(lettering)
                    self.assertTrue(all(c.measured_error_mm <= .01 for c in lettering))
                    panel.undo()
                    self.assertFalse(app.text_overrides)
                    self.assertEqual(len(app.raw_contours), before)
                    self.assertFalse(app.canvas1.find_withtag("ocr_replacement"))
                    from types import SimpleNamespace
                    def at(px,py):
                        x,y=app._to_screen(*vector_io.pixel_to_world(app.result.pixel_transform,px,py))
                        return SimpleNamespace(x=x,y=y)
                    app._text_region_start(at(10,10))
                    app._text_region_end(at(100,100))
                    selected = list(map(int, panel.region.get().split(",")))
                    self.assertAlmostEqual(selected[0], 10, delta=1)
                    self.assertAlmostEqual(selected[1], 10, delta=1)
                    self.assertAlmostEqual(selected[2], 90, delta=1)
                    window.close()
                    self.assertFalse(hasattr(app, "text_panel"))
                    app.open_ocr_tool()
                    self.assertTrue(app.ocr_window.winfo_exists())
                    self.assertFalse(app.text_panel.preview_loops)
            finally:
                app.destroy()

    def test_seal_detection_and_approval(self):
        if not (Path(__file__).resolve().parents[1] / "Logos" / "Seal_of_the_University_of_Tennessee.svg").exists():
            self.skipTest("Local logo fixture is not distributed")
        from Vector_2_Robot import App
        from workflow_options import HIGH_VECTOR
        self.require_ocr()
        app=App()
        app.withdraw()
        try:
            app.workflow.set(HIGH_VECTOR)
            app._on_workflow_changed()
            path=Path(__file__).resolve().parents[1]/"Logos"/"Seal_of_the_University_of_Tennessee.svg"
            self.assertTrue(app._load(path))
            app.processing_pending=False
            app.open_ocr_tool()
            panel=app.text_panel
            panel.detect_all()
            self.assertEqual(panel.text.get(),"THE UNIVERSITY OF TENNESSEE")
            self.assertEqual([row["text"] for row in panel.detected],
                             ["THE UNIVERSITY OF TENNESSEE","1794","AGRICULTURE","COMMERCE"])
            for index in (2,3):
                panel.lines.selection_clear(0,"end")
                panel.lines.selection_set(index)
                panel.pick_line()
                panel.match(paths=[self.font])
                self.assertFalse(panel.approve_button.instate(["disabled"]),panel.status.cget("text"))
                self.assertGreaterEqual(panel.removed_count,len(panel.text.get()))
                self.assertIn(f"Fitted {len(panel.text.get())} letters individually",panel.status.cget("text"))
            panel.lines.selection_clear(0,"end")
            panel.select_all_lines()
            panel.pick_line()
            original=list(app.raw_contours)
            panel.match(paths=[self.font])
            self.assertFalse(panel.approve_button.instate(["disabled"]),panel.status.cget("text"))
            self.assertGreaterEqual(panel.removed_count,24)
            from unittest.mock import patch
            before_primitives={id(ci.primitives) for ci in app.contour_infos}
            preview_primitives={id(ci.primitives) for ci in panel.direct_preview[-1]}
            with (patch.object(app,"_reimport",side_effect=AssertionError("unexpected full reimport")),
                  patch.object(app,"_artwork_task",side_effect=AssertionError("unexpected geometry fit"))):
                panel.approve()
            self.assertTrue(all(id(ci.primitives) in (preview_primitives if ci.layer==FONT_REPLACEMENT_LAYER
                                                     else before_primitives) for ci in app.contour_infos))
            self.assertEqual(len(app.text_overrides),4,panel.status.cget("text"))
            saved=app._validated_project_text_overrides(app.text_overrides)
            self.assertEqual(len(saved[0]["glyph_boxes"]),24)
            self.assertEqual([len(p["glyph_boxes"]) for p in saved],[24,4,11,8])
            def letter_height(item):
                ys=[y for path in item["loops"] for _,y in path]
                return max(ys)-min(ys)
            self.assertGreater(letter_height(saved[1]),letter_height(saved[2]))
            kept=apply_overrides(original,app.result.pixel_transform,saved)
            def remaining(contours):
                return [list(c) for c in contours if c.layer!=FONT_REPLACEMENT_LAYER]
            self.assertEqual(remaining(kept),remaining(app.raw_contours))
            self.assertGreater(len(remaining(kept)),len(original)//2)
            with patch.object(app,"_reimport",side_effect=AssertionError("unexpected full reimport")):
                panel.undo_last()
            self.assertFalse(app.text_overrides)
            self.assertEqual({id(ci.primitives) for ci in app.contour_infos},before_primitives)
        finally:
            app.destroy()

    def test_seal_emblem_is_excluded_from_text_results(self):
        if not (Path(__file__).resolve().parents[1] / "Logos" / "Motion_Lab_Seal.svg").exists():
            self.skipTest("Local logo fixture is not distributed")
        from text_geometry import render_vector_text_source
        self.require_ocr()
        path=Path(__file__).resolve().parents[1]/"Logos"/"Motion_Lab_Seal.svg"
        imported=vector_io.load(path,build_import_settings(Config()))
        image,_=render_vector_text_source(imported.contours)
        self.assertEqual([row["text"] for row in detect_lines(image)],["MOTION LAB","2026"])

    def test_detect_lines_keeps_two_text_lines(self):
        self.require_ocr()
        first = rendered_mask("ENGINEERING", self.font)
        second = rendered_mask("QUALITY", self.font)
        width = max(first.width, second.width) + 40
        image = Image.new("RGB", (width, first.height + second.height + 75), "#ff8200")
        image.paste("white", (20, 20), first)
        image.paste("white", (20, first.height + 55), second)
        lines = detect_lines(image)
        words = [line["text"] for line in lines]
        self.assertTrue(any("ENGINEERING" in word for word in words), words)
        self.assertTrue(any(word.endswith("UALITY") for word in words), words)
        self.assertGreaterEqual(len(lines), 2)

    def test_desktop_preview_approve_and_undo(self):
        from Vector_2_Robot import App
        try:
            app = App()
        except tk.TclError as exc:
            raise unittest.SkipTest(f"Desktop display unavailable: {exc}") from exc
        app.withdraw()
        try:
            app.workflow.set(IMAGE)
            app._on_workflow_changed()
            word = "ENGINEERING"
            mask = rendered_mask(word, self.font)
            image = Image.new("RGB", (mask.width + 40, mask.height + 40), "#ff8200")
            image.paste("white", (20, 20), mask)
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "desktop_word.png"
                image.save(path)
                self.assertTrue(app._load(path))
                app.processing_pending = False
                app.open_ocr_tool()
                panel = app.text_panel
                panel.whole_image()
                panel.text.set(word)
                self.assertFalse(panel.continue_button.instate(["disabled"]))
                panel.continue_button.invoke()
                self.assertEqual(panel.pages.select(),str(panel.style_page))
                panel.match(paths=[self.font],background=True)
                panel.compare_button.invoke()
                self.assertIsNone(panel.search_cancel)
                self.assertFalse(panel.preview_loops)
                panel.match(paths=[self.font],background=True)
                import time
                deadline=time.monotonic()+15
                while panel.search_cancel is not None and time.monotonic()<deadline:
                    app.update()
                    time.sleep(.01)
                self.assertTrue(panel.preview_loops)
                panel.effects["underline"].set(True)
                panel.bend.set("35")
                self.assertTrue(panel.approve_button.instate(["disabled"]))
                panel.preview()
                self.assertFalse(panel.approve_button.instate(["disabled"]))
                panel.approve()
                self.assertEqual(len(app.text_overrides), 1)
                self.assertTrue(any(c.layer == FONT_REPLACEMENT_LAYER for c in app.contour_infos))
                approved = list(app.text_overrides)
                panel.undo()
                self.assertFalse(app.text_overrides)
                self.assertFalse(any(c.layer == FONT_REPLACEMENT_LAYER for c in app.contour_infos))
                app.text_overrides = approved
                self.assertTrue(app._load_for_recalculation(path))
                self.assertTrue(any(c.layer == FONT_REPLACEMENT_LAYER for c in app.raw_contours))
                app.keep_approved_ocr.set(False)
                self.assertTrue(app._load_for_recalculation(path))
                self.assertFalse(app.text_overrides)
                self.assertFalse(any(c.layer == FONT_REPLACEMENT_LAYER for c in app.raw_contours))
        finally:
            app.destroy()


if __name__ == "__main__":
    unittest.main()

