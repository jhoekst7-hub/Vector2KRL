import math
import numpy as np
from primitive_fitting import FittedPrimitive,PrimitiveKind,fit_primitives
from curve_quality import quality
from geometry_engine import GeometryEngine,GeometryOptions
from reconstruction import primitive_points,sampled_error
from config import Config,build_geometry_options

def main():
    # Straight path versus a zigzag; protected joins exempt only when specified.
    straight=[FittedPrimitive(PrimitiveKind.LINE,[(0,0),(1,0)]),FittedPrimitive(PrimitiveKind.LINE,[(1,0),(2,0)])]
    zig=[FittedPrimitive(PrimitiveKind.LINE,[(0,0),(1,.02)]),FittedPrimitive(PrimitiveKind.LINE,[(1,.02),(2,0)])]
    assert quality(zig)['smoothness_cost']>quality(straight)['smoothness_cost']
    assert quality(zig,[(1,.02)])['smoothness_cost']==0
    print('PASS: final join quality distinguishes zigzag; protected corners exempt')
    t=np.linspace(0,math.pi,151);r=5+.02*np.sin(30*t)
    src=[(float(a*math.cos(b)),float(a*math.sin(b))) for a,b in zip(r,t)]
    options=GeometryOptions(min_contour_length_mm=0,preserve_corners=False)
    contours,report=GeometryEngine().process([src],options)
    c=contours[0]
    accepted=[trial for trial in c.fit_trials if trial['accepted']]
    selected=next(trial for trial in accepted if trial['candidate']==c.fit_selection)
    assert selected['smoothness_cost']==min(trial['smoothness_cost'] for trial in accepted)
    assert sampled_error(src,primitive_points(c.primitives,.005),.025)<=options.total_error_mm
    print('PASS: integrated geometry chooses lowest accepted smoothness cost; original-boundary budget passes')
    print('Selected',c.fit_selection,'primitives',len(c.primitives),'error',c.measured_error_mm,'quality',selected['smoothness_cost'])
    image_options=GeometryOptions(
        image_join_aware=True, edge_noise_enabled=True, edge_noise_mm=0.025,
        line_tolerance_mm=0.02, primitive_fit_tolerance_mm=0.075,
        preserve_corners=False)
    nearly_straight=[(float(i), 0.01*math.sin(i)) for i in range(12)]
    image_contours,_=GeometryEngine().process([nearly_straight],image_options)
    assert len(image_contours[0].primitives)==1
    assert image_contours[0].primitives[0].kind is PrimitiveKind.LINE
    print('PASS: image-fit noise does not fragment a nearly straight boundary')
    square=[(0,0),(10,0),(10,10),(0,10),(0,0)]
    cs,_=GeometryEngine().process([square],GeometryOptions())
    assert cs[0].points[0]==cs[0].points[-1]
    assert set(square).issubset(set(cs[0].points))
    assert cs[0].measured_error_mm<=.075
    circle=[(5*math.cos(a),5*math.sin(a)) for a in np.linspace(0,2*math.pi,129)]
    cs,_=GeometryEngine().process([circle],GeometryOptions())
    assert all(math.dist(p.start,p.end)>1e-8 for p in cs[0].primitives)
    print('PASS: square corners/closure and full-circle noncoincident sections')
    cfg=Config();assert build_geometry_options(cfg).prefer_smooth_fit
    assert Config.from_dict(cfg.to_dict())['geo.prefer_smooth_fit']
    print('PASS: smoothness setting profile round trip')

if __name__=='__main__':main()
