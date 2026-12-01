import unittest
from dataclasses import replace
from math import pi
from geometry_engine import GeometryEngine, GeometryOptions, _cached_vector_contour
from geometry_diagnostics import inspect_contour
from curve_model import CircularArcCurve, CurvePath, EllipticalArcCurve, sample_path
from color_trace import ColoredContour
from workflow_options import direct_vector_geometry
from motion_cost import MotionCostProfile


class GeometryReviewTests(unittest.TestCase):
    def test_native_circle_with_reflected_sweep(self):
        native = CurvePath((CircularArcCurve((0, 0), 5, 0, -2*pi),), closed=True)
        points = ColoredContour(sample_path(native, .001, .2))
        points.native_path = native
        fitted, _ = direct_vector_geometry([points])
        c = fitted[0]
        self.assertEqual(c.fit_selection, "native lines and circles")
        self.assertEqual(len(c.primitives), 2)
        self.assertTrue(all(not p.ccw and p.radius == 5 for p in c.primitives))
        row = inspect_contour(c, points)
        self.assertLess(row["error"], .01)
        self.assertLess(row["import_error"], .01)

    def test_nonuniform_circle_requires_fitting(self):
        native = CurvePath((EllipticalArcCurve((0,0),8,3,20,0,pi),))
        raw = ColoredContour(sample_path(native,.001,.2))
        raw.native_path = native
        cs,_ = direct_vector_geometry([raw])
        self.assertNotEqual(cs[0].fit_selection, "native lines and circles")

    def test_cache_reuses_only_compatible_results(self):
        _cached_vector_contour.cache_clear()
        engine = GeometryEngine()
        opts = GeometryOptions(allocate_vector_detail=True,auto_fit=True)
        paths = [[(0.,0.),(2.,1.),(5.,0.)],[(1.,2.),(3.,3.),(4.,2.)]]
        profile = MotionCostProfile()
        def run():
            return engine.process(paths,opts,output_profile=profile)[0]
        first = run()
        first[0].primitives.clear()
        self.assertTrue(run()[0].primitives)
        self.assertEqual(_cached_vector_contour.cache_info().hits,2)
        paths[1][0]=(1.2,2.)
        reused = run()
        self.assertEqual(_cached_vector_contour.cache_info().hits,3)
        _cached_vector_contour.cache_clear()
        self.assertEqual(reused, run())
        profile=replace(profile,decimals=4)
        run()
        self.assertEqual(_cached_vector_contour.cache_info().hits,0)
