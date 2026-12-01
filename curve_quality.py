"""Final emitted-geometry join metrics. Protected corners are exempt."""
import math

def actual_circle(p):
    a=p.start;b=p.auxiliary;c=p.end
    ux,uy=b[0]-a[0],b[1]-a[1];vx,vy=c[0]-a[0],c[1]-a[1]
    det=2*(ux*vy-uy*vx)
    if abs(det)<1e-14:raise ValueError('Degenerate three-point arc')
    u2=ux*ux+uy*uy;v2=vx*vx+vy*vy
    cx=a[0]+(u2*vy-v2*uy)/det;cy=a[1]+(ux*v2-vx*u2)/det
    radius=math.hypot(a[0]-cx,a[1]-cy)
    angles=[math.atan2(q[1]-cy,q[0]-cx) for q in (a,b,c)]
    ccw=(angles[1]-angles[0])%(2*math.pi)<(angles[2]-angles[0])%(2*math.pi)
    sweep=(angles[2]-angles[0])%(2*math.pi) if ccw else -((angles[0]-angles[2])%(2*math.pi))
    return cx,cy,radius,ccw,angles[0],sweep

def tangent(p,end=False):
    if p.kind.value=='arc':
        cx,cy,r,ccw,_,_=actual_circle(p);q=p.end if end else p.start
        sign=1 if ccw else -1
        return (-sign*(q[1]-cy)/r,sign*(q[0]-cx)/r),(sign/r)
    points=p.points
    a,b=(points[-2],points[-1]) if end else (points[0],points[1])
    dx=b[0]-a[0];dy=b[1]-a[1];n=math.hypot(dx,dy)
    return (dx/max(n,1e-15),dy/max(n,1e-15)),0.0

def quality(primitives,protected=(),closed=False):
    angles=[];jumps=[];reversals=0
    pairs=list(zip(primitives,primitives[1:]))
    if closed and len(primitives)>1:pairs.append((primitives[-1],primitives[0]))
    for left,right in pairs:
        if any(math.dist(left.end,p)<1e-7 for p in protected):continue
        a,ka=tangent(left,True);b,kb=tangent(right,False)
        angle=math.degrees(math.atan2(abs(a[0]*b[1]-a[1]*b[0]),a[0]*b[0]+a[1]*b[1]))
        angles.append(angle)
        # Relative curvature jump: bounded 0..2, avoids dependence on units.
        jumps.append(abs(ka-kb)/max(abs(ka),abs(kb),1e-12))
        if ka*kb<0:reversals+=1
    # Count even small joins. A two-degree dead band hid the repeated subtle
    # direction changes common in raster contours.
    tangent_penalty=sum(a*a for a in angles)
    return dict(max_tangent_deg=max(angles,default=0),tangent_penalty=tangent_penalty,
        curvature_jump=sum(jumps),curvature_reversals=reversals,
        smoothness_cost=tangent_penalty+4*sum(jumps)+25*reversals)
