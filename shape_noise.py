"""Corner-bounded shape reconstruction candidate; not a robot accuracy guarantee."""
import math
import numpy as np
from scipy.ndimage import gaussian_filter1d
from dataclasses import replace

def curvature_variation(points):
    p=np.asarray(points,float)
    if len(p)<4:return 0.0
    v=np.diff(p,axis=0);length=np.linalg.norm(v,axis=1)
    keep=length>1e-10;v=v[keep];length=length[keep]
    if len(v)<3:return 0.0
    angles=np.unwrap(np.arctan2(v[:,1],v[:,0]))
    curvature=np.diff(angles)/np.maximum((length[:-1]+length[1:])/2,1e-10)
    return float(np.sum(np.abs(np.diff(curvature))))

def reconstruct(points,corners,noise_mm,window_mm):
    """Return a candidate only; caller must validate against ORIGINAL boundary.
    Uniform physical sampling avoids dependence on raster vertex density.
    Corners and open endpoints remain exact. Local displacement is bounded.
    """
    if noise_mm<=0 or window_mm<=0:return list(points)
    if not math.isfinite(noise_mm) or not math.isfinite(window_mm):
        raise ValueError('Noise allowance and window must be finite')
    p=np.asarray(points,float)
    if len(p)<2:return [tuple(map(float,x)) for x in p]
    closed=np.linalg.norm(p[0]-p[-1])<1e-9
    anchors=sorted(set([0,len(p)-1]+[int(i) for i in corners if 0<=i<len(p)]))
    result=[]
    for start,end in zip(anchors,anchors[1:]):
        span=p[start:end+1]
        if len(span)<3:
            q=span
        else:
            distance=np.r_[0,np.cumsum(np.linalg.norm(np.diff(span,axis=0),axis=1))]
            valid=np.r_[True,np.diff(distance)>1e-10];span=span[valid];distance=distance[valid]
            total=distance[-1]
            if total<=1e-9:q=span
            else:
                n=max(3,min(20000,int(math.ceil(total/max(window_mm/6,.005)))+1))
                t=np.linspace(0,total,n)
                raw=np.column_stack([np.interp(t,distance,span[:,i]) for i in (0,1)])
                # Prefer a straight span if ALL original vertices lie within the noise budget.
                vector=span[-1]-span[0];den=float(vector@vector)
                u=np.clip((span-span[0])@vector/max(den,1e-24),0,1)
                line=span[0]+u[:,None]*vector
                if den>1e-12 and np.max(np.linalg.norm(span-line,axis=1))<=noise_mm:
                    q=np.array([span[0],span[-1]])
                else:
                    sigma=max(.5,window_mm/(total/(n-1))/2)
                    smoothed=gaussian_filter1d(raw,sigma,axis=0,mode='nearest')
                    # Taper endpoint corrections to preserve exact joins.
                    fraction=(t/total)[:,None]
                    smoothed+=(1-fraction)*(raw[0]-smoothed[0])+fraction*(raw[-1]-smoothed[-1])
                    delta=smoothed-raw;norm=np.linalg.norm(delta,axis=1)
                    delta*=np.minimum(1,noise_mm/np.maximum(norm,1e-24))[:,None]
                    q=raw+delta;q[0]=span[0];q[-1]=span[-1]
                    # Avoid accepting a filter that increases curvature oscillation.
                    if curvature_variation(q)>curvature_variation(raw)+1e-8:q=raw
        result.extend(q.tolist() if not result else q[1:].tolist())
    if closed and result:result[-1]=result[0]
    return [tuple(map(float,x)) for x in result]

def shape_candidate(reference,options):
    from primitive_fitting import detect_corner_indices,fit_primitives,_valid_arc,_to_arc
    base=options.primitive_options()
    corners=sorted(detect_corner_indices(reference,base)) if options.preserve_corners else []
    if reference[0]==reference[-1] and len(reference)>3 and options.preserve_corners:
        from geometry_engine import turn_angle_deg
        if turn_angle_deg(reference[-2],reference[0],reference[1])>=options.corner_angle_deg:
            corners=sorted(set(corners+[0]))
    noise=min(float(getattr(options,'edge_noise_mm',.025)),options.total_error_mm*.4)
    window=float(getattr(options,'edge_window_mm',.4))
    candidate=reconstruct(reference,corners,noise,window)
    # Map protected original corners to exact reconstructed vertices.
    locked=[]
    for i in corners:
        distances=[math.dist(reference[i],p) for p in candidate]
        j=int(np.argmin(distances))
        if distances[j]>1e-8:raise ValueError('Protected corner lost during reconstruction')
        locked.append(j)
    fit_options=replace(base,max_deviation_mm=min(base.max_deviation_mm,options.total_error_mm*.6),
        arc_tolerance_mm=min(base.arc_tolerance_mm,options.total_error_mm*.5))
    # Prefer a whole circular span before fragmenting it. Protected vertices
    # divide the spans; complete circles still use the existing splitter.
    anchors=sorted(set([0,len(candidate)-1]+locked))
    primitives=[]
    for start,end in zip(anchors,anchors[1:]):
        span=candidate[start:end+1]
        fit=_valid_arc(span,fit_options) if options.generate_arcs else None
        if fit is not None and fit[5]<=math.pi+1e-8:
            primitives.append(_to_arc(span,fit))
        else:
            primitives.extend(fit_primitives(span,options=fit_options,
                fixed_corner_indices=[0,len(span)-1]))
    return primitives
