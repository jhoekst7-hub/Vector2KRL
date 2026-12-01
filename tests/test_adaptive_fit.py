"""Regression for bounded selection; optional real sample paths."""
import sys
from pathlib import Path
from collections import Counter
from config import Config,build_import_settings,build_geometry_options
from geometry_engine import GeometryEngine
import vector_io

def compare(path):
    cfg=Config();r=vector_io.load(path,build_import_settings(cfg))
    results=[]
    for auto in (False,True):
        opts=build_geometry_options(cfg);opts.auto_fit=auto
        contours,_=GeometryEngine().process(r.contours,opts)
        counts=Counter(p.kind.value for c in contours for p in c.primitives)
        assert all(c.measured_error_mm<=opts.total_error_mm for c in contours)
        assert all(c.points[0]==c.points[-1] for c in contours if c.closed)
        results.append((sum(counts.values()),counts,sum(c.reconstruction_fallback for c in contours)))
        print(Path(path).name,'auto',auto,dict(counts),'fallback',results[-1][2])
    assert results[1][0]<=results[0][0]

if __name__=='__main__':
    for path in sys.argv[1:]:compare(path)
