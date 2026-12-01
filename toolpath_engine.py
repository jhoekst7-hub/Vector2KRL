"""Toolpath engine -- decides *what order to draw in and with which pen*.

Takes processed geometry from ``geometry_engine`` plus a ``MachineProfile``
from ``machine``, and produces an ordered, tool-assigned plan. It does not
emit controller syntax; that is the export engine's job. It does not clean
geometry; that already happened.

Why ordering lives here and not in the importer
------------------------------------------------
Ordering depends on machine facts -- which pens exist, whether a tool change
costs 20 seconds, how high the clearance plane is. The importer has none of
that context. Keeping ordering here means changing cells re-optimises the
path without re-importing the artwork.

Ordering strategy
-----------------
1. Assign every contour to a tool (by layer colour, else the active tool).
2. Group by tool so each pen is picked up exactly once -- a tool change is
   the most expensive thing in the program by an order of magnitude.
3. Within a group, order strokes by nearest-neighbour, then improve with
   2-opt until it stops paying for itself.
4. For closed loops, rotate the start point to whichever vertex is nearest
   the incoming position. A loop can start anywhere; this is free travel
   savings that nearest-neighbour alone cannot find.
"""

from __future__ import annotations

from reconstruction import reverse_primitives
import logging
import math
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Sequence, Tuple

from geometry_engine import ContourInfo, Point2, dist, polyline_length, signed_area
from primitive_fitting import FittedPrimitive, PrimitiveFitOptions, PrimitiveKind, fit_primitives
from reconstruction import primitive_points, sampled_error
from machine import MachineProfile, ToolDefinition

log = logging.getLogger(__name__)


# ===================================================================== #
# Options                                                               #
# ===================================================================== #
class OrderStrategy(str, Enum):
    AS_IMPORTED = "as_imported"
    NEAREST_NEIGHBOUR = "nearest"
    NEAREST_2OPT = "nearest_2opt"
    BY_SIZE_DESC = "size_desc"       # big shapes first, detail last
    BY_LAYER = "by_layer"


@dataclass
class ToolpathOptions:
    order_strategy: OrderStrategy = OrderStrategy.NEAREST_2OPT
    allow_reverse: bool = True          # draw a stroke backwards if closer
    rotate_closed_starts: bool = True   # pick the cheapest start on a loop
    group_by_tool: bool = True
    two_opt_time_budget_s: float = 0.75
    two_opt_max_contours: int = 800     # above this, skip 2-opt entirely
    lift_between_all: bool = True
    outline_only: bool = False          # ignore inner contours of nested shapes
    respect_disabled: bool = True
    marker_compensation: str = "center"  # center, inside, outside
    marker_compensation_layers: Dict[str, str] = field(default_factory=dict)
    marker_compensation_contours: Dict[str, str] = field(default_factory=dict)
    compensation_fit_tolerance_mm: float = 0.075


@dataclass
class ToolAssignment:
    tool_id: str
    tool: ToolDefinition
    contour_indices: List[int] = field(default_factory=list)


@dataclass
class ToolpathReport:
    stroke_count: int = 0
    draw_length_mm: float = 0.0
    travel_length_mm: float = 0.0
    travel_before_mm: float = 0.0
    tool_changes: int = 0
    tools_used: List[str] = field(default_factory=list)
    two_opt_passes: int = 0
    warnings: List[str] = field(default_factory=list)

    @property
    def travel_saved_pct(self) -> float:
        if self.travel_before_mm <= 0:
            return 0.0
        return 100.0 * (1.0 - self.travel_length_mm / self.travel_before_mm)

    @property
    def total_length_mm(self) -> float:
        return self.draw_length_mm + self.travel_length_mm

    def estimated_seconds(self, draw_ms: float, travel_ms: float,
                          per_stroke_overhead_s: float = 0.6) -> float:
        """Rough cycle time. Overhead covers lift/plunge and blend settling."""
        d = (self.draw_length_mm / 1000.0) / max(draw_ms, 1e-6)
        t = (self.travel_length_mm / 1000.0) / max(travel_ms, 1e-6)
        return d + t + self.stroke_count * per_stroke_overhead_s

    def summary(self) -> str:
        return (f"{self.stroke_count} strokes, {self.draw_length_mm:.0f} mm draw, "
                f"{self.travel_length_mm:.0f} mm travel "
                f"(-{self.travel_saved_pct:.0f}%), {self.tool_changes} tool changes")


@dataclass
class PlannedStroke:
    """One contour, in final draw order, bound to a specific tool."""
    order: int
    contour: ContourInfo
    tool_id: str
    reversed_: bool = False
    start_rotated: bool = False
    travel_in_mm: float = 0.0

    @property
    def points(self) -> List[Point2]:
        return self.contour.points


@dataclass
class Toolpath:
    strokes: List[PlannedStroke] = field(default_factory=list)
    assignments: List[ToolAssignment] = field(default_factory=list)
    report: ToolpathReport = field(default_factory=ToolpathReport)

    @property
    def point_count(self) -> int:
        return sum(len(s.points) for s in self.strokes)


def contour_size_mm(contour: ContourInfo) -> float:
    """Longest axis-aligned contour extent, used by the physical-size filter."""
    points = getattr(contour, "points", ())
    if not points:
        return 0.0
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return max(max(xs) - min(xs), max(ys) - min(ys))


def filter_contours_by_size(contours: Sequence[ContourInfo],
                            minimum_mm: Optional[float] = None,
                            maximum_mm: Optional[float] = None
                            ) -> List[ContourInfo]:
    """Return contours inside inclusive physical size limits."""
    if minimum_mm is not None and (not math.isfinite(minimum_mm) or minimum_mm < 0):
        raise ValueError("Minimum contour size must be finite and nonnegative")
    if maximum_mm is not None and (not math.isfinite(maximum_mm) or maximum_mm < 0):
        raise ValueError("Maximum contour size must be finite and nonnegative")
    if (minimum_mm is not None and maximum_mm is not None and
            minimum_mm > maximum_mm):
        raise ValueError("Minimum contour size must not exceed maximum size")
    return [contour for contour in contours
            if (minimum_mm is None or contour_size_mm(contour) >= minimum_mm)
            and (maximum_mm is None or contour_size_mm(contour) <= maximum_mm)]


# ===================================================================== #
# Ordering primitives                                                   #
# ===================================================================== #
def rotate_loop_start(pts: List[Point2], target: Point2) -> Tuple[List[Point2], bool]:
    """Re-index a closed loop so it starts at the vertex nearest ``target``."""
    if len(pts) < 4 or dist(pts[0], pts[-1]) > 1e-6:
        return pts, False
    ring = pts[:-1]
    best = min(range(len(ring)), key=lambda i: dist(ring[i], target))
    if best == 0:
        return pts, False
    rot = ring[best:] + ring[:best]
    return rot + [rot[0]], True


def _endpoints(c: ContourInfo) -> Tuple[Point2, Point2]:
    return c.points[0], c.points[-1]


def order_nearest(contours: Sequence[ContourInfo], start: Point2,
                  allow_reverse: bool) -> List[Tuple[int, bool]]:
    """Greedy nearest-neighbour. Returns ``(index, reversed)`` pairs."""
    remaining = list(range(len(contours)))
    cur = start
    out: List[Tuple[int, bool]] = []

    while remaining:
        best_i, best_d, best_rev = remaining[0], float("inf"), False
        for i in remaining:
            s, e = _endpoints(contours[i])
            ds = dist(cur, s)
            if ds < best_d:
                best_i, best_d, best_rev = i, ds, False
            if allow_reverse:
                de = dist(cur, e)
                if de < best_d:
                    best_i, best_d, best_rev = i, de, True
        remaining.remove(best_i)
        out.append((best_i, best_rev))
        s, e = _endpoints(contours[best_i])
        cur = s if best_rev else e
    return out


def _route_cost(seq: Sequence[Tuple[int, bool]],
                contours: Sequence[ContourInfo], start: Point2) -> float:
    cur = start
    total = 0.0
    for idx, rev in seq:
        s, e = _endpoints(contours[idx])
        entry, exit_ = (e, s) if rev else (s, e)
        total += dist(cur, entry)
        cur = exit_
    return total


def two_opt(seq: List[Tuple[int, bool]], contours: Sequence[ContourInfo],
            start: Point2, time_budget_s: float,
            allow_reverse: bool) -> Tuple[List[Tuple[int, bool]], int]:
    """2-opt segment reversal under a wall-clock budget.

    Bounded by time rather than iterations because cost per pass grows with
    the square of stroke count; a fixed iteration cap either wastes time on
    small jobs or stalls the UI on large ones.
    """
    best = list(seq)
    deadline = time.monotonic() + max(0.0, time_budget_s)
    passes = 0
    while best and time.monotonic() < deadline:
        ends = [_endpoints(contours[k])[::-1] if rev else _endpoints(contours[k])
                for k, rev in best]
        # Reversing stroke order without reversing drawing direction changes
        # the internal links too. Prefix sums give their exact cost difference.
        internal = [0.0]
        if not allow_reverse:
            for (a, b), (c, d) in zip(ends, ends[1:]):
                internal.append(internal[-1] + dist(d, a) - dist(b, c))
        passes += 1
        gain, move = 1e-9, None
        for i, (entry, exit_) in enumerate(ends):
            if time.monotonic() >= deadline:
                break
            previous = ends[i-1][1] if i else start
            incoming = dist(previous, entry)
            for j in range(i if allow_reverse else i+1, len(best)):
                last_start, last_end = ends[j]
                first = last_end if allow_reverse else last_start
                last = entry if allow_reverse else exit_
                saving = incoming - dist(previous, first)
                if j+1 < len(best):
                    following = ends[j+1][0]
                    saving += dist(last_end, following) - dist(last, following)
                if not allow_reverse:
                    saving -= internal[j] - internal[i]
                if saving > gain:
                    gain, move = saving, (i, j)
        if move is None:
            break
        i, j = move
        best[i:j+1] = [(k, not rev if allow_reverse else rev)
                       for k, rev in reversed(best[i:j+1])]
    return best, passes


def _optimize_link_states(order, choices, start, np):
    """Shortest path through ordered layers of permissible stroke states."""
    previous = np.asarray([start])
    costs = np.zeros(1)
    parents = []
    for k in order:
        states = choices[k]
        entries = np.asarray([s[0] for s in states])
        picks = np.empty(len(states), dtype=int)
        next_costs = np.empty(len(states))
        # Compute transition columns in batches for densely sampled loops.
        batch = max(1, 65536 // len(previous))
        for j in range(0, len(entries), batch):
            block = entries[j:j+batch]
            distances = np.hypot(previous[:, None, 0] - block[:, 0],
                                 previous[:, None, 1] - block[:, 1])
            distances += costs[:, None]
            winners = distances.argmin(axis=0)
            picks[j:j+len(block)] = winners
            next_costs[j:j+len(block)] = distances[winners, np.arange(len(block))]
        parents.append(picks)
        previous = np.asarray([s[1] for s in states])
        costs = next_costs
    winner = int(costs.argmin())
    length = float(costs[winner])
    selected = []
    for k, picks in zip(reversed(order), reversed(parents)):
        selected.append(choices[k][winner])
        winner = int(picks[winner])
    return length, order, selected[::-1]


def _relocate_strokes(order, states, start, deadline, np):
    """Improve order by removing one stroke and inserting it in another gap."""
    order, states = list(order), list(states)
    n = len(states)
    while n > 1 and time.monotonic() < deadline:
        entries = np.asarray([s[0] for s in states])
        exits = np.asarray([s[1] for s in states])
        left = np.vstack((start, exits))
        # Column j represents the gap immediately before stroke j, or the end.
        links = np.hypot(left[:-1,0]-entries[:,0], left[:-1,1]-entries[:,1])
        removal = links.copy()
        removal[:-1] += links[1:] - np.hypot(left[:-2,0]-entries[1:,0],
                                             left[:-2,1]-entries[1:,1])
        insertion = np.hypot(entries[:,None,0]-left[:,0], entries[:,None,1]-left[:,1])
        insertion[:,:-1] += np.hypot(exits[:,None,0]-entries[:,0],
                                      exits[:,None,1]-entries[:,1]) - links
        gains = removal[:,None] - insertion
        indices = np.arange(n)
        gains[indices,indices] = gains[indices,indices+1] = 0.
        i,j = np.unravel_index(gains.argmax(), gains.shape)
        if gains[i,j] <= 1e-9:
            break
        dest = j - int(j > i)
        order.insert(dest, order.pop(i))
        states.insert(dest, states.pop(i))
    return order


def _automatic_links(group, start, opts, report):
    """Choose order, direction and legal loop seams using the two adjacent links."""
    # Each choice stores entry, exit, original vertex, and primitive boundary.
    choices = []
    for contour in group:
        pts = contour.points
        states = [(pts[0], pts[-1], 0, 0, False)]
        if contour.closed and opts.rotate_closed_starts and pts[0] == pts[-1]:
            positions = {}
            for i, point in enumerate(pts[:-1]):
                key = tuple(point)
                positions[key] = i if key not in positions else None
            if contour.primitives:
                for k, prim in enumerate(contour.primitives[1:], 1):
                    i = positions.get(tuple(prim.start))
                    if i and prim.start == contour.primitives[k-1].end:
                        states.append((pts[i], pts[i], i, k, False))
            else:
                states.extend((p,p,i,0,False) for i,p in enumerate(pts[1:-1],1))
        elif opts.allow_reverse and pts[0] != pts[-1]:
            states.append((pts[-1], pts[0], 0, 0, True))
        choices.append(states)

    def refine(order, selected=None):
        if selected is None:
            selected = [choices[k][0] for k in order]
        # Include the outgoing link: the closest entry can be a poor exit.
        for sweep in range(12):
            changed = False
            indices = range(len(order)) if sweep % 2 == 0 else reversed(range(len(order)))
            for i in indices:
                prev = selected[i-1][1] if i else start
                nxt = selected[i+1][0] if i+1 < len(order) else None
                def cost(state):
                    return dist(prev,state[0]) + (dist(state[1],nxt) if nxt is not None else 0.)
                best = min(choices[order[i]], key=cost)
                if cost(best) < cost(selected[i])-1e-9:
                    selected[i] = best
                    changed = True
            if not changed:
                break
        length = sum(dist(selected[i-1][1] if i else start, state[0])
                     for i,state in enumerate(selected))
        return length, order, selected

    seed = [k for k,_ in order_nearest(group,start,opts.allow_reverse)]
    best = min((refine(seed), refine(list(range(len(group))))), key=lambda row: row[0])
    # Seed another route using every legal entry, including fitted loop seams.
    # Vectorized distances avoid Python loops over all boundaries at every pick.
    if 1 < len(group) <= opts.two_opt_max_contours:
        try:
            import numpy as np
        except ImportError:
            pass
        else:
            owners = np.repeat(np.arange(len(group)), [len(states) for states in choices])
            offsets = [0]
            for states in choices:
                offsets.append(offsets[-1] + len(states))
            entries = np.array([state[0] for states in choices for state in states], dtype=float)
            order, selected = [], []
            cursor = start
            for _ in group:
                dx = entries[:, 0] - cursor[0]
                dy = entries[:, 1] - cursor[1]
                slot = int(np.argmin(dx * dx + dy * dy))
                k = int(owners[slot])
                state = choices[k][slot-offsets[k]]
                order.append(k)
                selected.append(state)
                cursor = state[1]
                entries[offsets[k]:offsets[k+1]] = np.inf
            best = min(best, refine(order, selected), key=lambda row: row[0])
    if len(group) <= opts.two_opt_max_contours:
        # Alternate between a route pass on the chosen seams and reselecting
        # seams on the improved route. Retain only shorter complete solutions.
        for _ in range(2):
            length, order, states = best
            endpoints = [ContourInfo(index=i,points=[v[0],v[1]]) for i,v in enumerate(states)]
            route, passes = two_opt([(i,False) for i in range(len(order))], endpoints,
                                    start, opts.two_opt_time_budget_s/2, opts.allow_reverse)
            report.two_opt_passes += passes
            reordered = []
            for i, flip in route:
                state = states[i]
                if flip and state[0] != state[1]:
                    state = choices[order[i]][0 if state[4] else -1]
                reordered.append(state)
            candidate = refine([order[i] for i,_ in route], reordered)
            if candidate[0] >= length-1e-9:
                break
            best = candidate
    if 1 < len(group) <= min(800, opts.two_opt_max_contours) and opts.two_opt_time_budget_s > 0:
        try:
            import numpy as np
        except ImportError:
            pass
        else:
            # Bound dense state transitions; the preceding route remains available.
            def tractable(order):
                return sum(len(choices[a])*len(choices[b])
                           for a,b in zip(order,order[1:])) <= 3_000_000

            deadline = time.monotonic() + min(0.5, opts.two_opt_time_budget_s / 2)
            if tractable(best[1]):
                best = _optimize_link_states(best[1], choices, start, np)
                while time.monotonic() < deadline:
                    proposed = _relocate_strokes(best[1], best[2], start, deadline, np)
                    if proposed == best[1] or not tractable(proposed):
                        break
                    candidate = _optimize_link_states(proposed, choices, start, np)
                    if candidate[0] >= best[0] - 1e-9:
                        break
                    best = candidate
    return list(zip(best[1], best[2]))


def _marker_offset(contour: ContourInfo, tool: ToolDefinition,
                   opts: ToolpathOptions, report: ToolpathReport) -> List[ContourInfo]:
    """Offset a closed boundary by half the assigned marker width.

    The contour's own enclosed area defines inside. Open strokes remain on
    their centerline. Offset paths are fitted and checked against the offset
    boundary before they become exportable robot primitives.
    """
    if opts.marker_compensation == "center" or not contour.closed:
        return [contour]
    diameter = tool.tip_diameter_mm
    if not math.isfinite(diameter) or diameter <= 0:
        raise ValueError(f"Tool {tool.tool_id} needs a positive marker tip diameter")
    try:
        from shapely.geometry import Polygon
    except ImportError as exc:
        raise RuntimeError("Inside/outside marker compensation requires Shapely (pip install shapely)") from exc

    polygon = Polygon(contour.points)
    if not polygon.is_valid:
        raise ValueError(f"Contour {contour.index} crosses itself; repair it before marker compensation")
    distance = diameter / 2 * (1 if opts.marker_compensation == "outside" else -1)
    buffered = polygon.buffer(distance, quad_segs=16)
    if buffered.is_empty:
        report.warnings.append(f"Contour {contour.index} disappears with {diameter:g} mm marker inside compensation")
        return []
    polygons = list(buffered.geoms) if buffered.geom_type == "MultiPolygon" else [buffered]
    result: List[ContourInfo] = []
    fit_options = PrimitiveFitOptions(
        max_deviation_mm=opts.compensation_fit_tolerance_mm,
        line_tolerance_mm=opts.compensation_fit_tolerance_mm / 2,
        arc_tolerance_mm=opts.compensation_fit_tolerance_mm / 2,
        minimum_arc_length_mm=0.1, minimum_radius_mm=0.01,
        preserve_corners=True, generate_splines=False)
    for poly in polygons:
        for ring in (poly.exterior, *poly.interiors):
            points = [(float(x), float(y)) for x, y in ring.coords]
            primitives = fit_primitives(points, options=fit_options)
            measured = sampled_error(
                points, primitive_points(primitives, opts.compensation_fit_tolerance_mm / 8),
                opts.compensation_fit_tolerance_mm / 2,
                max_error=opts.compensation_fit_tolerance_mm) if primitives else float("inf")
            fallback = measured > opts.compensation_fit_tolerance_mm
            if fallback:
                primitives = [FittedPrimitive(PrimitiveKind.LINE, [a, b], 0.0)
                              for a, b in zip(points, points[1:])]
                measured = 0.0
            result.append(ContourInfo(
                index=contour.index, points=points, closed=True,
                length_mm=polyline_length(points), area_mm2=abs(signed_area(points)),
                original_point_count=contour.original_point_count,
                primitives=primitives, fit_selection="marker offset",
                measured_error_mm=measured,
                error_budget_mm=opts.compensation_fit_tolerance_mm,
                reconstruction_fallback=fallback,
                color=contour.color, layer=contour.layer,
                source_curve_path=contour.source_curve_path,
                is_hatch_fill=contour.is_hatch_fill))
    return result


def _contour_nesting_depths(contours: Sequence[ContourInfo]) -> List[int]:
    """Return even-odd nesting depth for closed rings within each paint layer."""
    try:
        from shapely.geometry import Polygon
    except ImportError:
        return [0] * len(contours)
    grouped: Dict[Tuple[str, str], List[Tuple[int, object]]] = {}
    for index, contour in enumerate(contours):
        if not contour.closed or len(contour.points) < 4:
            continue
        polygon = Polygon(contour.points)
        if not polygon.is_valid or polygon.is_empty or polygon.area <= 0:
            continue
        key = (contour.layer or "", contour.color or "")
        grouped.setdefault(key, []).append((index, polygon))
    depths = [0] * len(contours)
    for rings in grouped.values():
        for index, inner in rings:
            depths[index] = sum(
                1 for outer_index, outer in rings
                if outer_index != index and outer.area > inner.area and
                outer.contains(inner))
    return depths


# ===================================================================== #
# Engine                                                                #
# ===================================================================== #
class ToolpathEngine:
    """Interface contract:

        ``plan(contours, profile, options) -> Toolpath``

    Pure function of its inputs. No UI, no file IO, no controller syntax.
    """

    def __init__(self, options: Optional[ToolpathOptions] = None) -> None:
        self.options = options or ToolpathOptions()

    # ------------------------------------------------------------------ #
    def plan(self, contours: Sequence[ContourInfo], profile: MachineProfile,
             options: Optional[ToolpathOptions] = None) -> Toolpath:
        opts = options or self.options
        if opts.marker_compensation not in ("center", "inside", "outside"):
            raise ValueError("Marker compensation must be center, inside, or outside")
        if not math.isfinite(opts.compensation_fit_tolerance_mm) or opts.compensation_fit_tolerance_mm <= 0:
            raise ValueError("Compensation fit tolerance must be positive")
        rep = ToolpathReport()
        tp = Toolpath(report=rep)

        usable = list(contours)
        if opts.outline_only:
            usable = self._outlines_only(usable)
            if len(usable) != len(contours):
                rep.warnings.append(
                    f"outline-only: {len(contours) - len(usable)} inner contours "
                    "suppressed")

        if not usable:
            rep.warnings.append("nothing to draw")
            return tp

        modes = {opts.marker_compensation,
                 *opts.marker_compensation_layers.values(),
                 *opts.marker_compensation_contours.values()}
        nesting_depths = (_contour_nesting_depths(usable)
                          if modes.intersection({"inside", "outside"})
                          else [0] * len(usable))

        assignments = self._assign_tools(usable, profile, opts, rep)
        compensated: List[ContourInfo] = []
        updated: List[ToolAssignment] = []
        for assign in assignments:
            indices: List[int] = []
            for i in assign.contour_indices:
                contour = usable[i]
                layer_key = contour.layer or contour.color or "(unlayered)"
                mode = opts.marker_compensation_layers.get(layer_key, opts.marker_compensation)
                mode = opts.marker_compensation_contours.get(str(contour.index), mode)
                if mode not in ("center", "inside", "outside"):
                    raise ValueError(f"Invalid marker compensation mode {mode!r} for contour {contour.index}")
                if nesting_depths[i] % 2 and mode in ("inside", "outside"):
                    mode = "outside" if mode == "inside" else "inside"
                contour_options = opts if mode == opts.marker_compensation else ToolpathOptions(
                    marker_compensation=mode,
                    compensation_fit_tolerance_mm=opts.compensation_fit_tolerance_mm)
                for offset in _marker_offset(contour, assign.tool, contour_options, rep):
                    indices.append(len(compensated))
                    compensated.append(offset)
            if indices:
                updated.append(ToolAssignment(assign.tool_id, assign.tool, indices))
        usable, assignments = compensated, updated
        if not usable:
            rep.warnings.append("No contours remain after marker compensation")
            return tp
        tp.assignments = assignments

        # HOME is axis-space, so there is no known Cartesian XY start point.
        # Seed ordering from the first contour instead of assuming a workspace origin.
        start = usable[0].points[0]
        cursor = start
        order_counter = 0

        for ai, assign in enumerate(assignments):
            group = [usable[i] for i in assign.contour_indices]
            if not group:
                continue
            if ai > 0:
                rep.tool_changes += 1

            automatic = opts.order_strategy is OrderStrategy.NEAREST_2OPT and opts.rotate_closed_starts
            if automatic:
                links = _automatic_links(group, cursor, opts, rep)
                seq = [(idx, state[4]) for idx,state in links]
                seams = {idx: state[2:4] for idx,state in links}
            else:
                seq = self._order_group(group, cursor, opts, rep)

            for idx, rev in seq:
                c = group[idx]
                pts = list(reversed(c.points)) if rev else list(c.points)
                rotated = False
                primitives = reverse_primitives(c.primitives) if rev else list(c.primitives)
                if automatic:
                    vertex, boundary = seams[idx]
                    if vertex:
                        pts = pts[vertex:-1] + pts[:vertex+1]
                        primitives = primitives[boundary:] + primitives[:boundary]
                        rotated = True
                elif opts.rotate_closed_starts and c.closed and not c.primitives:
                    pts, rotated = rotate_loop_start(pts, cursor)

                travel_in = dist(cursor, pts[0])
                rep.travel_length_mm += travel_in
                rep.draw_length_mm += polyline_length(pts)

                moved = ContourInfo(
                    index=c.index, points=pts, closed=c.closed,
                    length_mm=polyline_length(pts), area_mm2=c.area_mm2,
                    original_point_count=c.original_point_count,
                    arcs=[] if rev or rotated else list(c.arcs),
                    primitives=primitives,
                    corner_points=list(c.corner_points), fit_selection=c.fit_selection, fit_trials=list(c.fit_trials), measured_error_mm=c.measured_error_mm,
                    error_budget_mm=c.error_budget_mm,
                    reconstruction_fallback=c.reconstruction_fallback, layer=c.layer, color=c.color,
                    source_curve_path=c.source_curve_path,
                    is_hatch_fill=c.is_hatch_fill)

                order_counter += 1
                tp.strokes.append(PlannedStroke(
                    order=order_counter, contour=moved, tool_id=assign.tool_id,
                    reversed_=rev, start_rotated=rotated, travel_in_mm=travel_in))
                cursor = pts[-1]

        rep.stroke_count = len(tp.strokes)
        rep.tools_used = [a.tool_id for a in assignments if a.contour_indices]
        rep.travel_before_mm = self._naive_travel(usable, start)
        self._check_dynamics(tp, profile, rep)
        return tp

    @staticmethod
    def _naive_travel(contours: Sequence[ContourInfo], start: Point2) -> float:
        cur = start
        total = 0.0
        for c in contours:
            total += dist(cur, c.points[0])
            cur = c.points[-1]
        return total

    # ------------------------------------------------------------------ #
    def _assign_tools(self, contours: Sequence[ContourInfo],
                      profile: MachineProfile, opts: ToolpathOptions,
                      rep: ToolpathReport) -> List[ToolAssignment]:
        lib = profile.tool_library
        active = lib.active
        if lib.mode not in ("simple", "advanced"):
            raise ValueError("Tool mode must be simple or advanced")
        if lib.mode == "simple":
            active = lib.get(lib.active_tool_id)
            if active is None or not active.enabled:
                raise ValueError("Simple tool setup requires an enabled selected tool")
            return [ToolAssignment(active.tool_id, active, list(range(len(contours))))]
        if active is None:
            rep.warnings.append("machine profile has no usable tool")
            return []

        buckets: Dict[str, List[int]] = {}
        ordered_assignments = []
        for i, c in enumerate(contours):
            tool = lib.by_color(c.color) if c.color else None
            if tool is None or (opts.respect_disabled and not tool.enabled):
                if c.color:
                    msg=f"No enabled tool matches layer {c.color}; active tool {active.tool_id} used. Review color assignment."
                    if msg not in rep.warnings:rep.warnings.append(msg)
                tool = active
            buckets.setdefault(tool.tool_id, []).append(i)
            if ordered_assignments and ordered_assignments[-1].tool_id == tool.tool_id:
                ordered_assignments[-1].contour_indices.append(i)
            else:
                ordered_assignments.append(ToolAssignment(tool.tool_id, tool, [i]))

        if not opts.group_by_tool:
            return ordered_assignments

        out = [ToolAssignment(tid, lib.tools[tid], idxs)
               for tid, idxs in buckets.items() if tid in lib.tools]
        # Draw the largest bucket first so the most common pen is loaded at start.
        out.sort(key=lambda a: -len(a.contour_indices))
        return out

    # ------------------------------------------------------------------ #
    def _order_group(self, group: Sequence[ContourInfo], cursor: Point2,
                     opts: ToolpathOptions,
                     rep: ToolpathReport) -> List[Tuple[int, bool]]:
        strat = opts.order_strategy

        if strat is OrderStrategy.AS_IMPORTED:
            return [(i, False) for i in range(len(group))]

        if strat is OrderStrategy.BY_SIZE_DESC:
            idx = sorted(range(len(group)), key=lambda i: -group[i].length_mm)
            return [(i, False) for i in idx]

        if strat is OrderStrategy.BY_LAYER:
            idx = sorted(range(len(group)), key=lambda i: (group[i].layer, i))
            return [(i, False) for i in idx]

        seq = order_nearest(group, cursor, opts.allow_reverse)

        if strat is OrderStrategy.NEAREST_2OPT:
            if len(group) > opts.two_opt_max_contours:
                rep.warnings.append(
                    f"2-opt skipped: {len(group)} contours exceeds the "
                    f"{opts.two_opt_max_contours} limit")
            else:
                seq, passes = two_opt(seq, group, cursor,
                                      opts.two_opt_time_budget_s,
                                      opts.allow_reverse)
                rep.two_opt_passes += passes
        return seq

    # ------------------------------------------------------------------ #
    @staticmethod
    def _outlines_only(contours: Sequence[ContourInfo]) -> List[ContourInfo]:
        """Keep only contours not contained inside another closed contour.

        Even-odd containment via a bounding-box prefilter then a point-in-
        polygon test on the first vertex. Good enough for letterforms and
        logos; a full topological nesting pass is not worth the cost here.
        """
        closed = [c for c in contours if c.closed and len(c.points) > 3]
        if not closed:
            return list(contours)

        boxes = {}
        for c in closed:
            xs = [p[0] for p in c.points]
            ys = [p[1] for p in c.points]
            boxes[id(c)] = (min(xs), min(ys), max(xs), max(ys))

        def inside(pt: Point2, poly: Sequence[Point2]) -> bool:
            x, y = pt
            hit = False
            n = len(poly)
            for i in range(n - 1):
                x0, y0 = poly[i]
                x1, y1 = poly[i + 1]
                if (y0 > y) != (y1 > y):
                    xin = x0 + (y - y0) * (x1 - x0) / (y1 - y0 + 1e-18)
                    if x < xin:
                        hit = not hit
            return hit

        out: List[ContourInfo] = []
        for c in contours:
            p = c.points[0]
            nested = False
            for other in closed:
                if other is c:
                    continue
                bx0, by0, bx1, by1 = boxes[id(other)]
                if not (bx0 <= p[0] <= bx1 and by0 <= p[1] <= by1):
                    continue
                if inside(p, other.points):
                    nested = True
                    break
            if not nested:
                out.append(c)
        return out or list(contours)

    @staticmethod
    def _check_dynamics(tp: Toolpath, profile: MachineProfile,
                        rep: ToolpathReport) -> None:
        """Flag the ramp-distance problem while it is still fixable."""
        tool = profile.tool_library.active
        if tool is None or not tp.strokes:
            return
        ramp = tool.ramp_distance_mm
        segs: List[float] = []
        for s in tp.strokes:
            p = s.points
            segs.extend(dist(p[i], p[i + 1]) for i in range(len(p) - 1))
        if not segs:
            return
        short = sum(1 for d in segs if d < ramp)
        if short > 0.5 * len(segs):
            suggested = math.sqrt(max(tool.draw_accel_ms2, 1e-6)
                                  * (sorted(segs)[len(segs) // 2] / 1000.0))
            rep.warnings.append(
                f"{short}/{len(segs)} draw segments are shorter than the "
                f"{ramp:.2f} mm accel ramp -- lower draw speed to about "
                f"{suggested:.3f} m/s or raise draw accel for an even feed")

        lift = profile.workspace.clearance_z - profile.workspace.standoff_z
        if lift > 0 and ramp > lift:
            rep.warnings.append(
                f"the {lift:.0f} mm vertical lift is shorter than the "
                f"{ramp:.2f} mm ramp; Z moves will never reach commanded speed")


__all__ = [
    "OrderStrategy", "ToolpathOptions", "ToolAssignment", "ToolpathReport",
    "PlannedStroke", "Toolpath", "ToolpathEngine",
    "rotate_loop_start", "order_nearest", "two_opt",
    "contour_size_mm", "filter_contours_by_size",
]
