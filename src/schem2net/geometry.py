"""Geometry helpers and a uniform-grid spatial index."""

import functools
import math
from collections import defaultdict
from collections.abc import Iterable, Iterator
from itertools import pairwise

import numpy as np
from scipy.optimize import linear_sum_assignment

from schem2net.primitives import BBox, Point

Segment = tuple[Point, Point]


def distance(a: Point, b: Point) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def distance_to_segment(p: Point, seg: Segment) -> float:
    (ax, ay), (bx, by) = seg
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 == 0:
        return distance(p, seg[0])
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / length2))
    return distance(p, (ax + t * dx, ay + t * dy))


def is_interior(p: Point, seg: Segment, tol: float) -> bool:
    """True if p lies on the segment but not at either end."""
    return (
        distance_to_segment(p, seg) <= tol
        and distance(p, seg[0]) > tol
        and distance(p, seg[1]) > tol
    )


def in_polygon(p: Point, points: list[Point]) -> bool:
    inside = False
    for (ax, ay), (bx, by) in segments(points + points[:1]):
        if (ay > p[1]) != (by > p[1]) and p[0] < ax + (p[1] - ay) * (bx - ax) / (by - ay):
            inside = not inside
    return inside


def unit(a: Point, b: Point) -> Point:
    length = distance(a, b)
    if length == 0:
        return 0.0, 0.0
    return (b[0] - a[0]) / length, (b[1] - a[1]) / length


def is_axis_aligned(seg: Segment, tol: float = 1e-3) -> bool:
    (ax, ay), (bx, by) = seg
    return abs(ax - bx) <= tol or abs(ay - by) <= tol


def is_horizontal(seg: Segment, tol: float = 1e-3) -> bool:
    return abs(seg[0][1] - seg[1][1]) <= tol


def segments(points: list[Point]) -> Iterator[Segment]:
    yield from pairwise(points)


class Polylines:
    """The segments of several polylines, found by place. A long one, a board outline or a
    curve drawn in many pieces, gets an index of them, so a point is not tried on all."""

    LONG = 32  # points

    def __init__(self, lines: list[list[Point]]):
        self.lines = lines
        self._indexed: dict[int, tuple[list[Segment], GridIndex]] = {}

    def near(self, k: int, p: Point, radius: float) -> Iterable[Segment]:
        """The segments of line k, among them every one within `radius` of p."""
        points = self.lines[k]
        if len(points) <= self.LONG:
            return segments(points)
        if k not in self._indexed:
            segs = list(segments(points))
            self._indexed[k] = segs, GridIndex(boxes=map(bbox_of, segs))
        segs, index = self._indexed[k]
        return (segs[i] for i in index.near(p, radius))


def bbox_of(points: Iterable[Point]) -> BBox:
    xs, ys = zip(*points, strict=True)
    return min(xs), min(ys), max(xs), max(ys)


def union_bbox(a: BBox, b: BBox) -> BBox:
    return min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])


def union_bboxes(boxes: Iterable[BBox]) -> BBox:
    return functools.reduce(union_bbox, boxes)


def longest_side(box: BBox) -> float:
    return max(box[2] - box[0], box[3] - box[1])


def contains(outer: BBox, inner: BBox) -> bool:
    return (
        outer[0] <= inner[0]
        and outer[1] <= inner[1]
        and inner[2] <= outer[2]
        and inner[3] <= outer[3]
    )


def in_bbox(point: Point, box: BBox) -> bool:
    return box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3]


def bbox_gap(a: BBox, b: BBox) -> float:
    """Distance between two boxes; 0 if they overlap."""
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return math.hypot(dx, dy)


def grown(box: BBox, by: float) -> BBox:
    """The box with `by` added on every side."""
    return box[0] - by, box[1] - by, box[2] + by, box[3] + by


def center(box: BBox) -> Point:
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def reading_frame(angle: float) -> tuple[Point, Point]:
    """Unit vectors along a text's reading direction and across it, towards its
    baseline, on a page whose y runs down: at 90 degrees text reads upwards, at 180
    right to left and upside down."""
    a = math.radians(round(angle))
    c, s = round(math.cos(a), 12), round(math.sin(a), 12)
    return (c, -s), (s, c)


def dot(p: Point, axis: Point) -> float:
    return p[0] * axis[0] + p[1] * axis[1]


def extent(box: BBox, axis: Point) -> tuple[float, float]:
    """The span of a box along a unit vector."""
    xs, ys = (axis[0] * box[0], axis[0] * box[2]), (axis[1] * box[1], axis[1] * box[3])
    return min(xs) + min(ys), max(xs) + max(ys)


class GridIndex:
    """Buckets integer ids by the grid cells their boxes cover."""

    # Boxes over more cells than this, such as a line a broken file runs kilometres off
    # its page, are kept with their span of cells rather than in each cell.
    WIDE = 100_000

    def __init__(self, cell: float = 2.54, boxes: Iterable[BBox] = ()):
        self.cell = cell
        self._cells: dict[tuple[int, int], list[int]] = defaultdict(list)
        self._wide: list[tuple[int, tuple[int, int, int, int]]] = []
        for k, box in enumerate(boxes):
            self.add(k, box)

    def add(self, item: int, box: BBox) -> None:
        span = self._span(box)
        if _cells(span) > self.WIDE:
            self._wide.append((item, span))
            return
        for key in _keys(span):
            self._cells[key].append(item)

    def near(self, p: Point, radius: float) -> set[int]:
        box = (p[0] - radius, p[1] - radius, p[0] + radius, p[1] + radius)
        return self.within(box)

    def within(self, box: BBox) -> set[int]:
        x0, y0, x1, y1 = span = self._span(box)
        found = {
            item for item, (a, b, c, d) in self._wide if a <= x1 and x0 <= c and b <= y1 and y0 <= d
        }
        cells = self._cells
        if _cells(span) > max(self.WIDE, len(cells)):
            for i, j in cells:
                if x0 <= i <= x1 and y0 <= j <= y1:
                    found.update(cells[i, j])
            return found
        for i in range(x0, x1 + 1):
            for j in range(y0, y1 + 1):
                if (i, j) in cells:
                    found.update(cells[i, j])
        return found

    def _span(self, box: BBox) -> tuple[int, int, int, int]:
        x0, y0, x1, y1 = box
        cell, floor = self.cell, math.floor
        return floor(x0 / cell), floor(y0 / cell), floor(x1 / cell), floor(y1 / cell)


def _cells(span: tuple[int, int, int, int]) -> int:
    return max(span[2] - span[0] + 1, 0) * max(span[3] - span[1] + 1, 0)


def _keys(span: tuple[int, int, int, int]) -> Iterator[tuple[int, int]]:
    for i in range(span[0], span[2] + 1):
        for j in range(span[1], span[3] + 1):
            yield i, j


class UnionFind:
    def __init__(self):
        self._parent: dict = {}

    def find(self, x):
        root = x
        while (parent := self._parent.setdefault(root, root)) != root:
            root = parent
        while x != root:
            self._parent[x], x = root, self._parent[x]
        return root

    def union(self, a, b) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self._parent[ra] = rb

    def groups(self) -> dict:
        out = defaultdict(list)
        for x in self._parent:  # Parents are registered; find only compresses existing links.
            out[self.find(x)].append(x)
        return out


def best_pairs(candidates: list[tuple[float, int, int]], unpaired: float) -> list[tuple[int, int]]:
    """Optimal one-to-one pairing of (cost, row, column) candidates, solved separately
    for each cluster of rivals. A row left unpaired costs `unpaired`, more than any pair,
    so as many rows as can be are paired."""
    clusters = UnionFind()
    for _, si, ti in candidates:
        clusters.union(("s", si), ("t", ti))
    by_cluster: dict = {}
    for cost, si, ti in candidates:
        by_cluster.setdefault(clusters.find(("s", si)), []).append((cost, si, ti))

    pairs = []
    for group in by_cluster.values():
        rows = sorted({si for _, si, _ in group})
        cols = sorted({ti for _, _, ti in group})
        row, col = {si: k for k, si in enumerate(rows)}, {ti: k for k, ti in enumerate(cols)}
        # Extra columns let a row stay unpaired at a cost.
        cost = np.full((len(rows), len(cols) + len(rows)), unpaired * 10)
        cost[:, len(cols) :] = unpaired
        for c, si, ti in group:
            cost[row[si], col[ti]] = c
        for r, c in zip(*linear_sum_assignment(cost), strict=True):
            if c < len(cols) and cost[r, c] < unpaired:
                pairs.append((rows[r], cols[c]))
    return pairs
