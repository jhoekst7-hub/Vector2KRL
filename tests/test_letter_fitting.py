"""Rigid-series placement and exterior-only scoring regressions."""
import math
import unittest

import numpy as np
from PIL import Image, ImageOps, ImageDraw

from font_rebuild import installed_fonts, outlines, rendered_mask, match_fonts
from outline_score import registered_outline_score
from text_geometry import fit_source_letters


class LetterFitTests(unittest.TestCase):
    def test_probe_rejects_fonts_without_losing_known_face(self):
        from outline_score import isolated_letter_metrics
        paths=list(installed_fonts())
        by_name={p.name.lower():p for p in paths}
        face=by_name.get("arial.ttf") or by_name.get("dejavusans.ttf")
        if not face or len(paths)<32:self.skipTest("Requires a mixed local font library")
        paths=[face]+[p for p in paths if p!=face][:31]
        text="FRAME"
        frames=[(ch,outlines(ch,face,0,None,em_px=160),np.eye(2)) for ch in text]
        metrics=isolated_letter_metrics(frames)
        image=ImageOps.expand(ImageOps.invert(rendered_mask(text,face)),12,255)
        result=match_fonts(image,text,paths=paths,letter_metrics=metrics)[0]
        exhaustive=match_fonts(image,text,paths=paths,letter_metrics=metrics,screen_fonts=False)[0]
        self.assertEqual(result["font"],exhaustive["font"])
        self.assertEqual(result["shape_score"],exhaustive["shape_score"])
        self.assertLess(result["full_fonts"],result["screened_fonts"])

    def test_counter_does_not_affect_score_but_translation_does(self):
        outer=[(0,0),(80,0),(80,55),(0,55),(0,0)]
        hole=[(10,10),(20,10),(20,20),(10,20),(10,10)]
        self.assertEqual(registered_outline_score([outer,hole],[outer],55),1)
        self.assertLess(registered_outline_score([outer],[np.asarray(outer)+[12,7]],55),.65)

    def test_two_different_sized_source_os_get_one_font_size(self):
        fonts=installed_fonts()
        if not fonts:self.skipTest("No fonts installed")
        first=outlines("O",fonts[0],0,(10,15,58,83))
        second=outlines("O",fonts[0],0,(100,25,160,78))
        groups=fit_source_letters("OO",fonts[0],first+second,(1,1,0,0),(0,0,180,90),None,.1)
        self.assertEqual(len(groups),2)
        for a,b in zip(*groups):
            np.testing.assert_allclose(np.linalg.norm(np.diff(a,axis=0),axis=1),
                                       np.linalg.norm(np.diff(b,axis=0),axis=1),atol=1e-9)
            np.testing.assert_allclose(np.asarray(a)[:,1],np.asarray(b)[:,1],atol=1e-9)

            # Even with different source offsets, translation is the only
            # per-letter change and its normal component is zero.
            delta=np.asarray(b)-np.asarray(a)
            np.testing.assert_allclose(delta[:,0],delta[0,0],atol=1e-9)
        self.assertGreater(len(groups[0]),1)
        self.assertGreater(np.concatenate(groups[1])[:,0].mean()-np.concatenate(groups[0])[:,0].mean(),70)

    def test_tilted_straight_banner_only_slides_along_its_axis(self):
        fonts=installed_fonts()
        if not fonts:self.skipTest("No fonts installed")
        source=[]
        boxes=[]
        for x,y in [(20,20),(110,50),(205,48)]:
            source.extend(outlines("H",fonts[0],0,(x,y,x+40,y+60)))
            boxes.append((x-1,y-1,x+41,y+61))
        line=dict(glyph_boxes=boxes,baseline=(0,120,0,.2,55))
        groups=fit_source_letters("HHH",fonts[0],source,(1,1,0,0),(0,0,260,130),line,.1)
        for group in groups[1:]:
            delta=np.concatenate(group)-np.concatenate(groups[0])
            np.testing.assert_allclose(delta[:,1]-.2*delta[:,0],0,atol=1e-9)

    def test_search_recommends_added_tracking_and_underline(self):
        fonts=installed_fonts()
        if not fonts:self.skipTest("No fonts installed")
        regular=next((p for p in fonts if p.name.lower() in ("arial.ttf","dejavusans.ttf")),fonts[0])
        mask=rendered_mask("MOTION",regular,12)
        ink=Image.new("L",(mask.width,mask.height+24))
        ink.paste(mask)
        ImageDraw.Draw(ink).rectangle((0,mask.height+16,mask.width-1,mask.height+23),fill=255)
        img=ImageOps.expand(ImageOps.invert(ink),10,255)
        candidate=match_fonts(img,"MOTION",paths=[regular])[0]
        self.assertTrue(candidate["underline"])
        self.assertAlmostEqual(candidate["tracking"],12,delta=2)

    def test_shape_search_ignores_irregular_spacing_and_rotation(self):
        from outline_score import isolated_letter_metrics
        fonts={p.name.lower():p for p in installed_fonts()}
        if not {"arial.ttf","times.ttf"}<=fonts.keys():self.skipTest("Test faces unavailable")
        face=fonts["times.ttf"]
        frames=[]
        for index,ch in enumerate("WATER"):
            glyph=outlines(ch,face,0,None,em_px=160)
            angle=math.radians((index-2)*20)
            rot=np.array([[math.cos(angle),-math.sin(angle)],[math.sin(angle),math.cos(angle)]])
            frames.append((ch,[np.asarray(p)@rot.T+[index**2*4,25*index] for p in glyph],rot))
        # Give the layout pass a different face. The registered shapes determine font identity.
        layout=ImageOps.expand(ImageOps.invert(rendered_mask("WATER",fonts["arial.ttf"])),12,255)
        ranked=match_fonts(layout,"WATER",paths=[fonts["arial.ttf"],face],
                           letter_metrics=isolated_letter_metrics(frames))
        self.assertEqual(ranked[0]["font"],str(face))
        self.assertGreater(ranked[0]["shape_score"],ranked[1]["shape_score"])
