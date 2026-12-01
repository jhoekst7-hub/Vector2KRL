"""Bounded per-contour search. Never increases the user's shape-error budget."""
from dataclasses import replace
import math
from primitive_fitting import fit_primitives,detect_corner_indices,PrimitiveKind
from reconstruction import primitive_points,sampled_error
from motion_cost import MotionCostProfile,estimate_drawing_cost

def _choose_fit(reference,baseline,options,output_profile=None):
    budget=options.total_error_mm
    output_profile=output_profile or MotionCostProfile()
    lengths=sorted(math.dist(a,b) for a,b in zip(reference,reference[1:]) if math.dist(a,b)>1e-9)
    median=lengths[len(lengths)//2] if lengths else .01
    base=options.primitive_options()
    if getattr(options,'image_join_aware',False):
        base=replace(base,join_aware=False)
    base_corners=sorted(detect_corner_indices(reference,base)) if options.preserve_corners else []
    locked=[reference[i] for i in base_corners]
    if reference[0]==reference[-1] and len(reference)>3 and options.preserve_corners:
        from geometry_engine import turn_angle_deg
        if turn_angle_deg(reference[-2],reference[0],reference[1])>=options.corner_angle_deg:locked.append(reference[0])
    candidates=[('current',baseline)]
    merge_cache={}
    candidates.append(('consolidated current',consolidate_arcs(
        baseline,options,locked,merge_cache)))
    if getattr(options,'image_join_aware',False):
        joined=fit_primitives(reference,options=replace(base,join_aware=True),
                              fixed_corner_indices=base_corners)
        candidates.append(('image join-aware',joined))
    # Raw boundaries avoid accumulated reduction error; shorter arc seeds can
    # recover letter bowls below old 0.5-mm / 5-degree minimums.
    for label,seed in [('raw conservative',max(.08,median*4)),('raw detail',max(.04,median*2))]:
        fit_options=replace(base,minimum_arc_length_mm=seed,minimum_arc_sweep_deg=3,
            minimum_radius_mm=min(base.minimum_radius_mm,max(.04,median*2)),
            minimum_line_length_mm=min(base.minimum_line_length_mm,seed),
            corner_neighborhood_mm=min(base.corner_neighborhood_mm,max(.15,seed*3)),
            arc_tolerance_mm=min(base.arc_tolerance_mm,budget*.5),
            line_tolerance_mm=min(base.line_tolerance_mm,budget*.3),
            max_deviation_mm=min(base.max_deviation_mm,budget*.75))
        corners=sorted(detect_corner_indices(reference,fit_options)) if options.preserve_corners else []
        if reference[0]==reference[-1] and len(reference)>3:
            from geometry_engine import turn_angle_deg
            if turn_angle_deg(reference[-2],reference[0],reference[1])>=options.corner_angle_deg:corners=sorted(set(corners+[0]))
        primitives=fit_primitives(reference,options=fit_options,fixed_corner_indices=corners)
        primitives=consolidate_arcs(
            primitives,options,[reference[i] for i in corners],merge_cache)
        candidates.append((label,primitives))
    if (getattr(options,'edge_noise_enabled',True) and
            not getattr(options,'contour_fit_applied',False)):
        try:
            from shape_noise import shape_candidate
            candidates.append(('shape reconstructed',shape_candidate(reference,options)))
        except (ValueError, ImportError):
            pass  # retain existing candidates if reconstruction is unavailable or degenerate
    accepted=[];records=[];validated={}
    for label,primitives in candidates:
        if not primitives:continue
        # Several candidate routes can produce the exact same primitive path
        # (for example, consolidation that has nothing to merge). Reuse its
        # strict error and join-quality result within this contour instead of
        # rebuilding and revalidating identical sampled geometry.
        signature=tuple((p.kind,tuple(p.points),p.center,p.radius,p.ccw,p.aux_point)
                        for p in primitives)
        cached=validated.get(signature)
        if cached is None:
            try:
                path=primitive_points(primitives,budget/8)
                error=sampled_error(reference,path,budget/2,max_error=budget)
            except ValueError:
                error=float('inf')
            from curve_quality import quality
            metrics=(quality(primitives,locked,reference[0]==reference[-1])
                     if error<=budget else dict(smoothness_cost=float('inf')))
            cost = estimate_drawing_cost(primitives, output_profile, options.maximum_spline_points)
            validated[signature] = (error, metrics, cost)
        else:
            error, metrics, cost = cached
        count=len(primitives);arcs=sum(p.kind is PrimitiveKind.ARC for p in primitives)
        records.append(dict(candidate=label,error_mm=error,primitives=count,arcs=arcs,
            accepted=error<=budget and cost["output_feasible"],**metrics,
            drawing_motions=cost["drawing_motions"],
            drawing_targets=cost["drawing_targets"],
            spline_blocks=cost["spline_blocks"],
            output_feasible=cost["output_feasible"],
            output_issue=cost["output_issue"],
            output_profile={"target":output_profile.target,
                "curve_mode":output_profile.curve_mode,
                "curve_tolerance_mm":output_profile.curve_tolerance_mm,
                "decimals":output_profile.decimals}))
        if error<=budget and cost["output_feasible"]:
            accepted.append((cost["drawing_motions"],cost["drawing_targets"],
                             count,error,label,primitives,
                             metrics["smoothness_cost"],metrics["max_tangent_deg"]))
    if not accepted:return None,records
    if getattr(options,'image_join_aware',False) and getattr(options,'prefer_smooth_fit',True):
        # Keep image geometry close to the best valid fit. Smoothness is a
        # preference only within the configured edge-repair allowance, and
        # every candidate remains subject to the full sampled-error budget.
        # When two candidates have nearly the same join quality, prefer fewer
        # emitted motions so raster edge noise does not win by adding arcs.
        best_error=min(row[3] for row in accepted)
        smooth_slack=(0.0 if getattr(options,'contour_fit_applied',False) else
                      min(max(0.0,float(getattr(options,'edge_noise_mm',0.0)))*0.5,
                          max(0.0,budget-best_error)))
        near_best=[row for row in accepted
                   if row[3] <= best_error+smooth_slack+1e-12]
        best_smoothness=min(row[6] for row in near_best)
        comparable_smoothness=[row for row in near_best
            if row[6] <= best_smoothness + max(1e-9, best_smoothness * 0.10)]
        best=min(comparable_smoothness,
                 key=lambda row:(row[0],row[1],row[6],row[3],row[7],row[2]))
    else:
        best=(min(accepted,key=lambda row:(row[0],row[1],row[6],row[2],row[3]))
              if getattr(options,"prefer_smooth_fit",True) else
              min(accepted,key=lambda row:(row[0],row[1],row[2],row[3])))
        if options.prefer_smooth_fit and not options.image_join_aware:
            # For cleanup vectors, allow a modest motion premium only for a
            # material fidelity gain. Protect both aggregate and worst join.
            motion_limit = best[0] * 1.10
            target_limit = best[1] * 1.10
            improved = [row for row in accepted
                        if row[3] < best[3] * 0.80
                        and row[0] <= motion_limit and row[1] <= target_limit
                        and row[6] <= best[6] + 1e-9 and row[7] <= best[7] + 1e-9]
            if improved:
                best = min(improved, key=lambda row: (row[3], row[0], row[1], row[6]))
    return (best[5],best[3],best[4]),records

def consolidate_arcs(primitives,options,protected=(),merge_cache=None):
    """Merge consecutive same-direction arcs only if a refit meets the budget.
    Protected corner coordinates are hard barriers; runs never exceed 180 deg.
    This does not force noncircular letter curves into one circle.
    """
    from primitive_fitting import _valid_arc,_to_arc
    fitting=replace(options.primitive_options(),minimum_arc_length_mm=.04,
        minimum_arc_sweep_deg=1,arc_tolerance_mm=min(options.total_error_mm*.65,options.arc_tolerance_mm),
        max_deviation_mm=options.total_error_mm*.75)
    if merge_cache is None:merge_cache={}
    missing=object()
    out=[]
    for current in primitives:
        barrier=any(math.dist(current.start,p)<1e-8 for p in protected)
        if out and not barrier and out[-1].kind is PrimitiveKind.ARC and current.kind is PrimitiveKind.ARC and out[-1].ccw==current.ccw:
            source=out[-1].points+current.points[1:]
            cache_key=(tuple(source),fitting)
            fit=merge_cache.get(cache_key,missing)
            if fit is missing:
                fit=_valid_arc(source,fitting)
                if fit is None or fit[5]>math.pi+1e-8:
                    fit=None
                else:
                    merged=_to_arc(source,fit)
                    try:
                        error=sampled_error(source,primitive_points(
                            [merged],options.total_error_mm/8),options.total_error_mm/2,
                            max_error=options.total_error_mm*.75)
                    except ValueError:error=float('inf')
                    if error>options.total_error_mm*.75:fit=None
                merge_cache[cache_key]=fit
            if fit is not None:
                out[-1]=_to_arc(source,fit);continue
        out.append(current)
    return out

# Session-local bounded cache: repeated geometry rebuilds reuse identical fits.
from collections import OrderedDict
from copy import deepcopy
_FIT_CACHE=OrderedDict()

def choose_fit(reference,baseline,options,output_profile=None):
    output_profile=output_profile or MotionCostProfile()
    key=(tuple(reference),repr(options),tuple((p.kind.value,tuple(p.points),p.aux_point,p.center,p.radius,p.ccw,p.max_error) for p in baseline))
    key+=(output_profile,)
    if key in _FIT_CACHE:
        value=_FIT_CACHE.pop(key);_FIT_CACHE[key]=value
        return deepcopy(value)
    value=_choose_fit(reference,baseline,options,output_profile)
    _FIT_CACHE[key]=deepcopy(value)
    if len(_FIT_CACHE)>1024:_FIT_CACHE.popitem(last=False)
    return value
