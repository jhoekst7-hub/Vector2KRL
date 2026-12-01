"""OCR, automatic local font discovery, comparison and approved outline APIs."""
from pathlib import Path
import math
import os
import shutil
import numpy as np
from PIL import Image,ImageDraw,ImageFont
from font_discovery import installed_fonts,refresh_fonts


def _tesseract():
    """Use an installed Windows Tesseract even when it is absent from PATH."""
    import pytesseract
    command = pytesseract.pytesseract.tesseract_cmd
    if shutil.which(command):
        return pytesseract
    if os.name == "nt":
        roots = (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                 os.environ.get("LOCALAPPDATA"))
        for root in filter(None, roots):
            path = Path(root) / "Tesseract-OCR" / "tesseract.exe"
            if path.is_file():
                pytesseract.pytesseract.tesseract_cmd = str(path)
                return pytesseract
    raise RuntimeError("Tesseract OCR executable was not found. Install it or type the text manually.")

def foreground_mask(image):
    from subpixel_edges import coverage
    a=np.asarray(image.convert('RGBA'));rgb=a[:,:,:3].astype(float)
    if np.mean(a[:,:,3]<128)>.02:return a[:,:,3]/255
    border=np.concatenate([rgb[0],rgb[-1],rgb[:,0],rgb[:,-1]])
    background=np.median(border,axis=0);dist=np.linalg.norm(rgb-background,axis=-1)
    ink=dist[dist>3]
    if not ink.size:return np.zeros(dist.shape)
    foreground=np.median(rgb[dist>=np.percentile(ink,85)],axis=0)
    return coverage(rgb,foreground,background)

def _ocr_image(image):
    from PIL import ImageOps
    try:
        mask=foreground_mask(image)
        return ImageOps.autocontrast(Image.fromarray(np.uint8(255*(1-mask))))
    except ValueError:
        return ImageOps.autocontrast(image.convert('L'))

def straighten_arc(prepared, bend):
    from scipy.ndimage import map_coordinates
    # Sample perpendicular to the arc so the outside letters rotate upright.
    w,h=prepared.size
    angle=math.radians(bend)
    radius=w/(2*math.sin(angle/2))
    sag=radius*(1-math.cos(angle/2))
    middle=(h-1-sag)/2
    rows,cols=np.ogrid[:h,:max(2,round(radius*angle))]
    theta=(cols/max(1,cols.size-1)-.5)*angle
    radial=radius-(rows-(h-1)/2)
    sx=(w-1)/2+radial*np.sin(theta)
    sy=middle+radius-radial*np.cos(theta)
    pixels=map_coordinates(np.asarray(prepared),[sy,sx],order=1,cval=255)
    return Image.fromarray(pixels)

def recognize(image, bend=0):
    from PIL import ImageOps
    pytesseract = _tesseract()
    prepared=_ocr_image(image)
    bounds=ImageOps.invert(prepared).getbbox()
    if bounds is None:return ''
    prepared=prepared.crop(bounds)
    if bend:prepared=straighten_arc(prepared,bend)
    scale=min(4,max(1,64/prepared.height),max(1,4096/prepared.width))
    prepared=prepared.resize(tuple(max(1,round(v*scale)) for v in prepared.size),Image.Resampling.LANCZOS)
    prepared=ImageOps.expand(prepared,12,255)
    best='';best_score=-1
    for mode in (7,13):
        data=pytesseract.image_to_data(prepared,config=f'--psm {mode}',output_type=pytesseract.Output.DICT)
        words=[(t.strip(),float(c)) for t,c in zip(data['text'],data['conf']) if t.strip()]
        if not words:continue
        score=sum(len(t)*c for t,c in words)/sum(len(t) for t,c in words)
        if score>best_score:best=' '.join(t for t,c in words);best_score=score
        if score>=90:break
    return best

def detect_lines(image):
    pytesseract = _tesseract()
    from pytesseract import Output
    prepared = _ocr_image(image)
    from ring_text import detect_ring
    curved=detect_ring(prepared,pytesseract)
    if curved:
        # Read the interior separately so straight-line segmentation cannot
        # report fragments of an already identified curved inscription.
        draw=ImageDraw.Draw(prepared)
        for line in curved:
            box=tuple(map(int,line["glyph_boxes"][0]))
            rgb=np.asarray(image.crop(box).convert("RGB"))
            ink=rgb[np.asarray(prepared.crop(box))<100]
            if len(ink):
                line["color"]="#%02x%02x%02x"%tuple(np.median(ink,axis=0).astype(int))
            for box in line["glyph_boxes"]:draw.rectangle(tuple(box),fill=255)
    from banner_text import detect_banners
    banners=detect_banners(prepared,pytesseract) if curved else []
    for line in banners:
        for box in line["glyph_boxes"]:draw.rectangle(tuple(box),fill=255)
    best = []
    best_score = -1.0
    for mode in (11, 6):
        data = pytesseract.image_to_data(prepared, config=f'--psm {mode}', output_type=Output.DICT)
        words = []
        for i, raw in enumerate(data['text']):
            text = raw.strip()
            confidence = float(data['conf'][i])
            if not text or '\ufffd' in text or confidence < 15: continue
            if curved and (confidence<80 or sum(c.isalnum() for c in text)<2):continue
            key = (data['block_num'][i], data['par_num'][i], data['line_num'][i])
            words.append((key, int(data['left'][i]), int(data['top'][i]),
                          int(data['width'][i]), int(data['height'][i]), text, confidence))
        score = sum(len(word[5]) * word[6] for word in words)
        if score > best_score:
            best, best_score = words, score
    groups={}
    for key, x, y, width, height, text, confidence in best:
        groups.setdefault(key,[]).append((x,y,width,height,text,confidence))
    lines=[]
    for words in groups.values():
        words.sort(key=lambda w:w[0]);x=max(0,min(w[0] for w in words)-4);y=max(0,min(w[1] for w in words)-4)
        right=min(image.width,max(w[0]+w[2] for w in words)+4);bottom=min(image.height,max(w[1]+w[3] for w in words)+4)
        confidence=sum(len(w[4])*w[5] for w in words)/sum(len(w[4]) for w in words)
        lines.append(dict(text=' '.join(w[4] for w in words),region=(x,y,right-x,bottom-y),
                          confidence=confidence))
    return curved+sorted(banners+lines,key=lambda line:(line['region'][1],line['region'][0]))

def rendered_mask(text,path,tracking=0):
    if not text.strip():raise ValueError('Enter text first')
    font=ImageFont.truetype(str(path),160)
    placements=[];bounds=[];x=0
    for ch in text:
        a,b,c,d=font.getbbox(ch)
        placements.append((x,ch))
        bounds.append((x+a,b,x+c,d))
        x+=font.getlength(ch)+tracking
    left=math.floor(min(a for a,b,c,d in bounds))
    top=min(b for a,b,c,d in bounds)
    width=math.ceil(max(c for a,b,c,d in bounds))-left+2
    height=max(d for a,b,c,d in bounds)-top+2
    image=Image.new('L',(width,height),0);draw=ImageDraw.Draw(image)
    for x,ch in placements:draw.text((x-left+1,1-top),ch,font=font,fill=255)
    bounds=image.getbbox()
    if bounds is None:raise ValueError('No visible glyphs')
    return image.crop(bounds)

def _raster_letter_metrics(ink,text):
    """Pair recognized boxes in a rectified ink strip with the corrected wording."""
    from PIL import ImageOps
    from outline_score import LetterShapeScore,normalized_ink
    try:
        reader=_tesseract()
        sample=ImageOps.expand(ImageOps.invert(ink),8,255)
        boxes=reader.image_to_boxes(sample,config="--psm 7").splitlines()
    except (ImportError,RuntimeError,OSError):
        return {}
    metrics={}
    chars=[ch for ch in text if not ch.isspace()]
    if len(chars)!=len(boxes):return {}
    for ch,row in zip(chars,boxes):
        parts=row.split()
        if len(parts)<5 or parts[0]!=ch:return {}
        x,y,r,t=map(int,parts[1:5])
        tile=ink.crop((x-8,sample.height-t-8,r-8,sample.height-y-8))
        metrics.setdefault(ch,[]).append(LetterShapeScore(normalized_ink(tile),1.5))
    return metrics


def match_fonts(image,text,limit=160,paths=None, *, bend=0,cancel=None,letter_metrics=None,screen_fonts=True):
    from fontTools.ttLib import TTFont
    target=foreground_mask(image);ys,xs=np.where(target>.5)
    if not len(xs):raise ValueError('No text foreground in region')
    box=(int(xs.min()),int(ys.min()),int(xs.max()+1),int(ys.max()+1))
    crop=Image.fromarray(np.uint8(target[box[1]:box[3],box[0]:box[2]]*255))
    if bend:
        from PIL import ImageOps
        crop=ImageOps.invert(straighten_arc(ImageOps.invert(crop),bend))
        crop=crop.crop(crop.getbbox())
    if letter_metrics is not None and not letter_metrics:
        letter_metrics=_raster_letter_metrics(crop,text)
    crop.thumbnail((500,180))
    target=np.asarray(crop)>127
    from outline_score import OutlineScore
    metric=OutlineScore(target,crop.height*.025)
    discovered=list(paths) if paths is not None else list(installed_fonts())
    if not discovered:raise ValueError('No accessible TTF/OTF fonts discovered. Check Windows Fonts or use Choose font.')
    selected=discovered if limit is None or int(limit)<=0 else discovered[:int(limit)]
    # A nearly continuous row below the lettering is evidence for an underline.
    row_fill=target.mean(axis=1)
    underline_hint=bool(row_fill[int(.70*len(row_fill)):].max()>.85)
    def compare(rendered):
        mask=np.asarray(rendered.resize(crop.size,Image.Resampling.LANCZOS))>127
        return metric.compare(mask)

    def styled_ink(base,bold,italic,underline):
        from scipy.ndimage import maximum_filter
        from PIL import ImageOps
        ink=base
        if bold:
            ink=Image.fromarray(maximum_filter(np.asarray(ImageOps.expand(ink,4)),size=7))
        if italic:
            shear=math.tan(math.radians(12))
            extra=math.ceil(shear*ink.height)
            ink=ink.transform((ink.width+extra,ink.height),Image.Transform.AFFINE,
                              (1,shear,-extra,0,1,0),Image.Resampling.BICUBIC)
        if underline:
            expanded=Image.new("L",(ink.width,ink.height+24))
            expanded.paste(ink)
            ImageDraw.Draw(expanded).rectangle((0,ink.height+16,ink.width-1,ink.height+23),fill=255)
            ink=expanded
        return ink

    def variants(path,tracking,styles):
        base=rendered_mask(text,path,tracking)
        for bold,italic,underline in styles:
            ink=styled_ink(base,bold,italic,underline)
            yield dict(font=str(path),tracking=tracking,score=compare(ink),box=box,
                       bold=bold,italic=italic,underline=underline,
                       discovered_fonts=len(discovered),searched_fonts=len(selected))
    from outline_score import normalized_ink,terminal_profile
    def glyph_scores(path,ch,styles):
        ink=rendered_mask(ch,path)
        scores={}
        for bold,italic in styles:
            glyph=normalized_ink(styled_ink(ink,bold,italic,False))
            terminals=terminal_profile(glyph)
            scores[bold,italic]=sum(m.compare_shape(glyph,terminals,ch) for m in letter_metrics[ch])
        return scores

    best=[]
    screened=[]
    if letter_metrics:
        # An initial I or punctuation mark gives little evidence about a typeface.
        probe=next((ch for ch in letter_metrics if ch.isalnum() and ch not in "Il1"),
                   next(iter(letter_metrics)))
    for path in selected:
        if cancel is not None and cancel.is_set():return []
        try:
            with TTFont(path) as font:
                cmap=font.getBestCmap() or {}
                if any(ord(ch) not in cmap for ch in text):continue
                flags=font['OS/2'].fsSelection if 'OS/2' in font else 0
                face_name=(font["name"].getDebugName(4) if "name" in font else None) or Path(path).stem
                native_bold=bool(flags&32 or font['head'].macStyle&1)
                native_italic=bool(flags&1 or font['head'].macStyle&2)
            if letter_metrics:
                styles=[(b,it) for b in ([False] if native_bold else [False,True])
                        for it in ([False] if native_italic else [False,True])]
                scores=glyph_scores(path,probe,styles)
                screened.append((max(scores.values())/len(letter_metrics[probe]),path,scores,
                                 native_bold,native_italic,face_name))
                continue
            else:
                styles=[(False,False,False)]
                if underline_hint:styles.append((False,False,True))
                options=[v for spacing in (0,-6,6) for v in variants(path,spacing,styles)]
                candidate=max(options,key=lambda v:v["score"])
            candidate.update(native_bold=native_bold,native_italic=native_italic,face_name=face_name)
            best.append(candidate)
        except (OSError,ValueError,KeyError):continue
    if screened:
        pool=screened
        if screen_fonts and len(pool)>24 and len(letter_metrics)>1:
            ordered=sorted(pool,key=lambda entry:-entry[0])
            threshold=min(float(np.quantile([entry[0] for entry in ordered],.70)),
                          ordered[0][0]-.10,ordered[15][0])
            pool=[entry for entry in ordered if entry[0]>=threshold]
        count=sum(map(len,letter_metrics.values()))
        for _,path,scores,native_bold,native_italic,face_name in pool:
            try:
                for ch in letter_metrics:
                    if cancel is not None and cancel.is_set():return []
                    if ch==probe:continue
                    extra=glyph_scores(path,ch,scores)
                    for style in scores:scores[style]+=extra[style]
                bold,italic=max(scores,key=scores.get)
                best.append(dict(font=str(path),tracking=0,score=0.,box=box,bold=bold,italic=italic,
                                 underline=False,shape_score=scores[bold,italic]/count,
                                 native_bold=native_bold,native_italic=native_italic,face_name=face_name,
                                 discovered_fonts=len(discovered),searched_fonts=len(selected)))
            except (OSError,ValueError,KeyError):continue
    if not best:raise ValueError('Discovered fonts could not render the wording. Check OCR text or choose another font.')
    shortlist=sorted(best,key=lambda v:-v.get('shape_score',v['score']))[:8]
    for i,seed in enumerate(shortlist):
        winner=seed
        styles=[(b,it,u) for b in ([False] if seed["native_bold"] else [False,True])
                for it in ([False] if seed["native_italic"] else [False,True])
                for u in ([False,True] if underline_hint else [False])]
        if letter_metrics:
            styles=[(seed["bold"],seed["italic"],u) for u in ([False,True] if underline_hint else [False])]
        for spacing in dict.fromkeys((seed["tracking"],0,-16,-8,8,16)):
            if cancel is not None and cancel.is_set():return []
            for choice in variants(seed["font"],spacing,styles):
                if choice["score"]>winner["score"]:winner=choice
        style=tuple(winner[k] for k in ("bold","italic","underline"))
        for spacing in range(winner["tracking"]-3,winner["tracking"]+4):
            if cancel is not None and cancel.is_set():return []
            choice=next(variants(seed["font"],spacing,[style]))
            if choice["score"]>winner["score"]:winner=choice
        winner.update(native_bold=seed["native_bold"],native_italic=seed["native_italic"],face_name=seed["face_name"])
        if letter_metrics:winner["shape_score"]=seed["shape_score"]
        if screened:winner.update(screened_fonts=len(screened),full_fonts=len(best),probe_letter=probe)
        shortlist[i]=winner
    return sorted(shortlist,key=lambda v:-v.get("shape_score",v["score"]))

def outlines(text,font_path,tracking,box,tolerance_px=.15, *, bold=False, italic=False,
             underline=False, strike=False, bend=0, em_px=None, baseline_origin=False):
    from fontTools.ttLib import TTFont
    from fontTools.pens.basePen import BasePen
    from fontTools.pens.boundsPen import BoundsPen
    with TTFont(font_path) as font:
        glyphs=font.getGlyphSet();cmap=font.getBestCmap();units=font['head'].unitsPerEm
        placements=[];x=0;bounds=[]
        for ch in text:
            if ord(ch) not in cmap:raise ValueError(f'Font lacks glyph {ch!r}')
            name=cmap[ord(ch)];pen=BoundsPen(glyphs);glyphs[name].draw(pen)
            if pen.bounds:
                a,b,c,d=pen.bounds;bounds.append((a+x,b,c+x,d))
            placements.append((name,x));x+=font['hmtx'][name][0]+tracking*units/160
        if not bounds:raise ValueError('No outlines')
        lo=(min(b[0] for b in bounds),min(b[1] for b in bounds));hi=(max(b[2] for b in bounds),max(b[3] for b in bounds))
        if em_px is not None:
            box=(0,0,(hi[0]-lo[0])*em_px/units,(hi[1]-lo[1])*em_px/units)
        sx=(box[2]-box[0])/(hi[0]-lo[0]);sy=(box[3]-box[1])/(hi[1]-lo[1]);loops=[]
        class Pen(BasePen):
            def __init__(self,offset):super().__init__(glyphs);self.offset=offset;self.points=[]
            def map(self,p):return (box[0]+(p[0]+self.offset-lo[0])*sx,box[3]-(p[1]-lo[1])*sy)
            def _moveTo(self,p):self.points=[self.map(p)]
            def _lineTo(self,p):self.points.append(self.map(p))
            def curve(self,control):
                def flat(q,depth=0):
                    a=np.array(q[0]);b=np.array(q[-1]);v=b-a;den=float(v@v)
                    deviation=max(np.linalg.norm(np.array(p)-(a+np.clip((np.array(p)-a)@v/max(den,1e-20),0,1)*v)) for p in q[1:-1])
                    if deviation<=tolerance_px or depth>=18:self.points.append(tuple(q[-1]));return
                    levels=[np.asarray(q,float)]
                    while len(levels[-1])>1:levels.append((levels[-1][:-1]+levels[-1][1:])/2)
                    flat([tuple(v[0]) for v in levels],depth+1);flat([tuple(v[-1]) for v in reversed(levels)],depth+1)
                flat(control)
            def _curveToOne(self,a,b,c):self.curve([self.points[-1],self.map(a),self.map(b),self.map(c)])
            def _qCurveToOne(self,a,b):self.curve([self.points[-1],self.map(a),self.map(b)])
            def _closePath(self):
                if self.points and self.points[-1]!=self.points[0]:self.points.append(self.points[0])
                if len(self.points)>3:loops.append(self.points)
                self.points=[]
            def _endPath(self):self._closePath()
        styled=any((bold,italic,underline,strike,bend))
        if styled:
            target_box=box
            from shapely import affinity
            from shapely.geometry import Polygon, LineString
            from shapely.ops import unary_union
            span=hi[0]-lo[0]
            angle=math.radians(bend)
            # Work in isotropic font units until the final fit to the selected ink box.
            tolerance_px/=max(sx,sy)
            sx=sy=1
            box=(0,0,0,-lo[1])
            pieces=[]
            def baseline(x):
                if not angle:return x,0
                theta=(x/span-.5)*angle
                return span/2+span/angle*math.sin(theta),span/angle*(1-math.cos(theta))
        for name,offset in placements:
            glyphs[name].draw(Pen(offset))
            if styled and loops:
                shape=Polygon()
                for loop in loops:
                    shape=shape.symmetric_difference(Polygon(loop).buffer(0))
                loops.clear()
                if italic:shape=affinity.skew(shape,xs=-12,origin=(0,0))
                if bold:shape=shape.buffer(units*.023)
                center=offset+font['hmtx'][name][0]/2-lo[0]
                px,py=baseline(center)
                shape=affinity.rotate(shape,bend*(center/span-.5),origin=(center,0))
                pieces.append(affinity.translate(shape,px-center,py))
        if styled:
            for enabled,height in ((underline,.13),(strike,-.31)):
                if enabled:
                    points=[]
                    for x in np.linspace(0,span,max(2,int(abs(bend))+1)):
                        px,py=baseline(x);theta=angle*(x/span-.5)
                        points.append((px-height*units*math.sin(theta),py+height*units*math.cos(theta)))
                    pieces.append(LineString(points).buffer(.025*units,cap_style=2))
            merged=unary_union(pieces)
            a,b,c,d=merged.bounds
            left,top,right,bottom=target_box
            if em_px is not None:right,bottom=(c-a)*em_px/units,(d-b)*em_px/units
            for poly in getattr(merged,'geoms',[merged]):
                for ring in (poly.exterior,*poly.interiors):
                    loops.append([(left+(x-a)*(right-left)/(c-a),top+(y-b)*(bottom-top)/(d-b))
                                  for x,y in ring.coords])
        if baseline_origin and em_px is not None:
            top=(b if styled else -hi[1])*em_px/units
            loops=[[(x,y+top) for x,y in loop] for loop in loops]
    return loops
