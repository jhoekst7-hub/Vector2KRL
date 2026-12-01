"""Headless regression tests; machine stand-in is test-only, never production."""
import math
import sys
import tempfile
import types
from pathlib import Path
from types import SimpleNamespace as NS
from PIL import Image, ImageDraw
import vector_io
from geometry_engine import GeometryEngine, GeometryOptions, smooth
from primitive_fitting import PrimitiveKind
from reconstruction import reverse_primitives
from accepted_plan import write_plan


def main():
    square=[(0,0),(10,0),(10,10),(0,10),(0,0)]
    result=smooth(square,.25,3,True)
    assert result[0]==result[-1]
    for mode in ('reduce','resample','spacing'):
        options=GeometryOptions(enable_smoothing=True,enable_resample=mode=='resample',
            resample_step_mm=2,min_point_spacing_mm=2 if mode=='spacing' else 0)
        contours,_=GeometryEngine().process([square],options)
        c=contours[0]
        assert c.closed and c.points[0]==c.points[-1]
        assert set(square[:-1]).issubset(set(c.points))
    print('PASS: closure and corners through smoothing/reduction/resampling/spacing')
    circle=[(10*math.cos(i*2*math.pi/128),10*math.sin(i*2*math.pi/128)) for i in range(129)]
    contours,_=GeometryEngine().process([circle])
    c=contours[0]
    assert len(c.primitives)==2
    assert all(p.kind is PrimitiveKind.ARC and math.dist(p.start,p.end)>1 for p in c.primitives)
    reversed_primitives=reverse_primitives(c.primitives)
    assert reversed_primitives[0].start==c.primitives[-1].end
    assert reversed_primitives[0].ccw != c.primitives[-1].ccw
    assert c.primitives[0].ccw
    print('PASS: full circle becomes two arcs; reversal does not mutate originals')
    # Large smoothing displacement must trigger original-segment fallback.
    options=GeometryOptions(auto_fit=False,enable_smoothing=True,preserve_corners=False,smoothing_passes=3,total_error_mm=.001)
    fallback,report=GeometryEngine().process([square],options)
    assert fallback[0].reconstruction_fallback and fallback[0].points==square
    assert report.warnings
    print('PASS: over-budget reconstruction falls back to original LINE segments')
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory)
        image=Image.new('RGBA',(100,100),(0,0,0,0));draw=ImageDraw.Draw(image)
        draw.rectangle((0,10,90,90),fill='black');draw.rectangle((25,25,65,65),fill='white')
        image.save(root/'nested.png')
        settings=vector_io.ImportSettings(image_mode="Monochrome",image_width_mm=31.75,origin_anchor='Center',optimize_order=False,min_contour_length=0)
        imported=vector_io.load(root/'nested.png',settings)
        assert len(imported.contours)==2 and abs(imported.size[0]-31.75)<1e-6
        assert all(p[0]==p[-1] for p in imported.contours)
        x0,y0,x1,y1=imported.bounds
        assert abs(x0+x1)<1e-6 and abs(y0+y1)<1e-6
        raster,_=GeometryEngine().process(imported.contours)
        assert len(raster)==2
        Image.new('RGB',(20,20),'white').save(root/'blank.png')
        try:vector_io.load(root/'blank.png',settings)
        except ValueError:pass
        else:raise AssertionError('blank image accepted')
        (root/'circle.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" width="20mm" viewBox="0 0 20 20"><circle cx="10" cy="10" r="9"/></svg>')
        imported=vector_io.load(root/'circle.svg',settings)
        assert len(imported.native_paths)==1
        vector,_=GeometryEngine().process(imported.contours)
        assert vector[0].source_curve_path is not None
        assert all(p.kind is PrimitiveKind.ARC for p in vector[0].primitives)
        print('PASS: raster alpha/holes/edge/size/center/blank rejection and SVG circle workflow')
        # The provided files omit machine.py. Supply an explicit test-only import stand-in.
        try:import machine
        except ImportError:
            module=types.ModuleType('machine');module.MachineProfile=object;module.ToolDefinition=object
            sys.modules['machine']=module
        from machine import Workspace
        from toolpath_engine import ToolpathEngine,ToolpathOptions,OrderStrategy
        ws = Workspace(x_min=0.0, x_max=10.0, y_min=0.0, y_max=10.0, margin_mm=0.0)
        assert ws.contains_xy(10.0 + 1e-8, 10.0 + 1e-8, tolerance_mm=1e-6)
        assert not ws.contains_xy(10.0 + 1e-3, 10.0 + 1e-3, tolerance_mm=1e-6)
        tool=NS(tool_id='test',enabled=True,ramp_distance_mm=0,draw_accel_ms2=1)
        library=NS(active=tool,tools={'test':tool},by_color=lambda color:tool)
        workspace=NS(x_min=-20,y_min=-20,margin_mm=0,width=40,height=40,
            clearance_z=10,standoff_z=0,contains_xy=lambda x,y,tolerance_mm=1e-6:True)
        profile=NS(workspace=workspace,tool_library=library)
        plan=ToolpathEngine().plan(contours,profile,ToolpathOptions(order_strategy=OrderStrategy.AS_IMPORTED))
        assert plan.strokes[0].contour.primitives
        assert plan.strokes[0].contour.primitives[0].start==c.primitives[0].start
        assert not plan.strokes[0].start_rotated
        write_plan(plan,root/'plan.json')
        import json
        data=json.loads((root/'plan.json').read_text())
        assert data['schema_version']==2 and data['units']=='mm'
        assert data['frame_id']=='artwork_xy'
        assert data['coordinate_frame']['handedness']=='right'
        assert data['placement_transform']['resolved'] is False
        assert data['orientation_policy']['resolved'] is False
        assert data['strokes'][0]['motion_type']=='contact_path'
        assert data['strokes'][0]['contact_state']=='engaged'
        assert data['strokes'][0]['primitives'][0]['kind']=='arc'
        assert data['strokes'][0]['curve_path']['segments'][0]['kind']=='circular_arc'
        source_plan=ToolpathEngine().plan(vector,profile,ToolpathOptions(order_strategy=OrderStrategy.AS_IMPORTED))
        write_plan(source_plan,root/'source-plan.json')
        source_data=json.loads((root/'source-plan.json').read_text())
        assert source_data['strokes'][0]['source_curve_path']['segments'][0]['kind']=='circular_arc'
        print('PASS: toolpath retains accepted primitives; plan JSON serializes arcs (actual machine module when installed)')
    print('All unified workflow regression checks passed')

if __name__=='__main__':main()
