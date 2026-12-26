"""Shapes: the outlines a collection gives to what is placed on a decor.

An outline is a list of polygons in heights of the shape: 0 = its foot (at the
height of its level), 1 = its top, x = 0 its middle. What is below 0 is hidden by a
level that hides (the water), unless the camera is there or the shape comes out of it.

A level is a height where shapes stand: the water, the edge, the ground, a stage.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from apps.collections_app.errors import ServiceError
from apps.illustrations import presets

Shape = dict[str, Any]
#: `z` in metres; None: the ground of the terrain (the edge of the pool).
Level = dict[str, Any]
Polygon = list[list[float]]
Bad = Callable[[str], ServiceError]

NAME_MAX, SHAPES_MAX = 60, 30
SIZE_LIMITS = (0.05, 20.0)
PARTS_MAX, POINTS_MAX = 30, 1000
#: An outline goes no farther than this from its foot, in heights.
REACH = 10.0
#: Flatter drawings have no usable top.
TOP_MIN = 0.02


def text(value: Any, limit: int, what: str, bad: Bad) -> str:
    if not isinstance(value, str) or len(value) > limit:
        raise bad(f"{what} has {limit} characters at most.")
    return value


def number(value: Any, name: str, limits: tuple[float, float], bad: Bad) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise bad(f"{name} is a number.")
    low, high = limits
    if not low <= value <= high:  # also refuses NaN
        raise bad(f"{name} goes from {low:g} to {high:g}.")
    return float(value)


def _bad(detail: str) -> ServiceError:
    return ServiceError("invalid_marker_shapes", detail)


def _parts(value: Any) -> list[Polygon]:
    """The polygons, scaled so that the highest point is at 1."""
    if not isinstance(value, list) or not 1 <= len(value) <= PARTS_MAX:
        raise _bad(f"An outline has 1 to {PARTS_MAX} parts.")
    limits = (-REACH, REACH)
    parts: list[Polygon] = []
    for part in value:
        if not isinstance(part, list) or not 3 <= len(part) <= POINTS_MAX:
            raise _bad(f"A part has 3 to {POINTS_MAX} points.")
        if any(not isinstance(p, list) or len(p) != 2 for p in part):
            raise _bad("A point is [x, y].")
        parts.append([[number(n, "A point", limits, _bad) for n in p] for p in part])
    if sum(map(len, parts)) > POINTS_MAX:
        raise _bad(f"An outline has {POINTS_MAX} points at most.")
    top = max(y for part in parts for _, y in part)
    if top < TOP_MIN:
        raise _bad("An outline rises above its foot.")
    parts = [[[round(n / top, 3) for n in p] for p in part] for part in parts]
    if any(abs(n) > REACH for part in parts for p in part for n in p):
        raise _bad("An outline is too wide or too deep for its height.")
    return parts


KEY = re.compile(r"[a-z0-9-]{1,40}")
LEVELS_MAX = 12


def parse_levels(value: Any) -> list[Level]:
    def bad(detail: str) -> ServiceError:
        return ServiceError("invalid_marker_levels", detail)

    if not isinstance(value, list) or not 1 <= len(value) <= LEVELS_MAX:
        raise bad(f"Levels are a list of 1 to {LEVELS_MAX}.")
    out: list[Level] = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {"key", "name", "z", "hides"}:
            raise bad("A level has exactly: key, name, z, hides.")
        key = item["key"]
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise bad("A key has 1 to 40 lowercase letters, digits or hyphens.")
        if any(lv["key"] == key for lv in out):
            raise bad(f"Two levels {key}.")
        name = text(item["name"], NAME_MAX, "A level's name", bad).strip()
        if not name:
            raise bad("A level has a name.")
        if not isinstance(item["hides"], bool):
            raise bad("hides is true or false.")
        z = item["z"]
        if z is not None:
            z = round(number(z, "The height of a level", (-10, 20), bad), 2)
        out.append({"key": key, "name": name, "z": z, "hides": item["hides"]})
    return out


def parse(value: Any, levels: list[Level]) -> list[Shape]:
    if not isinstance(value, list) or not 1 <= len(value) <= SHAPES_MAX:
        raise _bad(f"Shapes are a list of 1 to {SHAPES_MAX}.")
    out: list[Shape] = []
    for item in value:
        if not isinstance(item, dict) or set(item) != set(DEFAULTS[0]):
            raise _bad("A shape has exactly: key, name, level, size, parts.")
        key = item["key"]
        if not isinstance(key, str) or not KEY.fullmatch(key):
            raise _bad("A key has 1 to 40 lowercase letters, digits or hyphens.")
        if any(s["key"] == key for s in out):
            raise _bad(f"Two shapes {key}.")
        name = text(item["name"], NAME_MAX, "A shape's name", _bad).strip()
        if not name:
            raise _bad("A shape has a name.")
        if item["level"] not in [lv["key"] for lv in levels]:
            raise _bad("The level of a shape is the key of a level.")
        out.append(
            {
                "key": key,
                "name": name,
                "level": item["level"],
                "size": number(item["size"], "size", SIZE_LIMITS, _bad),
                "parts": _parts(item["parts"]),
            }
        )
    return out


def above(part: Polygon, floor: float) -> Polygon:
    """The part of a polygon that is not below `floor`."""
    out: Polygon = []
    for (ax, ay), (bx, by) in zip(part, part[1:] + part[:1], strict=True):
        if ay >= floor:
            out.append([ax, ay])
        if (ay >= floor) != (by >= floor):
            out.append([ax + (bx - ax) * (floor - ay) / (by - ay), floor])
    return out


DEFAULTS: list[Shape] = presets.load(presets.DEFAULT)["shapes"]
#: For a shape that is gone (an old image).
UNKNOWN = DEFAULTS[-1]
