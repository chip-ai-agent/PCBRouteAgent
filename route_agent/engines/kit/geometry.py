"""Plane geometry for the raw-copper kit: distances between segments, points and pad rectangles,
and the octilinear paths a hop may take."""
from __future__ import annotations

import math

Point = tuple[float, float]
EPS = 1e-9


def pt_seg_dist(p: Point, a: Point, b: Point) -> float:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    l2 = dx * dx + dy * dy
    if l2 < EPS:
        return math.hypot(p[0] - ax, p[1] - ay)
    t = max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / l2))
    return math.hypot(p[0] - (ax + t * dx), p[1] - (ay + t * dy))


def _orient(a: Point, b: Point, c: Point) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def segs_intersect(a: Point, b: Point, c: Point, d: Point) -> bool:
    o1, o2, o3, o4 = _orient(a, b, c), _orient(a, b, d), _orient(c, d, a), _orient(c, d, b)
    return (o1 * o2 < 0) and (o3 * o4 < 0)


def seg_seg_dist(a: Point, b: Point, c: Point, d: Point) -> float:
    if segs_intersect(a, b, c, d):
        return 0.0
    return min(pt_seg_dist(a, c, d), pt_seg_dist(b, c, d), pt_seg_dist(c, a, b), pt_seg_dist(d, a, b))


def pt_rect_dist(p: Point, rect: list[float]) -> float:
    """Distance from a point to an axis-aligned rectangle ``[x1, y1, x2, y2]`` (0 inside)."""
    dx = max(rect[0] - p[0], 0.0, p[0] - rect[2])
    dy = max(rect[1] - p[1], 0.0, p[1] - rect[3])
    return math.hypot(dx, dy)


def seg_rect_dist(a: Point, b: Point, rect: list[float]) -> float:
    x1, y1, x2, y2 = rect
    if pt_rect_dist(a, rect) == 0.0 or pt_rect_dist(b, rect) == 0.0:
        return 0.0
    corners = [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
    return min(seg_seg_dist(a, b, corners[i], corners[(i + 1) % 4]) for i in range(4))


def pad_rect(pad, grow: float = 0.0) -> list[float]:
    hw, hh = float(pad.width_mm) / 2 + grow, float(pad.height_mm) / 2 + grow
    return [pad.x_mm - hw, pad.y_mm - hh, pad.x_mm + hw, pad.y_mm + hh]


def octilinear_paths(a: Point, b: Point, flipped: bool = False) -> list[list[Point]]:
    """Candidate polylines from ``a`` to ``b`` with 45 / 90 degree corners only: the straight
    segment when the two points already line up, otherwise the two 45-degree doglegs (diagonal
    first / straight first; ``flipped`` swaps their order) and then the two L shapes."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    if math.hypot(dx, dy) < EPS:
        return [[a]]
    if abs(dx) < 1e-6 or abs(dy) < 1e-6 or abs(abs(dx) - abs(dy)) < 1e-6:
        return [[a, b]]
    d = min(abs(dx), abs(dy))
    sx, sy = math.copysign(1.0, dx), math.copysign(1.0, dy)
    diag_first = [a, (a[0] + sx * d, a[1] + sy * d), b]
    straight_first = [a, (b[0] - sx * d, b[1] - sy * d), b]
    doglegs = [straight_first, diag_first] if flipped else [diag_first, straight_first]
    return doglegs + [[a, (b[0], a[1]), b], [a, (a[0], b[1]), b]]
