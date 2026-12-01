"""Topology checks for skeleton-to-centerline graph extraction."""
import unittest

import numpy as np

from centerline_trace import graph_paths, topology


class CenterlineGraphTests(unittest.TestCase):
    def test_open_edges_t_junction_and_loop_are_preserved(self):
        skeleton = np.zeros((20, 24), dtype=bool)
        skeleton[2:9, 5] = True
        skeleton[8, 2:9] = True
        skeleton[2:7, 13] = True
        skeleton[2:7, 17] = True
        skeleton[11, 13:18] = True
        skeleton[15, 13:18] = True
        skeleton[11:16, 13] = True
        skeleton[11:16, 17] = True

        paths = graph_paths(skeleton)
        counts = topology(skeleton, paths)
        self.assertEqual(counts["components"], 4)
        self.assertEqual(counts["endpoints"], 7)
        self.assertEqual(counts["junction_pixels"], 1)
        self.assertEqual(counts["open_edges"], 5)
        self.assertEqual(counts["closed_paths"], 1)

    def test_short_endpoint_branch_is_pruned_in_pixel_units(self):
        skeleton = np.zeros((12, 12), dtype=bool)
        skeleton[7, 2:10] = True
        skeleton[5:8, 6] = True

        paths = graph_paths(skeleton, minimum_spur_length_px=3.0)
        self.assertEqual(len(paths), 1)
        self.assertEqual(paths[0][0], (2, 7))
        self.assertEqual(paths[0][-1], (9, 7))
        self.assertNotIn((6, 5), paths[0])


if __name__ == "__main__":
    unittest.main()
