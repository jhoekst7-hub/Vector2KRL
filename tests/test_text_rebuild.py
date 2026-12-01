from pathlib import Path
from types import SimpleNamespace
import tempfile
import numpy as np
from PIL import Image,ImageDraw
from font_rebuild import installed_fonts,rendered_mask,match_fonts,outlines,recognize
from subpixel_edges import coverage
from color_trace import read_color_image
from geometry_engine import GeometryEngine,GeometryOptions

def main():
    f=np.array([255,255,255]);b=np.array([255,130,0]);a=np.linspace(0,1,101)
    pixels=b+a[:,None]*(f-b)
    assert np.allclose(coverage(pixels,f,b),a)
    print('PASS: continuous color coverage recovered from synthetic antialias mixture')
    fonts=installed_fonts();assert fonts
    font=next((p for p in fonts if 'DejaVuSans.ttf'==p.name),fonts[0])
    mask=rendered_mask('ENGINEERING',font)
    im=Image.new('RGB',(mask.width+40,mask.height+40),'#ff8200')
    im.paste('white',(20,20),mask)
    candidates=match_fonts(im,'ENGINEERING',paths=[font])
    assert candidates[0]['score']>.9,candidates[0]['score']
    c=candidates[0];loops=outlines('ENGINEERING',font,c['tracking'],c['box'])
    assert loops and all(p[0]==p[-1] for p in loops)
    print('PASS: known-font comparison score',round(c['score'],4),'and closed outline extraction',len(loops),'contours')
    # Physical scaling before existing geometry processing.
    raw=[[(x*.05,y*.05) for x,y in loop] for loop in loops]
    cs,rep=GeometryEngine().process(raw,GeometryOptions())
    assert cs and all(c.measured_error_mm<=.075 for c in cs)
    print('PASS: extracted font outlines through actual geometry/fitting modules')
    try:
        text=recognize(im);assert 'ENGINEERING' in text,text
        print('PASS: OCR recognized',text)
    except (ImportError, __import__('pytesseract').TesseractNotFoundError):
        print('SKIP: optional OCR executable unavailable')
    with tempfile.TemporaryDirectory() as d:
        path=Path(d)/'text.png';im.save(path)
        contours,warnings=read_color_image(path,SimpleNamespace(image_width_mm=100,image_blur_px=0))
        assert contours and {c.color for c in contours}=={'#ffffff'}
        print('PASS: subpixel color tracer retains white text, excludes orange background')
    for name in ['TCE.png','UTK.webp']:
        path=Path('/mnt/data')/name
        if path.exists():
            contours,warnings=read_color_image(path,SimpleNamespace(image_width_mm=100,image_blur_px=0))
            print('Real sample',name,'contours',len(contours),'colors',sorted({c.color for c in contours}))

if __name__=='__main__':main()
