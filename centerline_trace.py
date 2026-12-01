"""Convert a thinned binary mask into open and closed centerline paths.

The image tracer owns pixels and topology. It returns pixel-coordinate graph
edges; image_trace.py applies the shared physical-size transform and the normal
geometry/toolpath stages afterward.
"""
from __future__ import annotations

import math
from typing import Dict, Iterable, List, Sequence, Set, Tuple

Pixel = Tuple[int, int]  # (column, row)
PixelGraph = Dict[Pixel, Set[Pixel]]


def _pixel_graph(skeleton) -> PixelGraph:
    """Build an 8-neighbour graph while suppressing redundant corner diagonals."""
    pixels = {(int(x), int(y)) for y, x in zip(*skeleton.nonzero())}
    graph: PixelGraph = {p: set() for p in pixels}
    for x, y in pixels:
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                if not (dx or dy):
                    continue
                q = (x + dx, y + dy)
                if q not in pixels:
                    continue
                # In a diagonal corner, the orthogonal pixel already connects
                # the path. Dropping the redundant edge avoids fake 3-way
                # junctions along otherwise ordinary 1-pixel bends.
                if dx and dy and ((x + dx, y) in pixels or (x, y + dy) in pixels):
                    continue
                graph[(x, y)].add(q)
    return graph


def _prune_spurs(graph: PixelGraph, minimum_length_px: float) -> None:
    """Remove short endpoint-to-junction branches, retaining their junction."""
    if minimum_length_px <= 0:
        return
    while True:
        remove: Set[Pixel] = set()
        for endpoint in sorted(p for p, neighbours in graph.items()
                               if len(neighbours) == 1):
            path = [endpoint]
            previous = None
            current = endpoint
            length = 0.0
            while True:
                following = [p for p in graph[current] if p != previous]
                if len(following) != 1:
                    break
                nxt = following[0]
                length += math.dist(current, nxt)
                path.append(nxt)
                previous, current = current, nxt
                degree = len(graph[current])
                if degree != 2:
                    if degree >= 3 and length < minimum_length_px:
                        remove.update(path[:-1])
                    break
        if not remove:
            return
        for pixel in remove:
            for neighbour in graph.get(pixel, ()):
                graph[neighbour].discard(pixel)
            graph.pop(pixel, None)


def _walk_edge(graph: PixelGraph, start: Pixel, first: Pixel,
               visited: Set[frozenset]) -> List[Pixel]:
    path = [start, first]
    visited.add(frozenset((start, first)))
    previous, current = start, first
    while len(graph[current]) == 2:
        following = next((p for p in graph[current] if p != previous), None)
        if following is None:
            break
        edge = frozenset((current, following))
        if edge in visited:
            if following == start:
                path.append(start)
            break
        visited.add(edge)
        path.append(following)
        previous, current = current, following
    return path


def graph_paths(skeleton, minimum_spur_length_px: float = 0.0) -> List[List[Pixel]]:
    """Walk each graph edge between endpoints/junctions and each closed loop."""
    if minimum_spur_length_px < 0 or not math.isfinite(minimum_spur_length_px):
        raise ValueError("minimum spur length must be finite and nonnegative")
    graph = _pixel_graph(skeleton)
    if not graph:
        return []
    _prune_spurs(graph, minimum_spur_length_px)
    visited: Set[frozenset] = set()
    paths: List[List[Pixel]] = []

    # Start open/branched graph edges at every endpoint or junction. A junction
    # appears as an endpoint in each incident path, preserving branch topology.
    for start in sorted(graph):
        if len(graph[start]) == 2:
            continue
        for first in sorted(graph[start]):
            if frozenset((start, first)) not in visited:
                paths.append(_walk_edge(graph, start, first, visited))

    # A connected loop has degree two everywhere, so it has no natural start.
    for start in sorted(graph):
        if len(graph[start]) != 2:
            continue
        for first in sorted(graph[start]):
            if frozenset((start, first)) in visited:
                continue
            loop = _walk_edge(graph, start, first, visited)
            if loop[-1] != loop[0]:
                loop.append(loop[0])
            paths.append(loop)

    return [path for path in paths if len(path) >= 2]


def topology(skeleton, paths: Sequence[Sequence[Pixel]] | None = None) -> dict:
    """Return pixel-graph component, endpoint, junction, and edge counts."""
    graph = _pixel_graph(skeleton)
    seen: Set[Pixel] = set()
    components = 0
    for start in graph:
        if start in seen:
            continue
        components += 1
        stack = [start]
        seen.add(start)
        while stack:
            current = stack.pop()
            for neighbour in graph[current]:
                if neighbour not in seen:
                    seen.add(neighbour)
                    stack.append(neighbour)
    open_edges = closed_paths = 0
    if paths is not None:
        for path in paths:
            if len(path) > 2 and path[0] == path[-1]:
                closed_paths += 1
            else:
                open_edges += 1
    return {
        "components": components,
        "endpoints": sum(len(neighbours) == 1 for neighbours in graph.values()),
        "junction_pixels": sum(len(neighbours) >= 3 for neighbours in graph.values()),
        "open_edges": open_edges,
        "closed_paths": closed_paths,
    }
