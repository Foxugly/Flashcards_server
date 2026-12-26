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
from apps.illustrations import curves, objects
from apps.illustrations.terrain import (
    DEFAULT,
    Terrain,
    figures,
    ground_at,
    view_limits,
)

RED, YELLOW, GREEN, WHITE = "#d62828", "#f4c20d", "#2a9d3a", "#ffffff"
BLUE, ORANGE, BLACK = "#1f5fc4", "#ee7a1b", "#1c1c1c"
INK = "#333333"
GHOST = "#8d9499"

SIZE = (2752, 1536)
NEAR = 0.4

Vec = tuple[float, float, float]
Point = tuple[float, float, float]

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
    bend: float
    color: str
    z: float
    of: dict[str, Any]

    @property
    def name(self) -> str:
        return self.of["name"]

    @property
    def length(self) -> float:
        return curves.length(self.start, self.end, self.bend)

    @property
    def width(self) -> float:
        return self.of["width"]

    def at(self, t: float) -> Vec:
        return (*curves.at(self.start, self.end, self.bend, t), self.z)

    def drawn(self, t: float) -> bool:
        """Not in a gap between two dashes."""
        dash, gap = self.of["dash"], self.of["gap"]
        return not gap or (t * self.length) % (dash + gap) <= dash

    def strokes(self) -> list[tuple[float, float]]:
        """The straight strokes that draw it, from t to t."""
        long, dash, gap = self.length, self.of["dash"], self.of["gap"]
        spans = [(0.0, 1.0)]
        if gap:
            step = dash + gap
            starts = [i * step for i in range(math.ceil(long / step - 1e-9))]
            spans = [(a / long, min(a + dash, long) / long) for a in starts]
        whole = curves.pieces(self.start, self.end, self.bend)
        out = []
        for a, b in spans:
            n = max(1, math.ceil(whole * (b - a) - 1e-9))
            out += [(a + (b - a) * i / n, a + (b - a) * (i + 1) / n) for i in range(n)]
        return out


def _parts(terrain: Terrain, line: dict[str, Any]) -> list[Line]:
    out = []
    for part in line["segments"]:
        a, b = part["start"], part["end"]
        z = ground_at(terrain, *curves.at(a, b, part["bend"], 0.5))
        z += 0.03 if line["style"] == "floats" else 0.005
        ends = (a[0], a[1]), (b[0], b[1])
        out.append(Line(*ends, part["bend"], part["color"], z, line))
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
        a, b = _same_way(a, b)
        p, q = self.cam.project(a), self.cam.project(b)
        w = max(1, int((p[2] + q[2]) / 2 * thickness))
        self.draw.line([p[:2], q[:2]], fill=INK, width=w + self.px(6))
        self.draw.line([p[:2], q[:2]], fill=fill, width=w)

    def thread(self, a: Vec, b: Vec, fill: str) -> None:
        if min(self.cam.depth(a), self.cam.depth(b)) < 0.1:
            return
        ends = [self.cam.project(p)[:2] for p in _same_way(a, b)]
        self.draw.line(ends, fill=fill, width=self.px(2))

    def hull(self, points: list[Vec], fill: str, outline: str) -> None:
        """The silhouette of a round body: what its points enclose."""
        if min(self.cam.depth(p) for p in points) < NEAR:
            return
        ordered = sorted({self.cam.project(p)[:2] for p in points})
        halves = []
        for row in (ordered, ordered[::-1]):
            half: list[tuple[float, float]] = []
            for p in row:
                while len(half) > 1 and _left(half[-2], half[-1], p) <= 0:
                    half.pop()
                half.append(p)
            halves += half[:-1]
        if len(halves) > 2:
            self.draw.polygon(halves, fill=fill, outline=outline, width=self.px(3))

    def loop(self, points: list[Vec], thickness: float, fill: str) -> None:
        if min(self.cam.depth(p) for p in points) < NEAR:
            return
        spots = [self.cam.project(p) for p in points]
        w = max(1, int(sum(p[2] for p in spots) / len(spots) * thickness))
        line = [p[:2] for p in [*spots, spots[0], spots[1]]]
        self.draw.line(line, fill=INK, width=w + self.px(6), joint="curve")
        self.draw.line(line, fill=fill, width=w, joint="curve")

    def pane(self, points: list[Vec], fill: str, opacity: float) -> None:
        if opacity >= 1:
            self.poly(points, fill, INK)
            return
        before = self.image.copy()
        self.poly(points, fill, INK)
        mixed = Image.blend(before, self.image, opacity)
        self.image.paste(mixed)
        # Its edge stays visible, even on clear glass.
        for i, p in enumerate(points):
            if min(self.cam.depth(points[i - 1]), self.cam.depth(p)) >= NEAR:
                ends = [self.cam.project(q)[:2] for q in (points[i - 1], p)]
                self.draw.line(ends, fill=INK, width=self.px(4))


def _same_way(a: Vec, b: Vec) -> tuple[Vec, Vec]:
    """The two ends in one order whatever the angle of the object: Pillow does not
    draw the same pixels both ways."""
    return (b, a) if a[1] > b[1] + 1e-6 else (a, b)


def _left(a: tuple, b: tuple, c: tuple) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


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
        points = curves.outline(zone["corners"])
        z = ground_at(t, *curves.middle(points))
        s.poly([(*p, z) for p in points], zone["color"], None)


def _pool(s: _Scene, pool: dict[str, Any], deck: float, split: bool) -> None:
    corners, deep = curves.outline(pool["corners"]), pool["depth"]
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
    for a, b in line.strokes():
        left, right = [], []
        for t in (a, b):
            x, y, z = line.at(t)
            dx, dy = _across(line, t)
            left.append((x + dx, y + dy, z))
            right.append((x - dx, y - dy, z))
        s.poly([left[0], left[1], right[1], right[0]], line.color)


def _across(line: Line, t: float) -> tuple[float, float]:
    """From the middle of the line to its edge."""
    if line.bend:
        (ax, ay, _), (bx, by, _) = line.at(t - 1e-4), line.at(t + 1e-4)
    else:
        (ax, ay), (bx, by) = line.start, line.end
    k = line.width / 2 / math.dist((ax, ay), (bx, by))
    return -(by - ay) * k, (bx - ax) * k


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
            if not line.drawn((i + 0.5) / n):
                continue
            p = line.at((i + 0.5) / n)

            def bead(p: Vec = p, line: Line = line) -> None:
                s.ball(p, line.width / 2, line.color)

            s.later(p, bead)
    models = {m["key"]: m for m in terrain["models"]}
    for item in terrain["objects"]:
        base = ground_at(terrain, item["x"], item["y"])
        objects.place(s, models[item["model"]], item, base, ghosts)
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
    if color in (BLUE, ORANGE):
        low, high = (200, 255) if color == BLUE else (12, 40)
        return s > 0.45 and low < h * 360 < high
    r, g, b = (int(color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    hue, strong, light = colorsys.rgb_to_hsv(r, g, b)
    if light < 0.25:
        return v < 0.35
    if strong < 0.2:
        return s < 0.25 and abs(v - light) < 0.25
    apart = abs(h - hue)
    return s > 0.6 * strong - 0.1 and min(apart, 1 - apart) * 360 < 20


def _found(cam: Camera, pixels: Any, line: Line) -> tuple[int, int]:
    """Points of the line found with their colour / points looked at."""
    hits = total = 0
    ends = [cam.project(line.at(t))[:2] for t in ((0, 0.5) if line.bend else (0, 1))]
    if min(cam.depth(line.at(0)), cam.depth(line.at(1))) > 0.5 and (
        math.dist(*ends) < MIN_PIXELS
    ):
        return 0, 0  # seen end on
    n = max(4, int(line.length / 0.1))
    for i in range(n):
        p = line.at((i + 0.5) / n)
        if cam.depth(p) < 0.5 or not line.drawn((i + 0.5) / n):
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
