"""Unwrap and register lettering around an oval border."""
import math
import numpy as np
from PIL import Image, ImageOps
from scipy import ndimage


def ring_xy(ring,x,y):
    cx,cy,rx,ry,scale,start,outer=ring
    angle=start+np.asarray(x)/scale
    radius=outer-np.asarray(y)/scale
    return cx+rx*radius*np.sin(angle),cy-ry*radius*np.cos(angle)


def ring_strip(image,ring,size):
    x,y=np.meshgrid(np.arange(size[0]),np.arange(size[1]))
    px,py=ring_xy(ring,x,y)
    return Image.fromarray(ndimage.map_coordinates(np.asarray(image),[py,px],order=1,cval=255))


def lettering_strip(image,line):
    from PIL import ImageDraw
    mask=Image.new("1",image.size)
    draw=ImageDraw.Draw(mask)
    for box in line["glyph_boxes"]:draw.rectangle(tuple(box),fill=1)
    clean=Image.new("L",image.size,255)
    clean.paste(image,mask=mask)
    strip=ring_strip(clean,line["ring"],line["strip_size"])
    return strip.rotate(180) if line["flipped"] else strip


def boundary(ring,size):
    w,h=size
    xs=np.linspace(0,w,max(4,math.ceil(w/ring[4]*90)))
    px,py=ring_xy(ring,np.r_[xs,xs[::-1]],np.r_[np.zeros_like(xs),np.full_like(xs,h)])
    return np.column_stack((px,py)).tolist()


def detect_ring(image,ocr):
    thumb=image.copy()
    thumb.thumbnail((1000,1000))
    ink=np.asarray(thumb)<128
    labels,_=ndimage.label(ink,np.ones((3,3)))
    boxes=[box for box in ndimage.find_objects(labels) if box]
    if not boxes:return []
    by,bx=max(boxes,key=lambda b:(b[0].stop-b[0].start)*(b[1].stop-b[1].start))
    rx,ry=(bx.stop-bx.start)/2,(by.stop-by.start)/2
    if min(rx,ry)<35:return []
    cx,cy=bx.start+rx-.5,by.start+ry-.5
    angles=np.linspace(0,2*np.pi,360,endpoint=False)
    radii=np.linspace(.55,1.015,135)
    px=cx+rx*radii[:,None]*np.sin(angles)
    py=cy-ry*radii[:,None]*np.cos(angles)
    density=ndimage.map_coordinates(ink.astype(float),[py,px],order=1).mean(axis=1)
    if density[radii>.96].max()<.65:return []
    inner=max([.70]+list(radii[(radii<.89)&(density>.67)]+.014))
    outer=radii[np.where((radii>.96)&(density>.55))[0][0]]-.014
    letters=[]
    selected=[]
    for index,(yy,xx) in enumerate(boxes,1):
        if not .023*min(rx,ry)<max(xx.stop-xx.start,yy.stop-yy.start)<.34*min(rx,ry):continue
        dx=((xx.start+xx.stop-1)/2-cx)/rx
        dy=((yy.start+yy.stop-1)/2-cy)/ry
        if inner+.015<math.hypot(dx,dy)<outer-.015:
            letters.append(math.atan2(dx,-dy)%(2*np.pi));selected.append(index)
    if len(letters)<5:return []
    letters.sort()
    gaps=np.diff(letters+[letters[0]+2*np.pi])
    midpoints=(np.asarray(letters)+gaps/2)%(2*np.pi)
    candidates=np.where((midpoints>np.pi)&(midpoints<1.5*np.pi))[0]
    cut=candidates[gaps[candidates].argmax()] if candidates.size else gaps.argmax()
    sx,sy=image.width/thumb.width,image.height/thumb.height
    scale=min(370.,(rx*sx+ry*sy)/2)
    ring=[cx*sx,cy*sy,rx*sx,ry*sy,scale,float(midpoints[cut]),float(outer)]
    size=(round(2*np.pi*scale),max(4,round((outer-inner)*scale)))
    mask=ndimage.binary_dilation(np.isin(labels,selected),iterations=2)
    mask=Image.fromarray(mask).resize(image.size,Image.Resampling.NEAREST)
    cleaned=Image.new("L",image.size,255)
    cleaned.paste(image,mask=mask)
    pixels=np.array(ring_strip(cleaned,ring,size))
    # Restore each glyph's orientation in the source image. Direct polar
    # resampling alone shears letters on the steep sides of an ellipse.
    from skimage.measure import approximate_polygon,find_contours
    glyphs=[]
    for index in selected:
        yy,xx=boxes[index-1]
        component=labels[yy,xx]==index
        edge=max(find_contours(np.pad(component,1),.5),key=len)
        vertices=approximate_polygon(edge,max(component.shape)*.045)[:-1]
        if len(vertices)==10:
            sides=np.roll(vertices,-1,axis=0)-vertices
            next_sides=np.roll(sides,-1,axis=0)
            turns=sides[:,0]*next_sides[:,1]-sides[:,1]*next_sides[:,0]
            if np.all(turns*np.roll(turns,1)<0):continue
        tile=Image.fromarray(np.where(component,np.asarray(thumb)[yy,xx],255).astype("uint8"))
        tile=ImageOps.expand(tile,2,255)
        angle=math.atan2(((xx.start+xx.stop)/2-cx)/rx,-((yy.start+yy.stop)/2-cy)/ry)
        tangent=math.atan2(ry*sy*math.sin(angle),rx*sx*math.cos(angle))
        tile=tile.rotate(math.degrees(tangent),Image.Resampling.BICUBIC,expand=True,fillcolor=255)
        tile=tile.crop(ImageOps.invert(tile).getbbox())
        position=((angle-ring[5])%(2*np.pi))*scale
        glyphs.append((position,tile,[max(0,xx.start*sx-3*sx),max(0,yy.start*sy-3*sy),
                                      min(image.width,xx.stop*sx+3*sx),min(image.height,yy.stop*sy+3*sy)]))
    if len(glyphs)<2:return []
    glyphs.sort(key=lambda entry:entry[0])
    centers=np.asarray([v[0] for v in glyphs])
    pitch=np.median(np.diff(centers))
    groups=[]
    for i,glyph in enumerate(glyphs):
        if i==0 or centers[i]-centers[i-1]>pitch*1.43:groups.append([])
        groups[-1].append(glyph)
    results=[]
    for group in groups:
        if len(group)<2:continue
        tiles=[entry[1] for entry in group]
        height=max(t.height for t in tiles)
        gap=max(1,round(height*.12))
        tile=Image.new("L",(sum(t.width+gap for t in tiles),height),255)
        offset=0
        for t in tiles:
            tile.paste(t,(offset,(height-t.height)//2))
            offset+=t.width+gap
        tile.thumbnail((1600,80))
        lo_i=np.searchsorted(centers,group[0][0]);hi_i=lo_i+len(group)
        a=0 if lo_i==0 else int((centers[lo_i-1]+centers[lo_i])/2)
        b=size[0] if hi_i==len(centers) else int((centers[hi_i-1]+centers[hi_i])/2)
        ys,xs=np.where(pixels[:,a:b]<150)
        if not len(xs):continue
        b=a+int(xs.max())+1;a+=int(xs.min())
        y=int(ys.min());h=int(ys.max()-y+1)
        choices=[]
        for flipped in (False,True):
            sample=tile.rotate(180) if flipped else tile
            data=ocr.image_to_data(ImageOps.expand(sample,12,255),config="--psm 7",output_type=ocr.Output.DICT)
            word="".join(t.strip() for t in data["text"])
            scores=[float(c) for c,t in zip(data["conf"],data["text"]) if t.strip()]
            if scores and min(scores)>=35 and word.isalnum() and len(word)>=2:
                choices.append((min(scores),word,flipped))
        if choices:
            conf,word,flipped=max(choices)
            lo=max(0,a-4);top=max(0,y-4)
            part=ring.copy();part[5]+=lo/scale;part[6]-=top/scale
            dims=(min(size[0],b+4)-lo,min(size[1],y+h+4)-top)
            polygon=boundary(part,dims)
            points=np.asarray(polygon)
            left,upper=np.maximum(0,np.floor(points.min(axis=0))).astype(int)
            right,lower=np.minimum(image.size,np.ceil(points.max(axis=0))).astype(int)
            results.append(dict(text=word,confidence=conf,region=tuple(map(int,(left,upper,right-left,lower-upper))),
                                glyph_boxes=[entry[2] for entry in group],ring=part,strip_size=dims,flipped=flipped,boundary=polygon))
    # Join adjacent words around the seam while keeping inverted dates separate.
    results.sort(key=lambda r:r["ring"][5])
    if len(results)>1:
        ends=[r["ring"][5]+r["strip_size"][0]/scale for r in results]
        breaks=[i for i,r in enumerate(results) if results[(i+1)%len(results)]["flipped"]!=r["flipped"]
                or (results[(i+1)%len(results)]["ring"][5]-ends[i])%(2*np.pi)>.32]
        if breaks:
            cut=breaks[0]+1
            results=results[cut:]+results[:cut]
    merged=[]
    for item in results:
        if merged and item["flipped"]==merged[-1]["flipped"]:
            prev=merged[-1]
            delta=(item["ring"][5]-prev["ring"][5])%(2*np.pi)*scale
            if 0<=delta-prev["strip_size"][0]<.32*scale:
                high=max(prev["ring"][6],item["ring"][6])
                low=min(r["ring"][6]-r["strip_size"][1]/scale for r in (prev,item))
                prev["ring"][6]=high
                prev["strip_size"]=(math.ceil(delta+item["strip_size"][0]),math.ceil((high-low)*scale))
                words=[prev["text"],item["text"]]
                prev["text"]=" ".join(reversed(words) if item["flipped"] else words)
                prev["glyph_boxes"]+=item["glyph_boxes"]
                prev["confidence"]=min(prev["confidence"],item["confidence"])
                prev["boundary"]=boundary(prev["ring"],prev["strip_size"])
                pts=np.asarray(prev["boundary"])
                left,top=np.maximum(0,np.floor(pts.min(axis=0))).astype(int)
                right,bottom=np.minimum(image.size,np.ceil(pts.max(axis=0))).astype(int)
                prev["region"]=tuple(map(int,(left,top,right-left,bottom-top)))
                continue
        merged.append(item)
    return sorted(merged,key=lambda row:-len(row["text"]))

def project_loops(loops,line):
    output=[]
    for loop in loops:
        flat=[]
        for a,b in zip(loop,loop[1:]):
            # Straight strokes on the unwrapped strip become curved on the seal.
            steps=max(1,math.ceil(abs(b[0]-a[0])/2))
            for fraction in np.arange(steps)/steps:
                flat.append((a[0]+fraction*(b[0]-a[0]),a[1]+fraction*(b[1]-a[1])))
        flat.append(loop[-1])
        x,y=np.array(flat).T
        if "baseline" in line:
            from banner_text import banner_xy
            px,py=banner_xy(line,x,y)
            output.append(np.column_stack((px,py)).tolist())
            continue
        if line["flipped"]:
            w,h=line["strip_size"]
            x,y=w-1-x,h-1-y
        px,py=ring_xy(line["ring"],x,y)
        output.append(np.column_stack((px,py)).tolist())
    return output
