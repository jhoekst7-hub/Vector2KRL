"""Pass paths to real samples: python test_color_samples.py TCE.png UTK.webp"""
import sys
from collections import Counter
from pathlib import Path
from config import Config,build_import_settings,build_geometry_options
from geometry_engine import GeometryEngine
from machine import factory_profiles
from toolpath_engine import ToolpathEngine
from export_engine import export
from krl_parser import parse_krl
import vector_io

def run(path):
    cfg=Config();cfg['image.width_mm']=100;cfg['import.origin_offset_x_mm']=50;cfg['import.origin_offset_y_mm']=50
    r=vector_io.load(path,build_import_settings(cfg))
    counts=Counter(c.color for c in r.contours)
    if Path(path).name=='TCE.png':assert set(counts)=={'#ffffff'}
    if Path(path).name=='UTK.webp':assert set(counts)=={'#ff8200','#58595b','#ffffff'}
    cs,report=GeometryEngine().process(r.contours,build_geometry_options(cfg))
    assert all(c.color for c in cs)
    profile=factory_profiles()[1]
    tp=ToolpathEngine().plan(cs,profile)
    result=export(tp,profile);sim=parse_krl(result.primary_text,.5)
    assert sim.samples
    print(Path(path).name,'layers',dict(counts),'geometry',len(cs),'KRL lines',result.line_count)
    print('warnings',tp.report.warnings[:3])

if __name__=='__main__':
    for p in sys.argv[1:]:run(p)
