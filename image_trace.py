"""Optional monochrome raster tracing. No robot or controller dependencies.
Smooth tracing is an approximation, not a metrology or collision-safety check.
"""
from dataclasses import dataclass
import math
from pathlib import Path

RASTER_EXTENSIONS = (".png", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff", ".webp")

@dataclass
class TraceOptions:
    width_mm: float = 100.0
    threshold: float = 128.0
    blur_px: float = 1.0
    smoothing_px: float = 0.20
    min_area_px: float = 3.0
    max_pixels: int = 16000000

def available():
    try:
        import PIL, numpy, scipy, skimage
        return True
    except ImportError:
        return False

def read_image(path, settings):
    """Raw subpixel outlines in mm. Shape smoothing belongs to GeometryEngine."""
    image_mode = getattr(settings, 'image_mode', 'Color layers')
    if image_mode in ('Color layers','Color centerlines'):
        from color_trace import read_color_image
        return read_color_image(path,settings)
    import numpy as np
    from PIL import Image, ImageOps
    from scipy.ndimage import gaussian_filter
    from skimage.measure import find_contours
    width=float(getattr(settings,"image_width_mm",100.0))
    threshold=float(getattr(settings,"image_threshold",128.0))
    blur=float(getattr(settings,"image_blur_px",1.0))
    if not math.isfinite(width) or width<=0 or not 0<threshold<255 or not 0<=blur<=5:
        raise ValueError("Invalid raster width, threshold or blur")
    with Image.open(path) as source:
        if source.width*source.height>16000000:
            raise ValueError("Image exceeds 16-million-pixel tracing limit")
        image=ImageOps.exif_transpose(source).convert("RGBA")
        white=Image.new("RGBA",image.size,"white");white.alpha_composite(image)
        a=np.pad(np.asarray(white.convert("L"),dtype=float),2,constant_values=255)
    if blur:a=gaussian_filter(a,blur)
    if image_mode == "Centerline":
        from centerline_trace import graph_paths
        from skimage.morphology import skeletonize
        skeleton = skeletonize(a < threshold)
        rows, cols = np.nonzero(skeleton)
        if not len(rows):
            raise ValueError("No centerline pixels found; adjust image threshold")
        x0, x1 = float(cols.min()), float(cols.max())
        y0, y1 = float(rows.min()), float(rows.max())
        if x1 <= x0:
            raise ValueError("Zero-width centerline artwork")
        k = width / (x1 - x0)
        min_spur_mm = float(getattr(settings, "image_centerline_min_spur_mm", 0.5))
        if not math.isfinite(min_spur_mm) or min_spur_mm < 0:
            raise ValueError("Centerline spur length must be finite and nonnegative")
        paths = graph_paths(skeleton, min_spur_mm / k)
        if not paths:
            raise ValueError("No centerline paths found; lower the spur-pruning length")
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        settings._pixel_transform = (k, k, k * (1.5 - cx), k * (1.5 - cy))
        contours = [[(k * (x - cx), k * (y - cy)) for x, y in path]
                    for path in paths]
        return contours, [
            "Centerline mode thins the thresholded foreground and walks its pixel graph.",
            (f"Pruned endpoint branches shorter than {min_spur_mm:g} mm."
             if min_spur_mm > 0 else "No endpoint-branch pruning was applied."),
            "Review branch and loop topology before generating robot motion.",
        ]
    contours=[];dropped=0
    for loop in find_contours(a,threshold):
        pts=loop[:,::-1]
        area=abs(np.sum(pts[:-1,0]*pts[1:,1]-pts[1:,0]*pts[:-1,1]))/2
        if len(pts)<5 or area<3:
            dropped+=1;continue
        contours.append([(float(x),float(y)) for x,y in pts])
    if not contours:raise ValueError("No dark outlines found; adjust image threshold")
    all_points=[p for c in contours for p in c]
    x0=min(p[0] for p in all_points);x1=max(p[0] for p in all_points)
    y0=min(p[1] for p in all_points);y1=max(p[1] for p in all_points)
    if x1<=x0:raise ValueError("Zero-width artwork")
    k=width/(x1-x0);cx=(x0+x1)/2;cy=(y0+y1)/2
    settings._pixel_transform=(k,k,k*(1.5-cx),k*(1.5-cy))
    contours=[[(k*(x-cx),k*(y-cy)) for x,y in c] for c in contours]
    warnings=["Raster boundaries, not centerlines. Shape smoothing and motion fitting use the shared geometry stage.",
              "The error reference is the thresholded, blurred boundary, not the original photograph."]
    if dropped:warnings.append(f"Dropped {dropped} pixel specks before physical sizing")
    return contours,warnings
