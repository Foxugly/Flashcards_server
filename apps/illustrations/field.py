"""A terrain (`terrain.py`) seen by a camera, to scale.

`render` draws it empty (the base Gemini dresses up as a backdrop), `missing_lines`
tells whether a generated image still shows the lines of that camera.
"""

from __future__ import annotations

import colorsys
import io
import math
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any

from PIL import Image, ImageDraw

from apps.collections_app.errors import ServiceError
from apps.illustrations.terrain import (
    DEFAULT,
    Terrain,
    figures,
    ground_at,
    view_limits,
)

RED, YELLOW, GREEN, WHITE = "#d62828", "#f4c20d", "#2a9d3a", "#ffffff"
PALETTE = {
    "red": RED,
    "yellow": YELLOW,
    "green": GREEN,
    "white": WHITE,
    "blue": "#1f5fc4",
    "orange": "#ee7a1b",
    "black": "#1c1c1c",
}
INK = "#333333"
GHOST = "#8d9499"

SIZE = (2752, 1536)
NEAR = 0.4

Vec = tuple[float, float, float]
Point = tuple[float, float, float]
#: From the axes of an object (along, ahead, z) to the terrain's.
At = Callable[[float, float, float], Vec]

VIEW_KEYS = ("x", "y", "z", "target_x", "target_y", "target_z", "zoom")


@dataclass(frozen=True)
class View:
    """A camera on a terrain: where it is, what it looks at, and its zoom (1 = 53
    degrees wide)."""

    x: float
    y: float
    z: float
    target_x: float
    target_y: float
    target_z: float
    zoom: float
    terrain: Terrain = dataclass_field(
        default_factory=lambda: DEFAULT, compare=False, repr=False
    )

    @classmethod
    def load(cls, data: dict[str, float], terrain: Terrain) -> View:
        """One that was checked when it was saved."""
        return cls(**{k: float(data[k]) for k in VIEW_KEYS}, terrain=terrain)

    @classmethod
    def parse(cls, data: Any, terrain: Terrain = DEFAULT) -> View:
        def bad(detail: str) -> ServiceError:
            return ServiceError("invalid_view", detail)

        if not isinstance(data, dict) or set(data) != set(VIEW_KEYS):
            raise bad(f"A view has exactly: {', '.join(VIEW_KEYS)}.")
        for name, (low, high) in view_limits(terrain).items():
            value = data[name]
            if isinstance(value, bool) or not isinstance(value, int | float):
                raise bad(f"{name} is a number.")
            if not low <= value <= high:  # also refuses NaN
                raise bad(f"{name} goes from {low:g} to {high:g}.")
        view = cls.load(data, terrain)
        if math.hypot(view.x - view.target_x, view.y - view.target_y) < 0.5:
            raise bad("The camera must not be right above what it looks at.")
        return view

    @property
    def split(self) -> bool:
        """At the surface: half above the water, half under it."""
        return self.z < 0.5 and self.terrain["pool"] is not None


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


class Camera:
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
    """One part of a line of the terrain (`of`), of one colour."""

    start: tuple[float, float]
    end: tuple[float, float]
    color: str
    z: float
    of: dict[str, Any]

    @property
    def name(self) -> str:
        return self.of["name"]

    @property
    def length(self) -> float:
        return math.dist(self.start, self.end)

    @property
    def width(self) -> float:
        return self.of["width"]

    def at(self, t: float) -> Vec:
        a, b = self.start, self.end
        return (a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, self.z)


def _parts(terrain: Terrain, line: dict[str, Any]) -> list[Line]:
    out = []
    for part in line["segments"]:
        a, b = part["start"], part["end"]
        z = ground_at(terrain, (a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        z += 0.03 if line["style"] == "floats" else 0.005
        color = PALETTE[part["color"]]
        out.append(Line((a[0], a[1]), (b[0], b[1]), color, z, line))
    return out


def lines(terrain: Terrain = DEFAULT) -> list[Line]:
    return [
        part
        for line in terrain["lines"]
        if not line["forbidden"]
        for part in _parts(terrain, line)
    ]


# --- drawing -----------------------------------------------------------------


class _Scene:
    def __init__(self, view: View, size: tuple[int, int]) -> None:
        self.cam = Camera(view, size)
        self.terrain = view.terrain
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

    def thread(self, a: Vec, b: Vec) -> None:
        if min(self.cam.depth(a), self.cam.depth(b)) < 0.1:
            return
        ends = [self.cam.project(a)[:2], self.cam.project(b)[:2]]
        self.draw.line(ends, fill="#f4f8fa", width=self.px(2))

    def box(self, at: At, x: tuple, y: tuple, z: tuple, side: str, top: str) -> None:
        """`at`: from the axes of an object (along, ahead) to the terrain's."""
        (x0, x1), (y0, y1), (z0, z1) = x, y, z
        nw, ne, sw, se = (
            at(*c, 0)[:2] for c in ((x0, y0), (x1, y0), (x0, y1), (x1, y1))
        )
        faces = [[nw, ne], [nw, sw], [ne, se], [sw, se]]
        faces.sort(
            key=lambda f: (
                -self.cam.depth(((f[0][0] + f[1][0]) / 2, (f[0][1] + f[1][1]) / 2, z0))
            )
        )
        for (ax, ay), (bx, by) in faces:
            self.poly(
                [(ax, ay, z0), (bx, by, z0), (bx, by, z1), (ax, ay, z1)], side, INK
            )
        self.poly([(*c, z1) for c in (nw, ne, se, sw)], top, INK)


def _hall(s: _Scene, view: View) -> None:
    t = view.terrain
    (west, north), (east, south) = t["hall"]["low"], t["hall"]["high"]
    deck, top = t["ground"]["z"], t["hall"]["height"]
    s.poly(
        [
            (west, north, deck),
            (east, north, deck),
            (east, south, deck),
            (west, south, deck),
        ],
        t["ground"]["color"],
    )
    for a, b, color in (
        ((west, north), (east, north), "#cfdbe0"),
        ((west, south), (east, south), "#cfdbe0"),
        ((west, north), (west, south), "#c3d2d9"),
        ((east, north), (east, south), "#c3d2d9"),
    ):
        if top > deck:
            s.poly([(*a, deck), (*b, deck), (*b, top), (*a, top)], color)
    if t["pool"]:
        _pool(s, t["pool"], deck, view.split)
    for zone in t["zones"]:
        (x0, y0), (x1, y1) = zone["low"], zone["high"]
        z = ground_at(t, (x0 + x1) / 2, (y0 + y1) / 2)
        s.poly(
            [(x0, y0, z), (x1, y0, z), (x1, y1, z), (x0, y1, z)], zone["color"], None
        )


def _pool(s: _Scene, pool: dict[str, Any], deck: float, split: bool) -> None:
    (x0, y0), (x1, y1), deep = pool["low"], pool["high"], pool["depth"]
    corners = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    if not split:
        s.poly([(*c, deck) for c in corners], "#8fb9c4")
        s.poly([(*c, 0) for c in corners], "#35b5d6", "#1f6f8b")
        return
    # Half under water: the pool's walls and its floor.
    s.poly([(*c, -deep) for c in corners], "#7fc4d6", "#1f6f8b")
    for i, c in enumerate(corners):
        d = corners[i - 1]
        s.poly([(*d, -deep), (*c, -deep), (*c, 0), (*d, 0)], "#58b2cb", "#1f6f8b")
        s.poly([(*d, 0), (*c, 0), (*c, deck), (*d, deck)], "#e9e2d3", INK)


def _stripe(s: _Scene, line: Line) -> None:
    """Paint on the ground."""
    (ax, ay, z), (bx, by, _) = line.at(0), line.at(1)
    k = line.width / 2 / line.length
    dx, dy = -(by - ay) * k, (bx - ax) * k
    s.poly(
        [
            (ax + dx, ay + dy, z),
            (bx + dx, by + dy, z),
            (bx - dx, by - dy, z),
            (ax - dx, ay - dy, z),
        ],
        line.color,
    )


# --- the objects ---


def _turn(angle: float) -> tuple[float, float]:
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    return (0.0 if abs(c) < 1e-9 else c, 0.0 if abs(s) < 1e-9 else s)


class _Item:
    """An object of the terrain and its own axes: `ahead` where it looks, `along` its
    width."""

    def __init__(self, scene: _Scene, item: dict[str, Any], ghosts: bool) -> None:
        self.s, self.ghosts = scene, ghosts
        self.x, self.y = item["x"], item["y"]
        self.width, self.depth = item["width"], item["depth"]
        self.height, self.seats = item["height"], item["seats"]
        self.color = item["color"]
        self.base = ground_at(scene.terrain, self.x, self.y)
        self.ahead = fx, fy = _turn(item["angle"])
        self.along = (-fy, fx) if fx > 0 or (fx == 0 and fy < 0) else (fy, -fx)

    def at(self, along: float, ahead: float, z: float) -> Vec:
        return (
            self.x + along * self.along[0] + ahead * self.ahead[0],
            self.y + along * self.along[1] + ahead * self.ahead[1],
            z,
        )

    def later(self, paint: Callable[[], None], ahead: float = 0) -> None:
        self.s.later(self.at(0, ahead, 0), paint)


def _lighter(color: str) -> str:
    if color == "#2d5fa6":  # the officials' table, as it always was
        return "#4377c0"
    return "#" + "".join(
        f"{min(255, int(color[i : i + 2], 16) + 26):02x}" for i in (1, 3, 5)
    )


def _darker(color: str) -> str:
    if color == "#b98a58":  # the wood of the benches
        return "#9c6b3f"
    return "#" + "".join(
        f"{int(int(color[i : i + 2], 16) * 0.8):02x}" for i in (1, 3, 5)
    )


def _goal(o: _Item) -> None:
    """Looks at the field; its net hangs behind it."""
    if o.s.cam.depth(o.at(0, -1, 0)) <= 1.5:
        return
    s, half, base, top = o.s, o.width / 2, o.base, o.base + o.height
    front = [o.at(-half, 0, top), o.at(half, 0, top)]
    rear = [o.at(-half, -o.depth, base + 0.05), o.at(half, -o.depth, base + 0.05)]

    def goal() -> None:
        for i in range(1, 16):
            t = i / 16
            for p, q in (
                (_between(front[0], front[1], t), _between(rear[0], rear[1], t)),
                (_between(front[0], rear[0], t), _between(front[1], rear[1], t)),
            ):
                s.thread(p, q)
        for p, q in (
            (rear[0], rear[1]),
            (o.at(-half, 0, base + 0.05), rear[0]),
            (o.at(half, 0, base + 0.05), rear[1]),
            (front[0], rear[0]),
            (front[1], rear[1]),
            (o.at(-half, 0, base), front[0]),
            (o.at(half, 0, base), front[1]),
            (front[0], front[1]),
        ):
            s.bar(p, q, 0.08, o.color)

    o.later(goal)


def _cone(o: _Item) -> None:
    f, s, half = o.s.cam.forward, o.s, o.width / 2

    def cone() -> None:
        dx, dy = -f[1] * half, f[0] * half
        s.poly(
            [
                (o.x - dx, o.y - dy, o.base),
                (o.x + dx, o.y + dy, o.base),
                (o.x, o.y, o.base + o.height),
            ],
            o.color,
            INK,
        )

    s.later((o.x, o.y, o.base), cone)


def _table(o: _Item) -> None:
    """The people behind it look ahead, one of them at a laptop."""
    s, base, top = o.s, o.base, o.base + o.height
    places = [(i - (o.seats - 1) / 2) * 1.4 for i in range(o.seats)]
    seat = -o.depth / 2 - 0.6
    for at in places:

        def person(at: float = at) -> None:
            chair = (base, base + 0.95)
            s.box(
                o.at,
                (at - 0.22, at + 0.22),
                (seat - 0.2, seat + 0.2),
                chair,
                "#8a5a34",
                "#a06a3f",
            )
            back = seat + 0.15
            s.bar(
                o.at(at, back, base + 0.5), o.at(at, back, base + 1.05), 0.4, "#f4f6f7"
            )
            s.ball(o.at(at, back, base + 1.28), 0.13, "#d9a47c")

        s.later(o.at(at, seat, 0), person)

    def table() -> None:
        half, deep = o.width / 2, o.depth / 2
        s.box(
            o.at, (-half, half), (-deep, deep), (base, top), o.color, _lighter(o.color)
        )
        if places:
            at = places[len(places) // 2]
            screen = (top, top + 0.24)
            s.box(
                o.at,
                (at - 0.18, at + 0.18),
                (-0.1, -0.07),
                screen,
                "#4b5358",
                "#4b5358",
            )

    o.later(table)


def _bench(o: _Item) -> None:
    s, base, top = o.s, o.base, o.base + o.height

    def bench() -> None:
        h, w = o.width / 2, o.depth / 2
        for i in (-h + 0.3, h - 0.3):
            for j in (-0.15, 0.15):
                s.bar(o.at(i, j, base), o.at(i, j, top), 0.05, "#6d4a2a")
        edge = [o.at(-h, w, 0), o.at(h, w, 0), o.at(h, -w, 0), o.at(-h, -w, 0)]
        for i, p in enumerate(edge):
            q = edge[i - 1]
            s.poly(
                [
                    (*p[:2], top - 0.08),
                    (*q[:2], top - 0.08),
                    (*q[:2], top),
                    (*p[:2], top),
                ],
                _darker(o.color),
                INK,
            )
        s.poly([(*p[:2], top) for p in edge], o.color, INK)
        for i in range(o.seats) if o.ghosts else ():
            x, y, z = o.at((i - (o.seats - 1) / 2) * 0.7, 0, top)
            s.bar((x, y, z), (x, y, z + 0.55), 0.36, GHOST)
            s.ball((x, y, z + 0.78), 0.13, GHOST)

    o.later(bench)


def _box(o: _Item) -> None:
    def box() -> None:
        half, deep = o.width / 2, o.depth / 2
        o.s.box(
            o.at,
            (-half, half),
            (-deep, deep),
            (o.base, o.base + o.height),
            o.color,
            _lighter(o.color),
        )

    o.later(box)


def _post(o: _Item) -> None:
    foot, top = o.at(0, 0, o.base), o.at(0, 0, o.base + o.height)
    o.later(lambda: o.s.bar(foot, top, o.width, o.color))


def _net(o: _Item) -> None:
    """Two posts and a net between them."""
    s, half, base, top = o.s, o.width / 2, o.base, o.base + o.height

    def net() -> None:
        columns, rows = min(60, max(2, round(o.width / 0.4))), 5
        for i in range(1, columns):
            along = -half + o.width * i / columns
            s.thread(o.at(along, 0, base), o.at(along, 0, top))
        for i in range(rows):
            z = base + o.height * i / rows
            s.thread(o.at(-half, 0, z), o.at(half, 0, z))
        for along in (-half, half):
            s.bar(o.at(along, 0, base), o.at(along, 0, top), 0.08, INK)
        s.bar(o.at(-half, 0, top), o.at(half, 0, top), 0.06, o.color)

    o.later(net)


DRAWN: dict[str, Callable[[_Item], None]] = {
    "goal": _goal,
    "bench": _bench,
    "table": _table,
    "cone": _cone,
    "box": _box,
    "post": _post,
    "net": _net,
}


def _figures(s: _Scene, view: View) -> None:
    for x, y in figures(view.terrain):
        base = ground_at(view.terrain, x, y)
        if s.cam.depth((x, y, base)) < 2.2:
            continue
        dry = view.terrain["pool"] is None or base > 0

        def person(x: float = x, y: float = y, base: float = base) -> None:
            s.bar((x, y, base), (x, y, base + 1.5), 0.4, GHOST)
            s.ball((x, y, base + 1.66), 0.13, GHOST)

        def swimmer(x: float = x, y: float = y) -> None:
            if view.split:  # the whole body: 1.90 m, the head out of the water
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

        s.later((x, y, base), person if dry else swimmer)


def render(view: View, *, ghosts: bool = False, width: int = SIZE[0]) -> Image.Image:
    """The empty field; `ghosts` adds grey figures at the right size (the scale)."""
    size = (width, round(width * SIZE[1] / SIZE[0]))
    s = _Scene(view, size)
    terrain = view.terrain
    _hall(s, view)
    for line in lines(terrain):
        if line.of["style"] == "paint":
            _stripe(s, line)
            continue
        n = max(1, round(line.length / (line.width + 0.01)))
        for i in range(n):
            p = line.at((i + 0.5) / n)

            def bead(p: Vec = p, line: Line = line) -> None:
                s.ball(p, line.width / 2, line.color)

            s.later(p, bead)
    for item in terrain["objects"]:
        DRAWN[item["kind"]](_Item(s, item, ghosts))
    if ghosts:
        _figures(s, view)
    return s.finish()


def png(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


# --- checking a generated image ----------------------------------------------

#: Not the name of a line: the whole picture is another one.
FRAMING = "framing"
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


def _is(pixel: tuple[int, int, int], color: str) -> bool:
    if color in (RED, YELLOW, GREEN, WHITE):
        return _color(pixel) == color
    h, s, v = colorsys.rgb_to_hsv(*(c / 255 for c in pixel))
    if color == PALETTE["black"]:
        return v < 0.35
    low, high = (200, 255) if color == PALETTE["blue"] else (12, 40)
    return s > 0.45 and low < h * 360 < high


def _found(cam: Camera, pixels: Any, line: Line) -> tuple[int, int]:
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
        if not (4 < x < cam.w - 4 and 4 < y < cam.h - 4) or scale * line.width < 3:
            continue  # out of the frame, or too small to judge
        total += 1
        hits += any(
            _is(pixels[q], line.color)
            for q in _around(cam, x, y, scale * line.width * 0.625)
        )
    return hits, total


def _around(cam: Camera, x: float, y: float, reach: float) -> Iterator[tuple[int, int]]:
    r = min(12, max(2, int(reach + 1e-9)))
    for i in range(-r, r + 1):
        for j in range(-r, r + 1):
            yield (
                min(cam.w - 1, max(0, int(x + i))),
                min(cam.h - 1, max(0, int(y + j))),
            )


def missing_lines(view: View, image: Image.Image) -> list[str]:
    """What is wrong with the lines of an image drawn on this view's backdrop:
    `FRAMING`, or the names of the lines lost (or added). Empty when it is right."""
    cam = Camera(view, _CHECK_SIZE)
    pixels = image.convert("RGB").resize(_CHECK_SIZE).load()
    hits = total = 0
    wrong: list[str] = []
    for line in lines(view.terrain):
        # At the surface every line lies on the horizon: few can be judged.
        if not line.of["checked"] or (view.split and not line.of["surface"]):
            continue
        h, n = _found(cam, pixels, line)
        if n < 4:
            continue
        if line.of["framing"]:
            hits, total = hits + h, total + n
        if h / n < FOUND_MIN and line.name not in wrong:
            wrong.append(line.name)
    if total and hits / total < FIELD_MIN:
        return [FRAMING]
    for extra in [] if view.split else view.terrain["lines"]:
        if not extra["forbidden"] or not extra["checked"]:
            continue
        found = [_found(cam, pixels, part) for part in _parts(view.terrain, extra)]
        # A side seen end on, or too far, says nothing: the others decide.
        shares = [h / n for h, n in found if n >= 4]
        if extra["name"] not in wrong and shares and min(shares) > 0.8:
            wrong.append(extra["name"])
    return wrong
