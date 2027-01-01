"""Where the objects of a backdrop are in the picture, computed from its camera.

Left and right change with the viewpoint: a text written by hand, or the name an object
has on the plan, is soon wrong. Here they are always those of the picture.
"""

from __future__ import annotations

from typing import TypedDict

from apps.illustrations import field, objects, terrain

SIDES = ("left", "centre", "right")
HEIGHTS = ("top", "middle", "bottom")
_SIDE_WORDS = {"left": "à gauche", "centre": "au centre", "right": "à droite"}
_HEIGHT_WORDS = {
    "top": "en haut de l'image",
    "middle": "à mi-hauteur",
    "bottom": "en bas de l'image",
}
#: An object cut by the edge counts when this part of it is seen, each way.
_SEEN = 0.3


class Place(TypedDict):
    #: The model's name: an object's own name often holds a side of the plan.
    name: str
    count: int
    side: str
    height: str
    #: Percent from the left edge (the middle of them all).
    left: int


def _third(value: float, names: tuple[str, str, str], low: float, high: float) -> str:
    return names[0] if value < low else names[1] if value <= high else names[2]


def _middle(low: float, high: float, size: int) -> float | None:
    """The middle of what is seen, in parts of the picture."""
    a, b = max(low, 0.0), min(high, float(size))
    if b <= a or b - a < _SEEN * (high - low):
        return None
    return (a + b) / 2 / size


def places(view: field.View | None) -> list[Place]:
    """One row for each kind of object and side. Hidden by another one is not known. A
    kind seen on all sides says nothing of left and right: it is left out."""
    if view is None:
        return []
    land, cam = view.terrain, field.Camera(view, field.SIZE)
    found: dict[str, dict[tuple[str, str], list[float]]] = {}
    models = {m["key"]: m for m in land["models"]}
    for item in land["objects"]:
        model = models[item["model"]]
        base = terrain.ground_at(land, item["x"], item["y"])
        points = objects.outline(model, item, base)
        if not points or min(cam.depth(p) for p in points) <= field.NEAR:
            continue
        seen = [cam.project(p) for p in points]
        x = _middle(min(p[0] for p in seen), max(p[0] for p in seen), cam.w)
        y = _middle(min(p[1] for p in seen), max(p[1] for p in seen), cam.h)
        if x is None or y is None:
            continue
        key = (_third(x, SIDES, 0.4, 0.6), _third(y, HEIGHTS, 1 / 3, 2 / 3))
        found.setdefault(model["name"], {}).setdefault(key, []).append(100 * x)
    return [
        Place(
            name=name,
            count=len(lefts),
            side=side,
            height=height,
            left=round(sum(lefts) / len(lefts)),
        )
        for name, spots in found.items()
        if len({side for side, _ in spots}) < len(SIDES)
        for (side, height), lefts in sorted(spots.items(), key=lambda s: sum(s[1]))
    ]


def words(rows: list[Place]) -> str:
    """For Gemini and Claude, in French like the other texts."""
    return "\n".join(
        f"- {r['name']}{' × ' + str(r['count']) if r['count'] > 1 else ''} : "
        f"{_SIDE_WORDS[r['side']]}, {_HEIGHT_WORDS[r['height']]} "
        f"(vers {r['left']} % de la largeur depuis le bord gauche)"
        for r in rows
    )
