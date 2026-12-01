"""Approved region replacement independent of desktop UI."""
FONT_REPLACEMENT_LAYER = "font replacement"


def render_vector_text_source(contours, max_side=2400, padding=24):
    """Rasterize imported mm geometry for OCR, retaining a pixel-to-mm map.

    Closed boundaries use even/odd filling per color so glyph counters stay
    empty. Open paths are stroked. This preview never replaces source geometry.
    """
    import math
    from PIL import Image, ImageChops, ImageDraw
    import vector_io
    contours = [c for c in contours if len(c) >= 2]
    if not contours:
        raise ValueError("Import vector paths before reading text")
    x0, y0, x1, y1 = vector_io.bounds_of(contours)
    span = max(x1-x0, y1-y0)
    if not math.isfinite(span) or span <= 0:
        raise ValueError("Vector artwork has no visible extent")
    scale = (max_side-2*padding)/span
    size = (max(1, math.ceil((x1-x0)*scale)+2*padding),
            max(1, math.ceil((y1-y0)*scale)+2*padding))
    transform = (1/scale, -1/scale, x0-padding/scale, y1+padding/scale)
    image = Image.new("RGB", size, "white")
    groups = {}
    for contour in contours:
        color = getattr(contour, "color", "") or "#000000"
        groups.setdefault(color, []).append(contour)
    for color, paths in groups.items():
        mask = Image.new("1", size)
        opened = []
        for contour in paths:
            points = [vector_io.world_to_pixel(transform, *p) for p in contour]
            if len(points) > 3 and math.dist(contour[0], contour[-1]) < 1e-7:
                part = Image.new("1", size)
                ImageDraw.Draw(part).polygon(points, fill=1)
                mask = ImageChops.logical_xor(mask, part)
            else:
                opened.append(points)
        draw = ImageDraw.Draw(mask)
        for points in opened:
            draw.line(points, fill=1, width=2)
        image.paste(color, mask=mask)
    return image, transform


def apply_overrides(contours,transform,overrides):
    from color_trace import ColoredContour
    import vector_io
    if not overrides:return contours
    if not transform:raise ValueError('Artwork registration required for font replacement')
    out=list(contours)
    for item in overrides:
        x0,y0,x1,y1=item['region'];kept=[]
        boxes=item.get("glyph_boxes",[])
        matched=set()
        for contour in out:
            pixels=[vector_io.world_to_pixel(transform,x,y) for x,y in contour]
            bx0=min(p[0] for p in pixels);bx1=max(p[0] for p in pixels);by0=min(p[1] for p in pixels);by1=max(p[1] for p in pixels)
            inside=bx0>=x0 and bx1<=x1 and by0>=y0 and by1<=y1
            if boxes:
                contained=[i for i,(a,b,c,d) in enumerate(boxes)
                           if bx0>=a and by0>=b and bx1<=c and by1<=d]
                if contained:matched.update(contained)
                else:kept.append(contour)
                continue
            overlap=bx1>x0 and bx0<x1 and by1>y0 and by0<y1
            if overlap and not inside:raise ValueError('Region crosses a contour. Select a larger isolated text region.')
            if not inside:kept.append(contour)
        if boxes and len(matched)!=len(boxes):
            raise ValueError(f"Only {len(matched)} of {len(boxes)} detected letters align with imported contours.")
        kept.extend(ColoredContour([vector_io.pixel_to_world(transform,x,y) for x,y in loop],item['color'],FONT_REPLACEMENT_LAYER) for loop in item['loops'])
        out=kept
    return out

def source_letter_frames(text,contours,transform,region,line):
    """Pair source contours with characters and estimate their local reading axes."""
    import math
    import numpy as np
    import vector_io
    chars=[char for char in text if not char.isspace()]
    boxes=line["glyph_boxes"] if line else [region]
    groups=[[] for _ in boxes]
    for contour in contours:
        points=np.array([vector_io.world_to_pixel(transform,*point) for point in contour])
        lo=points.min(axis=0)
        hi=points.max(axis=0)
        if hi[0]-lo[0]<1e-6 or hi[1]-lo[1]<1e-6:continue
        for group,(left,top,right,bottom) in zip(groups,boxes):
            if left<=lo[0] and top<=lo[1] and hi[0]<=right and hi[1]<=bottom:
                group.append(points)
                break
    if line is None:
        # Overlapping horizontal extents join counters and dots to their letter.
        paths=sorted((p for p in groups[0] if not (len(chars)>1 and
                     np.ptp(p[:,0])>.65*(region[2]-region[0]) and
                     np.ptp(p[:,1])*9<np.ptp(p[:,0]))),key=lambda p:p[:,0].min())
        groups=[]
        right=-math.inf
        for points in paths:
            left=points[:,0].min()
            if left>=right:
                groups.append([])
            groups[-1].append(points)
            right=max(right,points[:,0].max())
    elif line.get("flipped"):
        groups.reverse()
    if len(groups)!=len(chars) or not all(groups):return []
    frames=[]
    slope=straight_banner_slope(line)
    for char,group in zip(chars,groups):
        source=np.concatenate(group)
        lo,hi=source.min(axis=0),source.max(axis=0)
        cx,cy=(lo+hi)/2
        angle=0.
        if slope is not None:
            angle=math.atan(slope)
        elif line and "ring" in line:
            ox,oy,rx,ry,*_=line["ring"]
            theta=math.atan2((cx-ox)/rx,-(cy-oy)/ry)
            angle=math.atan2(ry*math.sin(theta),rx*math.cos(theta))
            if line["flipped"]:angle+=math.pi
        elif line and "baseline" in line:
            _,center,a,b,_=line["baseline"]
            angle=math.atan(2*a*(cx-center)+b)
        rotation=np.array([[math.cos(angle),-math.sin(angle)],[math.sin(angle),math.cos(angle)]])
        frames.append((char,group,rotation))
    return frames


def straight_banner_slope(line):
    """Return the common slope if the detected bow is small relative to a letter."""
    import numpy as np
    if line is None:return 0.
    if "baseline" not in line:return None
    _,center,a,b,_=line["baseline"]
    boxes=np.asarray(line["glyph_boxes"])
    xs=(boxes[:,0]+boxes[:,2])/2
    if abs(a)*np.ptp(xs)**2/4>.06*np.median(boxes[:,3]-boxes[:,1]):return None
    return 2*a*((xs.min()+xs.max())/2-center)+b


def fit_source_letters(text, font_path, contours, transform, region, line, tolerance_px, bold=False, italic=False):
    import numpy as np
    from font_rebuild import outlines
    from outline_score import sample_exteriors,rigid_pose
    frames=source_letter_frames(text,contours,transform,region,line)
    if not frames:return []
    slope=straight_banner_slope(line)
    straight=slope is not None
    common_rotation=np.eye(2)
    if straight:
        common_rotation=np.array([[1.,-slope],[slope,1.]])/np.hypot(1.,slope)
    canonical={}
    parts=[]
    scale_ratios=[]
    for char,group,rotation in frames:
        if straight:rotation=common_rotation
        upright=np.concatenate(group)@rotation
        if char not in canonical:
            canonical[char]=[np.asarray(loop) for loop in outlines(char,font_path,0,None,
                tolerance_px=min(tolerance_px,.05),bold=bold,italic=italic,em_px=160,baseline_origin=straight)]
        glyph=canonical[char]
        natural=np.ptp(np.concatenate(glyph),axis=0)
        scale_ratios.append(np.linalg.norm(np.ptp(upright,axis=0))/np.linalg.norm(natural))
        parts.append((glyph,group,rotation))
    # A single isotropic scale preserves the typeface's relative widths and heights.
    series_scale=float(np.median(scale_ratios))
    if straight:
        from scipy.spatial import cKDTree
        pairs=[(sample_exteriors(glyph)*series_scale,sample_exteriors(group)@common_rotation)
               for glyph,group,_ in parts]
        # Font coordinates retain natural descenders and capital/lowercase heights.
        baseline=np.median([source.mean(axis=0)[1]-model.mean(axis=0)[1] for model,source in pairs])
        fitted=[]
        for (glyph,_,_),(model,source) in zip(parts,pairs):
            offset=source[:,0].mean()-model[:,0].mean()
            tree=cKDTree(source)
            for _ in range(12):
                posed=model+[offset,baseline]
                forward=tree.query(posed)[1]
                backward=cKDTree(posed).query(source)[1]
                updated=np.mean(np.r_[source[forward,0]-model[:,0],source[:,0]-model[backward,0]])
                step=abs(updated-offset)
                offset=updated
                if step<.01:break
            fitted.append([((loop*series_scale+[offset,baseline])@common_rotation.T).tolist()
                           for loop in glyph])
        return fitted
    fitted=[]
    for glyph,group,rotation in parts:
        source_edge=sample_exteriors(group)
        glyph_edge=sample_exteriors(glyph)*series_scale
        rotation,shift=rigid_pose(glyph_edge,source_edge,rotation)
        fitted.append([(loop*series_scale@rotation.T+shift).tolist() for loop in glyph])
    return fitted

def decorate_letters(groups,underline,strike):
    """Connect decoration strokes along the positioned lettering baseline."""
    import numpy as np
    from shapely.geometry import Polygon, LineString
    from shapely.ops import unary_union
    shapes=[]
    clouds=[np.concatenate(group) for group in groups]
    centers=np.asarray([(p.min(axis=0)+p.max(axis=0))/2 for p in clouds])
    lower=[]; middle=[]; sizes=[]
    for i,(cloud,group) in enumerate(zip(clouds,groups)):
        tangent=centers[min(i+1,len(groups)-1)]-centers[max(i-1,0)]
        length=np.linalg.norm(tangent)
        tangent=tangent/length if length else np.array([1.,0.])
        normal=np.array([-tangent[1],tangent[0]])
        relative=cloud-centers[i]
        height=np.ptp(relative@normal)
        sizes.append(height)
        for points,offset in ((lower,(relative@normal).max()+.12*height),(middle,0)):
            anchor=centers[i]+normal*offset
            if i==0:points.append(anchor+tangent*(relative@tangent).min())
            points.append(anchor)
            if i==len(groups)-1:points.append(anchor+tangent*(relative@tangent).max())
        shape=Polygon()
        for loop in group:shape=shape.symmetric_difference(Polygon(loop).buffer(0))
        shapes.append(shape)
    for enabled,points in ((underline,lower),(strike,middle)):
        if enabled:shapes.append(LineString(points).buffer(.032*np.median(sizes),cap_style=2))
    merged=unary_union(shapes)
    return [list(ring.coords) for p in getattr(merged,"geoms",[merged]) for ring in (p.exterior,*p.interiors)]

def layout_source_letters(text,font_path,tracking,box,line,bend,tolerance_px,bold,italic):
    """Typeset unmatched text at one scale; map only its anchors onto a curve."""
    import math
    import numpy as np
    from fontTools.ttLib import TTFont
    from fontTools.pens.boundsPen import BoundsPen
    from font_rebuild import outlines
    from ring_text import ring_xy
    from banner_text import banner_xy

    placed=[]
    advance=0.
    with TTFont(font_path) as font:
        glyphs=font.getGlyphSet()
        cmap=font.getBestCmap()
        unit=160/font["head"].unitsPerEm
        for ch in text:
            name=cmap[ord(ch)]
            pen=BoundsPen(glyphs)
            glyphs[name].draw(pen)
            if pen.bounds:
                left,_,_,top=pen.bounds
                loops=outlines(ch,font_path,0,None,tolerance_px=min(tolerance_px,.05),
                               em_px=160,bold=bold,italic=italic)
                placed.append([np.asarray(loop)+[advance+left*unit,-top*unit] for loop in loops])
            advance+=font["hmtx"][name][0]*unit+tracking
    if not placed:raise ValueError("No visible letters")
    def rotate(angle):
        return np.array([[math.cos(angle),-math.sin(angle)],[math.sin(angle),math.cos(angle)]])
    if bend:
        sweep=math.radians(bend)
        radius=advance/sweep
        for i,group in enumerate(placed):
            points=np.concatenate(group)
            x=(points[:,0].min()+points[:,0].max())/2
            theta=(x/advance-.5)*sweep
            origin=np.array([radius*math.sin(theta),radius*(1-math.cos(theta))])
            placed[i]=[(p-[x,0])@rotate(theta).T+origin for p in group]
    points=np.concatenate([p for group in placed for p in group])
    lo,hi=points.min(axis=0),points.max(axis=0)
    target_lo,target_hi=np.array(box[:2]),np.array(box[2:])
    scale=min((target_hi-target_lo)/(hi-lo))
    shift=(target_lo+target_hi-scale*(lo+hi))/2
    placed=[[p*scale+shift for p in group] for group in placed]
    if line:
        slope=straight_banner_slope(line)
        if slope is not None:
            start,center,a,b,c=line["baseline"]
            mid=start+line["strip_size"][0]/2
            height=a*(mid-center)**2+b*(mid-center)+c
            line=dict(line,baseline=(start,mid,0.,slope,height))
        def project(x,y):
            if "baseline" in line:return np.array(banner_xy(line,x,y))
            if line.get("flipped"):x,y=line["strip_size"][0]-1-x,line["strip_size"][1]-1-y
            return np.array(ring_xy(line["ring"],x,y))
        poses=[]
        for group in placed:
            points=np.concatenate(group)
            center=(points.min(axis=0)+points.max(axis=0))/2
            origin=project(*center)
            tangent=project(*(center+[.5,0]))-project(*(center-[.5,0]))
            normal=project(*(center+[0,.5]))-project(*(center-[0,.5]))
            poses.append((center,origin,rotate(math.atan2(tangent[1],tangent[0])),np.linalg.norm(normal)))
        common_scale=np.median([pose[3] for pose in poses])
        placed=[[(p-center)@rotation.T*common_scale+origin for p in group]
                for group,(center,origin,rotation,_) in zip(placed,poses)]
    return [[p.tolist() for p in group] for group in placed]

def rank_positioned_fonts(candidates,text,contours,transform,region,line):
    """Compare shortlisted faces on the same registered source lettering."""
    from outline_score import registered_outline_score
    import vector_io
    boxes=line["glyph_boxes"] if line else [region]
    selected=[]
    pixels=[]
    for contour in contours:
        points=[vector_io.world_to_pixel(transform,*point) for point in contour]
        xs,ys=zip(*points)
        l,t,r,b=min(xs),min(ys),max(xs),max(ys)
        if any(a<=l and y<=t and r<=c and b<=d for a,y,c,d in boxes):
            selected.append(contour)
            pixels.append(points)
    heights=sorted(d-b for a,b,c,d in boxes)
    for candidate in candidates:
        groups=fit_source_letters(text,candidate["font"],selected,transform,region,line,.15,
                                  candidate["bold"],candidate["italic"])
        if not groups:return candidates
        loops=(decorate_letters(groups,True,False) if candidate["underline"] else
               [loop for group in groups for loop in group])
        candidate["placement_score"]=registered_outline_score(pixels,loops,heights[len(heights)//2])
    return sorted(candidates,key=lambda c:(-c.get("shape_score",c["placement_score"]),-c["placement_score"]))

# Geometry arrays are replaced as a unit; snapshots share immutable point and primitive lists.
_OCR_STATE=("raw_contours","contour_fit_contours","contour_fit_report","contour_fit_ready",
            "contour_infos","geo_report","geometry_fit_ready","enabled","contour_enabled_by_id",
            "contour_order_ids","reversed_contour_ids")


def commit_direct_text(app,proposal,preview):
    from dataclasses import replace
    from geometry_engine import GeometryEngine,GeometryReport
    from workflow_options import IMAGE,HIGH_VECTOR,direct_vector_geometry,image_geometry_with_text
    from motion_cost import MotionCostProfile
    raw=app.raw_contours
    result=app.result
    old_result,old_raw,old_profile,letters=preview
    profile=MotionCostProfile.from_controller(app.machine.controller)
    if result is not old_result or raw is not old_raw or profile!=old_profile or app.processing_pending:
        raise ValueError("Artwork or controller settings changed. Preview the lettering again.")
    proposals=proposal if isinstance(proposal,list) else [proposal]
    removed=set()
    additions=[]
    colors=[]
    for item in proposals:
        updated=apply_overrides(raw,result.pixel_transform,[item])
        n=len(item["loops"])
        remaining={id(c) for c in updated[:-n]}
        hit={id(c) for c in raw if id(c) not in remaining}
        if removed & hit:raise ValueError("Selected text lines overlap. Choose separate lines before approving.")
        removed.update(hit)
        additions.extend(updated[-n:])
        colors.extend([item["color"]]*n)
    replaced=[c for c in raw if id(c) not in removed]+additions
    kept_count=len(replaced)-len(letters)
    retained={id(c) for c in replaced[:kept_count]}
    keep=[i for i,c in enumerate(raw) if id(c) in retained]
    snapshot={key:getattr(app,key) for key in _OCR_STATE}
    processed=app.contour_fit_contours if app.contour_fit_ready else raw
    kept_inputs=[processed[i] for i in keep]
    image=app.workflow.get()==IMAGE
    contour_report=dict(app.contour_fit_report)
    if image and not app.contour_fit_ready:
        from contour_fit import fit_image_contours
        shift=app.cfg["image.contour_fit_shift_mm"] if app.cfg["image.contour_fit_enabled"] else 0.
        kept_inputs,contour_report=app._artwork_task("Fitting remaining contours","Preparing previously unfitted image contours.",
            fit_image_contours,kept_inputs,shift,app.cfg["image.contour_fit_window_mm"])
    elif image:
        new_index={old+1:i+1 for i,old in enumerate(keep)}
        details=[dict(d,contour_index=new_index[d["contour_index"]]) for d in contour_report.get("fallback_details",[])
                 if d["contour_index"] in new_index]
        contour_report.update(fallback_details=details,fallback_contours=len(details))
    if app.geometry_fit_ready:
        # Match to the exact geometry input, including raster cleanup and dropped specks.
        # Iterating in canonical ID order also handles operator reordering and duplicate paths.
        from collections import defaultdict,deque
        keys=defaultdict(deque)
        for i,c in enumerate(processed):
            keys[(tuple(c),getattr(c,"color",""),getattr(c,"layer",""))].append(i)
        ids=set()
        for ci in sorted(app.contour_infos,key=lambda c:c.index):
            indices=keys[(tuple(ci.imported_points),ci.color,ci.layer)]
            if not indices:raise ValueError("Source contours changed. Refresh geometry before approving.")
            if id(raw[indices.popleft()]) in retained:ids.add(ci.index)
        survivors=[ci for ci in app.contour_infos if ci.index in ids]
    elif kept_inputs and app.workflow.get()==HIGH_VECTOR:
        survivors,_=app._artwork_task("Fitting remaining geometry","Preparing previously unfitted vectors.",
                                      direct_vector_geometry,kept_inputs,profile)
    elif kept_inputs:
        options=app._shared_geometry_options()
        if image:
            options.edge_noise_enabled=False
            options.contour_fit_applied=True
        survivors,_=app._artwork_task("Fitting remaining geometry","Preparing previously unfitted contours.",
                                      image_geometry_with_text,kept_inputs,options,profile)
    else:survivors=[]
    remap={old:i for i,old in enumerate(sorted(ci.index for ci in survivors),1)}
    infos=[replace(ci,index=remap[ci.index]) for ci in survivors]
    infos.extend(replace(ci,index=len(survivors)+i,color=color) for i,(ci,color) in enumerate(zip(letters,colors),1))
    enabled=[app.contour_enabled_by_id.get(ci.index,True) for ci in survivors]+[True]*len(letters)
    report=GeometryReport(input_contours=len(replaced),output_contours=len(infos),input_points=sum(map(len,replaced)),
                          output_points=sum(len(ci.points) for ci in infos),closed_loops=sum(ci.closed for ci in infos),
                          corners_protected=sum(len(ci.corner_points) for ci in infos))
    GeometryEngine._collect_segment_stats(infos,report)
    import json
    marker_rules=app._marker_rules()
    old_rules=app.cfg["toolpath.marker_compensation_rules"]
    marker_rules["contours"]={str(new):marker_rules["contours"][str(old)] for old,new in remap.items()
                              if str(old) in marker_rules["contours"]}
    app.cfg["toolpath.marker_compensation_rules"]=json.dumps(marker_rules,sort_keys=True)
    app.raw_contours=replaced
    app.contour_infos=infos
    app.geo_report=report
    app.geometry_fit_ready=True
    if image:
        app.contour_fit_ready=True
        app.contour_fit_contours=kept_inputs+replaced[kept_count:]
        contour_report.update(input_points=report.input_points,output_points=sum(map(len,app.contour_fit_contours)))
        app.contour_fit_report=contour_report
    app.enabled=enabled
    app.contour_order_ids=[ci.index for ci in infos]
    app.contour_enabled_by_id=dict(zip(app.contour_order_ids,enabled))
    app.reversed_contour_ids={remap[i] for i in app.reversed_contour_ids if i in remap}
    app.text_overrides.extend(proposals)
    history=getattr(app,"_ocr_geometry_history",[])
    if history and (history[-1][1] is not raw or history[-1][2] is not snapshot["contour_infos"]):
        history=[]
    history.append((proposals,replaced,infos,snapshot,old_rules))
    app._ocr_geometry_history=history
    refresh_text_geometry(app)


def undo_direct_text(app,count):
    history=getattr(app,"_ocr_geometry_history",[])
    if not history or not count:return False
    entries=history[-1:] if count==1 else history[:]
    items=[item for entry in entries for item in entry[0]]
    if count!=1 and len(items)!=count:return False
    count=len(items)
    if (entries[-1][1] is not app.raw_contours or entries[-1][2] is not app.contour_infos or
            any(a is not b for a,b in zip(items,app.text_overrides[-count:]))):
        return False
    for key,value in entries[0][3].items():setattr(app,key,value)
    app.cfg["toolpath.marker_compensation_rules"]=entries[0][4]
    del app.text_overrides[-count:]
    del history[-len(entries):]
    refresh_text_geometry(app)
    return True


def refresh_text_geometry(app):
    app.result.contours=app.raw_contours
    app.result.native_paths=[c.native_path for c in app.raw_contours if getattr(c,"native_path",None) is not None]
    app.result.raw_point_count=sum(map(len,app.raw_contours))
    app.artwork_approved=False
    app.deviation_overlay=None
    app._overlay_cache=None
    app.selected=None
    app._invalidate_from(1)
    app._refresh_color_layer_selector()
    app._refresh_tree(preserve_selection=False)
    app.lbl_geo1.configure(text=f"{len(app.raw_contours)} contours, {app.result.raw_point_count:,} source points.")
    app.lbl_geo_detail.configure(text="")
    app.lbl_preview_state.configure(text="Geometry current" if app.geometry_fit_ready else "Source geometry")
    app.diagnostics.delete("1.0","end")
    app.diagnostics.insert("end",f"{len(app.text_overrides)} approved OCR regions. {len(app.contour_infos)} fitted contours.")
    app.geometry_preview_mode.set("fitted" if app.geometry_fit_ready else "raw")
    app._sync_source_actions()
