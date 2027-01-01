"""Markers: who and what is where on a card's decor.

A marker is a letter (`ref`), a place on the field in metres (`field`'s axes; `z` =
height above its level), a text that says what it stands for and maybe a colour. The
picture sent to the image service shows a pink figure at each place with its letter;
the prompt says what each letter is. The colour only helps the editor on the screen:
figures in natural colours, or their letters, were left in the image.
"""

from __future__ import annotations

import io
import re
import string
from typing import TYPE_CHECKING, Any

from PIL import Image, ImageDraw, ImageFont

from apps.collections_app.errors import ServiceError
from apps.illustrations import field, presets, shapes, terrain
from apps.illustrations.shapes import Bad, Level, Shape, number, text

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
OPTIONAL = {"size", "color", "bounce", "comes_from"}
#: Image services draw a head and shoulders larger than their figure (ChatGPT 1.8
#: times, measured on two scenes): the figure is smaller by as much. Theirs for a
#: whole body is right.
ENLARGED = 1.8
PINK, INK = "#ff2fd0", "#400030"


def _bad(detail: str) -> ServiceError:
    return ServiceError("invalid_markers", detail)


def _color(item: dict[str, Any], bad: Bad) -> dict[str, str]:
    """`{"color": …}`, or nothing when it has none."""
    if "color" not in item:
        return {}
    value = item["color"]
    if not isinstance(value, str) or not re.fullmatch("#[0-9a-f]{6}", value.lower()):
        raise bad("A colour is written #rrggbb.")
    return {"color": value.lower()}


def shapes_of(collection: Collection) -> list[Shape]:
    own = collection.marker_shapes
    if own is None:
        return presets.load(collection.preset)["shapes"]
    # Drawn before there were levels.
    return [_levelled(s) if "deck" in s else s for s in own]


def _levelled(shape: Shape) -> Shape:
    out = {k: v for k, v in shape.items() if k != "deck"}
    return {**out, "level": "deck" if shape["deck"] else "water"}


def levels_of(collection: Collection) -> list[Level]:
    own = collection.marker_levels
    return presets.load(collection.preset)["levels"] if own is None else own


def elements_of(collection: Collection) -> list[Element]:
    own = collection.marker_elements
    return presets.load(collection.preset)["elements"] if own is None else own


def shaped(collection: Collection, placed: list[Marker]) -> list[Marker]:
    """The markers, each with its `shape` and `level`: what the functions below read."""
    known = {s["key"]: s for s in shapes_of(collection)}
    levels = levels_of(collection)
    heights = {lv["key"]: lv for lv in levels}
    out = []
    for m in placed:
        shape = known.get(m["kind"], shapes.UNKNOWN)
        level = heights.get(shape["level"], levels[0])
        size = m.get("size", shape["size"])
        out.append({**m, "shape": shape, "level": level, "size": size})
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
        if not isinstance(item, dict) or set(item) - OPTIONAL != keys:
            raise _bad("A marker has: ref, kind, x, y, z, text, maybe others.")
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
        row = {"ref": ref, "kind": shape["key"], **place, "size": size, "text": words}
        out.append({**row, **_color(item, _bad), **_bounce(item), **_sender(item)})
    return out


def _bounce(item: dict[str, Any]) -> dict[str, list[float]]:
    """`{"bounce": [x, y, z]}`: where it hit something. The finished image shows it
    there, and an arrow from there to the marker (`resize`)."""
    if "bounce" not in item:
        return {}
    value = item["bounce"]
    if not isinstance(value, list) or len(value) != len(LIMITS):
        raise _bad("A bounce is a place: x, y, z.")
    pairs = zip(value, LIMITS.items(), strict=True)
    return {"bounce": [number(v, n, limit, _bad) for v, (n, limit) in pairs]}


def _sender(item: dict[str, Any]) -> dict[str, str]:
    """`{"comes_from": "A"}`: an arrow goes from that marker to it (none when there is
    no such marker any more)."""
    if "comes_from" not in item:
        return {}
    ref = item["comes_from"]
    if not isinstance(ref, str) or ref not in tuple(string.ascii_uppercase):
        raise _bad("What a marker comes from is a letter from A to Z.")
    return {"comes_from": ref}


def parse_elements(value: Any, known: list[Shape]) -> list[Element]:
    """What the owner offers to place: a name, a kind, a size, a ready-made text and a
    colour (optional).
    A marker copies them: changing an element does not change the cards."""

    def bad(detail: str) -> ServiceError:
        return ServiceError("invalid_marker_elements", detail)

    if not isinstance(value, list) or len(value) > ELEMENTS_MAX:
        raise bad(f"Elements are a list of {ELEMENTS_MAX} at most.")
    out: list[Element] = []
    keys = {"name", "kind", "size", "text"}
    for item in value:
        if not isinstance(item, dict) or set(item) - {"color"} != keys:
            raise bad("An element has: name, kind, size, text, maybe color.")
        name = text(item["name"], shapes.NAME_MAX, "An element's name", bad).strip()
        if not name:
            raise bad("An element has a name.")
        out.append(
            {
                "name": name,
                "kind": _kind(item["kind"], known, bad)["key"],
                "size": number(item["size"], "size", shapes.SIZE_LIMITS, bad),
                "text": text(item["text"], TEXT_MAX, "An element's text", bad),
                **_color(item, bad),
            }
        )
    return out


def _at(view: field.View, m: Marker) -> field.Vec:
    level = m["level"]["z"]
    base = view.terrain["ground"]["z"] if level is None else level
    return (m["x"], m["y"], base + m["z"])


def place(view: field.View, size: tuple[int, int], m: Marker) -> field.Point:
    """Pixel x, y of its foot, and how many pixels one metre measures there."""
    return field.Camera(view, size).project(_at(view, m))


def _visible(cam: field.Camera, view: field.View, m: Marker) -> bool:
    x, y, _ = cam.project(_at(view, m))
    inside = 0 <= x < cam.w and 0 <= y < cam.h
    return cam.depth(_at(view, m)) > field.NEAR and inside


def hit(m: Marker) -> Marker:
    """It where it hit something, if it did."""
    if "bounce" not in m:
        return m
    return {**m, **dict(zip(LIMITS, m["bounce"], strict=True))}


def problems(
    view: field.View, size: tuple[int, int], placed: list[Marker]
) -> list[str]:
    """The letters that nothing explains or that are out of the picture."""
    cam = field.Camera(view, size)
    return [
        m["ref"]
        for m in placed
        if not m["text"].strip()
        or not _visible(cam, view, m)
        or not _visible(cam, view, hit(m))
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
            x, y, _ = place(view, field.SIZE, hit(m))
            row["left"] = round(100 * x / field.SIZE[0])
            row["top"] = round(100 * y / field.SIZE[1])
        if "bounce" in m or "comes_from" in m:
            row["arrows"] = (
                "The application draws orange arrows along its way, and a burst where "
                "it hits something: they are wanted, never a fault."
            )
        out.append(row)
    return out


def is_cut(m: Marker) -> bool:
    """Its shape goes on below its level: a swimmer."""
    return any(b < 0 for part in m["shape"]["parts"] for _, b in part)


def _compensated(m: Marker, split: bool) -> Marker:
    """Smaller when the water hides the body and less than a metre shows."""
    above = max(m["z"], 0.0)
    if split or not m["level"]["hides"] or not is_cut(m) or m["size"] + above >= 1:
        return m
    z = above / ENLARGED if above else m["z"]
    return {**m, "size": m["size"] / ENLARGED, "z": z}


def _figure(d: ImageDraw.ImageDraw, m: Marker, p: field.Point, split: bool) -> float:
    """Draw it; the height of its top, where the letter goes."""
    x, y, metre = p
    s = metre * m["size"]
    width = max(2, int(metre * 0.03))
    # Seen from above, the water hides what is below it.
    all_seen = split or not m["level"]["hides"]
    floor = -shapes.REACH if all_seen else -max(m["z"], 0.0) / m["size"]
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
        m = _compensated(m, view.split)
        p = cam.project(_at(view, m))
        tops.append((m["ref"], p[0], _figure(d, m, p, view.split)))
    # The letters last: no figure may hide one, and they do not cover each other.
    # Small: a white disc as large as a head would be taken for one.
    r = image.width / 125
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
