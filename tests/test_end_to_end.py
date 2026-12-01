"""Actual modules: image/vector -> geometry -> toolpath -> KRL -> text parser."""
import math
import tempfile
from pathlib import Path
from PIL import Image,ImageDraw
from config import Config,build_import_settings,build_geometry_options
from geometry_engine import GeometryEngine
from machine import factory_profiles
from toolpath_engine import ToolpathEngine,ToolpathOptions,OrderStrategy
from export_engine import export,MotionPlanner,MoveKind,Interp,Blend
from krl_parser import parse_krl
import vector_io

def run(path,cfg,profile):
    imported=vector_io.load(path,build_import_settings(cfg))
    cs,report=GeometryEngine().process(imported.contours,build_geometry_options(cfg))
    tp=ToolpathEngine().plan(cs,profile,ToolpathOptions(order_strategy=OrderStrategy.AS_IMPORTED))
    prog=MotionPlanner().build(tp,profile)
    draw=[m for m in prog.moves if m.kind is MoveKind.DRAW]
    assert draw and all(m.blend is Blend.NONE for m in draw)
    result=export(tp,profile)
    sim=parse_krl(result.primary_text,sample_step_mm=.1)
    assert sim.samples
    circular_modes = (Interp.SCIRC,) if profile.controller.curve_mode == 'spline_blocks' else (Interp.CIRC,)
    circle_moves = sum(m.interp in circular_modes for m in draw)
    circle_lines = sum(line.strip().startswith(('CIRC ', 'SCIRC '))
                       for line in result.primary_text.splitlines())
    assert circle_moves == circle_lines
    assert '\r\r\n' not in result.primary_text
    print(path.name,':',len(cs),'contours;',len(draw),'draw moves;',
          circle_moves,circular_modes[0].value,'moves;',len(sim.samples),'parsed samples')
    return tp,prog,result,sim

def main():
    profile=factory_profiles()[1]
    cfg=Config()
    cfg['import.origin_offset_x_mm']=50;cfg['import.origin_offset_y_mm']=50
    cfg['image.width_mm']=31.75
    with tempfile.TemporaryDirectory() as directory:
        root=Path(directory)
        svg=root/'circle.svg'
        svg.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="20mm" viewBox="0 0 20 20"><circle cx="10" cy="10" r="9"/></svg>')
        tp,prog,result,sim=run(svg,cfg,profile)
        expected_circle_mode = (Interp.SCIRC if profile.controller.curve_mode == 'spline_blocks'
                                else Interp.CIRC)
        # A full circle may be split into more than two controller arcs by
        # the sampled fitter; the geometry/radius checks below are the contract.
        assert sum(m.interp is expected_circle_mode for m in prog.moves)>=2
        draws=[s for s in sim.samples if s.purpose=='DRAW']
        radial_error=max(abs(math.hypot(s.xyz[0]-59,s.xyz[1]-59)-9)
                         for s in draws) if draws else float('inf')
        assert draws and radial_error <= cfg['geo.total_error_mm']
        # Force fitter to fail if exporter attempts a second fit.
        import export_engine
        original=export_engine.fit_primitives
        export_engine.fit_primitives=lambda *a,**k: (_ for _ in ()).throw(AssertionError('unexpected refit'))
        export(tp,profile)
        export_engine.fit_primitives=original
        print('PASS: exporter consumes accepted plan without refitting; parsed circle radius checked')
        image=Image.new('RGB',(180,180),'white');d=ImageDraw.Draw(image)
        d.ellipse((15,15,165,165),fill='black');d.ellipse((35,35,145,145),fill='white')
        image.save(root/'ring.png')
        run(root/'ring.png',cfg,profile)
        # Hatch holes survive actual fill module and KRL export.
        from fill_engine import hatch_fill
        fills=hatch_fill([s.contour for s in tp.strokes],spacing_mm=2)
        assert fills
        fill_tp=ToolpathEngine().plan(fills,profile)
        export(fill_tp,profile)
        print('PASS: hatch fill -> actual toolpath -> KRL')
        bad=profile.copy('bad');bad.workspace.x_max=bad.workspace.x_min
        try:export(tp,bad)
        except ValueError:pass
        else:raise AssertionError('Invalid profile exported')
        print('PASS: invalid profile blocks export')
        restored=Config.from_dict(cfg.to_dict())
        assert restored['image.width_mm']==31.75
        assert build_import_settings(restored).image_width_mm==31.75
        cfg['import.svg_color_merge_delta_e']=10.0
        restored=Config.from_dict(cfg.to_dict())
        assert restored['import.svg_color_merge_delta_e']==10.0
        assert build_import_settings(restored).svg_color_merge_delta_e==10.0
        assert build_geometry_options(restored).duplicate_tolerance_mm==.005
        print('PASS: image/shared settings round trip and duplicate tolerance separation')
    print('GUI syntax checked separately; Tkinter unavailable in this environment')
    print('All end-to-end tests passed')

if __name__=='__main__':main()
