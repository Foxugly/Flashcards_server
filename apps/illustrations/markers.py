"""Markers: who and what is where on a card's decor.

A marker is a letter (`ref`), a place on the field in metres (`field`'s axes; `z` =
height above the water or the deck) and a text that says what it stands for. The
picture sent to Gemini shows a pink figure at each place, at the right size, with its
letter; the prompt says what each letter is.
"""

from __future__ import annotations

import io
import string
from typing import TYPE_CHECKING, Any

from PIL import Image, ImageDraw, ImageFont

from apps.collections_app.errors import ServiceError
from apps.illustrations import field, shapes, terrain
from apps.illustrations.shapes import Bad, Shape, number, text

if TYPE_CHECKING:
    from apps.collections_app.models import Collection

Marker = dict[str, Any]
Element = dict[str, Any]

TEXT_MAX = 300
LIMITS = {
    # Wide: what counts is that it shows in the picture (`problems`).
    "x": terrain.PLACE,
    "y": terrain.PLACE,
    "z": (-10.0, 10.0),
}
ELEMENTS_MAX = 40
_USUAL = {s["key"]: s["size"] for s in shapes.DEFAULTS}
#: What a collection offers until its owner changes the list.
DEFAULT_ELEMENTS: list[Element] = [
    {"name": name, "kind": kind, "size": _USUAL[kind], "text": words}
    for name, kind, words in (
        ("Joueur blanc", "water", "joueur, bonnet blanc"),
        ("Joueur bleu", "water", "joueur, bonnet bleu"),
        ("Gardien blanc", "water", "gardien de l'équipe blanche, bonnet rouge n° 1"),
        ("Gardien bleu", "water", "gardien de l'équipe bleue, bonnet rouge n° 1"),
        ("Ballon", "object", "le ballon jaune"),
        ("Arbitre", "standing", "arbitre tout en blanc"),
        ("Coach", "standing", "coach, debout au bord du bassin"),
        ("Remplaçant", "seated", "remplaçant assis sur le banc"),
    )
]
PINK, INK = "#ff2fd0", "#400030"


def _bad(detail: str) -> ServiceError:
    return ServiceError("invalid_markers", detail)


def shapes_of(collection: Collection) -> list[Shape]:
    own = collection.marker_shapes
    return shapes.DEFAULTS if own is None else own


def elements_of(collection: Collection) -> list[Element]:
    own = collection.marker_elements
    return DEFAULT_ELEMENTS if own is None else own


def shaped(collection: Collection, placed: list[Marker]) -> list[Marker]:
    """The markers, each with its `shape`: what the functions below read."""
    known = {s["key"]: s for s in shapes_of(collection)}
    out = []
    for m in placed:
        shape = known.get(m["kind"], shapes.UNKNOWN)
        out.append({**m, "shape": shape, "size": m.get("size", shape["size"])})
    return out


def _kind(value: Any, known: list[Shape], bad: Bad) -> Shape:
    for shape in known:
        if shape["key"] == value:
            return shape
    raise bad("A kind is the key of a shape of the collection.")


def parse(value: Any, known: list[Shape]) -> list[Marker]:
    if not isinstance(value, list):
        raise _bad("Markers are a list.")
    out: list[Marker] = []
    keys = {"ref", "kind", "text", *LIMITS}
    for item in value:
        if not isinstance(item, dict) or set(item) - {"size"} != keys:
            raise _bad("A marker has exactly: ref, kind, x, y, z, size, text.")
        ref = item["ref"]
        if not isinstance(ref, str) or ref not in tuple(string.ascii_uppercase):
            raise _bad("A marker's ref is a letter from A to Z.")
        if any(m["ref"] == ref for m in out):
            raise _bad(f"Two markers {ref}.")
        shape = _kind(item["kind"], known, _bad)
        place = {n: number(item[n], n, limit, _bad) for n, limit in LIMITS.items()}
        size = item.get("size", shape["size"])
        size = number(size, "size", shapes.SIZE_LIMITS, _bad)
        words = text(item["text"], TEXT_MAX, "A marker's text", _bad)
        out.append(
            {"ref": ref, "kind": shape["key"], **place, "size": size, "text": words}
        )
    return out


def parse_elements(value: Any, known: list[Shape]) -> list[Element]:
    """What the owner offers to place: a name, a kind, a size and a ready-made text.
    A marker copies them: changing an element does not change the cards."""

    def bad(detail: str) -> ServiceError:
        return ServiceError("invalid_marker_elements", detail)

    if not isinstance(value, list) or len(value) > ELEMENTS_MAX:
        raise bad(f"Elements are a list of {ELEMENTS_MAX} at most.")
    out: list[Element] = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {"name", "kind", "size", "text"}:
            raise bad("An element has exactly: name, kind, size, text.")
        name = text(item["name"], shapes.NAME_MAX, "An element's name", bad).strip()
        if not name:
            raise bad("An element has a name.")
        out.append(
            {
                "name": name,
                "kind": _kind(item["kind"], known, bad)["key"],
                "size": number(item["size"], "size", shapes.SIZE_LIMITS, bad),
                "text": text(item["text"], TEXT_MAX, "An element's text", bad),
            }
        )
    return out


def _at(view: field.View, m: Marker) -> field.Vec:
    base = view.terrain["ground"]["z"] if m["shape"]["deck"] else 0.0
    return (m["x"], m["y"], base + m["z"])


def place(view: field.View, size: tuple[int, int], m: Marker) -> field.Point:
    """Pixel x, y of its foot, and how many pixels one metre measures there."""
    return field.Camera(view, size).project(_at(view, m))


def _visible(cam: field.Camera, view: field.View, m: Marker) -> bool:
    x, y, _ = cam.project(_at(view, m))
    inside = 0 <= x < cam.w and 0 <= y < cam.h
    return cam.depth(_at(view, m)) > field.NEAR and inside


def problems(
    view: field.View, size: tuple[int, int], placed: list[Marker]
) -> list[str]:
    """The letters that nothing explains or that are out of the picture."""
    cam = field.Camera(view, size)
    return [
        m["ref"] for m in placed if not m["text"].strip() or not _visible(cam, view, m)
    ]


def _called(m: Marker) -> str:
    name = " ".join(m["shape"]["name"].split())
    return name[:1].lower() + name[1:]


def legend(placed: list[Marker]) -> str:
    return "\n".join(
        f"- {m['ref']} ({_called(m)}) = {' '.join(m['text'].split())}" for m in placed
    )


def described(view: field.View | None, placed: list[Marker]) -> list[dict[str, Any]]:
    """For Claude: what each letter is, and where in the picture (percent)."""
    out = []
    for m in placed:
        row = {"ref": m["ref"], "kind": _called(m), "text": m["text"]}
        if view is not None:
            x, y, _ = place(view, field.SIZE, m)
            row["left"] = round(100 * x / field.SIZE[0])
            row["top"] = round(100 * y / field.SIZE[1])
        out.append(row)
    return out


def _figure(d: ImageDraw.ImageDraw, m: Marker, p: field.Point, split: bool) -> float:
    """Draw it; the height of its top, where the letter goes."""
    x, y, metre = p
    s = metre * m["size"]
    width = max(2, int(metre * 0.03))
    # Seen from above, the water hides what is below it.
    floor = -shapes.REACH if split else -max(m["z"], 0.0) / m["size"]
    for part in m["shape"]["parts"]:
        seen = shapes.above(part, floor)
        if len(seen) > 2:
            points = [(x + a * s, y - b * s) for a, b in seen]
            d.polygon(points, fill=PINK, outline=INK, width=width)
    return y - s


def draw(view: field.View, backdrop: Image.Image, placed: list[Marker]) -> Image.Image:
    """The backdrop with a figure and a letter at each marker."""
    image = backdrop.convert("RGB")
    d = ImageDraw.Draw(image)
    cam = field.Camera(view, image.size)
    tops = []
    for m in sorted(placed, key=lambda m: -cam.depth(_at(view, m))):
        p = cam.project(_at(view, m))
        tops.append((m["ref"], p[0], _figure(d, m, p, view.split)))
    # The letters last: no figure may hide one, and they do not cover each other.
    r = image.width / 80
    font = ImageFont.load_default(r * 1.6)
    taken: list[tuple[float, float]] = []
    for ref, x, top in sorted(tops, key=lambda t: t[2]):
        cx, cy = min(max(x, r), image.width - r), max(top - 1.2 * r, r)
        while any(abs(cx - a) < 2 * r and abs(cy - b) < 2 * r for a, b in taken):
            # Upwards; from the top edge, sideways.
            cx, cy = (cx, cy - 2 * r) if cy > 3 * r else (cx + 2 * r, cy)
        taken.append((cx, cy))
        width = max(2, round(r / 9))
        d.line([(cx, cy), (x, top)], fill=INK, width=width)
        d.ellipse(
            [cx - r, cy - r, cx + r, cy + r], fill="white", outline=INK, width=width
        )
        d.text((cx, cy), ref, font=font, fill=INK, anchor="mm")
    return image


def attachment(view: field.View, backdrop: bytes, placed: list[Marker]) -> tuple:
    with Image.open(io.BytesIO(backdrop)) as image:
        out = io.BytesIO()
        draw(view, image, placed).save(out, "JPEG", quality=92)
    return out.getvalue(), "image/jpeg"
