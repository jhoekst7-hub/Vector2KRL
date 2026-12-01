"""Exercise the indexed path at a query-batch boundary and near its tolerance."""
import unittest
from reconstruction import sampled_error


class IndexedValidationTest(unittest.TestCase):
    def test_final_endpoint_and_degenerate_segments(self):
        # Exactly 2048 sample intervals. Repeated vertices bring the pair above
        # the index threshold without changing either polyline's geometry.
        reference = [(0., 0.)] * 1024 + [(1025., 0.)]
        shortened = [(0., 0.)] * 1024 + [(1024., 0.)]
        self.assertAlmostEqual(sampled_error(reference, shortened, 1.), 1.)
        self.assertGreater(sampled_error(reference, shortened, 1., max_error=.99), .99)

    def test_tolerance_equality_is_accepted(self):
        source = [(float(i), 0.) for i in range(1001)]
        target = [(x, .01) for x, _ in source]
        self.assertLessEqual(sampled_error(source, target, 1., max_error=.01), .01)
