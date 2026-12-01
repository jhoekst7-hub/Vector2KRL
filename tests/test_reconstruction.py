"""Accuracy checks for the two-sided sampled contour error."""

import math
import unittest

from reconstruction import sampled_error


def brute_sampled_error(source, target, step):
    def one(a, b):
        worst = 0.0
        for start, end in zip(a, a[1:]):
            count = max(1, math.ceil(math.dist(start, end) / max(step, 1e-6)))
            for i in range(count + 1):
                x = start[0] + (end[0] - start[0]) * i / count
                y = start[1] + (end[1] - start[1]) * i / count
                nearest = float("inf")
                for p, q in zip(b, b[1:]):
                    vx, vy = q[0] - p[0], q[1] - p[1]
                    den = max(vx * vx + vy * vy, 1e-24)
                    t = max(0.0, min(1.0, ((x - p[0]) * vx + (y - p[1]) * vy) / den))
                    nearest = min(nearest, (x - p[0] - t * vx) ** 2 + (y - p[1] - t * vy) ** 2)
                worst = max(worst, nearest)
        return math.sqrt(worst)

    return max(one(source, target), one(target, source))


class SampledErrorTests(unittest.TestCase):
    def test_dense_spatial_comparison_matches_brute_force(self):
        source = [(i * 0.05, 0.2 * math.sin(i * 0.07)) for i in range(201)]
        target = [(i * 0.05, 0.1 + 0.2 * math.sin(i * 0.07)) for i in range(201)]
        self.assertAlmostEqual(sampled_error(source, target, 0.1),
                               brute_sampled_error(source, target, 0.1), places=10)

    def test_small_comparison_matches_brute_force(self):
        source = [(0, 0), (1, 0), (1, 1)]
        target = [(0, 0.1), (1, 0.1), (1, 1.1)]
        self.assertAlmostEqual(sampled_error(source, target, 0.05),
                               brute_sampled_error(source, target, 0.05), places=10)


if __name__ == "__main__":
    unittest.main()
