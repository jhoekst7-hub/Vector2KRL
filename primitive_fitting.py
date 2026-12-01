"""Robust ARC -> LINE -> residual primitive fitting for Vector2KRL.

The fitter works on imported polylines and keeps all decisions inside explicit
millimetre tolerances. Corners are hard boundaries. Circular candidates are
found from physical length/sweep/error rather than a fixed sample count, can be
seeded slightly ahead of the current point, and compatible neighbours are
merged by refitting their original source samples.
"""
from __future__ import annotations
import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from enum import Enum
from typing import List, Optional, Sequence, Tuple
Point2 = Tuple[float, float]
EPS = 1e-12

class PrimitiveKind(str, Enum):
    LINE = "line"
    ARC = "arc"
    SPLINE = "spline"

@dataclass(frozen=True)
class PrimitiveFitOptions:
    generate_arcs: bool = True
    generate_lines: bool = True
    generate_splines: bool = True
    max_deviation_mm: float = 0.075
    preserve_corners: bool = True
    corner_angle_deg: float = 35.0
    corner_neighborhood_mm: float = 1.5
    force_corner_lines: bool = True
    line_tolerance_mm: float = 0.02
    minimum_line_length_mm: float = 0.5
    line_merge_angle_deg: float = 0.5
    arc_tolerance_mm: float = 0.05
    minimum_arc_length_mm: float = 0.5
    minimum_arc_sweep_deg: float = 5.0
    minimum_radius_mm: float = 0.5
    maximum_radius_mm: float = 1.0e9
    spline_tolerance_mm: float = 0.05
    minimum_spline_length_mm: float = 2.0
    maximum_spline_spacing_mm: float = 2.0
    maximum_spline_points: int = 12
    spline_policy: str = "kuka_spl"
    arc_seed_points: int = 4
    arc_lookahead_points: int = 6
    arc_merge_center_tolerance_mm: float = 0.08
    arc_merge_radius_tolerance_mm: float = 0.08
    arc_merge_tangent_deg: float = 2.0
    # An arc must bow away from its end-to-end chord by more than this
    # multiple of line tolerance. Otherwise LIN is both simpler and more exact.
    arc_minimum_bow_multiplier: float = 1.0
    # Image contours can choose an arc boundary using a local source tangent
    # instead of always consuming the longest valid prefix.
    join_aware: bool = False

@dataclass
class FittedPrimitive:
    kind: PrimitiveKind
    points: List[Point2]
    max_error: float = 0.0
    center: Optional[Point2] = None
    radius: float = 0.0
    ccw: bool = True
    aux_point: Optional[Point2] = None
    @property
    def start(self) -> Point2: return self.points[0]
    @property
    def end(self) -> Point2: return self.points[-1]
    @property
    def auxiliary(self) -> Point2:
        return self.aux_point if self.aux_point is not None else self.points[len(self.points)//2]

def _distance(a: Point2, b: Point2) -> float: return math.hypot(b[0]-a[0], b[1]-a[1])
def _length(points: Sequence[Point2]) -> float: return sum(_distance(a,b) for a,b in zip(points,points[1:]))
def _turn(a: Point2,b: Point2,c: Point2) -> float:
    u=(b[0]-a[0],b[1]-a[1]); v=(c[0]-b[0],c[1]-b[1]); nu=math.hypot(*u); nv=math.hypot(*v)
    if nu<EPS or nv<EPS:return 0.0
    return math.atan2(u[0]*v[1]-u[1]*v[0],u[0]*v[0]+u[1]*v[1])
def _point_segment_distance(p:Point2,a:Point2,b:Point2)->float:
    vx,vy=b[0]-a[0],b[1]-a[1]; den=vx*vx+vy*vy
    if den<EPS:return _distance(p,a)
    t=max(0.0,min(1.0,((p[0]-a[0])*vx+(p[1]-a[1])*vy)/den))
    return math.hypot(p[0]-(a[0]+t*vx),p[1]-(a[1]+t*vy))
def _line_error(points:Sequence[Point2])->float:
    return 0.0 if len(points)<=2 else max(_point_segment_distance(p,points[0],points[-1]) for p in points[1:-1])
def _rdp(points:Sequence[Point2],tol:float)->List[Point2]:
    if len(points)<=2:return list(points)
    k=max(range(1,len(points)-1),key=lambda i:_point_segment_distance(points[i],points[0],points[-1]))
    if _point_segment_distance(points[k],points[0],points[-1])<=tol:return [points[0],points[-1]]
    return _rdp(points[:k+1],tol)[:-1]+_rdp(points[k:],tol)
def _point_polyline_distance(p:Point2,polyline:Sequence[Point2])->float:
    if not polyline:return float("inf")
    if len(polyline)==1:return _distance(p,polyline[0])
    return min(_point_segment_distance(p,a,b) for a,b in zip(polyline,polyline[1:]))

def _poly_error(src:Sequence[Point2],reduced:Sequence[Point2],tolerance:float=0.05)->float:
    """Fast two-sided polyline error using vertices and fitted-segment interiors.

    Source vertices catch ordinary simplification error. Midpoints at 25, 50 and
    75 percent of every fitted segment catch long shortcut segments that leave
    the original contour between otherwise valid endpoints. Complexity stays
    bounded by the small fitted waypoint count instead of tolerance-driven
    dense sampling.
    """
    if len(src)<2 or len(reduced)<2:return float("inf")
    error=max((_point_polyline_distance(p,reduced) for p in src),default=0.0)
    for a,b in zip(reduced,reduced[1:]):
        for t in (0.25,0.5,0.75):
            q=(a[0]+(b[0]-a[0])*t,a[1]+(b[1]-a[1])*t)
            error=max(error,_point_polyline_distance(q,src))
    return error

def _spline_waypoints(points:Sequence[Point2],maximum_spacing:float,
                      maximum_points:int)->Optional[List[Point2]]:
    """Limit KUKA SPL target spacing without exceeding the configured count."""
    if len(points)<2:return None
    spacing=max(0.1,float(maximum_spacing))
    result=[points[0]]
    for a,b in zip(points,points[1:]):
        length=_distance(a,b)
        divisions=max(1,int(math.ceil(length/spacing)))
        for index in range(1,divisions+1):
            t=index/divisions
            result.append((a[0]+(b[0]-a[0])*t,
                           a[1]+(b[1]-a[1])*t))
            if len(result)>maximum_points:return None
    # KSS 8.x recommends SPL spans longer than 0.5 mm. Reject point sets
    # that would create degenerate or controller-hostile short SPL segments.
    if any(_distance(a,b)<=0.5 for a,b in zip(result,result[1:])):
        return None
    return result

def _arc_path_error(points:Sequence[Point2],fit,tolerance:float)->float:
    """Fast interior validation of a fitted arc against its source polyline.

    The existing radial error checks source-to-circle deviation. This adds the
    missing circle-to-source check at a bounded number of ordered locations.
    Local segment windows avoid repeatedly scanning the full candidate run.
    """
    if len(points)<3:return float("inf")
    cx,cy,radius,radial_error,ccw,sweep,_aux=fit
    # Radial deviation is already a lower bound on the two-sided arc error.
    # If it exceeds the budget, interior arc-to-source checks cannot make this
    # candidate acceptable, so skip the more expensive point/polyline queries.
    if radial_error>tolerance:return radial_error
    start=math.atan2(points[0][1]-cy,points[0][0]-cx)
    signed=sweep if ccw else -sweep
    segment_count=len(points)-1
    sample_count=max(5,min(12,segment_count))
    # Match arc samples by unwrapped angle, not vertex index. Raster vertices
    # have unequal spacing; index windows can reject otherwise valid long arcs.
    import bisect
    source_angles=[math.atan2(p[1]-cy,p[0]-cx) for p in points]
    progress=[0.0]
    for a,b in zip(source_angles,source_angles[1:]):
        progress.append(progress[-1]+abs((b-a+math.pi)%(2*math.pi)-math.pi))
    worst=float(radial_error)
    for k in range(1,sample_count):
        t=k/sample_count
        angle=start+signed*t
        q=(cx+radius*math.cos(angle),cy+radius*math.sin(angle))
        center=max(0,min(segment_count-1,bisect.bisect_left(progress,t*sweep)-1))
        lo=max(0,center-2);hi=min(segment_count,center+3)
        local=points[lo:hi+1]
        worst=max(worst,_point_polyline_distance(q,local))
        if worst>tolerance:return worst
    return worst

def _spline_is_warranted(source:Sequence[Point2],reduced:Sequence[Point2],o:PrimitiveFitOptions)->bool:
    """Use SPL only for genuinely curved residual geometry.

    SPL is a freeform fallback, not a replacement for straight residual runs.
    Requiring interior shape and measurable accumulated turning prevents RDP
    results containing only their endpoints from turning lettering and boxes
    into large SPL blocks.
    """
    if len(source)<4 or len(reduced)<3:return False
    effective_line_tol=min(o.line_tolerance_mm,o.max_deviation_mm)
    if _line_error(source)<=effective_line_tol:return False
    turns=[abs(_turn(a,b,c)) for a,b,c in zip(source,source[1:],source[2:])]
    meaningful=sum(t for t in turns if t>math.radians(0.25))
    if meaningful<math.radians(5.0):return False
    # Protected corners are already hard run boundaries. Reject any remaining
    # sharp interior event rather than allowing SPL to round it.
    if turns and max(turns)>=math.radians(max(5.0,o.corner_angle_deg)):return False
    return True

def _circle_fit(points:Sequence[Point2],max_radial_error:Optional[float]=None):
    """Least-squares circle; valid for non-collinear sets of 3+ samples."""
    n=len(points)
    if n<3:return None
    sx=sy=sxx=syy=sxy=sxz=syz=0.0
    for x,y in points:
        z=x*x+y*y
        sx+=x;sy+=y
        sxx+=x*x;syy+=y*y;sxy+=x*y
        sxz+=x*z;syz+=y*z
    a11=2*(n*sxx-sx*sx); a12=2*(n*sxy-sx*sy); a22=2*(n*syy-sy*sy)
    b1=n*sxz-sx*(sxx+syy); b2=n*syz-sy*(sxx+syy); det=a11*a22-a12*a12
    if abs(det)<EPS:return None
    cx=(b1*a22-b2*a12)/det; cy=(a11*b2-a12*b1)/det
    radii=[math.hypot(x-cx,y-cy) for x,y in points]; radius=sum(radii)/n
    if radius<EPS:return None
    error=max(abs(r-radius) for r in radii)
    # Radial deviation is a lower bound on arc-to-source error. The caller can
    # reject an over-budget fit before calculating angle order and sweep.
    if max_radial_error is not None and error>max_radial_error:return None
    angles=[math.atan2(y-cy,x-cx) for x,y in points]
    deltas=[((b-a+math.pi)%(2*math.pi))-math.pi for a,b in zip(angles,angles[1:])]
    live=[d for d in deltas if abs(d)>1e-8]
    if len(live)<2:return None
    sign=1.0 if sum(live)>=0 else -1.0
    if any(d*sign<=0 for d in live):return None
    sweep=sum(abs(d) for d in live)
    mid=angles[0]+sign*sweep/2
    aux=(cx+radius*math.cos(mid),cy+radius*math.sin(mid))
    return cx,cy,radius,error,sign>0,sweep,aux

def _valid_arc(points:Sequence[Point2],o:PrimitiveFitOptions):
    error_limit=min(o.arc_tolerance_mm,o.max_deviation_mm)
    fit=_circle_fit(points,max_radial_error=error_limit)
    if fit is None:return None
    cx,cy,radius,error,ccw,sweep,aux=fit
    # Apply inexpensive necessary conditions before checking arc-to-polyline
    # distance. Most short, near-linear, or out-of-range prefixes fail here.
    if _length(points)<o.minimum_arc_length_mm:return None
    if math.degrees(sweep)<o.minimum_arc_sweep_deg:return None
    if not o.minimum_radius_mm<=radius<=o.maximum_radius_mm:return None
    chord_bow=_line_error(points)
    minimum_bow=max(1e-6,o.line_tolerance_mm*o.arc_minimum_bow_multiplier)
    if chord_bow<=minimum_bow:return None
    path_error=_arc_path_error(points,fit,error_limit)
    if path_error>error_limit:return None
    fit=(cx,cy,radius,path_error,ccw,sweep,aux)
    return fit

def _tangent_arc(points:Sequence[Point2],o:PrimitiveFitOptions,direction:Point2):
    """Circle through both ends with its entry tangent fixed to a smooth join."""
    if len(points)<3:return None
    norm=math.hypot(*direction)
    if norm<EPS:return None
    nx,ny=-direction[1]/norm,direction[0]/norm
    dx=points[-1][0]-points[0][0];dy=points[-1][1]-points[0][1]
    projection=dx*nx+dy*ny
    if abs(projection)<EPS:return None
    signed_radius=(dx*dx+dy*dy)/(2*projection)
    radius=abs(signed_radius)
    if not o.minimum_radius_mm<=radius<=o.maximum_radius_mm:return None
    cx=points[0][0]+signed_radius*nx;cy=points[0][1]+signed_radius*ny
    angles=[math.atan2(y-cy,x-cx) for x,y in points]
    deltas=[((b-a+math.pi)%(2*math.pi))-math.pi for a,b in zip(angles,angles[1:])]
    ccw=signed_radius>0
    sign=1 if ccw else -1
    if any(delta*sign<=1e-8 for delta in deltas):return None
    sweep=sum(abs(delta) for delta in deltas)
    if math.degrees(sweep)<o.minimum_arc_sweep_deg:return None
    if _length(points)<o.minimum_arc_length_mm:return None
    if _line_error(points)<=max(1e-6,o.line_tolerance_mm*o.arc_minimum_bow_multiplier):return None
    radial=max(abs(math.hypot(x-cx,y-cy)-radius) for x,y in points)
    limit=min(o.arc_tolerance_mm,o.max_deviation_mm)
    if radial>limit:return None
    mid=angles[0]+sign*sweep/2
    aux=(cx+radius*math.cos(mid),cy+radius*math.sin(mid))
    fit=(cx,cy,radius,radial,ccw,sweep,aux)
    error=_arc_path_error(points,fit,limit)
    return (cx,cy,radius,error,ccw,sweep,aux) if error<=limit else None

def _neighbour_index(points:Sequence[Point2],start:int,direction:int,distance:float)->int:
    i=start;travel=0.0
    while 0<=i+direction<len(points) and travel<distance:
        travel+=_distance(points[i],points[i+direction]);i+=direction
    return i

def detect_corner_indices(points:Sequence[Point2],o:PrimitiveFitOptions)->set[int]:
    """Detect true discontinuities and consolidate nearby candidates.

    corner_neighborhood_mm is a physical consolidation radius. Circular
    neighborhoods are smooth, and nearby candidates are reduced to the
    strongest local direction change. Larger values therefore yield fewer,
    more stable protected corners.
    """
    if not o.preserve_corners or len(points)<3:return set()
    threshold=math.radians(max(1.0,min(179.0,o.corner_angle_deg)))
    neighborhood=max(0.0,o.corner_neighborhood_mm)
    cumulative=[0.0]
    for p,q in zip(points,points[1:]):cumulative.append(cumulative[-1]+_distance(p,q))
    closed=len(points)>3 and _distance(points[0],points[-1])<=1e-8
    total=cumulative[-1]
    candidates=[]
    for i in range(1,len(points)-1):
        local_turn=abs(_turn(points[i-1],points[i],points[i+1]))
        if local_turn+1e-12<threshold:continue
        # Cumulative arc length is already available, so locate the physical
        # neighborhood with binary search instead of walking every nearby
        # vertex for every corner candidate.
        a=bisect_left(cumulative, cumulative[i]-neighborhood, 0, i+1)
        c=bisect_left(cumulative, cumulative[i]+neighborhood, i, len(cumulative))
        # A configured neighborhood can be shorter than the imported sample
        # spacing. Keep at least one vertex on each side so sparse vector
        # paths still expose sharp local turns to the detector.
        if a==i:a=i-1
        if c==i:c=i+1
        window=points[a:c+1]
        # Three points always define a circle, so require at least five before
        # using circularity to reject a candidate as a smooth bend.
        if len(window)>=5 and _valid_arc(window,o) is not None:continue
        candidates.append((local_turn,i))
    kept=[]
    kept_bins={}
    bucket_width=neighborhood if neighborhood>0 else 1.0
    for strength,i in sorted(candidates,reverse=True):
        position=cumulative[i]
        bucket=int(position//bucket_width)
        nearby=False
        if neighborhood>0:
            adjacent_buckets={bucket-1,bucket,bucket+1}
            if closed and total>0:
                total_bucket=int(total//bucket_width)
                if position<=neighborhood:
                    adjacent_buckets.update((total_bucket-1,total_bucket,total_bucket+1))
                if total-position<=neighborhood:
                    adjacent_buckets.update((-1,0,1))
            for adjacent in adjacent_buckets:
                if any(abs(position-other)<=neighborhood or
                       (closed and total>0 and total-abs(position-other)<=neighborhood)
                       for other in kept_bins.get(adjacent,())):
                    nearby=True
                    break
        if not nearby:
            kept.append(i)
            kept_bins.setdefault(bucket,[]).append(position)
    return set(kept)

def _linearize(points:Sequence[Point2],tol:float)->List[FittedPrimitive]:
    reduced=_rdp(points,max(tol,1e-6))
    return [FittedPrimitive(PrimitiveKind.LINE,[a,b],0.0) for a,b in zip(reduced,reduced[1:])]

def _to_arc(points:Sequence[Point2],fit)->FittedPrimitive:
    cx,cy,radius,error,ccw,sweep,aux=fit
    return FittedPrimitive(PrimitiveKind.ARC,list(points),error,(cx,cy),radius,ccw,aux)

def _join_angle(a:Point2,b:Point2)->float:
    return math.degrees(math.atan2(abs(a[0]*b[1]-a[1]*b[0]),
                                   a[0]*b[0]+a[1]*b[1]))

def _arc_tangent(fit,point:Point2)->Point2:
    cx,cy,radius,_,ccw,_,_=fit
    sign=1 if ccw else -1
    return (-sign*(point[1]-cy)/radius,sign*(point[0]-cx)/radius)

def _source_tangent(points:Sequence[Point2],index:int)->Point2:
    before=_neighbour_index(points,index,-1,0.3)
    after=_neighbour_index(points,index,1,0.3)
    return (points[after][0]-points[before][0],
            points[after][1]-points[before][1])

def _choose_join_aware_arc(points,start,candidates,previous,corner_indices):
    """Choose an accurate arc endpoint that follows the smooth image boundary."""
    from curve_quality import tangent
    longest=candidates[-1][0]
    nearby=[item for item in candidates if item[0]>=longest-6]
    previous_direction=(tangent(previous,True)[0]
                        if previous is not None else None)
    def score(item):
        end,fit=item
        incoming=(0.0 if previous_direction is None
                  else _join_angle(previous_direction,_arc_tangent(fit,points[start])))
        outgoing=(0.0 if end in corner_indices or end==len(points)-1
                  else _join_angle(_arc_tangent(fit,points[end]),
                                   _source_tangent(points,end)))
        return (max(incoming,outgoing),incoming+outgoing,-end)
    return min(nearby,key=score)

def _merge_primitives(primitives:List[FittedPrimitive],o:PrimitiveFitOptions,protected=())->List[FittedPrimitive]:
    merged=[]
    protected_points = protected if isinstance(protected, (set, frozenset)) else set(protected)
    for cur in primitives:
        # Protected points are exact source vertices from fit_primitives.
        # Set membership avoids comparing every primitive against every corner.
        if cur.start in protected_points:
            merged.append(cur);continue
        if merged and cur.kind is PrimitiveKind.LINE and merged[-1].kind is PrimitiveKind.LINE:
            candidate=[merged[-1].start,merged[-1].end,cur.end]
            if _line_error(candidate)<=o.line_tolerance_mm and abs(_turn(*candidate))<=math.radians(o.line_merge_angle_deg):
                merged[-1]=FittedPrimitive(PrimitiveKind.LINE,[candidate[0],candidate[-1]],_line_error(candidate));continue
        if merged and cur.kind is PrimitiveKind.ARC and merged[-1].kind is PrimitiveKind.ARC:
            prev=merged[-1]
            if prev.ccw==cur.ccw and prev.center and cur.center:
                center_close=_distance(prev.center,cur.center)<=o.arc_merge_center_tolerance_mm
                radius_close=abs(prev.radius-cur.radius)<=o.arc_merge_radius_tolerance_mm
                combined=prev.points+cur.points[1:]
                fit=_valid_arc(combined,o) if center_close and radius_close else None
                if fit is not None:
                    merged[-1]=_to_arc(combined,fit);continue
        merged.append(cur)
    return merged

def fit_primitives(points:Sequence[Point2],tolerance:float=0.05,max_spline_points:int=12,corner_angle_deg:float=30.0,options:Optional[PrimitiveFitOptions]=None,fixed_corner_indices:Optional[Sequence[int]]=None)->List[FittedPrimitive]:
    o=options or PrimitiveFitOptions(max_deviation_mm=tolerance,arc_tolerance_mm=tolerance,spline_tolerance_mm=tolerance,corner_angle_deg=corner_angle_deg,maximum_spline_points=max_spline_points,generate_splines=True,spline_policy="kuka_spl")
    clean=[]
    for p in points:
        q=(float(p[0]),float(p[1]))
        if not clean or _distance(clean[-1],q)>1e-10:clean.append(q)
    n=len(clean)
    if n<2:return []
    # When the geometry engine supplies fixed corners, never detect again on
    # the reduced contour. This removes the threshold/reduction feedback loop.
    corners=(set(int(i) for i in fixed_corner_indices if 0<int(i)<n-1)
             if fixed_corner_indices is not None else detect_corner_indices(clean,o))
    remaining_length=None
    if o.join_aware:
        remaining_length=[0.0]*n
        for index in range(n-2,-1,-1):
            remaining_length[index]=remaining_length[index+1]+_distance(clean[index],clean[index+1])
    ordered_corners=sorted(corners)
    out=[];i=0
    while i<n-1:
        if o.force_corner_lines and (i in corners or i+1 in corners):
            out.append(FittedPrimitive(PrimitiveKind.LINE,[clean[i],clean[i+1]],0.0));i+=1;continue
        corner_slot=bisect_right(ordered_corners, i)
        stop=ordered_corners[corner_slot] if corner_slot<len(ordered_corners) else n-1
        # First try the longest accurate arc beginning at the current point.
        best_arc=None
        if o.generate_arcs:
            # Bound candidate growth. Testing every prefix to the contour end
            # makes circle fitting cubic on dense designs. Longer circular runs
            # are recovered by the existing adjacent-arc merge pass.
            arc_span=max(16,int(o.arc_lookahead_points)*4)
            arc_stop=min(stop,i+arc_span)
            arc_candidates=[]
            tangent_candidates=[]
            previous_direction=None
            if o.join_aware and out and i not in corners:
                from curve_quality import tangent
                previous_direction=tangent(out[-1],True)[0]
            # Ordinary fitting keeps the longest valid prefix. Trying that end
            # first avoids fitting shorter arcs that could never be selected.
            ends = (range(i + 2, arc_stop + 1) if o.join_aware
                    else range(arc_stop, i + 1, -1))
            for j in ends:
                if (remaining_length is not None and stop==n-1 and j<stop and
                        remaining_length[j]<max(o.minimum_line_length_mm,0.3)):
                    continue
                fit=_valid_arc(clean[i:j+1],o)
                if fit is not None:
                    best_arc=(j,fit)
                    if not o.join_aware:
                        break
                    arc_candidates.append((j,fit))
                if previous_direction is not None:
                    joined=_tangent_arc(clean[i:j+1],o,previous_direction)
                    if joined is not None:tangent_candidates.append((j,joined))
            if o.join_aware and len(arc_candidates)>1:
                best_arc=_choose_join_aware_arc(
                    clean,i,arc_candidates,
                    out[-1] if out and i not in corners else None,corners)
            if tangent_candidates and (best_arc is None or
                                       tangent_candidates[-1][0]>=best_arc[0]-6):
                best_arc=tangent_candidates[-1]
        if best_arc is not None:
            j,fit=best_arc;out.append(_to_arc(clean[i:j+1],fit));i=j;continue
        # Detect an arc seed just ahead. This keeps a line/chord from consuming
        # the first samples of a tangent circular region.
        seed=None
        if o.generate_arcs:
            for k in range(i+1,min(stop,i+o.arc_lookahead_points)+1):
                seed_end=min(stop,k+max(2,o.arc_seed_points-1))
                if seed_end>=k+2 and _valid_arc(clean[k:seed_end+1],o) is not None:
                    seed=k;break
        line_end=i+1;line_error=0.0
        if o.generate_lines:
            # Bound line growth too; adjacent collinear runs are recombined by
            # _merge_primitives. This prevents quadratic scans on dense input.
            line_span=max(24,int(o.arc_lookahead_points)*8)
            limit=min(seed if seed is not None else stop,i+line_span)
            for j in range(limit, i + 1, -1):
                error=_line_error(clean[i:j+1])
                if error<=o.line_tolerance_mm and _length(clean[i:j+1])>=o.minimum_line_length_mm:
                    line_end,line_error=j,error
                    break
        if line_end>i+1:
            out.append(FittedPrimitive(PrimitiveKind.LINE,[clean[i],clean[line_end]],line_error));i=line_end;continue
        if seed is not None:
            out.append(FittedPrimitive(PrimitiveKind.LINE,[clean[i],clean[seed]],_line_error(clean[i:seed+1])));i=seed;continue
        max_spline_points=max(3,int(o.maximum_spline_points))
        end=min(stop,i+max(2,max_spline_points-1));residual=clean[i:end+1]
        if o.generate_splines and o.spline_policy=="kuka_spl" and _length(residual)>=o.minimum_spline_length_mm:
            reduced=_rdp(residual,max(o.spline_tolerance_mm*.5,1e-6))
            reduced=_spline_waypoints(
                reduced,o.maximum_spline_spacing_mm,max_spline_points)
            spline_limit=min(o.spline_tolerance_mm,o.max_deviation_mm)
            spline_error=(_poly_error(residual,reduced,spline_limit)
                          if reduced is not None else float("inf"))
            if (reduced is not None and
                    _spline_is_warranted(residual,reduced,o) and
                    spline_error<=spline_limit):
                out.append(FittedPrimitive(PrimitiveKind.SPLINE,reduced,spline_error))
            else:
                out.extend(_linearize(residual,o.max_deviation_mm))
        elif o.spline_policy=="reject":
            raise ValueError("Residual freeform geometry remains but Freeform output is Reject")
        else:
            out.extend(_linearize(residual,o.max_deviation_mm))
        i=end
    merged = _merge_primitives(out,o,{clean[i] for i in corners})
    safe = []
    def split_arc(p):
        fit = _circle_fit(p.points)
        if fit is None or fit[5] <= math.pi + 1e-8:
            safe.append(p);return
        mid = len(p.points)//2
        for span in (p.points[:mid+1],p.points[mid:]):
            subfit = _valid_arc(span,o)
            if subfit is None:
                safe.extend(_linearize(span,min(o.max_deviation_mm,o.line_tolerance_mm)))
            else:split_arc(_to_arc(span,subfit))
    for p in merged:
        if p.kind is PrimitiveKind.ARC:split_arc(p)
        else:safe.append(p)
    return safe
