"""Check accepted geometry and emitted three-point arc definitions before export."""
import math
from primitive_fitting import PrimitiveKind

def validate_primitives(primitives,points,decimals):
    if not points or not primitives:raise ValueError("Empty accepted stroke")
    previous=points[0]
    rounding=2*math.sqrt(2)*0.5*10**(-decimals)
    for p in primitives:
        if math.dist(previous,p.start)>1e-7:raise ValueError("Discontinuous accepted primitive plan")
        if not all(math.isfinite(v) for point in p.points for v in point):raise ValueError("Nonfinite accepted coordinates")
        if p.kind is PrimitiveKind.ARC:
            a=tuple(round(v,decimals) for v in p.start)
            m=tuple(round(v,decimals) for v in p.auxiliary)
            e=tuple(round(v,decimals) for v in p.end)
            if min(math.dist(a,m),math.dist(m,e),math.dist(a,e))<1e-9:
                raise ValueError("Arc collapses at output precision; increase decimals or use LIN")
            from krl_parser import _circle3
            from reconstruction import sampled_error,primitive_points
            actual=_circle3((*a,0),(*m,0),(*e,0),0.05)
            if actual is None:raise ValueError("Degenerate three-point CIRC")
            actual=[a]+[(q[0],q[1]) for q in actual]
            expected=primitive_points([p],0.002)
            # Compare actual three-point circle against the accepted fitted circle.
            error=sampled_error(expected,actual,0.025)
            if error>max(0.01,rounding*4):
                raise ValueError(f"Three-point CIRC differs from accepted circle by {error:.4f} mm; tighten fitting or use LIN")
        previous=p.end
    if math.dist(previous,points[-1])>1e-7:raise ValueError("Accepted plan endpoint differs from contour")
