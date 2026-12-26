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
from apps.illustrations import curves, objects, presets
from apps.illustrations.shapes import number, text
from apps.illustrations.terrain_v1 import upgraded

if TYPE_CHECKING:
    from apps.collections_app.models import Collection

Terrain = dict[str, Any]

STYLES = ("floats", "paint")
LINES_MAX, SEGMENTS_MAX, OBJECTS_MAX, ZONES_MAX, FIGURES_MAX = 80, 40, 150, 40, 40
CORNERS_MAX = 40
#: Dashes of a terrain, and parts of all its objects: each one is drawn.
DASHES_MAX, PARTS_MAX = 4000, 2500
#: All the floats of a terrain, one after the other: each one is drawn.
FLOATS_MAX = 2000.0
NAME_MAX, PROBLEM_MAX = 80, 300
#: Any place, before it is compared with the hall.
PLACE = (-200.0, 200.0)
WALL_MIN = 2.0

DEFAULT: Terrain = presets.load(presets.DEFAULT)["terrain"]
LINE_KEYS = set(DEFAULT["lines"][0])
KEYS = set(DEFAULT)


def bad(detail: str) -> ServiceError:
    return ServiceError("invalid_terrain", detail)


def of(collection: Collection) -> Terrain:
    own = collection.terrain
    return presets.load(collection.preset)["terrain"] if own is None else upgraded(own)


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


def color_of(value: Any) -> str:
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


def _bend(value: Any, start: list[float], end: list[float], what: str) -> float:
    if math.dist(start, end) < 0.05:
        raise bad(f"{what} measures 5 cm at least.")
    bend = _n(value, "The bend", *PLACE)
    if abs(bend) > 10 * math.dist(start, end):
        raise bad("The bend is too strong.")
    return 0 if abs(bend) < 0.005 else bend


def _segment(value: Any) -> dict[str, Any]:
    s = _object(value, {"start", "end", "bend", "color"}, "A part of a line")
    start, end = _point(s["start"], "The start"), _point(s["end"], "The end")
    bend = _bend(s["bend"], start, end, "A part of a line")
    return {"start": start, "end": end, "bend": bend, "color": color_of(s["color"])}


def _corners(value: Any, what: str) -> list[dict[str, Any]]:
    """The corners of a closed shape; `bend`: of the side that follows."""
    corners = [
        _object(c, {"at", "bend"}, f"A corner of {what}")
        for c in _list(value, CORNERS_MAX, f"The corners of {what}")
    ]
    if len(corners) < 2:
        raise bad(f"{what} has 2 corners at least.")
    places = [_point(c["at"], f"A corner of {what}") for c in corners]
    sides = zip(corners, places, places[1:] + places[:1], strict=True)
    out = [
        {"at": a, "bend": _bend(c["bend"], a, b, f"A side of {what}")}
        for c, a, b in sides
    ]
    if _area(curves.outline(out)) < 0.0025:
        raise bad(f"{what} has no surface.")
    return out


def _area(points: list[curves.Place]) -> float:
    around = zip(points, points[1:] + points[:1], strict=True)
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in around)) / 2


def _line(value: Any) -> dict[str, Any]:
    v = _object(value, LINE_KEYS, "A line")
    parts = _list(v["segments"], SEGMENTS_MAX, "The parts of a line")
    if not parts:
        raise bad("A line has a part at least.")
    return {
        "name": _name(v["name"], "The name of a line"),
        "problem": text(v["problem"], PROBLEM_MAX, "The message", bad).strip(),
        "style": _choice(v["style"], STYLES, "The style of a line"),
        "width": _n(v["width"], "The width of a line", 0.02, 1),
        "dash": _n(v["dash"], "The dashes", 0, 50),
        "gap": _n(v["gap"], "The gaps", 0, 50),
        **{k: _flag(v[k], k) for k in ("checked", "framing", "surface", "forbidden")},
        "segments": [_segment(s) for s in parts],
    }


def _item(value: Any, models: set[str]) -> dict[str, Any]:
    keys = {"model", "name", "x", "y", "z", "angle", "scale", "color"}
    v = _object(value, keys, "An object")
    name = _name(v["name"], "The name of an object")
    if not isinstance(v["model"], str) or v["model"] not in models:
        raise bad(f"{name}: its model does not exist.")
    return {
        "model": v["model"],
        "name": name,
        "x": _n(v["x"], "x", *PLACE),
        "y": _n(v["y"], "y", *PLACE),
        "z": _n(v["z"], "The height of an object", -10, 50),
        "angle": _n(v["angle"], "The angle", -360, 360) % 360,
        "scale": _n(v["scale"], "The scale", 0.05, 20),
        "color": color_of(v["color"]),
    }


def model_of(value: Any) -> dict[str, Any]:
    return objects.parse_model(value, bad, color_of)


def _zone(value: Any) -> dict[str, Any]:
    v = _object(value, {"name", "corners", "color"}, "A zone")
    name = _name(v["name"], "The name of a zone")
    corners = _corners(v["corners"], name)
    return {"name": name, "corners": corners, "color": color_of(v["color"])}


def _pool(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    v = _object(value, {"corners", "depth"}, "The pool")
    depth = _n(v["depth"], "The depth", 0.1, 20)
    return {"corners": _corners(v["corners"], "The pool"), "depth": depth}


def parse(value: Any) -> Terrain:
    v = _object(value, KEYS, "A terrain")
    hall = _object(v["hall"], {"low", "high", "height"}, "The hall")
    ground = _object(v["ground"], {"z", "color"}, "The ground")
    size = v["size"]
    if not isinstance(size, list) or len(size) != 2:
        raise bad("The size is [length, width].")
    models = [model_of(m) for m in _list(v["models"], objects.MODELS_MAX, "Models")]
    sizes = {m["key"]: len(m["parts"]) for m in models}
    if len(sizes) < len(models):
        raise bad("Two models have the same key.")
    out = {
        "locked": _flag(v["locked"], "locked"),
        "size": [_n(n, "The size", 1, 150) for n in size],
        "hall": {
            **_rectangle(hall, "The hall", 3),
            "height": _n(hall["height"], "The height of the walls", 0, 50),
        },
        "ground": {
            "z": _n(ground["z"], "The height of the ground", 0, 5),
            "color": color_of(ground["color"]),
        },
        "pool": _pool(v["pool"]),
        "zones": [_zone(z) for z in _list(v["zones"], ZONES_MAX, "Zones")],
        "lines": [_line(ln) for ln in _list(v["lines"], LINES_MAX, "Lines")],
        "models": models,
        "objects": [
            _item(o, set(sizes)) for o in _list(v["objects"], OBJECTS_MAX, "Objects")
        ],
        "figures": [
            _point(p, "A figure") for p in _list(v["figures"], FIGURES_MAX, "Figures")
        ],
    }
    if out["pool"] is None and out["ground"]["z"]:
        raise bad("Without a pool, the ground is at 0.")
    _inside(out)
    floats = dashes = 0.0
    for ln in out["lines"]:
        if ln["gap"] and ln["dash"] < 0.02:
            raise bad(f"{ln['name']}: its dashes measure 2 cm at least.")
        parts = ln["segments"]
        long = sum(curves.length(s["start"], s["end"], s["bend"]) for s in parts)
        if ln["style"] == "floats" and not ln["forbidden"]:
            floats += long
        if ln["gap"]:
            dashes += long / (ln["dash"] + ln["gap"])
    if floats > FLOATS_MAX:
        raise bad(f"{FLOATS_MAX:g} m of floats at most.")
    if dashes > DASHES_MAX:
        raise bad(f"{DASHES_MAX} dashes at most.")
    if sum(sizes[o["model"]] for o in out["objects"]) > PARTS_MAX:
        raise bad(f"{PARTS_MAX} parts of objects at most.")
    return out


def _inside(t: Terrain) -> None:
    low, high = t["hall"]["low"], t["hall"]["high"]
    named = [("The field", [0, 0]), ("The field", t["size"])]
    if t["pool"]:
        named += [("The pool", p) for p in curves.outline(t["pool"]["corners"])]
    named += [(z["name"], p) for z in t["zones"] for p in curves.outline(z["corners"])]
    named += [
        (ln["name"], curves.at(s["start"], s["end"], s["bend"], k / 4))
        for ln in t["lines"]
        for s in ln["segments"]
        for k in range(5)
    ]
    named += [(o["name"], [o["x"], o["y"]]) for o in t["objects"]]
    for name, (x, y) in named:
        # A hair of tolerance: a curve is computed.
        inside = low[0] - 1e-6 <= x <= high[0] + 1e-6
        if not (inside and low[1] - 1e-6 <= y <= high[1] + 1e-6):
            raise bad(f"{name} is outside the hall.")


# --- what the views need -----------------------------------------------------------


def ground_at(t: Terrain, x: float, y: float) -> float:
    """The height one stands at: the water in the pool, the ground elsewhere."""
    p = t["pool"]
    if p is None:
        return 0.0
    wet = curves.inside(curves.outline(p["corners"]), x, y)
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
