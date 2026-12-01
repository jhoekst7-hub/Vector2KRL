"""Read small runs of separate letters embedded in line artwork."""
import math

import numpy as np
from PIL import Image, ImageOps
from scipy import ndimage


def banner_xy(line, u, v):
    start, center, a, b, c = line["baseline"]
    x = start + u
    dx = x - center
    slope = 2*a*dx + b
    offset = (v-line["strip_size"][1]/2) / np.sqrt(1+slope*slope)
    return x-slope*offset, a*dx*dx+b*dx+c+offset


def banner_strip(image, line):
    w,h=line["strip_size"]
    u,v=np.meshgrid(np.arange(w),np.arange(h))
    x,y=banner_xy(line,u,v)
    return Image.fromarray(ndimage.map_coordinates(np.asarray(image),[y,x],order=1,cval=255))


def detect_banners(image, ocr):
    pixels=np.asarray(image)
    labels,_=ndimage.label(pixels<145,np.ones((3,3)))
    boxes=[]
    for index,box in enumerate(ndimage.find_objects(labels),1):
        if box is None:continue
        yy,xx=box
        w,h=xx.stop-xx.start,yy.stop-yy.start
        if 5<=h<=image.height*.22 and .13*h<=w<=1.65*h:
            boxes.append((xx.start,yy.start,xx.stop,yy.stop,index))
    boxes.sort()
    groups=[]
    ends={}
    for box in boxes:
        x,y,r,b,_=box
        h=b-y
        cx,cy=(x+r)/2,(y+b)/2
        choices=[]
        for key,(right,px,py,ph) in list(ends.items()):
            gap=x-right
            if gap>max(ph,h)*.8:
                del ends[key]
                continue
            if (.69<h/ph<1.45 and -.35*h<=gap<=.62*h and cx>px
                    and abs(cy-py)<min(h,ph)*.78):
                choices.append((math.hypot(cx-px,cy-py),key))
        if choices:
            key=min(choices)[1]
            groups[key].append(box)
        else:
            key=len(groups)
            groups.append([box])
        ends[key]=(r,cx,cy,h)
    results=[]
    for group in groups:
        if len(group)<3:continue
        points=np.asarray([((l+r)/2,(t+b)/2) for l,t,r,b,_ in group])
        xs,ys=points.T
        height=np.median([b-t for _,t,_,b,_ in group])
        center=xs.mean()
        a,b,c=np.polyfit(xs-center,ys,2)
        if np.max(np.abs(np.polyval((a,b,c),xs-center)-ys))>.32*height:continue
        if max(abs(2*a*(xs-center)+b))>1.3:continue
        left=min(box[0] for box in group)
        right=max(box[2] for box in group)
        top=min(box[1] for box in group)
        bottom=max(box[3] for box in group)
        pad=math.ceil(.45*height)
        line=dict(baseline=(left-pad,center,a,b,c),strip_size=(right-left+2*pad,math.ceil(1.8*height)),
                  region=(max(0,left-3),max(0,top-3),min(image.width,right+3)-max(0,left-3),
                          min(image.height,bottom+3)-max(0,top-3)),
                  glyph_boxes=[[l-2,t-2,r+2,bot+2] for l,t,r,bot,_ in group])
        # Exclude the ribbon and nearby emblem strokes even when they enter the crop.
        mask=np.isin(labels[top:bottom,left:right],[box[4] for box in group])
        isolated=Image.fromarray(np.where(mask,pixels[top:bottom,left:right],255).astype(np.uint8))
        local=dict(line,baseline=(-pad,center-left,a,b,c-top))
        strip=banner_strip(isolated,local)
        crop=strip.crop(ImageOps.invert(strip).getbbox())
        crop.thumbnail((1600,80))
        sample=ImageOps.expand(crop,12,255)
        data=ocr.image_to_data(sample,config="--psm 7",output_type=ocr.Output.DICT)
        words=[(t.strip(),float(v)) for t,v in zip(data["text"],data["conf"]) if t.strip()]
        text=" ".join(t for t,_ in words)
        letters=sum(ch.isalnum() for ch in text)
        if not words or min(v for _,v in words)<60 or abs(letters-len(group))>max(1,len(group)*.2):continue
        line.update(text=text,confidence=min(v for _,v in words),strip=strip)
        u=np.linspace(pad/2,line["strip_size"][0]-pad/2,30)
        x,y=banner_xy(line,np.r_[u,u[::-1]],np.r_[np.full_like(u,height*.22),np.full_like(u,height*1.58)])
        line["boundary"]=np.column_stack((x,y)).tolist()
        results.append(line)
    return results
