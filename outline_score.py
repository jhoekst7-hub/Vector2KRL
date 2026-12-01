"""Compare exterior letter boundaries in a common pixel coordinate system."""
import numpy as np
from scipy import ndimage
from PIL import Image,ImageDraw


def exterior(mask):
    silhouette=ndimage.binary_fill_holes(mask)
    return silhouette & ~ndimage.binary_erosion(silhouette)


class OutlineScore:
    def __init__(self, target, tolerance):
        self.edge=exterior(target)
        self.distance=ndimage.distance_transform_edt(~self.edge)
        self.tolerance=max(1.,tolerance)

    def compare(self, candidate):
        edge=exterior(candidate)
        if not edge.any() or not self.edge.any():return 0.
        distance=ndimage.distance_transform_edt(~edge)
        def agreement(errors):
            return np.mean(1/(1+(errors/self.tolerance)**2))
        precision=agreement(self.distance[edge])
        recall=agreement(distance[self.edge])
        return float(2*precision*recall/(precision+recall))


def registered_outline_score(source, fitted, letter_height):
    """Rasterize both sets at the same origin and scale, retaining placement error."""
    reference=[np.asarray(loop) for loop in source if len(loop)>=3]
    proposal=[np.asarray(loop) for loop in fitted if len(loop)>=3]
    if not reference or not proposal:return 0.
    points=np.concatenate(reference+proposal)
    origin=points.min(axis=0)
    span=points.max(axis=0)-origin
    scale=min(3.,1400/max(1.,span.max()),96/max(1.,letter_height))
    size=tuple(np.ceil(span*scale).astype(int)+5)
    def silhouette(loops):
        image=Image.new("1",size)
        draw=ImageDraw.Draw(image)
        for loop in loops:
            coords=(loop-origin)*scale+2
            draw.polygon(coords.flatten().tolist(),fill=1)
        return np.asarray(image)
    return OutlineScore(silhouette(reference),letter_height*scale*.025).compare(silhouette(proposal))

def sample_exteriors(loops):
    from shapely.geometry import Polygon
    from shapely.ops import unary_union
    shape=unary_union([Polygon(loop).buffer(0) for loop in loops if len(loop)>=3])
    pieces=getattr(shape,"geoms",[shape])
    samples=[]
    for poly in pieces:
        if poly.is_empty or poly.geom_type!="Polygon":continue
        ring=np.asarray(poly.exterior.coords)
        dist=np.r_[0,np.cumsum(np.linalg.norm(np.diff(ring,axis=0),axis=1))]
        steps=np.linspace(0,dist[-1],max(12,round(180*dist[-1]/max(shape.length,1e-9))),endpoint=False)
        samples.append(np.column_stack([np.interp(steps,dist,axis) for axis in ring.T]))
    return np.concatenate(samples) if samples else np.concatenate(loops)


def rigid_pose(glyph, source, rotation):
    """Symmetric closest-point registration with a rotation and translation only."""
    from scipy.spatial import cKDTree
    tree=cKDTree(source)
    shift=source.mean(axis=0)-glyph.mean(axis=0)@rotation.T
    for _ in range(12):
        placed=glyph@rotation.T+shift
        forward=tree.query(placed)[1]
        backward=cKDTree(placed).query(source)[1]
        left=np.vstack((glyph,glyph[backward]))
        right=np.vstack((source[forward],source))
        lc,rc=left.mean(axis=0),right.mean(axis=0)
        u,_,vt=np.linalg.svd((left-lc).T@(right-rc))
        # Reflection would mirror the character.
        vt[-1]*=np.sign(np.linalg.det(vt.T@u.T))
        updated=vt.T@u.T
        translation=rc-lc@updated.T
        movement=np.max(np.linalg.norm(glyph@updated.T+translation-placed,axis=1))
        rotation,shift=updated,translation
        if movement<.01:break
    return rotation,shift

def normalized_ink(image):
    """A centered isotropic descriptor, independent of original glyph position."""
    box=image.getbbox()
    if not box:return np.zeros((56,56),bool)
    ink=image.crop(box)
    ratio=48/max(ink.size)
    ink=ink.resize(tuple(max(1,round(n*ratio)) for n in ink.size),Image.Resampling.LANCZOS)
    tile=Image.new("L",(56,56))
    tile.paste(ink,((56-ink.width)//2,(56-ink.height)//2))
    return np.asarray(tile)>127


def isolated_letter_metrics(frames):
    metrics={}
    for char,loops,rotation in frames:
        upright=[np.asarray(p)@rotation for p in loops]
        points=np.concatenate(upright)
        origin=points.min(axis=0)
        scale=128/max(np.ptp(points,axis=0).max(),1e-9)
        size=tuple(np.ceil(np.ptp(points,axis=0)*scale).astype(int)+3)
        ink=Image.new("L",size)
        draw=ImageDraw.Draw(ink)
        for loop in upright:draw.polygon(((loop-origin)*scale+1).flatten().tolist(),fill=255)
        metrics.setdefault(char,[]).append(LetterShapeScore(normalized_ink(ink),1.5))
    return metrics

def terminal_profile(mask):
    """Measure local stroke widening where upright strokes meet their ends."""
    ink=ndimage.binary_fill_holes(mask)
    yy,xx=np.where(ink)
    if not len(xx):return np.zeros(4)
    cropped=ink[yy.min():yy.max()+1,xx.min():xx.max()+1]
    profile=[]
    for axis in (cropped,cropped.T):
        for rows in (axis,axis[::-1]):
            h,w=rows.shape
            depth=max(3,round(.23*h))
            outer=max(2,round(.105*h))
            widths=[]
            for row in rows[:depth]:
                edges=np.flatnonzero(np.diff(np.r_[False,row,False]))
                widths.append([(a,b) for a,b in zip(edges[::2],edges[1::2])])
            flares=[]
            for inner in widths[outer:]:
                for a,b in inner:
                    if b-a>max(h,w)*.32:continue
                    mid=(a+b)/2
                    outer_widths=[v-u for runs in widths[:outer] for u,v in runs
                                  if u<=mid<=v and v-u<=2.7*(b-a) and
                                  abs((u+v)/2-mid)<(b-a)*.5]
                    if outer_widths:
                        flares.append(max(0,max(outer_widths)/(b-a)-1))
            profile.append(float(np.quantile(flares,.8)) if flares else 0.)
    return np.array(profile)


class LetterShapeScore(OutlineScore):
    def __init__(self, target, tolerance):
        super().__init__(target,tolerance)
        self.terminals=terminal_profile(target)

    def compare_shape(self,candidate,terminals,char):
        edge_score=super().compare(candidate)
        difference=np.minimum(abs(self.terminals-terminals),1.)
        # Flat ends and flared ends can occupy almost the same overall silhouette.
        # Weight their disagreement at the ends where either form has a flare.
        weights=np.maximum(self.terminals,terminals).clip(0,1)
        score=edge_score * (1-.55*np.sum(weights*difference)/max(1.,weights.sum()))
        # These capitals expose an unobstructed vertical stem at the specified
        # end. A crossbar or curved shoulder on the opposite end is not a serif.
        stem_ends={"H":(0,1),"I":(0,1),"T":(1,),"F":(1,),"P":(1,),"L":(0,)}
        ends=stem_ends.get(char)
        if ends:
            src=np.clip((self.terminals[list(ends)]-.12)/.30,0,1)
            dst=np.clip((terminals[list(ends)]-.12)/.30,0,1)
            score*=1-.72*np.mean(abs(src-dst))
        return float(score)
