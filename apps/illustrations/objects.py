"""The objects of a terrain: models made of simple parts, and their drawing.

A model has its own axes, in metres: `along` (its width), `ahead` (where it looks) and
up, from the middle of its foot. An object places a model on the terrain. Nothing here
knows a goal or a table: a preset or the owner puts them together.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from apps.illustrations.shapes import KEY, Bad, number, text

if TYPE_CHECKING:
    from apps.illustrations.field import Vec, _Scene

MODELS_MAX, PARTS_MAX, NAME_MAX = 60, 80, 80
SPAN = (-50.0, 50.0)
_SIZE = (0.005, 50.0)
_COUNT = (1, 60)

#: kind -> (fewest points, most points, name and limits of each size)
PARTS: dict[str, tuple[int, int, tuple[tuple[str, tuple[float, float]], ...]]] = {
    "box": (1, 1, (("width", _SIZE), ("depth", _SIZE), ("height", _SIZE))),
    "cylinder": (1, 1, (("bottom", _SIZE), ("top", _SIZE), ("height", _SIZE))),
    "cone": (1, 1, (("width", _SIZE), ("height", _SIZE))),
    "ball": (1, 1, (("diameter", _SIZE),)),
    "bar": (2, 2, (("thickness", _SIZE),)),
    "ring": (1, 1, (("diameter", _SIZE), ("thickness", _SIZE), ("tilt", (0, 180)))),
    "panel": (3, 12, (("opacity", (0.0, 1.0)),)),
    "net": (4, 4, (("columns", _COUNT), ("rows", _COUNT))),
}
KINDS = tuple(PARTS)
INK = "#333333"
_AROUND = 32
#: An object nearer than this to the camera would fill the picture.
_TOO_NEAR = 0.6


# --- checking what is sent ---------------------------------------------------------


def _n(value: Any, what: str, limits: tuple[float, float], bad: Bad) -> float:
    n = number(value, what, limits, bad)
    return int(n) if n.is_integer() else round(n, 3)


def _part(value: Any, bad: Bad, color: Callable[[Any], str]) -> dict[str, Any]:
    keys = {"kind", "points", "size", "angle", "color", "top", "ghost"}
    if not isinstance(value, dict) or set(value) != keys:
        raise bad(f"A part has exactly: {', '.join(sorted(keys))}.")
    kind = value["kind"]
    if not isinstance(kind, str) or kind not in PARTS:
        raise bad(f"The kind of a part is one of: {', '.join(KINDS)}.")
    least, most, sizes = PARTS[kind]
    points, size = value["points"], value["size"]
    if not isinstance(points, list) or not least <= len(points) <= most:
        raise bad(f"A {kind} has {least} to {most} points.")
    if not isinstance(size, list) or len(size) != len(sizes):
        raise bad(f"The size of a {kind}: {', '.join(n for n, _ in sizes)}.")
    kept = []
    for point in points:
        if not isinstance(point, list) or len(point) != 3:
            raise bad("A point of a part is [along, ahead, up].")
        kept.append([_n(n, "A point of a part", SPAN, bad) for n in point])
    if kind == "bar" and math.dist(*kept) < 0.005:
        raise bad("The two ends of a bar are apart.")
    if not isinstance(value["ghost"], bool):
        raise bad("ghost is true or false.")
    measured = [
        _n(n, f"The {name} of a {kind}", limits, bad)
        for n, (name, limits) in zip(size, sizes, strict=True)
    ]
    if kind == "net" and any(not isinstance(n, int) for n in measured):
        raise bad("The columns and rows of a net are whole numbers.")
    return {
        "kind": kind,
        "points": kept,
        "size": measured,
        "angle": _n(value["angle"], "The angle of a part", (-360, 360), bad) % 360,
        "color": None if value["color"] is None else color(value["color"]),
        "top": None if value["top"] is None else color(value["top"]),
        "ghost": value["ghost"],
    }


def parse_model(value: Any, bad: Bad, color: Callable[[Any], str]) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != {"key", "name", "layered", "parts"}:
        raise bad("A model has exactly: key, name, layered, parts.")
    key, parts = value["key"], value["parts"]
    if not isinstance(key, str) or not KEY.fullmatch(key):
        raise bad("A key has 1 to 40 lowercase letters, digits or hyphens.")
    name = text(value["name"], NAME_MAX, "The name of a model", bad).strip()
    if not name:
        raise bad("A model has a name.")
    if not isinstance(value["layered"], bool):
        raise bad("layered is true or false.")
    if not isinstance(parts, list) or not 1 <= len(parts) <= PARTS_MAX:
        raise bad(f"A model has 1 to {PARTS_MAX} parts.")
    return {
        "key": key,
        "name": name,
        "layered": value["layered"],
        "parts": [_part(p, bad, color) for p in parts],
    }


# --- drawing -----------------------------------------------------------------------


def _turn(angle: float) -> tuple[float, float]:
    c, s = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    return (0.0 if abs(c) < 1e-9 else c, 0.0 if abs(s) < 1e-9 else s)


def lighter(color: str) -> str:
    return "#" + "".join(
        f"{min(255, int(color[i : i + 2], 16) + 26):02x}" for i in (1, 3, 5)
    )


class _Placed:
    """An object on the terrain, and its own axes; `s` is None to measure it only."""

    def __init__(self, s: Any, item: dict[str, Any], base: float) -> None:
        self.s, self.base = s, base + item["z"]
        self.x, self.y, self.scale = item["x"], item["y"], item["scale"]
        self.color = item["color"]
        self.ahead = fx, fy = _turn(item["angle"])
        self.along = (-fy, fx)

    def at(self, along: float, ahead: float, up: float) -> Vec:
        along, ahead = along * self.scale, ahead * self.scale
        return (
            self.x + along * self.along[0] + ahead * self.ahead[0],
            self.y + along * self.along[1] + ahead * self.ahead[1],
            self.base + up * self.scale,
        )

    def around(self, part: dict[str, Any]) -> Callable[[float, float, float], Vec]:
        """The axes of a part, turned around its own point."""
        px, py, pz = part["points"][0]
        c, s = _turn(part["angle"])
        return lambda a, b, z: self.at(px + a * c - b * s, py + a * s + b * c, pz + z)


def _box(o: _Placed, part: dict[str, Any], color: str) -> None:
    w, d, h = part["size"]
    spot = o.around(part)
    top = part["top"] or lighter(color)
    foot = [spot(*c, 0) for c in _corners(w / 2, d / 2)]
    head = [spot(*c, h) for c in _corners(w / 2, d / 2)]
    sides = [[0, 1], [0, 2], [1, 3], [2, 3]]
    cam = o.s.cam

    def far(side: list[int]) -> float:
        (ax, ay, z), (bx, by, _) = foot[side[0]], foot[side[1]]
        return -cam.depth(((ax + bx) / 2, (ay + by) / 2, z))

    for i, j in sorted(sides, key=far):
        o.s.poly([foot[i], foot[j], head[j], head[i]], color, INK)
    if cam.at[2] < foot[0][2]:  # seen from below
        o.s.poly([foot[k] for k in (0, 1, 3, 2)], color, INK)
        return
    o.s.poly([head[k] for k in (0, 1, 3, 2)], top, INK)


def _corners(a: float, b: float) -> list[tuple[float, float]]:
    return [(-a, -b), (a, -b), (-a, b), (a, b)]


def _cylinder(o: _Placed, part: dict[str, Any], color: str) -> None:
    bottom, top, h = part["size"]
    spot, s = o.around(part), o.s

    def circle(diameter: float, z: float) -> list[Vec]:
        r = diameter / 2
        turns = [2 * math.pi * i / _AROUND for i in range(_AROUND)]
        return [spot(r * math.cos(t), r * math.sin(t), z) for t in turns]

    foot, head = circle(bottom, 0), circle(top, h)
    s.hull(foot + head, color, INK)
    above = s.cam.at[2] > head[0][2]
    if above or s.cam.at[2] < foot[0][2]:
        cap = part["top"] or lighter(color)
        s.poly(head if above else foot, cap, INK)


def _cone(o: _Placed, part: dict[str, Any], color: str) -> None:
    """Always faces the camera."""
    half, h = part["size"][0] / 2 * o.scale, part["size"][1]
    x, y, z = o.at(*part["points"][0])
    f = o.s.cam.forward
    dx, dy = -f[1] * half, f[0] * half
    tip = o.around(part)(0, 0, h)
    o.s.poly([(x - dx, y - dy, z), (x + dx, y + dy, z), tip], color, INK)


def _ball(o: _Placed, part: dict[str, Any], color: str) -> None:
    o.s.ball(o.at(*part["points"][0]), part["size"][0] / 2 * o.scale, color)


def _bar(o: _Placed, part: dict[str, Any], color: str) -> None:
    a, b = part["points"]
    o.s.bar(o.at(*a), o.at(*b), part["size"][0] * o.scale, color)


def _ring(o: _Placed, part: dict[str, Any], color: str) -> None:
    """Flat at 0 degrees, upright and facing ahead at 90."""
    diameter, thickness, tilt = part["size"]
    spot, r = o.around(part), diameter / 2
    c, up = _turn(tilt)
    points = []
    for i in range(_AROUND):
        a = 2 * math.pi * i / _AROUND
        points.append(spot(r * math.cos(a), r * math.sin(a) * c, r * math.sin(a) * up))
    o.s.loop(points, thickness * o.scale, color)


def _panel(o: _Placed, part: dict[str, Any], color: str) -> None:
    o.s.pane([o.at(*p) for p in part["points"]], color, part["size"][0])


def _net(o: _Placed, part: dict[str, Any], color: str) -> None:
    """Threads inside four corners, given one after the other."""
    a, b, c, d = (o.at(*p) for p in part["points"])
    columns, rows = part["size"]
    for i in range(1, columns):
        t = i / columns
        o.s.thread(_mix(a, b, t), _mix(d, c, t), color)
    for i in range(1, rows):
        t = i / rows
        o.s.thread(_mix(a, d, t), _mix(b, c, t), color)


def _mix(a: Vec, b: Vec, t: float) -> Vec:
    return (
        a[0] + (b[0] - a[0]) * t,
        a[1] + (b[1] - a[1]) * t,
        a[2] + (b[2] - a[2]) * t,
    )


_DRAWN: dict[str, Callable[[_Placed, dict[str, Any], str], None]] = {
    "box": _box,
    "cylinder": _cylinder,
    "cone": _cone,
    "ball": _ball,
    "bar": _bar,
    "ring": _ring,
    "panel": _panel,
    "net": _net,
}


def outline(model: dict[str, Any], item: dict[str, Any], base: float) -> list[Vec]:
    """Points around each part, without drawing it: where the object is."""
    o = _Placed(None, item, base)
    out: list[Vec] = []
    for part in model["parts"]:
        if part["ghost"]:
            continue
        kind, size = part["kind"], part["size"]
        if kind in ("bar", "panel", "net"):
            out += [o.at(*p) for p in part["points"]]
            continue
        a = b = size[0] / 2
        low, high = 0.0, size[-1]
        if kind == "box":
            b = size[1] / 2
        elif kind == "cylinder":
            a = b = max(size[0], size[1]) / 2
        elif kind in ("ball", "ring"):
            low, high = -a, a
        spot = o.around(part)
        out += [spot(i, j, z) for i in (-a, a) for j in (-b, b) for z in (low, high)]
    return out


def place(
    s: _Scene, model: dict[str, Any], item: dict[str, Any], base: float, ghosts: bool
) -> None:
    """Painted with the rest of the scene, from the farthest to the nearest."""
    o = _Placed(s, item, base)
    parts = [p for p in model["parts"] if ghosts or not p["ghost"]]
    middles = {}
    for i, part in enumerate(parts):
        n = len(part["points"])
        a, b, z = (sum(p[k] for p in part["points"]) / n for k in range(3))
        up = part["size"][-1] / 2 if part["kind"] in ("box", "cylinder", "cone") else 0
        middles[i] = s.cam.depth(o.at(a, b, z + up))
    if not parts or min(middles.values()) < _TOO_NEAR:
        return
    # The figures of the scale come last, the farthest first.
    order = sorted(
        range(len(parts)),
        key=lambda i: (
            parts[i]["ghost"],
            0 if model["layered"] and not parts[i]["ghost"] else -middles[i],
        ),
    )

    def paint() -> None:
        for i in order:
            part = parts[i]
            _DRAWN[part["kind"]](o, part, part["color"] or o.color)

    s.later((o.x, o.y, 0), paint)
