"""Viewport-sized registered raster overlay; avoids allocating a zoomed full image."""
def viewport_image(image,transform,zoom,ox,oy,width,height,opacity,
                   background="#171a20"):
    from PIL import Image
    from vector_io import affine_matrix
    a,b,c,d,e,f=affine_matrix(transform)
    # Map source pixels to screen, then invert for PIL's output-to-input map.
    ax,bx=zoom*a,zoom*c
    dx,ex=-zoom*b,-zoom*d
    cx,fx=ox+zoom*e,oy-zoom*f
    determinant=ax*ex-bx*dx
    if abs(determinant)<1e-12:raise ValueError('Degenerate overlay transform')
    inverse=(ex/determinant,-bx/determinant,
             (bx*fx-ex*cx)/determinant,
             -dx/determinant,ax/determinant,
             (dx*cx-ax*fx)/determinant)
    rendered=image.transform((width,height),Image.Transform.AFFINE,
        inverse,Image.Resampling.BILINEAR)
    alpha=rendered.getchannel('A').point(lambda a:round(a*max(0,min(1,opacity))))
    rendered.putalpha(alpha)
    if background is None:
        return rendered
    base=Image.new('RGBA',(width,height),background);base.alpha_composite(rendered)
    return base.convert('RGB')
