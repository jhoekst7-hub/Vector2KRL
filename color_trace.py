"""Flat-color subpixel tracing; compatible read_color_image API."""
class ColoredContour(list):
    def __init__(self,points,color='',layer='',native_path=None,trace_mode='boundary'):
        super().__init__(points);self.color=color;self.layer=layer
        self.trace_mode=trace_mode
        # Optional exact source-curve provenance; geometry fitting also keeps
        # the sampled point list for the existing contour pipeline.
        self.native_path=native_path


def _palette_centers(rgb,alpha,settings):
    import numpy as np
    valid=alpha>=128
    if not valid.any():raise ValueError('No opaque artwork')
    bins=(rgb//16).astype(np.int32)
    codes=bins[:,:,0]*256+bins[:,:,1]*16+bins[:,:,2]
    keys,counts=np.unique(codes[valid],return_counts=True);centers=[]
    for j in np.argsort(-counts):
        if counts[j]<max(8,valid.sum()*getattr(settings,'image_min_color_percent',1.5)/100):continue
        color=np.median(rgb[valid&(codes==keys[j])],axis=0)
        if not centers or min(np.linalg.norm(color-c) for c in centers)>45:centers.append(color)
        if len(centers)>=getattr(settings,'image_palette_colors',8):break
    if not centers:raise ValueError('No palette colors; lower minimum coverage')
    return np.asarray(centers)


def _palette_labels(rgb,alpha,settings,centers=None):
    import numpy as np
    valid=alpha>=128
    if not valid.any():raise ValueError('No opaque artwork')
    if centers is None:centers=_palette_centers(rgb,alpha,settings)
    else:centers=np.asarray(centers)
    labels=np.full(valid.shape,-1,dtype=np.int16)
    for y in range(0,rgb.shape[0],128):
        labels[y:y+128]=np.argmin(np.sum(
            (rgb[y:y+128,:,None,:].astype(float)-centers[None,None,:,:])**2,
            axis=-1),axis=-1)
    labels[~valid]=-1
    return valid,centers,labels


def _edge_background_mask(labels,valid):
    """Find palette regions connected to the image edge, including checkerboards."""
    import numpy as np
    from scipy import ndimage
    border=np.concatenate((labels[0,:],labels[-1,:],labels[:,0],labels[:,-1]))
    border=border[border>=0]
    if not len(border):return np.zeros(labels.shape,dtype=bool),[]
    values,counts=np.unique(border,return_counts=True)
    threshold=max(8,int(np.ceil(len(border)*.01)))
    background_colors=values[counts>=threshold]
    if not len(background_colors):background_colors=values[[int(np.argmax(counts))]]
    candidates=np.isin(labels,background_colors)&valid
    cross=np.array([[0,1,0],[1,1,1],[0,1,0]],dtype=bool)
    components,_=ndimage.label(candidates,structure=cross)
    edge_components=np.unique(np.concatenate((components[0,:],components[-1,:],
                                               components[:,0],components[:,-1])))
    edge_components=edge_components[edge_components>0]
    if not len(edge_components):return np.zeros(labels.shape,dtype=bool),[]
    return np.isin(components,edge_components)&candidates,background_colors.tolist()


def _include_color_set(settings):
    raw=str(getattr(settings,'image_include_colors','') or '').strip()
    return {value.strip().lower() for value in raw.split(',') if value.strip()}


def _layer_trace_modes(settings):
    import json
    raw=getattr(settings,'image_layer_trace_modes','{}') or '{}'
    try:
        modes=json.loads(raw) if isinstance(raw,str) else raw
    except (TypeError,ValueError):
        return {}
    if not isinstance(modes,dict):return {}
    return {str(color).lower():str(mode).strip().lower()
            for color,mode in modes.items()}


def _color_hex(color):
    return '#'+''.join(f'{int(v):02x}' for v in color)


def _deduplicate_shared_boundaries(contours, tolerance_px=0.95, *,
                                  labels=None, label_ids=None):
    """Remove overlapping color interfaces despite different subpixel samples.

    Per-color coverage can place the same interface a fraction of a pixel apart
    and subdivide it differently. Compare near-parallel segment overlap within
    a pixel-space tolerance, keep the first layer's copy, and split the later
    contour around removed portions.
    """
    import math
    from collections import defaultdict
    import numpy as np

    tolerance=max(float(tolerance_px),1e-6)
    cell=tolerance
    cos_limit=math.cos(math.radians(35.0))
    seen=[]
    buckets=defaultdict(list)
    result=[]
    removed=0

    def cells_for(a,b,pad=tolerance):
        x0=math.floor((min(a[0],b[0])-pad)/cell)
        x1=math.floor((max(a[0],b[0])+pad)/cell)
        y0=math.floor((min(a[1],b[1])-pad)/cell)
        y1=math.floor((max(a[1],b[1])+pad)/cell)
        if (x1-x0+1)*(y1-y0+1)>256:
            return None
        return [(x,y) for x in range(x0,x1+1) for y in range(y0,y1+1)]

    def add_seen(a,b,color,trace_mode):
        record=(a,b,color,trace_mode)
        index=len(seen);seen.append(record)
        keys=cells_for(a,b)
        if keys is None:
            buckets[None].append(index)
        else:
            for key in keys:buckets[key].append(index)

    def overlap_interval(a,b,other_a,other_b):
        dx=b[0]-a[0];dy=b[1]-a[1]
        length=math.hypot(dx,dy)
        odx=other_b[0]-other_a[0];ody=other_b[1]-other_a[1]
        other_length=math.hypot(odx,ody)
        if length<=1e-9 or other_length<=1e-9:return None
        ux,uy=dx/length,dy/length
        if abs(ux*odx/other_length+uy*ody/other_length)<cos_limit:
            return None
        def perpendicular(point):
            return abs((point[0]-a[0])*(-uy)+(point[1]-a[1])*ux)
        if max(perpendicular(other_a),perpendicular(other_b))>tolerance:
            return None
        t0=((other_a[0]-a[0])*ux+(other_a[1]-a[1])*uy)/length
        t1=((other_b[0]-a[0])*ux+(other_b[1]-a[1])*uy)/length
        low=max(0.0,min(t0,t1));high=min(1.0,max(t0,t1))
        overlap=max(0.0,high-low)*length
        if overlap < 0.3*min(length,other_length):return None
        return (low,high) if high-low>1e-6 else None

    def is_shared_color_interface(midpoint,ux,uy,color_a,color_b):
        """Confirm that the source pixels on both sides belong to these layers."""
        if labels is None or not label_ids:
            return True
        ida=label_ids.get(str(color_a).lower())
        idb=label_ids.get(str(color_b).lower())
        if ida is None or idb is None or ida==idb:
            return False
        # find_contours ran on a two-pixel padded coverage map, so subtract
        # that pad to address the original source label image.
        px,py=midpoint[0]-2.0,midpoint[1]-2.0
        nx,ny=-uy,ux
        height,width=labels.shape
        for distance in (0.5,0.9,1.3,1.7):
            ax=int(round(py+ny*distance));ay=int(round(px+nx*distance))
            bx=int(round(py-ny*distance));by=int(round(px-nx*distance))
            if (0<=ax<height and 0<=ay<width and
                    0<=bx<height and 0<=by<width):
                if ((int(labels[ax,ay])==ida and int(labels[bx,by])==idb) or
                        (int(labels[ax,ay])==idb and int(labels[bx,by])==ida)):
                    return True
        return False

    def flush(chain,color,layer):
        if len(chain)>=2:
            result.append(ColoredContour(chain.copy(),color,layer))
        chain.clear()

    for contour in contours:
        points=np.asarray(contour,dtype=float)
        if len(points)<2:continue
        edge_count=len(points)-1
        any_removed=False
        chain=[]
        for edge_index in range(edge_count):
            a=tuple(map(float,points[edge_index]))
            b=tuple(map(float,points[edge_index+1]))
            dx=b[0]-a[0];dy=b[1]-a[1];length=math.hypot(dx,dy)
            if length<=1e-9:continue
            keys=cells_for(a,b)
            candidates=set(buckets.get(None,()))
            if keys is None:
                candidates.update(range(len(seen)))
            else:
                for key in keys:candidates.update(buckets.get(key,()))
            intervals=[]
            for index in candidates:
                old_a,old_b,owner,owner_mode=seen[index]
                if (owner==contour.color or owner_mode!="boundary" or
                        getattr(contour,"trace_mode","boundary")!="boundary"):
                    continue
                interval=overlap_interval(a,b,old_a,old_b)
                if interval:
                    middle=(interval[0]+interval[1])*0.5
                    midpoint=(a[0]+dx*middle,a[1]+dy*middle)
                    if is_shared_color_interface(
                            midpoint,dx/length,dy/length,
                            contour.color,owner):
                        intervals.append(interval)
            intervals.sort()
            merged=[]
            for low,high in intervals:
                # Independent subpixel samples rarely meet at identical
                # parameters. Tiny uncovered intervals are sampling slivers,
                # not new drawing strokes. Use the same pixel-space tolerance
                # as the interface match, after source-label confirmation.
                if merged and (low-merged[-1][1])*length<=tolerance:
                    merged[-1]=(merged[-1][0],max(merged[-1][1],high))
                else:merged.append((low,high))
            if merged:
                if merged[0][0]*length<=tolerance:
                    merged[0]=(0.0,merged[0][1])
                if (1.0-merged[-1][1])*length<=tolerance:
                    merged[-1]=(merged[-1][0],1.0)
            parts=[];cursor=0.0
            for low,high in merged:
                if low>cursor+1e-6:parts.append((cursor,low))
                cursor=max(cursor,high)
            if cursor<1.0-1e-6:parts.append((cursor,1.0))
            if merged:
                any_removed=True
                removed+=1
            if not parts:
                flush(chain,contour.color,contour.layer)
                continue
            for part_index,(low,high) in enumerate(parts):
                start=(a[0]+dx*low,a[1]+dy*low)
                end=(a[0]+dx*high,a[1]+dy*high)
                if low>1e-6:flush(chain,contour.color,contour.layer)
                if chain and math.dist(chain[-1],start)>tolerance:
                    flush(chain,contour.color,contour.layer)
                if not chain:chain.append(start)
                chain.append(end)
                if high<1.0-1e-6:flush(chain,contour.color,contour.layer)
            for low,high in parts:
                add_seen((a[0]+dx*low,a[1]+dy*low),
                         (a[0]+dx*high,a[1]+dy*high),contour.color,
                         getattr(contour,"trace_mode","boundary"))
        flush(chain,contour.color,contour.layer)
        if not any_removed and result and result[-1].color==contour.color:
            # The segmented path above is geometrically identical; retain the
            # original contour object (and any future provenance metadata).
            result[-1]=contour
    return result,removed


def detect_color_layers(image,settings):
    """Return detected source palette colors and visible pixel counts without tracing."""
    import numpy as np
    if image.width*image.height>16000000:
        raise ValueError('Image exceeds pixel limit')
    pixels=np.asarray(image.convert('RGBA'))
    valid,centers,labels=_palette_labels(pixels[:,:,:3],pixels[:,:,3],settings)
    background_mask=np.zeros(valid.shape,dtype=bool)
    if (getattr(settings,'image_background','Auto')=='Auto' and
            np.mean(~valid)<.01):
        background_mask,_=_edge_background_mask(labels,valid)
    total=max(1,int((valid&~background_mask).sum()))
    layers=[]
    for index,color in enumerate(centers):
        count=int(((labels==index)&valid&~background_mask).sum())
        if count:
            layers.append({'color':_color_hex(color),'pixels':count,
                           'coverage':100.0*count/total})
    return layers


def transparent_preview(image,settings):
    """Preview selected raster colors with Auto edge background transparent."""
    if getattr(settings,'image_mode','Color layers') not in (
            'Color layers','Color centerlines'):
        return image
    chosen=_include_color_set(settings)
    auto_background=getattr(settings,'image_background','Auto')=='Auto'
    if not auto_background and not chosen:
        return image
    import numpy as np
    from PIL import Image
    source=image.convert('RGBA')
    sample=source.copy()
    sample.thumbnail((960,960),Image.Resampling.BILINEAR)
    source_pixels=np.asarray(source)
    pixels=np.asarray(sample)
    opaque=pixels[:,:,3]>=128
    if not opaque.any():return source
    try:
        centers=_palette_centers(
            source_pixels[:,:,:3],source_pixels[:,:,3],settings)
        valid,centers,labels=_palette_labels(
            pixels[:,:,:3],pixels[:,:,3],settings,centers=centers)
    except (ImportError,ValueError):
        return source
    mask=np.zeros(valid.shape,dtype=bool)
    try:
        if auto_background and np.mean(~valid)<.01:
            mask,_=_edge_background_mask(labels,valid)
    except (ImportError,ValueError):
        return source
    if chosen:
        for index,color in enumerate(centers):
            if _color_hex(color) not in chosen:
                mask|=labels==index
    if not mask.any():return source
    mask_image=Image.fromarray(mask.astype(np.uint8)*255,mode='L')
    if mask_image.size!=source.size:
        mask_image=mask_image.resize(source.size,Image.Resampling.NEAREST)
    alpha=np.asarray(source.getchannel('A')).copy()
    alpha[np.asarray(mask_image)>0]=0
    source.putalpha(Image.fromarray(alpha,mode='L'))
    return source


def read_color_image(path,settings):
    import numpy as np
    from PIL import Image,ImageOps
    from skimage.measure import find_contours
    from scipy.ndimage import gaussian_filter
    from subpixel_edges import palette_coverage
    with Image.open(path) as src:
        if src.width*src.height>16000000:raise ValueError('Image exceeds pixel limit')
        image=ImageOps.exif_transpose(src).convert('RGBA')
    a=np.asarray(image);rgb=a[:,:,:3];alpha=a[:,:,3]
    valid,centers,labels=_palette_labels(rgb,alpha,settings)
    coverage_labels=labels.copy()
    background_mask=np.zeros(valid.shape,dtype=bool);background_colors=[]
    if getattr(settings,'image_background','Auto')=='Auto' and np.mean(~valid)<.01:
        background_mask,background_colors=_edge_background_mask(labels,valid)
        labels[background_mask]=-1
    # Register every selected layer to the same source-art frame. Using the
    # filtered contours here made color selection and per-layer centerlines
    # change the physical scale and placement of all remaining layers.
    width=float(getattr(settings,'image_width_mm',100.0))
    if not np.isfinite(width) or width<=0:
        raise ValueError('Invalid width')
    frame_rows,frame_cols=np.nonzero(labels>=0)
    if not len(frame_cols) or frame_cols.max()<=frame_cols.min():
        raise ValueError('Invalid raster artwork width')
    pixel_scale=width/float(frame_cols.max()-frame_cols.min()+1)
    frame_x0=float(frame_cols.min())+1.0
    frame_x1=float(frame_cols.max())+2.0
    frame_y0=float(frame_rows.min())+1.0
    frame_y1=float(frame_rows.max())+2.0
    cx,cy=(frame_x0+frame_x1)/2,(frame_y0+frame_y1)/2
    settings._raster_fit_bounds=(-width/2,
        pixel_scale*(frame_y0-cy),width/2,pixel_scale*(frame_y1-cy))
    settings._pixel_transform=(pixel_scale,pixel_scale,
        pixel_scale*(1.5-cx),pixel_scale*(1.5-cy))
    contours=[];dropped_small=0
    chosen=_include_color_set(settings)
    if getattr(settings,'image_mode','Color layers')=='Color centerlines':
        from centerline_trace import graph_paths
        from skimage.morphology import skeletonize
        spur_mm=float(getattr(settings,'image_centerline_min_spur_mm',0))
        if not np.isfinite(spur_mm) or spur_mm<0:
            raise ValueError('Centerline spur length must be finite and nonnegative')
        selected_layers=[]
        for i,color in enumerate(centers):
            hexcolor=_color_hex(color)
            if chosen and hexcolor not in chosen:
                continue
            if np.any(labels==i):selected_layers.append((i,hexcolor))
        if selected_layers:
            for index,hexcolor in selected_layers:
                skeleton=skeletonize(labels==index)
                for path_points in graph_paths(skeleton,spur_mm/pixel_scale):
                    contours.append(ColoredContour(
                        [(float(x),float(y)) for x,y in path_points],
                        hexcolor,hexcolor,trace_mode='centerline'))
    else:
        blur=float(getattr(settings,'image_blur_px',1.0))
        if not np.isfinite(blur) or not 0<=blur<=5:
            raise ValueError('Image noise blur must be finite and between 0 and 5 pixels')
        # Keep enough neighboring pixels around every color region for the
        # Gaussian filter. Matching shared interfaces depends on both colors
        # seeing the same source pixels at their boundary.
        halo=max(3,int(np.ceil(4*blur))+2)
        layer_modes=_layer_trace_modes(settings)
        spur_mm=float(getattr(settings,'image_centerline_min_spur_mm',0.0))
        if not np.isfinite(spur_mm) or spur_mm<0:
            raise ValueError('Centerline spur length must be finite and nonnegative')
        for i,color in enumerate(centers):
            hexcolor=_color_hex(color)
            if chosen and hexcolor not in chosen:
                continue
            if layer_modes.get(hexcolor)=='centerline':
                from centerline_trace import graph_paths
                from skimage.morphology import skeletonize
                skeleton=skeletonize(labels==i)
                rows,cols=np.nonzero(skeleton)
                if len(cols)>1 and cols.max()>cols.min():
                    for path_points in graph_paths(skeleton,spur_mm/pixel_scale):
                        contours.append(ColoredContour(
                            [(float(x),float(y)) for x,y in path_points],
                            hexcolor,hexcolor,trace_mode='centerline'))
                continue
            # Most logo colors occupy only part of the canvas. Trace each layer in
            # its own bounding box, retaining a halo for mixed boundary pixels.
            rows,cols=np.nonzero(labels==i)
            if not len(rows):continue
            y0=max(0,int(rows.min())-halo);y1=min(image.height,int(rows.max())+halo+1)
            x0=max(0,int(cols.min())-halo);x1=min(image.width,int(cols.max())+halo+1)
            layer_rgb=rgb[y0:y1,x0:x1]
            layer_alpha=alpha[y0:y1,x0:x1].copy()
            layer_alpha[background_mask[y0:y1,x0:x1]]=0
            layer_labels=labels[y0:y1,x0:x1]
            local_coverage_labels=coverage_labels[y0:y1,x0:x1]
            amount=np.zeros(layer_labels.shape,float)
            for y in range(0,amount.shape[0],128):
                # Neighborhood palette selection needs a halo across chunks.
                top=max(0,y-3);bottom=min(amount.shape[0],y+128+3)
                coverage=palette_coverage(layer_rgb[top:bottom],layer_alpha[top:bottom],centers,i,local_coverage_labels[top:bottom])
                amount[y:y+128]=coverage[y-top:min(y+128,amount.shape[0])-top]
            # Alpha is already a subpixel coverage signal for transparent flat artwork.
            if np.mean(~valid)>.01:
                amount=np.where(layer_labels==i,layer_alpha/255,amount)
            amount=np.pad(amount,2)
            if blur:amount=gaussian_filter(amount,blur)
            for loop in find_contours(amount,.5):
                p=loop[:,::-1];area=abs(np.sum(p[:-1,0]*p[1:,1]-p[1:,0]*p[:-1,1]))/2
                if area>=3:contours.append(ColoredContour([(float(q[0])+x0,float(q[1])+y0) for q in p],hexcolor,hexcolor))
                else:dropped_small+=1
        layer_ids={_color_hex(color):index for index,color in enumerate(centers)}
        contours,shared_edges_removed=_deduplicate_shared_boundaries(
            contours,labels=labels,label_ids=layer_ids)
    if not contours:
        if _include_color_set(settings):
            raise ValueError('No traced foreground for the selected colors')
        raise ValueError('No traced foreground')
    out=[ColoredContour([(pixel_scale*(x-cx),pixel_scale*(y-cy)) for x,y in c],c.color,c.layer,
                         trace_mode=getattr(c,'trace_mode','boundary')) for c in contours]
    palette=['#'+''.join(f'{int(v):02x}' for v in c) for c in centers]
    if getattr(settings,'image_background','Auto')=='Keep all colors':
        background_status='kept all colors'
    elif background_mask.any():
        background_status=', '.join(palette[i] for i in background_colors)
    else:
        background_status='transparent / none'
    if getattr(settings,'image_mode','Color layers')=='Color centerlines':
        trace_note='Selected color regions are thinned to single-pixel centerlines; inspect branches and loops before generating motion.'
    else:
        trace_note='Raster artwork is approximated as vector boundaries; source pixels and color transitions are not preserved exactly.'
    warnings=[
        trace_note,
        f'Color quantization uses at most {len(centers)} palette colors; colors below {getattr(settings,"image_min_color_percent",1.5):g}% coverage or within the 45 RGB-distance merge threshold are assigned to a representative color.',
        'Detected palette: '+', '.join(palette),
        'Background: '+background_status]
    if background_mask.any():
        warnings.append('Auto-detected edge-connected background colors were excluded from imported geometry.')
    if chosen:
        warnings.append('Included raster colors: '+', '.join(sorted(chosen)))
    if getattr(settings,'image_mode','Color layers')=='Color layers' and shared_edges_removed:
        warnings.append(
            f'Removed {shared_edges_removed} duplicate shared color-boundary segment(s); '
            'review remaining joins at color junctions.')
    if dropped_small:
        warnings.append(f'Dropped {dropped_small} traced component(s) smaller than 3 pixel-square units.')
    return out,warnings
