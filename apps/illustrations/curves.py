"""Lines that may bend, on the plan of a terrain.

`bend` is how far the middle of a part leaves the straight line between its ends, in
metres: 0 = straight, positive = to the left of who walks from start to end (seen from
above). Half a circle bends by half its length; a circle is two of them.
"""

from __future__ import annotations

import math
from typing import Any

Place = tuple[float, float]

#: One straight piece for so many radians of a curve.
STEP = math.radians(7.5)


def at(start: Any, end: Any, bend: float, t: float) -> Place:
    dx, dy = end[0] - start[0], end[1] - start[1]
    if not bend:
        return (start[0] + dx * t, start[1] + dy * t)
    chord = math.hypot(dx, dy)
    ux, uy = dx / chord, dy / chord
    radius = _radius(chord, bend)
    turn = 2 * math.atan(2 * bend / chord) * (2 * t - 1)
    along = radius * math.sin(turn)
    aside = radius * math.cos(turn) + bend - radius
    mx, my = (start[0] + end[0]) / 2, (start[1] + end[1]) / 2
    return (mx + ux * along + uy * aside, my + uy * along - ux * aside)


def _radius(chord: float, bend: float) -> float:
    return (chord * chord / 4 + bend * bend) / (2 * bend)


def length(start: Any, end: Any, bend: float) -> float:
    chord = math.dist(start, end)
    if not bend:
        return chord
    return abs(_radius(chord, bend) * 4 * math.atan(2 * bend / chord))


def pieces(start: Any, end: Any, bend: float) -> int:
    """How many straight pieces make this part."""
    if not bend:
        return 1
    turn = abs(4 * math.atan(2 * bend / math.dist(start, end)))
    return max(2, math.ceil(turn / STEP))


def outline(corners: list[dict[str, Any]]) -> list[Place]:
    """The points of a closed shape; each corner says how the side after it bends."""
    out: list[Place] = []
    for i, corner in enumerate(corners):
        a, b, bend = corner["at"], corners[(i + 1) % len(corners)]["at"], corner["bend"]
        n = pieces(a, b, bend)
        out.append((a[0], a[1]))
        out += [at(a, b, bend, k / n) for k in range(1, n)]
    return out


def middle(points: list[Place]) -> Place:
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2


def inside(points: list[Place], x: float, y: float) -> bool:
    """The edge counts as inside."""
    within = False
    for i, (bx, by) in enumerate(points):
        ax, ay = points[i - 1]
        side = (bx - ax) * (y - ay) - (by - ay) * (x - ax)
        if (
            abs(side) < 1e-9
            and min(ax, bx) - 1e-9 <= x <= max(ax, bx) + 1e-9
            and min(ay, by) - 1e-9 <= y <= max(ay, by) + 1e-9
        ):
            return True
        if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
            within = not within
    return within
