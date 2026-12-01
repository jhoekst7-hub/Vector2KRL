import unittest
from geometry_engine import ContourInfo
from toolpath_engine import _route_cost,two_opt


class LinkingTests(unittest.TestCase):
    def test_fixed_direction_includes_internal_links(self):
        paths=[[(8,1),(2,3)],[(5,4),(9,4)],[(1,2),(3,2)],[(6,3),(4,6)]]
        contours=[ContourInfo(i,p) for i,p in enumerate(paths)]
        seq=[(i,False) for i in range(4)]
        result,_=two_opt(seq,contours,(0,0),1,False)
        score=lambda order:_route_cost(order,contours,(0,0))
        self.assertLess(score(result),score(seq))
        self.assertEqual(sorted(result),seq)
        for i in range(4):
            for j in range(i+1,4):
                candidate=result[:i]+result[i:j+1][::-1]+result[j+1:]
                self.assertGreaterEqual(score(candidate)+1e-9,score(result))

    def test_open_route_can_flip_first_and_last_strokes(self):
        contours=[ContourInfo(0,[(2,0),(1,0)]),ContourInfo(1,[(5,0),(4,0)])]
        seq=[(0,False),(1,False)]
        result,_=two_opt(seq,contours,(0,0),1,True)
        self.assertEqual(result,[(0,True),(1,True)])
        self.assertEqual(two_opt(seq,contours,(0,0),0,True)[0],seq)

    def test_fitted_loop_changes_seam_without_changing_primitives(self):
        from machine import factory_profiles
        from primitive_fitting import FittedPrimitive, PrimitiveKind
        from toolpath_engine import ToolpathEngine
        first = ContourInfo(1, [(0.,0.),(1.,0.)])
        ring = [(12.,1.),(2.,1.),(2.,3.),(12.,3.),(12.,1.)]
        segments = [FittedPrimitive(PrimitiveKind.LINE,[a,b]) for a,b in zip(ring,ring[1:])]
        loop = ContourInfo(2,ring,closed=True,primitives=segments)
        plan = ToolpathEngine().plan([first,loop],factory_profiles()[1])
        moved = next(s for s in plan.strokes if s.contour.index == 2)
        self.assertTrue(moved.start_rotated)
        self.assertEqual(moved.contour.primitives, segments[1:] + segments[:1])
        self.assertEqual(moved.contour.points[0], moved.contour.primitives[0].start)
        self.assertEqual(moved.contour.points[-1], moved.contour.primitives[-1].end)
        self.assertEqual(loop.points, ring)

    def test_fixed_order_states_match_exhaustive_search(self):
        import itertools
        import math
        import numpy as np
        from toolpath_engine import _optimize_link_states
        choices = [[((2,3),(3,4)), ((3,4),(2,3))],
                   [((7,7),(7,7)), ((3,8),(3,8)), ((8,2),(8,2))],
                   [((9,1),(2,1)), ((2,1),(9,1))]]
        def length(seq):
            return math.dist((0,0),seq[0][0])+sum(math.dist(a[1],b[0]) for a,b in zip(seq,seq[1:]))
        actual,_,states = _optimize_link_states([0,1,2],choices,(0,0),np)
        self.assertAlmostEqual(actual,min(map(length,itertools.product(*choices))))
        self.assertAlmostEqual(actual,length(states))
