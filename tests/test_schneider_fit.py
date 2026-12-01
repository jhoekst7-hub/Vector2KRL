import math
import unittest

from curve_model import CurvePath, sample_path
from reconstruction import sampled_error
from schneider_fit import fit_polyline


class SchneiderFitterTests(unittest.TestCase):
    def test_smooth_cubic_stays_within_sampled_mm_budget(self):
        def truth(t):
            u = 1.0 - t
            return (u**3 * 0.0 + 3*u*u*t*10.0 + 3*u*t*t*60.0 + t**3*80.0,
                    3*u*u*t*40.0 - 3*u*t*t*30.0 + t**3*10.0)

        source = [truth(i / 1200.0) for i in range(1201)]
        fitted = fit_polyline(source, 0.075)
        self.assertGreaterEqual(len(fitted), 1)
        self.assertTrue(all(math.dist(a.control_points[-1], b.control_points[0]) < 1e-7
                            for a, b in zip(fitted, fitted[1:])))
        output = sample_path(CurvePath(tuple(fitted)),
                             max_chord_error_mm=0.005,
                             max_spacing_mm=0.25)
        self.assertLessEqual(sampled_error(source, output, step=0.025), 0.075)
        self.assertEqual(fitted[0].control_points[0], source[0])
        self.assertEqual(fitted[-1].control_points[-1], source[-1])

    def test_protected_corner_remains_a_cubic_join(self):
        vertices = [(0.0, 0.0), (10.0, 0.0), (10.0, 12.0), (25.0, 12.0)]
        samples = [vertices[0]]
        corners = []
        for segment_index, (a, b) in enumerate(zip(vertices, vertices[1:])):
            count = max(1, int(math.ceil(math.dist(a, b) / 0.5)))
            samples.extend((a[0] + (b[0] - a[0]) * i / count,
                            a[1] + (b[1] - a[1]) * i / count)
                           for i in range(1, count + 1))
            if segment_index < len(vertices) - 2:
                corners.append(len(samples) - 1)
        fitted = fit_polyline(samples, 0.075, corners)
        joins = [curve.control_points[-1] for curve in fitted[:-1]]
        self.assertEqual(joins, vertices[1:-1])


if __name__ == "__main__":
    unittest.main()
