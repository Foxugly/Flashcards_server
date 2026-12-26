"""Terrains saved before 2026-12-27, when the objects were seven kinds known to the
code, the lines straight with a colour of a list, and the zones rectangles. Read as
they are written now: a decor keeps the terrain it shows, and must not look changed.
"""

from __future__ import annotations

import json
from typing import Any

COLORS = {
    "white": "#ffffff",
    "red": "#d62828",
    "yellow": "#f4c20d",
    "green": "#2a9d3a",
    "blue": "#1f5fc4",
    "orange": "#ee7a1b",
    "black": "#1c1c1c",
}
NAMES = {
    "goal": "But",
    "bench": "Banc",
    "table": "Table",
    "cone": "Plot",
    "box": "Caisse",
    "post": "Poteau",
    "net": "Filet",
    "sitting": "Personne assise à table",
}
_THREAD, _GHOST, _INK = "#f4f8fa", "#8d9499", "#333333"

Part = dict[str, Any]


def upgraded(old: dict[str, Any]) -> dict[str, Any]:
    if "models" in old:
        return old
    models: list[dict[str, Any]] = []
    known: dict[str, str] = {}

    def model(kind: str, parts: list[Part]) -> str:
        """The same parts are the same model."""
        said = json.dumps(parts)
        if said not in known:
            n = sum(m["key"].split("-")[0] == kind for m in models)
            known[said] = f"{kind}-{n + 1}" if n else kind
            name = f"{NAMES[kind]} {n + 1}" if n else NAMES[kind]
            models.append(
                {"key": known[said], "name": name, "layered": True, "parts": parts}
            )
        return known[said]

    objects = []
    for o in old["objects"]:
        placed = {k: o[k] for k in ("x", "y")} | {"z": 0, "angle": o["angle"]}
        rest = {"scale": 1, "color": o["color"]}
        key = model(o["kind"], _PARTS[o["kind"]](o))
        objects.append({"model": key, "name": o["name"], **placed, **rest})
        if o["kind"] == "table":
            objects += _sitting(o, model("sitting", _person()) if o["seats"] else "")
    return {
        **old,
        "pool": old["pool"]
        and {"corners": _rectangle(old["pool"]), "depth": old["pool"]["depth"]},
        "zones": [
            {"name": z["name"], "corners": _rectangle(z), "color": z["color"]}
            for z in old["zones"]
        ],
        "lines": [_line(ln) for ln in old["lines"]],
        "models": models,
        "objects": objects,
    }


def _rectangle(old: dict[str, Any]) -> list[dict[str, Any]]:
    (x0, y0), (x1, y1) = old["low"], old["high"]
    return [{"at": p, "bend": 0} for p in ([x0, y0], [x1, y0], [x1, y1], [x0, y1])]


def _line(old: dict[str, Any]) -> dict[str, Any]:
    segments = [
        {"start": s["start"], "end": s["end"], "bend": 0, "color": COLORS[s["color"]]}
        for s in old["segments"]
    ]
    return {**old, "dash": 0, "gap": 0, "segments": segments}


def _part(kind: str, points: list[Any], size: list[Any], **kw: Any) -> Part:
    kept = [[_n(n) for n in p] for p in points]
    usual = {"angle": 0, "color": None, "top": None, "ghost": False}
    return {"kind": kind, "points": kept, "size": [_n(n) for n in size], **usual, **kw}


def _n(value: float) -> float:
    n = round(float(value), 3)
    return int(n) if n.is_integer() else n


def _lighter(color: str) -> str | None:
    return "#4377c0" if color == "#2d5fa6" else None


def _darker(color: str) -> str:
    if color == "#b98a58":  # the wood of the benches
        return "#9c6b3f"
    return "#" + "".join(
        f"{int(int(color[i : i + 2], 16) * 0.8):02x}" for i in (1, 3, 5)
    )


def _goal(o: dict[str, Any]) -> list[Part]:
    half, top, deep = o["width"] / 2, o["height"], -o["depth"]
    front, rear = (
        [[-half, 0, top], [half, 0, top]],
        [[-half, deep, 0.05], [half, deep, 0.05]],
    )
    bars = (
        (rear[0], rear[1]),
        ([-half, 0, 0.05], rear[0]),
        ([half, 0, 0.05], rear[1]),
        (front[0], rear[0]),
        (front[1], rear[1]),
        ([-half, 0, 0], front[0]),
        ([half, 0, 0], front[1]),
        (front[0], front[1]),
    )
    net = [front[0], front[1], rear[1], rear[0]]
    return [
        _part("net", net, [16, 16], color=_THREAD),
        *(_part("bar", [a, b], [0.08]) for a, b in bars),
    ]


def _bench(o: dict[str, Any]) -> list[Part]:
    half, top = o["width"] / 2, o["height"]
    legs = [
        _part("bar", [[i, j, 0], [i, j, top]], [0.05], color="#6d4a2a")
        for i in (-half + 0.3, half - 0.3)
        for j in (-0.15, 0.15)
    ]
    plank = [o["width"], o["depth"], 0.08]
    seat = _part("box", [[0, 0, top - 0.08]], plank)
    seat |= {"color": _darker(o["color"]), "top": o["color"]}
    people = []
    for i in range(o["seats"]):
        at = (i - (o["seats"] - 1) / 2) * 0.7
        body = [[at, 0, top], [at, 0, top + 0.55]]
        people.append(_part("bar", body, [0.36], color=_GHOST, ghost=True))
        head = [[at, 0, top + 0.78]]
        people.append(_part("ball", head, [0.26], color=_GHOST, ghost=True))
    return [*legs, seat, *people]


def _table(o: dict[str, Any]) -> list[Part]:
    size = [o["width"], o["depth"], o["height"]]
    parts = [_part("box", [[0, 0, 0]], size, top=_lighter(o["color"]))]
    if o["seats"]:
        at = -(o["seats"] // 2 - (o["seats"] - 1) / 2) * 1.4
        grey = {"color": "#4b5358", "top": "#4b5358"}
        screen = [[at, -0.085, o["height"]]]
        parts.append(_part("box", screen, [0.36, 0.03, 0.24], **grey))
    return parts


def _person() -> list[Part]:
    """On a chair, from the middle of the seat."""
    wood = {"color": "#8a5a34", "top": "#a06a3f"}
    return [
        _part("box", [[0, 0, 0]], [0.44, 0.4, 0.95], **wood),
        _part("bar", [[0, 0.15, 0.5], [0, 0.15, 1.05]], [0.4], color="#f4f6f7"),
        _part("ball", [[0, 0.15, 1.28]], [0.26], color="#d9a47c"),
    ]


def _sitting(table: dict[str, Any], model: str) -> list[dict[str, Any]]:
    from apps.illustrations.objects import _turn

    fx, fy = _turn(table["angle"])
    back = -table["depth"] / 2 - 0.6
    out = []
    for i in range(table["seats"]):
        at = (i - (table["seats"] - 1) / 2) * 1.4
        x = table["x"] + (at if fy >= 0 else -at) * abs(fy) + back * fx
        y = table["y"] - at * fx * (1 if fy >= 0 else -1) + back * fy
        out.append(
            {
                "model": model,
                "name": f"{table['name']}, place {i + 1}"[:80],
                "x": _n(x),
                "y": _n(y),
                "z": 0,
                "angle": table["angle"],
                "scale": 1,
                "color": "#8a5a34",
            }
        )
    return out


_PARTS = {
    "goal": _goal,
    "bench": _bench,
    "table": _table,
    "cone": lambda o: [_part("cone", [[0, 0, 0]], [o["width"], o["height"]])],
    "box": lambda o: [_part("box", [[0, 0, 0]], [o["width"], o["depth"], o["height"]])],
    "post": lambda o: [_part("bar", [[0, 0, 0], [0, 0, o["height"]]], [o["width"]])],
    "net": lambda o: [
        _part(
            "net",
            [
                [-o["width"] / 2, 0, 0],
                [o["width"] / 2, 0, 0],
                [o["width"] / 2, 0, o["height"]],
                [-o["width"] / 2, 0, o["height"]],
            ],
            [min(60, max(2, round(o["width"] / 0.4))), 5],
            color=_THREAD,
        ),
        *(
            _part("bar", [[x, 0, 0], [x, 0, o["height"]]], [0.08], color=_INK)
            for x in (-o["width"] / 2, o["width"] / 2)
        ),
        _part(
            "bar",
            [
                [-o["width"] / 2, 0, o["height"]],
                [o["width"] / 2, 0, o["height"]],
            ],
            [0.06],
        ),
    ],
}
