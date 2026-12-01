"""Fill color layers separately; preserve each layer's compound holes."""
from fill_engine import hatch_fill

def layered_fill(contours,**kwargs):
    groups={}
    for c in contours:groups.setdefault(c.color,[]).append(c)
    out=[]
    for color,group in groups.items():
        fills=hatch_fill(group,**kwargs)
        for c in fills:
            c.color=color;c.layer=color or c.layer;c.index=len(out);out.append(c)
    return out
