"""Shared reconstruction helpers. No robot/controller dependencies."""
import math
from dataclasses import replace

def smooth_locked(points,strength,passes,closed=False,protected=()):
    ring=list(points[:-1] if closed and points[0]==points[-1] else points)
    locked=set(protected)
    if not closed:locked.update((0,len(ring)-1))
    if len(ring)<3:return list(points)
    for _ in range(max(0,passes)):
        src=list(ring)
        for i,p in enumerate(src):
            if i in locked:continue
            a=src[(i-1)%len(src)];b=src[(i+1)%len(src)]
            ring[i]=(p[0]+strength*((a[0]+b[0])/2-p[0]),p[1]+strength*((a[1]+b[1])/2-p[1]))
    return ring+[ring[0]] if closed else ring

def transform_spans(points,corners,operation):
    anchors=sorted(set([0,len(points)-1]+list(corners)))
    out=[];mapped=[]
    for a,b in zip(anchors,anchors[1:]):
        span=operation(points[a:b+1])
        out.extend(span if not out else span[1:])
        if b!=anchors[-1]:mapped.append(len(out)-1)
    return out,mapped

def reverse_primitives(primitives):
    return [replace(p,points=list(reversed(p.points)),ccw=not p.ccw if p.kind.value=="arc" else p.ccw)
            for p in reversed(primitives)]

def primitive_points(primitives,tolerance):
    out=[]
    for p in primitives:
        if p.kind.value=="arc" and p.center:
            from curve_quality import actual_circle
            cx,cy,r,ccw,start,sweep=actual_circle(p)
            chord_step=2*math.acos(max(-1,min(1,1-max(tolerance,1e-7)/r)))
            count=max(2,int(math.ceil(abs(sweep)/max(chord_step,1e-5))))
            pts=[(cx+r*math.cos(start+sweep*i/count),cy+r*math.sin(start+sweep*i/count)) for i in range(count+1)]
            pts[0]=p.start;pts[-1]=p.end
        else:pts=list(p.points)
        out.extend(pts if not out else pts[1:])
    return out

def sampled_error(source,target,step,max_error=None):
    """Two-sided sampled polyline distance, NOT a continuous proof."""
    if len(source)<2 or len(target)<2:return float("inf")
    if len(source)*len(target)>=40_000:
        try:
            import numpy as np
            import shapely
        except ImportError:
            pass
        else:
            def one_shapely(a, b):
                vertices = np.asarray(b, dtype=float)
                # Building a segment index pays off primarily on large comparisons.
                if len(a) * len(b) >= 1_000_000:
                    segments = np.stack((vertices[:-1], vertices[1:]), axis=1)
                    index = shapely.STRtree(shapely.linestrings(segments))
                    def distances_to_path(samples):
                        return index.query_nearest(samples, return_distance=True,
                                                   all_matches=False)[1]
                else:
                    line = shapely.LineString(vertices)
                    def distances_to_path(samples):
                        return shapely.distance(samples, line)

                # Match the original sample grid, including its final endpoint.
                # Slice the global sample indices to bound query memory even for
                # one long edge with millions of sample positions.
                spacing = max(step, 1e-6)
                counts = np.fromiter(
                    (max(1, math.ceil(math.dist(p, q) / spacing))
                     for p, q in zip(a, a[1:])), dtype=np.int64, count=len(a)-1)
                ends = np.cumsum(counts)
                starts = ends - counts
                points = np.asarray(a, dtype=float)
                increments = np.diff(points, axis=0) / counts[:, None]
                total = int(ends[-1])
                worst = 0.0
                for offset in range(0, total + 1, 2048):
                    indices = np.arange(offset, min(offset + 2048, total))
                    edges = np.searchsorted(ends, indices, side="right")
                    batch = points[edges] + (indices - starts[edges])[:, None] * increments[edges]
                    if offset <= total < offset + 2048:
                        batch = np.concatenate((batch, points[-1:]))
                    distances = distances_to_path(shapely.points(batch))
                    worst = max(worst, float(distances.max()))
                    if max_error is not None and worst > max_error:
                        break
                return worst
            forward=one_shapely(source,target)
            return forward if max_error is not None and forward>max_error else max(forward,one_shapely(target,source))
    # Dense contour comparisons create a large all-pairs NumPy matrix in each
    # block. The spatial tree below checks the same samples and segments while
    # pruning distant segments, and is faster once both paths are substantial.
    np = None
    if len(source) * len(target) < 40_000:
        try:
            import numpy as np
        except ImportError:
            pass
    if np is None:
        # Vector paths should still validate when the optional image stack is
        # absent. Keep the same sampling and point-to-segment calculation.
        def one(a,b):
            segments=[]
            for p,q in zip(b,b[1:]):
                vx=q[0]-p[0];vy=q[1]-p[1]
                segments.append((p[0],p[1],vx,vy,max(vx*vx+vy*vy,1e-24),
                                 min(p[0],q[0]),min(p[1],q[1]),max(p[0],q[0]),max(p[1],q[1])))

            def tree(items):
                x0=min(s[5] for s in items);y0=min(s[6] for s in items)
                x1=max(s[7] for s in items);y1=max(s[8] for s in items)
                if len(items)<=12:return (x0,y0,x1,y1,None,None,items)
                axis=0 if x1-x0>=y1-y0 else 1
                items.sort(key=lambda s:(s[5]+s[7]) if axis==0 else (s[6]+s[8]))
                mid=len(items)//2
                return (x0,y0,x1,y1,tree(items[:mid]),tree(items[mid:]),None)

            root=tree(segments)

            def box_distance(node,x,y):
                dx=max(node[0]-x,0.0,x-node[2]);dy=max(node[1]-y,0.0,y-node[3])
                return dx*dx+dy*dy

            def nearest_on(node,x,y,best):
                if box_distance(node,x,y)>=best:return best
                if node[6] is not None:
                    for sx,sy,vx,vy,den,*_ in node[6]:
                        t=max(0.0,min(1.0,((x-sx)*vx+(y-sy)*vy)/den))
                        ex=x-sx-t*vx;ey=y-sy-t*vy
                        best=min(best,ex*ex+ey*ey)
                    return best
                left,right=node[4],node[5]
                if box_distance(right,x,y)<box_distance(left,x,y):left,right=right,left
                best=nearest_on(left,x,y,best)
                return nearest_on(right,x,y,best)

            worst=0.0
            limit_sq = max_error * max_error if max_error is not None else float("inf")
            for p,q in zip(a,a[1:]):
                n=max(1,int(math.ceil(math.dist(p,q)/max(step,1e-6))))
                dx=(q[0]-p[0])/n;dy=(q[1]-p[1])/n
                for i in range(n+1):
                    x=p[0]+dx*i;y=p[1]+dy*i
                    nearest=nearest_on(root,x,y,float("inf"))
                    worst=max(worst,nearest)
                    if worst>limit_sq:return math.sqrt(worst)
            return math.sqrt(worst)
        forward=one(source,target)
        return forward if max_error is not None and forward>max_error else max(forward,one(target,source))
    def one(a,b):
        # Preserve both endpoint samples per edge and their order: the
        # early-exit error reported for a rejected fit depends on block order.
        spacing = max(step, 1e-6)
        counts = np.fromiter((max(1, math.ceil(math.dist(p, q) / spacing))
                              for p, q in zip(a, a[1:])), dtype=np.int64, count=len(a)-1)
        ends = np.cumsum(counts + 1)
        offsets = ends - (counts + 1)
        vertices = np.asarray(a, dtype=float)
        directions = np.diff(vertices, axis=0)

        def sample_batches():
            # Chunk boundaries are multiples of the 128-sample distance block.
            for start in range(0, int(ends[-1]), 4096):
                indices = np.arange(start, min(start + 4096, ends[-1]))
                edges = np.searchsorted(ends, indices, side="right")
                fractions = (indices - offsets[edges]) / counts[edges]
                samples = vertices[edges] + fractions[:, None] * directions[edges]
                for first in range(0, len(samples), 128):
                    yield samples[first:first + 128]

        b=np.asarray(b,dtype=float);starts=b[:-1];vec=b[1:]-starts
        den=np.maximum(np.sum(vec*vec,axis=1),1e-24)
        worst=0.0
        for block in sample_batches():
            nearest=np.full(len(block),np.inf)
            for j in range(0,len(starts),512):
                st=starts[j:j+512];v=vec[j:j+512]
                # Work on the two coordinates separately to avoid allocating
                # 3-D arrays and reducing their two-element coordinate axis.
                dx = block[:, None, 0] - st[None, :, 0]
                dy = block[:, None, 1] - st[None, :, 1]
                t = (dx * v[:, 0] + dy * v[:, 1]) / den[j:j+512]
                np.clip(t, 0, 1, out=t)
                dx -= t * v[:, 0]
                dy -= t * v[:, 1]
                squared = dx * dx + dy * dy
                nearest=np.minimum(nearest,squared.min(axis=1))
            worst=max(worst,float(np.sqrt(nearest.max())))
            if max_error is not None and worst>max_error:return worst
        return worst
    forward=one(source,target)
    return forward if max_error is not None and forward>max_error else max(forward,one(target,source))
