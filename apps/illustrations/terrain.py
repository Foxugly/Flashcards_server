"""The terrain of a collection: what every view of it draws, in metres.

x and y on the plan, seen from above; z up, 0 = the water, or the floor without a pool.
A preset gives it (`presets/`), locked or not; a collection keeps its own copy once it
changes something (`Collection.terrain`). `field.py` draws it and checks its lines.
"""

from __future__ import annotations

import math
import re
from typing import TYPE_CHECKING, Any

from apps.collections_app.errors import ServiceError
from apps.illustrations import presets
from apps.illustrations.shapes import number, text

if TYPE_CHECKING:
    from apps.collections_app.models import Collection

Terrain = dict[str, Any]

COLORS = ("white", "red", "yellow", "green", "blue", "orange", "black")
KINDS = ("goal", "bench", "table", "cone", "box", "post", "net")
STYLES = ("floats", "paint")
LINES_MAX, SEGMENTS_MAX, OBJECTS_MAX, ZONES_MAX, FIGURES_MAX = 60, 40, 100, 30, 40
#: All the floats of a terrain, one after the other: each one is drawn.
FLOATS_MAX = 2000.0
NAME_MAX, PROBLEM_MAX, SEATS_MAX = 80, 300, 20
#: Any place, before it is compared with the hall.
PLACE = (-200.0, 200.0)
WALL_MIN = 2.0

DEFAULT: Terrain = presets.load(presets.DEFAULT)["terrain"]
KEYS = set(DEFAULT)


def bad(detail: str) -> ServiceError:
    return ServiceError("invalid_terrain", detail)


def of(collection: Collection) -> Terrain:
    own = collection.terrain
    return presets.load(collection.preset)["terrain"] if own is None else own


def snapshot(terrain: Terrain) -> Terrain | None:
    """What an image keeps of the terrain it shows; None: the water-polo one."""
    return None if same(terrain, DEFAULT) else terrain


def same(a: Terrain, b: Terrain) -> bool:
    return {**a, "locked": True} == {**b, "locked": True}


def changed(collection: Collection, value: Any) -> Terrain | None:
    """The collection's own terrain after a change; None: back to its preset's. A
    locked one can only be unlocked."""
    now = of(collection)
    new = None if value is None else parse(value)
    if now["locked"] and (new is None or not same(new, now)):
        raise ServiceError("terrain_locked", "Unlock the terrain first.")
    if new == presets.load(collection.preset)["terrain"]:
        return None
    return new


# --- checking what is sent ---------------------------------------------------------


def _object(value: Any, keys: set[str], what: str) -> dict[str, Any]:
    if not isinstance(value, dict) or set(value) != keys:
        raise bad(f"{what} has exactly: {', '.join(sorted(keys))}.")
    return value


def _list(value: Any, most: int, what: str) -> list[Any]:
    if not isinstance(value, list) or len(value) > most:
        raise bad(f"{what}: a list of {most} at most.")
    return value


def _flag(value: Any, what: str) -> bool:
    if not isinstance(value, bool):
        raise bad(f"{what} is true or false.")
    return value


def _choice(value: Any, choices: tuple[str, ...], what: str) -> str:
    if value not in choices:
        raise bad(f"{what} is one of: {', '.join(choices)}.")
    return str(value)


def _color(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch("#[0-9a-f]{6}", value.lower()):
        raise bad("A colour is written #rrggbb.")
    return value.lower()


def _n(value: Any, what: str, low: float, high: float) -> float:
    n = number(value, what, (low, high), bad)
    return int(n) if n.is_integer() else round(n, 3)


def _point(value: Any, what: str) -> list[float]:
    if not isinstance(value, list) or len(value) != 2:
        raise bad(f"{what} is [x, y].")
    return [_n(n, what, *PLACE) for n in value]


def _rectangle(value: dict[str, Any], what: str, least: float) -> dict[str, Any]:
    low, high = (_point(value[k], f"{what}, {k}") for k in ("low", "high"))
    if any(b - a < least for a, b in zip(low, high, strict=True)):
        raise bad(f"{what} measures {least:g} m at least.")
    return {"low": low, "high": high}


def _name(value: Any, what: str) -> str:
    name = text(value, NAME_MAX, what, bad).strip()
    if not name:
        raise bad(f"{what} is missing.")
    return name


def _segment(value: Any) -> dict[str, Any]:
    s = _object(value, {"start", "end", "color"}, "A part of a line")
    start, end = _point(s["start"], "The start"), _point(s["end"], "The end")
    if math.dist(start, end) < 0.05:
        raise bad("A part of a line measures 5 cm at least.")
    color = _choice(s["color"], COLORS, "The colour of a line")
    return {"start": start, "end": end, "color": color}


def _line(value: Any) -> dict[str, Any]:
    v = _object(value, set(DEFAULT["lines"][0]), "A line")
    parts = _list(v["segments"], SEGMENTS_MAX, "The parts of a line")
    if not parts:
        raise bad("A line has a part at least.")
    return {
        "name": _name(v["name"], "The name of a line"),
        "problem": text(v["problem"], PROBLEM_MAX, "The message", bad).strip(),
        "style": _choice(v["style"], STYLES, "The style of a line"),
        "width": _n(v["width"], "The width of a line", 0.02, 1),
        **{k: _flag(v[k], k) for k in ("checked", "framing", "surface", "forbidden")},
        "segments": [_segment(s) for s in parts],
    }


def _item(value: Any) -> dict[str, Any]:
    v = _object(value, set(DEFAULT["objects"][0]), "An object")
    seats = _n(v["seats"], "The number of seats", 0, SEATS_MAX)
    if not isinstance(seats, int):
        raise bad("The number of seats is a whole number.")
    return {
        "kind": _choice(v["kind"], KINDS, "The kind of an object"),
        "name": _name(v["name"], "The name of an object"),
        "x": _n(v["x"], "x", *PLACE),
        "y": _n(v["y"], "y", *PLACE),
        "angle": _n(v["angle"], "The angle", -360, 360) % 360,
        **{k: _n(v[k], k, 0.05, 50) for k in ("width", "depth", "height")},
        "seats": seats,
        "color": _color(v["color"]),
    }


def _zone(value: Any) -> dict[str, Any]:
    v = _object(value, {"name", "low", "high", "color"}, "A zone")
    return {
        "name": _name(v["name"], "The name of a zone"),
        **_rectangle(v, "A zone", 0.05),
        "color": _color(v["color"]),
    }


def _pool(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    v = _object(value, {"low", "high", "depth"}, "The pool")
    depth = _n(v["depth"], "The depth", 0.3, 10)
    return {**_rectangle(v, "The pool", 1), "depth": depth}


def parse(value: Any) -> Terrain:
    v = _object(value, KEYS, "A terrain")
    hall = _object(v["hall"], {"low", "high", "height"}, "The hall")
    ground = _object(v["ground"], {"z", "color"}, "The ground")
    size = v["size"]
    if not isinstance(size, list) or len(size) != 2:
        raise bad("The size is [length, width].")
    out = {
        "locked": _flag(v["locked"], "locked"),
        "size": [_n(n, "The size", 1, 150) for n in size],
        "hall": {
            **_rectangle(hall, "The hall", 3),
            "height": _n(hall["height"], "The height of the walls", 0, 50),
        },
        "ground": {
            "z": _n(ground["z"], "The height of the ground", 0, 5),
            "color": _color(ground["color"]),
        },
        "pool": _pool(v["pool"]),
        "zones": [_zone(z) for z in _list(v["zones"], ZONES_MAX, "Zones")],
        "lines": [_line(ln) for ln in _list(v["lines"], LINES_MAX, "Lines")],
        "objects": [_item(o) for o in _list(v["objects"], OBJECTS_MAX, "Objects")],
        "figures": [
            _point(p, "A figure") for p in _list(v["figures"], FIGURES_MAX, "Figures")
        ],
    }
    if out["pool"] is None and out["ground"]["z"]:
        raise bad("Without a pool, the ground is at 0.")
    _inside(out)
    floats = sum(
        math.dist(s["start"], s["end"])
        for ln in out["lines"]
        if ln["style"] == "floats" and not ln["forbidden"]
        for s in ln["segments"]
    )
    if floats > FLOATS_MAX:
        raise bad(f"{FLOATS_MAX:g} m of floats at most.")
    return out


def _inside(t: Terrain) -> None:
    low, high = t["hall"]["low"], t["hall"]["high"]
    named = [("The field", [0, 0]), ("The field", t["size"])]
    if t["pool"]:
        named += [("The pool", t["pool"][k]) for k in ("low", "high")]
    named += [(z["name"], z[k]) for z in t["zones"] for k in ("low", "high")]
    named += [
        (ln["name"], s[k])
        for ln in t["lines"]
        for s in ln["segments"]
        for k in ("start", "end")
    ]
    named += [(o["name"], [o["x"], o["y"]]) for o in t["objects"]]
    for name, (x, y) in named:
        if not (low[0] <= x <= high[0] and low[1] <= y <= high[1]):
            raise bad(f"{name} is outside the hall.")


# --- what the views need -----------------------------------------------------------


def ground_at(t: Terrain, x: float, y: float) -> float:
    """The height one stands at: the water in the pool, the ground elsewhere."""
    p = t["pool"]
    if p is None:
        return 0.0
    wet = p["low"][0] <= x <= p["high"][0] and p["low"][1] <= y <= p["high"][1]
    return 0.0 if wet else float(t["ground"]["z"])


def view_limits(t: Terrain) -> dict[str, tuple[float, float]]:
    """name -> (lowest, highest) of each number of a view."""
    low, high = t["hall"]["low"], t["hall"]["high"]
    x, y = (low[0], high[0]), (low[1], high[1])
    deep = t["pool"]["depth"] if t["pool"] else 0
    return {
        "x": x,
        "y": y,
        "z": (0.1, 60.0),
        "target_x": x,
        "target_y": y,
        "target_z": (-deep, 3.0),
        "zoom": (0.3, 3.0),
    }


def default_view(t: Terrain) -> dict[str, float]:
    """The whole field, from the middle of its near side."""
    long, wide = t["size"]
    reach = max(long, wide * 1.25)
    low, high = t["hall"]["low"], t["hall"]["high"]
    middle = min(max(long / 2, low[0]), high[0])
    return {
        "x": round(middle, 2),
        "y": round(min(wide + 0.556 * reach, high[1] - 0.1), 2),
        "z": round(min(0.7 * reach, 60.0), 2),
        "target_x": round(middle, 2),
        "target_y": round(0.61 * wide, 2),
        "target_z": 0.0,
        "zoom": 0.6,
    }


def figures(t: Terrain) -> list[list[float]]:
    """Where the grey figures that give the scale stand."""
    if t["figures"]:
        return t["figures"]
    long, wide = t["size"]
    return [
        [long * (i + 0.5) / 4, wide * (j + 0.5 + 0.2 * (i % 2)) / 3]
        for i in range(4)
        for j in range(3)
    ]
