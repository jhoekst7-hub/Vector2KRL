import math
from primitive_fitting import PrimitiveFitOptions, detect_corner_indices

def opts(distance):
    return PrimitiveFitOptions(corner_angle_deg=10.0, corner_neighborhood_mm=distance,
                               arc_tolerance_mm=0.05, max_deviation_mm=0.075,
                               minimum_arc_sweep_deg=5.0)

# Sparse quarter-circle points exceed a 10-degree local threshold. A useful
# neighborhood must recognize the run as smooth rather than mark every sample.
arc=[(20*math.cos(i*math.pi/16),20*math.sin(i*math.pi/16)) for i in range(9)]
small=detect_corner_indices(arc,opts(0.5))
large=detect_corner_indices(arc,opts(15.0))
assert len(large)<len(small),(small,large)

# A true 90-degree discontinuity remains protected at a practical distance.
corner=[(-10,0),(-5,0),(0,0),(0,5),(0,10)]
found=detect_corner_indices(corner,opts(6.0))
assert 2 in found,found

# Nearby noisy candidates consolidate as the distance increases.
zig=[(0,0),(1,0),(2,.3),(3,0),(4,.3),(5,0),(6,0)]
assert len(detect_corner_indices(zig,opts(2.0))) < len(detect_corner_indices(zig,opts(.1)))
print('corner neighborhood regression checks passed')
