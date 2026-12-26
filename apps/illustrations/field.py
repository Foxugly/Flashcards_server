"""The water-polo field, to scale: the one place where its dimensions live.

`render` draws it empty from any camera (the base Gemini dresses up as a backdrop),
`missing_lines` tells whether a generated image still shows the lines of that camera.

Metres. x: along the field (goal lines at 0 and 25). y: across it (0 = officials'
table side, 20 = benches side). z: up, 0 = the water surface.
"""

from __future__ import annotations

import colorsys
import io
import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageDraw

from apps.collections_app.errors import ServiceError

LENGTH, WIDTH, DEPTH = 25.0, 20.0, 1.8
#: Open water around the field: behind the goal lines, along the touch lines.
BEHIND, BESIDE = 5.0, 1.0
DECK = 0.3
GOAL_FROM, GOAL_TO, GOAL_HEIGHT, GOAL_DEPTH = 8.5, 11.5, 0.9, 1.1
FLOAT_RADIUS = 0.08
#: Bench centre and half length. Turned 45 degrees, right behind the goal line: the
#: seated players face the centre of the field.
BENCH_BEHIND, BENCH_Y, BENCH_HALF = 2.0, 23.6, 1.9

RED, YELLOW, GREEN, WHITE = "#d62828", "#f4c20d", "#2a9d3a", "#ffffff"
INK = "#333333"
GHOST = "#8d9499"

SIZE = (2752, 1536)
NEAR = 0.4

Vec = tuple[float, float, float]
Point = tuple[float, float, float]

#: name -> (lowest, highest) of each number of a view.
VIEW_LIMITS = {
    "x": (-14.0, 39.0),
    "y": (-12.0, 34.0),
    "z": (0.1, 60.0),
    "target_x": (-5.0, 30.0),
    "target_y": (-5.0, 25.0),
    "target_z": (-1.8, 3.0),
    "zoom": (0.3, 3.0),
}


@dataclass(frozen=True)
class View:
    """A camera: where it is, what it looks at, and its zoom (1 = 53 degrees wide)."""

    x: float
    y: float
    z: float
    target_x: float
    target_y: float
    target_z: float
    zoom: float

    @classmethod
    def parse(cls, data: Any) -> View:
        def bad(detail: str) -> ServiceError:
            return ServiceError("invalid_view", detail)

        if not isinstance(data, dict) or set(data) != set(VIEW_LIMITS):
            raise bad(f"A view has exactly: {', '.join(VIEW_LIMITS)}.")
        for name, (low, high) in VIEW_LIMITS.items():
            value = data[name]
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise bad(f"{name} is a number.")
            if not low <= value <= high:  # also refuses NaN
                raise bad(f"{name} goes from {low:g} to {high:g}.")
        view = cls(**{k: float(v) for k, v in data.items()})
        if math.hypot(view.x - view.target_x, view.y - view.target_y) < 0.5:
            raise bad("The camera must not be right above what it looks at.")
        return view

    @property
    def split(self) -> bool:
        """At the surface: half above the water, half under it."""
        return self.z < 0.5


def _sub(a: Vec, b: Vec) -> Vec:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _dot(a: Vec, b: Vec) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _unit(a: Vec) -> Vec:
    n = math.sqrt(_dot(a, a))
    return (a[0] / n, a[1] / n, a[2] / n)


def _cross(a: Vec, b: Vec) -> Vec:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _between(a: Vec, b: Vec, t: float) -> Vec:
    return (
        a[0] + (b[0] - a[0]) * t,
        a[1] + (b[1] - a[1]) * t,
        a[2] + (b[2] - a[2]) * t,
    )


class _Camera:
    def __init__(self, view: View, size: tuple[int, int]) -> None:
        self.w, self.h = size
        self.at: Vec = (view.x, view.y, view.z)
        self.focal = view.zoom * self.w
        target: Vec = (view.target_x, view.target_y, view.target_z)
        self.forward = _unit(_sub(target, self.at))
        # y grows towards the viewer of the plan: the frame is left-handed.
        self.right = _unit(_cross((0, 0, 1), self.forward))
        up = _cross(self.right, self.forward)
        self.up: Vec = up if up[2] >= 0 else (-up[0], -up[1], -up[2])

    def depth(self, p: Vec) -> float:
        return _dot(_sub(p, self.at), self.forward)

    def project(self, p: Vec) -> Point:
        """Pixel x, y, and how many pixels one metre measures there."""
        v = _sub(p, self.at)
        d = max(_dot(v, self.forward), 1e-3)
        scale = self.focal / d
        return (
            self.w / 2 + scale * _dot(v, self.right),
            self.h / 2 - scale * _dot(v, self.up),
            scale,
        )


# --- the lines ---------------------------------------------------------------


@dataclass(frozen=True)
class Line:
    name: str
    start: tuple[float, float]
    end: tuple[float, float]
    color: str

    @property
    def length(self) -> float:
        return math.dist(self.start, self.end)

    def at(self, t: float) -> Vec:
        a, b = self.start, self.end
        return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, 0.03)


def lines() -> list[Line]:
    out = []
    for y, side in ((0.0, "table"), (WIDTH, "bench")):
        for a, b, c in (
            (0, 2, RED),
            (2, 6, YELLOW),
            (6, 19, GREEN),
            (19, 23, YELLOW),
            (23, 25, RED),
        ):
            out.append(Line(f"touch line ({side} side)", (a, y), (b, y), c))
    for x, sign in ((0.0, -1), (LENGTH, 1)):
        for a, b, c in (
            (0, GOAL_FROM - 2, WHITE),
            (GOAL_FROM - 2, GOAL_FROM, RED),
            (GOAL_TO, GOAL_TO + 2, RED),
            (GOAL_TO + 2, WIDTH - 2, WHITE),
            (WIDTH - 2, WIDTH, RED),
        ):
            out.append(Line("goal line", (x, a), (x, b), c))
        back = x + sign
        out += _reentry(x, back, WIDTH - 2, WIDTH)
        out += _outer(x, sign)
    return out


def _outer(x: float, sign: int) -> list[Line]:
    """White floats outside the field: every line goes on to the walls of the pool, and
    a second line runs 1 m behind the goal line, through the back of the goal."""
    back, wall = x + sign, x + sign * BEHIND
    return [
        Line("outer line", a, b, WHITE)
        for a, b in (
            ((x, 0.0), (wall, 0.0)),
            ((back, WIDTH), (wall, WIDTH)),
            ((x, -BESIDE), (x, 0.0)),
            ((x, WIDTH), (x, WIDTH + BESIDE)),
            ((back, -BESIDE), (back, GOAL_FROM)),
            ((back, GOAL_TO), (back, WIDTH - 2)),
            ((back, WIDTH), (back, WIDTH + BESIDE)),
        )
    ]


def _reentry(x: float, back: float, near: float, far: float) -> list[Line]:
    return [
        Line("re-entry area", (x, near), (back, near), RED),
        Line("re-entry area", (back, near), (back, far), RED),
        Line("re-entry area", (back, far), (x, far), RED),
    ]


def _forbidden() -> list[tuple[str, list[Line]]]:
    """What Gemini likes to add: a second re-entry area on the table side, and red
    floats past the corners of the field (they are white there)."""
    out = [
        ("re-entry area (table side)", _reentry(0.0, -1.0, 2.0, 0.0)),
        ("re-entry area (table side)", _reentry(LENGTH, LENGTH + 1, 2.0, 0.0)),
    ]
    for y in (0.0, WIDTH):
        for a, b in ((-1.5, -4.5), (LENGTH + 1.5, LENGTH + 4.5)):
            out.append(("line past the corner", [Line("", (a, y), (b, y), RED)]))
    return out


# --- drawing -----------------------------------------------------------------


class _Scene:
    def __init__(self, view: View, size: tuple[int, int]) -> None:
        self.cam = _Camera(view, size)
        self.unit = size[0] / SIZE[0]
        self.image = Image.new("RGB", size, "#e4e8ea")
        self.draw = ImageDraw.Draw(self.image)
        self.items: list[tuple[float, Callable[[], None]]] = []

    def px(self, n: float) -> int:
        return max(1, round(n * self.unit))

    def later(self, p: Vec, paint: Callable[[], None]) -> None:
        """Painted from the farthest to the nearest."""
        self.items.append((self.cam.depth(p), paint))

    def finish(self) -> Image.Image:
        for _, paint in sorted(self.items, key=lambda i: -i[0]):
            paint()
        return self.image

    def poly(self, points: list[Vec], fill: str, outline: str | None = None) -> None:
        kept: list[Vec] = []
        for i, p in enumerate(points):
            before = points[i - 1]
            a, b = self.cam.depth(before) - NEAR, self.cam.depth(p) - NEAR
            if (a < 0) != (b < 0):
                kept.append(_between(before, p, a / (a - b)))
            if b >= 0:
                kept.append(p)
        if len(kept) > 2:
            self.draw.polygon(
                [self.cam.project(p)[:2] for p in kept],
                fill=fill,
                outline=outline,
                width=self.px(3),
            )

    def ball(self, p: Vec, radius: float, fill: str) -> None:
        if self.cam.depth(p) < NEAR:
            return
        x, y, s = self.cam.project(p)
        r = radius * s
        self.draw.ellipse(
            [x - r, y - r, x + r, y + r],
            fill=fill,
            outline=INK,
            width=max(1, int(r * 0.08)),
        )

    def bar(self, a: Vec, b: Vec, thickness: float, fill: str) -> None:
        if min(self.cam.depth(a), self.cam.depth(b)) < NEAR:
            return
        p, q = self.cam.project(a), self.cam.project(b)
        w = max(1, int((p[2] + q[2]) / 2 * thickness))
        self.draw.line([p[:2], q[:2]], fill=INK, width=w + self.px(6))
        self.draw.line([p[:2], q[:2]], fill=fill, width=w)

    def box(self, x: tuple, y: tuple, z: tuple, side: str, top: str) -> None:
        (x0, x1), (y0, y1), (z0, z1) = x, y, z
        faces = [
            [(x0, y0), (x1, y0)],
            [(x0, y0), (x0, y1)],
            [(x1, y0), (x1, y1)],
            [(x0, y1), (x1, y1)],
        ]
        faces.sort(
            key=lambda f: (
                -self.cam.depth(((f[0][0] + f[1][0]) / 2, (f[0][1] + f[1][1]) / 2, z0))
            )
        )
        for (ax, ay), (bx, by) in faces:
            self.poly(
                [(ax, ay, z0), (bx, by, z0), (bx, by, z1), (ax, ay, z1)], side, INK
            )
        self.poly([(x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1)], top, INK)


def _hall(s: _Scene, split: bool) -> None:
    west, east, north, south, top = -14.0, 39.0, -12.0, 34.0, 9.0
    s.poly(
        [
            (west, north, DECK),
            (east, north, DECK),
            (east, south, DECK),
            (west, south, DECK),
        ],
        "#d9cfbd",
    )
    for a, b, color in (
        ((west, north), (east, north), "#cfdbe0"),
        ((west, south), (east, south), "#cfdbe0"),
        ((west, north), (west, south), "#c3d2d9"),
        ((east, north), (east, south), "#c3d2d9"),
    ):
        s.poly([(*a, DECK), (*b, DECK), (*b, top), (*a, top)], color)
    x0, x1, y0, y1 = -BEHIND, LENGTH + BEHIND, -BESIDE, WIDTH + BESIDE
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    if not split:
        s.poly([(*c, DECK) for c in corners], "#8fb9c4")
        s.poly([(*c, 0) for c in corners], "#35b5d6", "#1f6f8b")
        return
    # Half under water: the pool's walls and its floor, 1.80 m down.
    s.poly([(*c, -DEPTH) for c in corners], "#7fc4d6", "#1f6f8b")
    for i, c in enumerate(corners):
        d = corners[i - 1]
        s.poly([(*d, -DEPTH), (*c, -DEPTH), (*c, 0), (*d, 0)], "#58b2cb", "#1f6f8b")
        s.poly([(*d, 0), (*c, 0), (*c, DECK), (*d, DECK)], "#e9e2d3", INK)


def _goal(s: _Scene, x: float, sign: int) -> None:
    a, b, back = GOAL_FROM, GOAL_TO, x + sign * GOAL_DEPTH
    front = [(x, a, GOAL_HEIGHT), (x, b, GOAL_HEIGHT)]
    rear = [(back, a, 0.05), (back, b, 0.05)]
    for i in range(1, 16):
        t = i / 16
        for p, q in (
            (_between(front[0], front[1], t), _between(rear[0], rear[1], t)),
            (_between(front[0], rear[0], t), _between(front[1], rear[1], t)),
        ):
            s.draw.line(
                [s.cam.project(p)[:2], s.cam.project(q)[:2]],
                fill="#f4f8fa",
                width=s.px(2),
            )
    for p, q in (
        (rear[0], rear[1]),
        ((x, a, 0.05), rear[0]),
        ((x, b, 0.05), rear[1]),
        (front[0], rear[0]),
        (front[1], rear[1]),
        ((x, a, 0.0), front[0]),
        ((x, b, 0.0), front[1]),
        (front[0], front[1]),
    ):
        s.bar(p, q, 0.08, WHITE)


def _markers(s: _Scene) -> None:
    f = s.cam.forward
    for y in (-1.6, WIDTH + 1.6):
        for x, color in (
            (0, WHITE),
            (2, RED),
            (5, RED),
            (6, YELLOW),
            (12.5, WHITE),
            (19, YELLOW),
            (20, RED),
            (23, RED),
            (25, WHITE),
        ):

            def cone(x: float = x, y: float = y, color: str = color) -> None:
                dx, dy = -f[1] * 0.15, f[0] * 0.15
                s.poly(
                    [(x - dx, y - dy, DECK), (x + dx, y + dy, DECK), (x, y, 0.65)],
                    color,
                    INK,
                )

            s.later((x, y, DECK), cone)


def _table(s: _Scene) -> None:
    """Four officials facing the water, one of them at a laptop."""
    for x in (10.4, 11.8, 13.2, 14.6):

        def official(x: float = x) -> None:
            chair = (DECK, DECK + 0.95)
            s.box((x - 0.22, x + 0.22), (-5.2, -4.8), chair, "#8a5a34", "#a06a3f")
            s.bar((x, -4.85, DECK + 0.5), (x, -4.85, DECK + 1.05), 0.4, "#f4f6f7")
            s.ball((x, -4.85, DECK + 1.28), 0.13, "#d9a47c")

        s.later((x, -5.0, 0), official)

    def table() -> None:
        top = DECK + 0.75
        s.box((9.5, 15.5), (-4.4, -3.6), (DECK, top), "#2d5fa6", "#4377c0")
        s.box((13.02, 13.38), (-4.1, -4.07), (top, top + 0.24), "#4b5358", "#4b5358")

    s.later((12.5, -4.0, 0), table)


def _benches(s: _Scene, ghosts: bool) -> None:
    k = math.sqrt(0.5)
    for sign, cx in ((-1, -BENCH_BEHIND), (1, LENGTH + BENCH_BEHIND)):

        def at(along: float, ahead: float, z: float, cx=cx, sign=sign) -> Vec:
            return (
                cx - sign * k * (along + ahead),
                BENCH_Y + k * (along - ahead),
                z,
            )

        def bench(at: Any = at) -> None:
            h, w, top = BENCH_HALF, 0.22, DECK + 0.45
            for i in (-h + 0.3, h - 0.3):
                for j in (-0.15, 0.15):
                    s.bar(at(i, j, DECK), at(i, j, top), 0.05, "#6d4a2a")
            edge = [at(-h, w, 0), at(h, w, 0), at(h, -w, 0), at(-h, -w, 0)]
            for i, p in enumerate(edge):
                q = edge[i - 1]
                s.poly(
                    [
                        (*p[:2], top - 0.08),
                        (*q[:2], top - 0.08),
                        (*q[:2], top),
                        (*p[:2], top),
                    ],
                    "#9c6b3f",
                    INK,
                )
            s.poly([(*p[:2], top) for p in edge], "#b98a58", INK)

        def seated(at: Any = at, bench: Any = bench) -> None:
            bench()
            for along in (-1.4, -0.7, 0.0, 0.7, 1.4) if ghosts else ():
                x, y, z = at(along, 0, DECK + 0.45)
                s.bar((x, y, z), (x, y, z + 0.55), 0.36, GHOST)
                s.ball((x, y, z + 0.78), 0.13, GHOST)

        s.later((cx, BENCH_Y, 0), seated)


#: Where the grey scale figures float.
_FIGURES = (
    (1.0, 10.0),
    (2.5, 14.5),
    (3.5, 6.5),
    (5.5, 11.0),
    (8.5, 15.5),
    (9.5, 8.0),
    (13.0, 11.5),
    (16.5, 6.0),
    (18.0, 14.0),
    (21.5, 9.0),
    (24.0, 10.0),
)


def _figures(s: _Scene, split: bool) -> None:
    for x, y in _FIGURES:
        if s.cam.depth((x, y, 0)) < 2.2:
            continue

        def swimmer(x: float = x, y: float = y) -> None:
            if split:  # the whole body: 1.90 m, the head out of the water
                s.bar((x, y, -0.75), (x, y, -1.5), 0.24, GHOST)
                s.bar((x, y, -0.05), (x, y, -0.75), 0.42, GHOST)
            px, py, m = s.cam.project((x, y, 0))
            s.draw.polygon(
                [
                    (px - 0.24 * m, py),
                    (px - 0.21 * m, py - 0.12 * m),
                    (px + 0.21 * m, py - 0.12 * m),
                    (px + 0.24 * m, py),
                ],
                fill=GHOST,
                outline=INK,
            )
            s.draw.ellipse(
                [px - 0.1 * m, py - 0.38 * m, px + 0.1 * m, py - 0.1 * m],
                fill=GHOST,
                outline=INK,
            )

        s.later((x, y, 0), swimmer)


def render(view: View, *, ghosts: bool = False, width: int = SIZE[0]) -> Image.Image:
    """The empty field; `ghosts` adds grey figures at the right size (the scale)."""
    size = (width, round(width * SIZE[1] / SIZE[0]))
    s = _Scene(view, size)
    _hall(s, view.split)
    for line in lines():
        n = max(1, round(line.length / 0.17))
        for i in range(n):
            p = line.at((i + 0.5) / n)

            def bead(p: Vec = p, color: str = line.color) -> None:
                s.ball(p, FLOAT_RADIUS, color)

            s.later(p, bead)
    for x, sign in ((0.0, -1), (LENGTH, 1)):
        if s.cam.depth((x + sign, 10, 0)) > 1.5:
            s.later((x, 10, 0), lambda x=x, sign=sign: _goal(s, x, sign))
    _markers(s)
    _table(s)
    _benches(s, ghosts)
    if ghosts:
        _figures(s, view.split)
    return s.finish()


def png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


# --- checking a generated image ----------------------------------------------

_CHECK_SIZE = (1376, 768)
MIN_PIXELS = 25
#: A line is lost when fewer of its points are found (a player may hide some).
FOUND_MIN = 0.5
#: Below this share of all the points, it is another field (or another framing).
FIELD_MIN = 0.85


def _color(pixel: tuple[int, int, int]) -> str | None:
    h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in pixel))
    h *= 360
    if s < 0.22 and v > 0.6:
        return WHITE
    if s < 0.35:
        return None
    if h < 18 or h > 340:
        return RED
    if 35 < h < 62:
        return YELLOW
    if 85 < h < 165:
        return GREEN
    return None


def _found(cam: _Camera, pixels: Any, line: Line) -> tuple[int, int]:
    """Points of the line found with their colour / points looked at."""
    hits = total = 0
    ends = [cam.project(line.at(t))[:2] for t in (0, 1)]
    if min(cam.depth(line.at(0)), cam.depth(line.at(1))) > 0.5 and (
        math.dist(*ends) < MIN_PIXELS
    ):
        return 0, 0  # seen end on
    n = max(4, int(line.length / 0.1))
    for i in range(n):
        p = line.at((i + 0.5) / n)
        if cam.depth(p) < 0.5:
            continue
        x, y, scale = cam.project(p)
        if not (4 < x < cam.w - 4 and 4 < y < cam.h - 4) or scale * 0.16 < 3:
            continue  # out of the frame, or too small to judge
        total += 1
        hits += any(_color(pixels[q]) == line.color for q in _around(cam, x, y, scale))
    return hits, total


def _around(
    cam: _Camera, x: float, y: float, scale: float
) -> Iterator[tuple[int, int]]:
    r = max(2, int(scale * 0.1))
    for i in range(-r, r + 1):
        for j in range(-r, r + 1):
            yield (
                min(cam.w - 1, max(0, int(x + i))),
                min(cam.h - 1, max(0, int(y + j))),
            )


def missing_lines(view: View, image: Image.Image) -> list[str]:
    """What is wrong with the field of an image drawn on this view's backdrop:
    `framing`, or the names of the lines lost (or added). Empty when it is right."""
    cam = _Camera(view, _CHECK_SIZE)
    pixels = image.convert("RGB").resize(_CHECK_SIZE).load()
    hits = total = 0
    wrong: list[str] = []
    # At the surface every line lies on the horizon: only the goal line can be judged.
    judged = [ln for ln in lines() if not view.split or ln.name == "goal line"]
    for line in judged:
        h, n = _found(cam, pixels, line)
        if n < 4:
            continue
        if line.name != "outer line":  # backdrops made before them: same field
            hits, total = hits + h, total + n
        if h / n < FOUND_MIN and line.name not in wrong:
            wrong.append(line.name)
    if total and hits / total < FIELD_MIN:
        return ["framing"]
    for name, group in [] if view.split else _forbidden():
        found = [_found(cam, pixels, line) for line in group]
        # A side seen end on, or too far, says nothing: the others decide.
        shares = [h / n for h, n in found if n >= 4]
        if name not in wrong and shares and min(shares) > 0.8:
            wrong.append(name)
    return wrong
