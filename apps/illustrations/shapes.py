"""Shapes: the outlines a collection gives to what is placed on a decor.

An outline is a list of polygons in heights of the shape: 0 = its foot (the water or
the deck), 1 = its top, x = 0 its middle. What is below 0 is the part under the water:
only seen from under the water, or when the shape comes out of it.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from typing import Any

from apps.collections_app.errors import ServiceError

Shape = dict[str, Any]
Polygon = list[list[float]]
Bad = Callable[[str], ServiceError]

NAME_MAX, SHAPES_MAX = 60, 30
SIZE_LIMITS = (0.05, 3.0)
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


def parse(value: Any) -> list[Shape]:
    if not isinstance(value, list) or not 1 <= len(value) <= SHAPES_MAX:
        raise _bad(f"Shapes are a list of 1 to {SHAPES_MAX}.")
    out: list[Shape] = []
    for item in value:
        if not isinstance(item, dict) or set(item) != set(DEFAULTS[0]):
            raise _bad("A shape has exactly: key, name, deck, size, parts.")
        key = item["key"]
        if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9-]{1,40}", key):
            raise _bad("A key has 1 to 40 lowercase letters, digits or hyphens.")
        if any(s["key"] == key for s in out):
            raise _bad(f"Two shapes {key}.")
        name = text(item["name"], NAME_MAX, "A shape's name", _bad).strip()
        if not name:
            raise _bad("A shape has a name.")
        if not isinstance(item["deck"], bool):
            raise _bad("deck is true or false.")
        out.append(
            {
                "key": key,
                "name": name,
                "deck": item["deck"],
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


# --- what a collection starts with, drawn in metres --------------------------------


def _oval(low: float, high: float, half: float) -> Polygon:
    middle, tall = (low + high) / 2, (high - low) / 2
    turns = [2 * math.pi * i / 24 for i in range(24)]
    return [[half * math.sin(a), middle + tall * math.cos(a)] for a in turns]


def _bar(half: float, low: float, high: float) -> Polygon:
    """A rectangle with cut corners."""
    c = 0.04
    right = [[half - c, low], [half, low + c], [half, high - c], [half - c, high]]
    return right + [[-x, y] for x, y in reversed(right)]


def _shape(key: str, name: str, deck: bool, size: float, *parts: Polygon) -> Shape:
    scaled = [[[round(n / size, 3) for n in p] for p in part] for part in parts]
    return {"key": key, "name": name, "deck": deck, "size": size, "parts": scaled}


_SHOULDERS = [[-0.26, 0.0], [-0.21, 0.14], [0.21, 0.14], [0.26, 0.0]]
#: Until the owner changes the list; the keys are those of the first markers.
DEFAULTS: list[Shape] = [
    _shape(
        "water",
        "Dans l'eau",
        False,
        0.38,
        _bar(0.12, -1.5, -0.7),
        _bar(0.21, -0.75, 0.04),
        _SHOULDERS,
        _oval(0.1, 0.38, 0.1),
    ),
    _shape("standing", "Debout", True, 1.8, _bar(0.25, 0, 1.5), _oval(1.5, 1.8, 0.1)),
    _shape(
        "seated",
        "Assis",
        True,
        1.33,
        _bar(0.22, 0, 0.5),
        _bar(0.25, 0.45, 1.05),
        _oval(1.05, 1.33, 0.1),
    ),
    _shape("object", "Objet", False, 0.22, _oval(0, 0.22, 0.11)),
]
#: For a shape that is gone (an old image).
UNKNOWN = DEFAULTS[-1]
