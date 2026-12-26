"""Markers: who and what is where on a card's decor.

A marker is a letter (`ref`), a place on the field in metres (`field`'s axes; `z` =
height above the water or the deck) and a text that says what it stands for. The
picture sent to Gemini shows a pink figure at each place, at the right size, with its
letter; the prompt says what each letter is.
"""

from __future__ import annotations

import io
import string
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from apps.collections_app.errors import ServiceError
from apps.illustrations import field

Marker = dict[str, Any]

#: kind -> what the prompt calls it.
KINDS = {
    "water": "dans l'eau",
    "standing": "debout",
    "seated": "assis",
    "object": "objet",
}
#: Beside the pool, a marker stands on the deck; the others are at the surface.
ON_DECK = ("standing", "seated")
TEXT_MAX = 300
LIMITS = {
    "x": field.VIEW_LIMITS["x"],
    "y": field.VIEW_LIMITS["y"],
    "z": (-field.DEPTH, 3.0),
}
PINK, INK = "#ff2fd0", "#400030"


def _bad(detail: str) -> ServiceError:
    return ServiceError("invalid_markers", detail)


def parse(value: Any) -> list[Marker]:
    if not isinstance(value, list):
        raise _bad("Markers are a list.")
    out: list[Marker] = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {"ref", "kind", "text", *LIMITS}:
            raise _bad("A marker has exactly: ref, kind, x, y, z, text.")
        ref, kind, text = item["ref"], item["kind"], item["text"]
        if not isinstance(ref, str) or ref not in tuple(string.ascii_uppercase):
            raise _bad("A marker's ref is a letter from A to Z.")
        if any(m["ref"] == ref for m in out):
            raise _bad(f"Two markers {ref}.")
        if not isinstance(kind, str) or kind not in KINDS:
            raise _bad(f"A marker's kind is one of: {', '.join(KINDS)}.")
        if not isinstance(text, str) or len(text) > TEXT_MAX:
            raise _bad(f"A marker's text has {TEXT_MAX} characters at most.")
        place = {}
        for name, (low, high) in LIMITS.items():
            n = item[name]
            if isinstance(n, bool) or not isinstance(n, int | float):
                raise _bad(f"{name} is a number.")
            if not low <= n <= high:  # also refuses NaN
                raise _bad(f"{name} goes from {low:g} to {high:g}.")
            place[name] = float(n)
        out.append({"ref": ref, "kind": kind, **place, "text": text})
    return out


def _at(m: Marker) -> field.Vec:
    base = field.DECK if m["kind"] in ON_DECK else 0.0
    return (m["x"], m["y"], base + m["z"])


def place(view: field.View, size: tuple[int, int], m: Marker) -> field.Point:
    """Pixel x, y of its foot, and how many pixels one metre measures there."""
    return field.Camera(view, size).project(_at(m))


def _visible(cam: field.Camera, m: Marker) -> bool:
    x, y, _ = cam.project(_at(m))
    inside = 0 <= x < cam.w and 0 <= y < cam.h
    return cam.depth(_at(m)) > field.NEAR and inside


def problems(
    view: field.View, size: tuple[int, int], placed: list[Marker]
) -> list[str]:
    """The letters that nothing explains or that are out of the picture."""
    cam = field.Camera(view, size)
    return [m["ref"] for m in placed if not m["text"].strip() or not _visible(cam, m)]


def legend(placed: list[Marker]) -> str:
    return "\n".join(
        f"- {m['ref']} ({KINDS[m['kind']]}) = {' '.join(m['text'].split())}"
        for m in placed
    )


def described(
    view: dict[str, Any] | None, placed: list[Marker]
) -> list[dict[str, Any]]:
    """For Claude: what each letter is, and where in the picture (percent)."""
    out = []
    for m in placed:
        row = {"ref": m["ref"], "kind": m["kind"], "text": m["text"]}
        if view is not None:
            x, y, _ = place(field.View.parse(view), field.SIZE, m)
            row["left"] = round(100 * x / field.SIZE[0])
            row["top"] = round(100 * y / field.SIZE[1])
        out.append(row)
    return out


def _figure(d: ImageDraw.ImageDraw, m: Marker, p: field.Point, split: bool) -> float:
    """Draw it; the height of its top, where the letter goes."""
    x, y, s = p
    pen: dict[str, Any] = {"fill": PINK, "outline": INK, "width": max(2, int(s * 0.03))}

    def bar(half: float, low: float, high: float) -> None:
        box = [x - half * s, y - high * s, x + half * s, y - low * s]
        d.rounded_rectangle(box, 0.08 * s, **pen)

    def head(low: float, high: float, half: float = 0.1) -> float:
        d.ellipse([x - half * s, y - high * s, x + half * s, y - low * s], **pen)
        return y - high * s

    if m["kind"] == "object":
        return head(0, 0.22, 0.11)
    if m["kind"] == "standing":
        bar(0.25, 0, 1.5)
        return head(1.5, 1.8)
    if m["kind"] == "seated":
        bar(0.22, 0, 0.5)
        bar(0.25, 0.45, 1.05)
        return head(1.05, 1.33)
    if split:  # the whole body, under the water too
        bar(0.12, -1.5, -0.7)
        bar(0.21, -0.75, 0)
    shoulders = [(-0.26, 0.0), (-0.21, 0.14), (0.21, 0.14), (0.26, 0.0)]
    d.polygon([(x + a * s, y - b * s) for a, b in shoulders], **pen)
    return head(0.1, 0.38)


def draw(view: field.View, backdrop: Image.Image, placed: list[Marker]) -> Image.Image:
    """The backdrop with a figure and a letter at each marker."""
    image = backdrop.convert("RGB")
    d = ImageDraw.Draw(image)
    cam = field.Camera(view, image.size)
    tops = []
    for m in sorted(placed, key=lambda m: -cam.depth(_at(m))):
        p = cam.project(_at(m))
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


def attachment(view: dict[str, Any], backdrop: bytes, placed: list[Marker]) -> tuple:
    with Image.open(io.BytesIO(backdrop)) as image:
        out = io.BytesIO()
        draw(field.View.parse(view), image, placed).save(out, "JPEG", quality=92)
    return out.getvalue(), "image/jpeg"
