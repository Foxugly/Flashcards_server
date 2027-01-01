"""Bring what was drawn at the markers to its true size and place.

Image services draw a head and shoulders 1.5 to 2 times too large, whatever they are
told. The camera knows the right size: each figure is found in the finished image, the
backdrop is put back where it was, and it is pasted smaller on its marker. Only what
the water (or a floor) cuts, and small objects: whole bodies are drawn right.

Nothing is changed when one of them cannot be found: one giant among the others would
be worse than all too large.
"""

from __future__ import annotations

import io
import math
import statistics
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageStat

from apps.illustrations import field, markers

Box = tuple[int, int, int, int]
Size = tuple[int, int]

#: Not the surface: another colour than most of the window, or much darker.
CHROMA, DARKER = 38, 45
#: Not the backdrop.
CHANGED = 45
#: How far an object of the backdrop may have moved (pixels of a 2048 wide picture),
#: and how close its colour stays.
NEAR, ALIKE = 5, 8
#: Drawn / true height when no figure of the picture says it.
USUAL = 1.6
#: Beyond, what was found is something else.
SCALES = (0.25, 1.3)
#: How far from its marker a ball is looked for, and how much too large it may be (in
#: its true height).
FAR, ROUND = 12, 3.5
#: How much larger than at its marker a thing may be where it hits: beyond, that place
#: is against the camera.
NEARER = 4
#: Wider than that, arms are spread: its height is not that of a head and shoulders.
PLAIN = 1.6
#: The arc: no backdrop has much of it, neither water nor nets nor lines.
ARC, INK, BURST = "#ff8a1e", "#1e1e1e", "#fffbe6"


@dataclass
class _Spot:
    marker: markers.Marker
    #: Its foot in the picture, and how high it should be there.
    x: float
    y: float
    height: float
    #: Resized; False: only kept in front of the others.
    moved: bool
    #: Where it was looked for; `mask` has that size.
    window: Box
    mask: Image.Image | None = None

    @property
    def cut(self) -> bool:
        return markers.is_cut(self.marker)

    def box(self) -> Box:
        """What was drawn, in the picture."""
        assert self.mask is not None  # noqa: S101 - only for what was found
        a, b, c, d = self.mask.getbbox() or (0, 0, 1, 1)
        left, top = self.window[:2]
        return a + left, b + top, c + left, d + top


def true_sizes(
    view: field.View, backdrop: bytes, drawn: bytes, placed: list[markers.Marker]
) -> tuple[bytes | None, list[str]]:
    """The corrected JPEG and the letters not found; None: keep the image as it is."""
    with Image.open(io.BytesIO(drawn)) as file:
        image = file.convert("RGB")
    with Image.open(io.BytesIO(backdrop)) as file:
        scale = (image.width / file.width, image.height / file.height)
        spots = _spots(view, file.size, scale, image.size, placed)
        empty = file.convert("RGB").resize(image.size, Image.Resampling.LANCZOS)
    moved = [s for s in spots if s.moved]
    if not moved:
        return None, []
    _find(image, empty, spots)
    factors = _factors(moved)
    low, high = SCALES
    lost = [
        s.marker["ref"]
        for s in moved
        if s.mask is None or not low <= factors.get(s.marker["ref"], 0) <= high
    ]
    if lost:
        return None, lost
    where = _Where(view, file.size, scale)
    for s in moved:
        if "bounce" in s.marker:
            # Drawn where nothing touches it, shown where it hits.
            s.x, s.y, high = where.foot(markers.hit(s.marker))
            if not (
                0 < high <= NEARER * s.height
                and 0 <= s.x <= image.width
                and 0 <= s.y <= image.height
            ):
                return None, [s.marker["ref"]]
            factors[s.marker["ref"]] *= high / s.height
    out = _rebuilt(image, empty, spots, factors, where)
    data = io.BytesIO()
    out.save(data, "JPEG", quality=92)
    return data.getvalue(), []


def _spots(
    view: field.View,
    size: Size,
    scale: tuple[float, float],
    limits: Size,
    placed: list[markers.Marker],
) -> list[_Spot]:
    out = []
    for m in placed:
        x, y, metre = markers.place(view, size, m)
        x, y, metre = x * scale[0], y * scale[1], metre * scale[1]
        shown = m["size"] + (max(m["z"], 0.0) if markers.is_cut(m) else 0.0)
        small = shown < 1 and not view.split and m["level"]["hides"]
        foot = markers.place(view, size, {**m, "z": 0.0})[1] * scale[1]
        # A jump: what shows starts at the water, not at the marker.
        y = foot if markers.is_cut(m) and m["z"] > 0 else y
        h = max(shown * metre, 4.0)
        reach = 7 * h if small else h
        window = (
            max(0, int(x - reach)),
            max(0, int(y - (5 * h if small else 1.5 * h))),
            min(limits[0], int(x + reach) + 1),
            min(limits[1], int(y + (3 if small else 0.3) * h) + 1),
        )
        out.append(_Spot(m, x, y, h, small, window))
    return out


# --- finding them -------------------------------------------------------------------


def _unlike(image: Image.Image) -> Image.Image:
    """White where it is not the surface, which is most of it."""
    light, blue, red = image.convert("YCbCr").split()
    middle = [ImageStat.Stat(band).median[0] for band in (light, blue, red)]

    def other(band: Image.Image, usual: float) -> Image.Image:
        return band.point(lambda v: 255 if abs(v - usual) > CHROMA else 0)

    dark = light.point(lambda v: 255 if middle[0] - v > DARKER else 0)
    out = ImageChops.lighter(other(blue, middle[1]), other(red, middle[2]))
    return ImageChops.lighter(out, dark)


def _shifted(new: Image.Image, old: Image.Image, unit: float) -> Image.Image:
    """White where an object of the backdrop (a goal, a line) was drawn a little
    aside: near it, and of its colour."""
    fixed = _unlike(old)
    wide = 2 * round(NEAR * unit) + 1
    out = Image.new("L", new.size, 255)
    bands = zip(new.convert("YCbCr").split(), old.convert("YCbCr").split(), strict=True)
    for now, before in list(bands)[1:]:
        high = Image.composite(before, Image.new("L", new.size, 0), fixed)
        low = Image.composite(before, Image.new("L", new.size, 255), fixed)
        high = high.filter(ImageFilter.MaxFilter(wide))
        low = low.filter(ImageFilter.MinFilter(wide))
        off = ImageChops.lighter(
            ImageChops.subtract(now, high), ImageChops.subtract(low, now)
        )
        alike = off.point(lambda v: 255 if v <= ALIKE else 0)
        out = ImageChops.multiply(out, alike)
    return out


def _changed(image: Image.Image, empty: Image.Image, window: Box) -> Image.Image:
    """White where somebody or something was drawn on the surface."""
    blur = ImageFilter.GaussianBlur(image.width / 1400)
    new, old = (i.crop(window).filter(blur) for i in (image, empty))
    # The service may shift the backdrop by a pixel or two: compared with what is near.
    near = 2 * round(image.width / 900) + 1
    above = ImageChops.subtract(new, old.filter(ImageFilter.MaxFilter(near)))
    below = ImageChops.subtract(old.filter(ImageFilter.MinFilter(near)), new)
    r, g, b = ImageChops.lighter(above, below).split()
    moved = ImageChops.lighter(r, ImageChops.lighter(g, b))
    moved = moved.point(lambda v: 255 if v > CHANGED else 0)
    mask = ImageChops.multiply(_unlike(new), moved)
    mask = ImageChops.subtract(mask, _shifted(new, old, image.width / 2048))
    return mask.filter(ImageFilter.MinFilter(3)).filter(ImageFilter.MaxFilter(5))


def _seed(mask: Image.Image, s: _Spot, reach: float) -> tuple[int, int] | None:
    """The white pixel nearest to the middle of where it should be."""
    left, top = s.window[:2]
    x, y, h = s.x - left, s.y - top, s.height
    pixels = mask.load()
    assert pixels is not None  # noqa: S101 - an image in memory
    best: tuple[float, tuple[int, int]] | None = None
    for py in range(max(0, int(y - 2.2 * h)), min(mask.height, int(y + h)), 2):
        for px in range(
            max(0, int(x - reach * h)), min(mask.width, int(x + reach * h) + 1), 2
        ):
            if pixels[px, py]:
                far = abs(px - x) + abs(py - (y - 0.6 * h))
                if best is None or far < best[0]:
                    best = far, (px, py)
    return best[1] if best else None


def _piece(mask: Image.Image, seed: tuple[int, int]) -> Image.Image:
    out = mask.copy()
    ImageDraw.floodfill(out, seed, 128)
    return out.point(lambda v: 255 if v == 128 else 0)


def _drawn(mask: Image.Image, s: _Spot) -> Image.Image | None:
    """What was drawn for it: the nearest piece that is no mere splash, a head apart
    from its shoulders included."""
    near = 2 * round(0.12 * s.height) + 3 if s.moved else 3
    joined = mask.filter(ImageFilter.MaxFilter(near))
    while seed := _seed(joined, s, 1.3 if s.moved else 0.2):
        piece = _piece(joined, seed)
        found = ImageChops.multiply(piece, mask)
        if s.moved and not s.cut:
            # Without the thin edges of what is behind a ball.
            found = _opened(found, 2 * round(0.2 * s.height) + 1)
        if ImageStat.Stat(found).sum[0] / 255 > 0.4 * s.height**2 * (
            1.0 if s.moved else 0.2
        ):
            return found
        joined = ImageChops.subtract(joined, piece)
    return None


def _opened(mask: Image.Image, width: int) -> Image.Image:
    width = max(3, width)
    worn = mask.filter(ImageFilter.MinFilter(width))
    return ImageChops.multiply(worn.filter(ImageFilter.MaxFilter(width)), mask)


def _find(image: Image.Image, empty: Image.Image, spots: list[_Spot]) -> None:
    for s in spots:
        s.mask = _drawn(_changed(image, empty, s.window), s)
    _loose(image, empty, spots)
    groups: list[list[_Spot]] = []
    for s in spots:
        if s.mask is None:
            continue
        for group in groups:
            if any(_overlap(s, other) for other in group):
                group.append(s)
                break
        else:
            groups.append([s])
    for group in groups:
        if len(group) > 1:
            _part(image.size, group)


def _loose(image: Image.Image, empty: Image.Image, spots: list[_Spot]) -> None:
    """A ball drawn apart from everybody, even some way from its marker: the nearest
    round piece that belongs to nobody."""
    people = Image.new("L", image.size)
    for s in spots:
        if s.mask is not None and (s.cut or not s.moved):
            people = ImageChops.lighter(people, _full(image.size, s, 7))
    for s in spots:
        if s.cut or not s.moved:
            continue
        x, y, far = s.x, s.y - s.height / 2, FAR * s.height
        window = (
            max(0, int(x - far)),
            max(0, int(y - far)),
            min(image.width, int(x + far) + 1),
            min(image.height, int(y + far) + 1),
        )
        mask = ImageChops.subtract(_changed(image, empty, window), people.crop(window))
        mask = _opened(mask, 2 * round(0.2 * s.height) + 1)
        best: tuple[float, Image.Image] | None = None
        while box := mask.getbbox():
            row = mask.crop((box[0], box[1], box[2], box[1] + 1)).getbbox()
            assert row is not None  # noqa: S101 - the first row of the box
            piece = _piece(mask, (box[0] + row[0], box[1]))
            mask = ImageChops.subtract(mask, piece)
            a, b, c, d = piece.getbbox() or box
            wide, tall = c - a, d - b
            full = ImageStat.Stat(piece).sum[0] / 255 / (wide * tall)
            if not (
                0.7 < wide / tall < 1.4
                and full > 0.65
                and s.height / SCALES[1] < tall < ROUND * s.height
            ):
                continue
            away = math.hypot(window[0] + (a + c) / 2 - x, window[1] + (b + d) / 2 - y)
            if best is None or away < best[0]:
                best = away, piece
        if best is not None:
            s.mask, s.window = best[1], window
            people = ImageChops.lighter(people, _full(image.size, s, 7))


def _overlap(a: _Spot, b: _Spot) -> bool:
    """The same pixels were taken for both."""
    boxes = zip(a.box(), b.box(), strict=True)
    left, top, right, bottom = (
        f(p) for f, p in zip((max, max, min, min), boxes, strict=True)
    )
    if left >= right or top >= bottom:
        return False
    parts = []
    for s in (a, b):
        assert s.mask is not None  # noqa: S101 - see `_find`
        x, y = s.window[:2]
        parts.append(s.mask.crop((left - x, top - y, right - x, bottom - y)))
    return ImageChops.multiply(*parts).getbbox() is not None


def _part(size: Size, together: list[_Spot]) -> None:
    """Several markers in one piece: wear it away until they part, then let each grow
    back inside it."""
    boxes = [s.window for s in together]
    lefts, tops, rights, bottoms = zip(*boxes, strict=True)
    window = (min(lefts), min(tops), max(rights), max(bottoms))
    whole = Image.new("L", size)
    for s in together:
        whole = ImageChops.lighter(whole, _full(size, s, 1))
    whole = whole.crop(window)
    for s in together:
        s.mask, s.window = None, window
    for width in range(3, 41, 2):
        worn = whole.filter(ImageFilter.MinFilter(width))
        parts: list[Image.Image] = []
        for s in together:
            seed = _seed(worn, s, 1.8)
            if seed is None:
                break
            part = _piece(worn, seed)
            worn = ImageChops.subtract(worn, part)
            parts.append(part)
        if len(parts) < len(together):
            continue
        for step in range(4 * width):
            before = list(parts)
            for i, part in enumerate(parts):
                # A body takes what is left; a ball is round and only grows back.
                if step > width // 2 and not together[i].cut:
                    continue
                grown = part.filter(ImageFilter.MaxFilter(3))
                grown = ImageChops.multiply(grown, whole)
                for j, other in enumerate(parts):
                    if i != j:
                        grown = ImageChops.subtract(grown, other)
                parts[i] = grown
            if all(
                ImageChops.difference(a, b).getbbox() is None
                for a, b in zip(before, parts, strict=True)
            ):
                break
        for s, part in zip(together, parts, strict=True):
            s.mask = part
        return


def _factors(moved: list[_Spot]) -> dict[str, float]:
    """How much each is to be scaled. Arms, splashes and balls in hand make the height
    of one figure a poor guide: those of all say how the service enlarges them."""
    seen = []
    for s in moved:
        if s.mask is not None and s.cut:
            left, top, right, bottom = s.box()
            if right - left < PLAIN * (bottom - top):
                seen.append((s.height, bottom - top))
    slopes = [
        (b - a) / (h - g)
        for i, (g, a) in enumerate(seen)
        for h, b in seen[i + 1 :]
        if abs(h - g) > 0.05 * h
    ]
    # The small ones are enlarged more: a line, not a ratio.
    slope = max(0.0, statistics.median(slopes)) if len(seen) > 3 and slopes else None
    out = {}
    for s in moved:
        if s.mask is None:
            continue
        _, top, _, bottom = s.box()
        if not s.cut:
            tall = float(bottom - top)
        elif slope is not None:
            rest = statistics.median(b - slope * h for h, b in seen)
            tall = rest + slope * s.height
        else:
            ratio = statistics.median(b / h for h, b in seen) if seen else USUAL
            tall = ratio * s.height
        out[s.marker["ref"]] = s.height / max(tall, 1.0)
    return out


# --- putting them back ----------------------------------------------------------------


def _full(size: Size, s: _Spot, grow: int) -> Image.Image:
    """Its mask in the whole picture, wider by half of `grow`."""
    out = Image.new("L", size)
    assert s.mask is not None  # noqa: S101 - only for what was found
    out.paste(s.mask.filter(ImageFilter.MaxFilter(grow)), s.window[:2])
    return out


def _rebuilt(
    image: Image.Image,
    empty: Image.Image,
    spots: list[_Spot],
    factors: dict[str, float],
    where: _Where,
) -> Image.Image:
    unit = image.width / 2048
    out = image.copy()
    masks = {
        s.marker["ref"]: _full(image.size, s, 2 * round(3 * unit) + 3)
        for s in spots
        if s.mask is not None
    }
    moved = [s for s in spots if s.moved]
    still = Image.new("L", image.size)
    for s in spots:
        if not s.moved and s.mask is not None:
            still = ImageChops.lighter(still, masks[s.marker["ref"]])
    drawn = still.copy()
    for s in moved:
        drawn = ImageChops.lighter(drawn, masks[s.marker["ref"]])
    tint = _tint(image, empty, moved, drawn)
    for s in moved:
        _emptied(out, empty, s, drawn, still, tint)
    trailed = False
    # Far to near, then what hit something: over its impact.
    for s in sorted(moved, key=lambda s: ("bounce" in s.marker, s.y)):
        ref = s.marker["ref"]
        if "bounce" in s.marker and not trailed:
            _trails(out, where, spots, factors)
            trailed = True
        mask = _with_ripples(masks[ref], image, empty, s, unit)
        for other, theirs in masks.items():
            if other != ref:
                mask = ImageChops.subtract(mask, theirs)
        _pasted(out, image, s, mask, factors[ref], unit)
    if not trailed:
        _trails(out, where, spots, factors)
    # Somebody standing in front stays in front.
    soft = still.filter(ImageFilter.GaussianBlur(unit))
    out.paste(image, (0, 0), ImageChops.multiply(soft, still))
    return out


def _tint(
    image: Image.Image, empty: Image.Image, moved: list[_Spot], drawn: Image.Image
) -> list[float]:
    """How the surface of the new image differs from the backdrop's, where nobody is."""
    lefts, tops, rights, bottoms = zip(*(s.window for s in moved), strict=True)
    area = (min(lefts), min(tops), max(rights), max(bottoms))
    old = empty.crop(area)
    clear = ImageChops.invert(ImageChops.lighter(drawn.crop(area), _unlike(old)))
    if not clear.getbbox():
        return [0.0, 0.0, 0.0]
    new, before = (ImageStat.Stat(i, clear).mean for i in (image.crop(area), old))
    return [n - b for n, b in zip(new, before, strict=True)]


def _emptied(
    out: Image.Image,
    empty: Image.Image,
    s: _Spot,
    drawn: Image.Image,
    still: Image.Image,
    tint: list[float],
) -> None:
    """The backdrop around it, in the tint of the new image; wide: its splashes and
    its reflection go with it."""
    unit = out.width / 2048
    left, top, right, bottom = s.box()
    w, h = right - left, bottom - top
    soft = 8 * unit
    side, above, below = (
        0.5 * w + 30 * unit,
        0.3 * h + soft,
        (0.7 if s.cut else 3.0) * h + soft,
    )
    hole = (left - side, top - above, right + side, bottom + below)
    edge = 3 * soft
    a, b = int(max(0, hole[0] - edge)), int(max(0, hole[1] - edge))
    c = int(min(out.width, hole[2] + edge))
    d = int(min(out.height, hole[3] + edge))
    area = (a, b, c, d)
    zone = Image.new("L", (c - a, d - b))
    ImageDraw.Draw(zone).rounded_rectangle(
        [hole[0] - a, hole[1] - b, hole[2] - a, hole[3] - b], radius=h / 2, fill=255
    )
    old = empty.crop(area)
    fixed = _unlike(old).filter(ImageFilter.MaxFilter(2 * round(2 * unit) + 3))
    bands = [
        band.point(lambda v, t=t: max(0, min(255, round(v + t))))
        for band, t in zip(old.split(), tint, strict=True)
    ]
    zone = zone.filter(ImageFilter.GaussianBlur(soft))
    zone = ImageChops.multiply(zone, ImageChops.invert(still.crop(area)))
    # What stands in the backdrop is right in both: only what hid it is replaced.
    hidden = drawn.crop(area).filter(ImageFilter.GaussianBlur(unit))
    zone = ImageChops.multiply(
        zone, ImageChops.lighter(hidden, ImageChops.invert(fixed))
    )
    out.paste(Image.composite(old, Image.merge("RGB", bands), fixed), (a, b), zone)


def _with_ripples(
    mask: Image.Image, image: Image.Image, empty: Image.Image, s: _Spot, unit: float
) -> Image.Image:
    if not s.cut:
        return mask
    left, top, right, bottom = s.box()
    wide, tall = (right - left) / 2 + 45 * unit, 0.28 * (bottom - top)
    middle = (left + right) / 2
    a, b = int(middle - wide), int(bottom - 1.2 * tall)
    size = int(2 * wide), int(2.2 * tall)
    area = (a, b, a + size[0], b + size[1])
    ripples = Image.new("L", size)
    ImageDraw.Draw(ripples).ellipse([0, 0, size[0] - 1, size[1] - 1], fill=255)
    # The water only: neither a net nor somebody else's shoulder.
    other = ImageChops.lighter(
        _unlike(image.crop(s.window)), _unlike(empty.crop(s.window))
    )
    around = Image.new("L", image.size)
    around.paste(
        other.filter(ImageFilter.MaxFilter(2 * round(4 * unit) + 3)), s.window[:2]
    )
    ripples = ImageChops.subtract(ripples, around.crop(area))
    out = mask.copy()
    out.paste(ImageChops.lighter(mask.crop(area), ripples), (a, b))
    return out


def _pasted(
    out: Image.Image,
    image: Image.Image,
    s: _Spot,
    mask: Image.Image,
    factor: float,
    unit: float,
) -> None:
    soft = mask.filter(ImageFilter.GaussianBlur(3 * unit))
    area = soft.getbbox()
    if area is None:
        return
    left, _, right, bottom = s.box()
    size = (
        max(1, round((area[2] - area[0]) * factor)),
        max(1, round((area[3] - area[1]) * factor)),
    )
    figure, shape = (
        i.crop(area).resize(size, Image.Resampling.LANCZOS) for i in (image, soft)
    )
    x = s.x - ((left + right) / 2 - area[0]) * factor
    y = s.y - (bottom - area[1]) * factor
    out.paste(figure, (round(x), round(y)), shape)


# --- where something comes from and goes ----------------------------------------------

Point = tuple[float, float]


@dataclass
class _Where:
    """From metres to the pixels of the image."""

    view: field.View
    size: Size
    scale: tuple[float, float]

    def foot(self, m: markers.Marker) -> tuple[float, float, float]:
        """And its height there."""
        x, y, metre = markers.place(self.view, self.size, m)
        return x * self.scale[0], y * self.scale[1], metre * m["size"] * self.scale[1]

    def middle(self, m: markers.Marker) -> tuple[Point, float]:
        """And its radius."""
        x, y, high = self.foot(m)
        return (x, y - high / 2), high / 2


def _trails(
    out: Image.Image, where: _Where, spots: list[_Spot], factors: dict[str, float]
) -> None:
    """An arrow from whoever sent it, the impact, an arrow to where it goes."""
    known = {s.marker["ref"]: s for s in spots}
    for m in (s.marker for s in spots):
        at, radius = where.middle(markers.hit(m))
        sender = known.get(m.get("comes_from", ""))
        if sender is not None and sender.marker is not m:
            start = _hand(sender, factors.get(sender.marker["ref"], 1.0), at)
            _arrow(out, start, at, 0.25, (1.5 * radius, 2.2 * radius))
        if "bounce" in m:
            _impact(out, at, radius)
            _arrow(out, at, where.middle(m)[0], 0.15, (2.2 * radius, 0))


def _hand(s: _Spot, factor: float, target: Point) -> Point:
    """The point of somebody nearest to what they sent, splashes left out."""
    if s.mask is None:
        return s.x, s.y - 0.75 * s.height
    left, top, right, bottom = s.box()
    dx, dy = s.window[:2]
    shape = s.mask.crop((left - dx, top - dy, right - dx, bottom - dy))
    best: tuple[float, Point] | None = None
    for row in range(max(1, round(0.75 * shape.height))):
        ends = shape.crop((0, row, shape.width, row + 1)).getbbox()
        for column in (ends[0], ends[2]) if ends else ():
            x = s.x + (column - shape.width / 2) * factor
            y = s.y + (row - shape.height) * factor
            away = math.hypot(x - target[0], y - target[1])
            if best is None or away < best[0]:
                best = away, (x, y)
    return best[1] if best else (s.x, s.y - 0.75 * s.height)


def _inked(out: Image.Image, shape: list[Point], fill: str, line: float) -> None:
    """A polygon with a dark outline, smooth."""
    fine = 4
    xs, ys = zip(*shape, strict=True)
    left, top = int(min(xs) - 2 * line), int(min(ys) - 2 * line)
    wide = int(max(xs) - left + 3 * line), int(max(ys) - top + 3 * line)
    if wide[0] > out.width or wide[1] > out.height:
        return  # never more memory than the picture needs
    layer = Image.new("RGBA", (wide[0] * fine, wide[1] * fine))
    points = [((x - left) * fine, (y - top) * fine) for x, y in shape]
    d = ImageDraw.Draw(layer)
    d.polygon(points, fill=fill)
    d.line([*points, *points[:2]], fill=INK, width=round(line * fine), joint="curve")
    layer = layer.resize(wide, Image.Resampling.LANCZOS)
    out.paste(layer, (left, top), layer)


def _arrow(
    out: Image.Image, a: Point, b: Point, rise: float, gaps: tuple[float, float]
) -> None:
    """A curved arrow, thin where it starts; `gaps`: left free at both ends. Same
    drawing in the editor (`decor-markers.ts`)."""
    length = math.hypot(b[0] - a[0], b[1] - a[1])
    wide = min(out.width / 190, length / 9)
    if length - sum(gaps) < 4 * wide or wide < 1:
        return
    control = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2 - rise * length

    def at(t: float) -> Point:
        x, y = (
            (1 - t) ** 2 * p + 2 * t * (1 - t) * q + t * t * r
            for p, q, r in zip(a, control, b, strict=True)
        )
        return x, y

    line = [
        p
        for p in (at(i / 200) for i in range(201))
        if math.hypot(p[0] - a[0], p[1] - a[1]) >= gaps[0]
        and math.hypot(p[0] - b[0], p[1] - b[1]) >= gaps[1]
    ]
    tip = line[-1]
    shaft = [p for p in line if math.hypot(p[0] - tip[0], p[1] - tip[1]) >= 2.6 * wide]
    if len(shaft) < 3:
        return
    sides: tuple[list[Point], list[Point]] = ([], [])
    for i, (p, q) in enumerate(zip(shaft, shaft[1:], strict=False)):
        angle = math.atan2(q[1] - p[1], q[0] - p[0])
        half = wide * (0.15 + 0.35 * i / (len(shaft) - 2))
        nx, ny = -math.sin(angle) * half, math.cos(angle) * half
        sides[0].append((p[0] + nx, p[1] + ny))
        sides[1].append((p[0] - nx, p[1] - ny))
    neck = shaft[-1]
    angle = math.atan2(tip[1] - neck[1], tip[0] - neck[0])
    nx, ny = -math.sin(angle) * 1.25 * wide, math.cos(angle) * 1.25 * wide
    head = [(neck[0] + nx, neck[1] + ny), tip, (neck[0] - nx, neck[1] - ny)]
    _inked(out, [*sides[0], *head, *reversed(sides[1])], ARC, max(1.5, wide / 6))


def _impact(out: Image.Image, at: Point, radius: float) -> None:
    star = []
    for i in range(20):
        r = radius * (1.3 if i % 2 else 2.3 if i % 4 else 1.9)
        turn = math.pi * i / 10
        star.append((at[0] + r * math.cos(turn), at[1] + r * math.sin(turn)))
    _inked(out, star, BURST, max(1.0, out.width / 1400))
