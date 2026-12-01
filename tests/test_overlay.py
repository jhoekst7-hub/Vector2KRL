"""Numerical registration and viewport rendering without Tkinter."""
import tempfile
from pathlib import Path
from PIL import Image,ImageDraw
import numpy as np
from vector_io import ImportSettings,load
from overlay_render import viewport_image

def main():
    with tempfile.TemporaryDirectory() as d:
        path=Path(d)/'rect.png';im=Image.new('RGBA',(80,60),(0,0,0,0))
        ImageDraw.Draw(im).rectangle((10,15,29,34),fill='black');im.save(path)
        for flip in (True,False):
            for anchor in ('Center','Bottom left','Keep file origin'):
                s=ImportSettings(image_mode='Monochrome',image_threshold=127.5,image_blur_px=0,image_width_mm=20,
                    flip_y=flip,unit_scale=1.2,fit_to=(80,70),margin=3,origin_anchor=anchor,origin_offset=(17,23),optimize_order=False)
                r=load(path,s);sx,sy,tx,ty=r.pixel_transform
                x0,y0,x1,y1=r.bounds
                # Actual image pixel edges are 10..30 and 15..35.
                mapped=sorted([sx*10+tx,sx*30+tx]);mapped_y=sorted([sy*15+ty,sy*35+ty])
                assert np.allclose(mapped,[x0,x1]),(mapped,r.bounds)
                assert np.allclose(mapped_y,[y0,y1]),(mapped_y,r.bounds)
                rendered=viewport_image(im,r.pixel_transform,2,120,180,400,300,.5)
                assert rendered.size==(400,300)
        print('PASS: overlay registration across Y flip, unit scale, fit, anchor and offsets; viewport rendering')
    # Numeric equality of optimized distance to previous scalar implementation.
    import importlib.util
    spec=importlib.util.spec_from_file_location('previous_reconstruction','/mnt/data/adaptive_build/reconstruction.py')
    if Path(spec.origin).exists():
        old=importlib.util.module_from_spec(spec);spec.loader.exec_module(old)
        from reconstruction import sampled_error
        rng=np.random.default_rng(12)
        for _ in range(5):
            a=rng.normal(size=(20,2)).cumsum(axis=0).tolist();b=rng.normal(size=(15,2)).cumsum(axis=0).tolist()
            assert abs(old.sampled_error(a,b,.3)-sampled_error(a,b,.3))<1e-10
        print('PASS: block-vectorized distance equals previous scalar check')

if __name__=='__main__':main()
