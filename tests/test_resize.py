# ruff: noqa: F811 - fixtures imported from another test module
"""What was drawn too large at the markers comes back at its true size and place."""

from __future__ import annotations

import io
from typing import Any

import pytest
from PIL import Image, ImageDraw

from apps.collections_app.errors import ServiceError
from apps.illustrations import field, markers, resize, services
from apps.illustrations.resize import true_sizes
from tests.test_decors import VIEW, claude, decor, drawing  # noqa: F401 - fixtures
from tests.test_illustrations_services import card, env, fake, run  # noqa: F401
from tests.test_markers import dressed, marker, place

WATER, CAP, SKIN, BALL = "#3cb4d2", "#c81e28", "#dca078", "#f0c814"
VIEWED = field.View.parse(VIEW)
SIZE = (2048, 1143)
A = marker(x=3.0, y=14.0, size=0.38)
B = marker("B", x=6.0, y=13.0, size=0.38)
BALL_C = marker("C", kind="object", x=4.5, y=12.0, z=0.5, size=0.22)


def jpeg(image: Image.Image) -> bytes:
    out = io.BytesIO()
    image.save(out, "JPEG", quality=95)
    return out.getvalue()


def drawn(*placed: dict[str, Any], times: float = 1.7, aside: float = 20) -> bytes:
    """A swimmer or a ball at each marker, too large and a little aside."""
    image = Image.new("RGB", SIZE, WATER)
    d = ImageDraw.Draw(image)
    for m in dressed(*placed):
        x, y, metre = markers.place(VIEWED, SIZE, m)
        h, x = times * metre * m["size"], x + aside
        if m["kind"] == "object":
            d.ellipse([x - h / 2, y - h, x + h / 2, y], fill=BALL)
            continue
        d.rectangle([x - 0.5 * h, y - 0.4 * h, x + 0.5 * h, y], fill=SKIN)
        d.ellipse([x - 0.25 * h, y - h, x + 0.25 * h, y - 0.35 * h], fill=CAP)
    return jpeg(image)


EMPTY = jpeg(Image.new("RGB", SIZE, WATER))


def sized(data: bytes, *placed: dict[str, Any]) -> tuple[Image.Image | None, list[str]]:
    out, lost = true_sizes(VIEWED, EMPTY, data, dressed(*placed))
    return (Image.open(io.BytesIO(out)).convert("RGB") if out else None), lost


def seen(image: Image.Image, m: dict[str, Any]) -> tuple[float, float, float]:
    """Middle, foot and height of what is not water around a marker."""
    (one,) = dressed(m)
    x, y, metre = markers.place(VIEWED, SIZE, one)
    reach = int(0.45 * metre)
    left, top = int(x) - reach, int(y) - reach
    area = image.crop((left, top, int(x) + reach, int(y) + reach))
    red = area.split()[0].point(lambda v: 255 if v > 150 else 0)
    a, b, c, d = red.getbbox() or (0, 0, 0, 0)
    return left + (a + c) / 2, top + d, d - b


@pytest.mark.parametrize("m", [A, B, BALL_C])
def test_each_comes_back_to_its_size_and_place(m: dict[str, Any]) -> None:
    image, lost = sized(drawn(A, B, BALL_C), A, B, BALL_C)
    assert image is not None and not lost
    x, y, metre = markers.place(VIEWED, SIZE, *dressed(m))
    middle, foot, height = seen(image, m)
    assert middle == pytest.approx(x, abs=5) and foot == pytest.approx(y, abs=5)
    assert height == pytest.approx(metre * m["size"], rel=0.2)


def test_nothing_changes_when_one_is_missing() -> None:
    assert sized(drawn(A), A, B) == (None, ["B"])


def test_whole_bodies_are_left_alone() -> None:
    standing = marker(kind="standing", size=1.8)
    assert sized(EMPTY, standing) == (None, [])


def test_a_ball_against_a_swimmer_is_parted_from_them() -> None:
    near = {**BALL_C, "x": 3.8, "y": 14.0, "z": 0.1}
    image, lost = sized(drawn(A, near, B), A, near, B)
    assert image is not None and not lost


def test_a_ball_drawn_far_from_its_marker_is_not_taken_for_a_swimmer() -> None:
    near = {**BALL_C, "x": 3.45, "y": 15.3, "z": 0.1}
    far = {**near, "x": near["x"] + 1.9}
    image, lost = sized(drawn(A, far, B), A, near, B)
    assert image is not None and not lost
    x, y, _ = markers.place(VIEWED, SIZE, *dressed(near))
    assert seen(image, near)[0] == pytest.approx(x, abs=5)


def orange(i: Image.Image) -> int:
    return sum(
        r > 230 and 110 < g < 165 and b < 60 for r, g, b in i.get_flattened_data()
    )


def test_a_ball_is_shown_where_it_hits_with_an_arrow_to_its_marker() -> None:
    hit = {**BALL_C, "bounce": [5.8, 12.0, 0.5]}
    plain, _ = sized(drawn(A, B, BALL_C), A, B, BALL_C)
    image, _ = sized(drawn(A, B, hit), A, B, hit)
    assert plain is not None and image is not None
    assert orange(image) > orange(plain) + 100
    x, y, metre = markers.place(
        VIEWED, SIZE, *dressed({**BALL_C, "x": 5.8, "y": 12.0, "z": 0.5})
    )
    r, g, b = image.getpixel((round(x), round(y - 0.11 * metre)))
    assert r > 200 and g > 160 and b < 90  # the ball, at the impact
    (row,) = markers.described(VIEWED, dressed(hit))
    assert row["left"] == round(100 * x / SIZE[0]) and "arrows" in row


def test_an_arrow_goes_from_the_sender_to_the_ball() -> None:
    plain, _ = sized(drawn(A, B, BALL_C), A, B, BALL_C)
    for sender, more in (("A", 60), ("Z", -1)):  # Z: gone since
        sent = {**BALL_C, "comes_from": sender}
        image, lost = sized(drawn(A, B, sent), A, B, sent)
        assert plain is not None and image is not None and not lost
        assert orange(image) > orange(plain) + more
        assert more > 0 or orange(image) == orange(plain)


@pytest.mark.parametrize(
    "bounce",
    [
        [VIEW["x"], VIEW["y"], VIEW["z"]],  # the camera itself
        [VIEW["x"] + 0.01, VIEW["y"] - 0.2, VIEW["z"] - 0.1],  # against it
        [49.0, 49.0, 9.0],
    ],
)
def test_a_bounce_out_of_the_picture_is_refused(bounce: list[float]) -> None:
    hit = {**BALL_C, "bounce": bounce}
    assert sized(drawn(A, B, hit), A, B, hit) == (None, ["C"])


def test_a_bounce_out_of_the_picture_stops_the_generation() -> None:
    hit = {**BALL_C, "bounce": [VIEW["x"], VIEW["y"] + 3, VIEW["z"]]}
    assert markers.problems(VIEWED, SIZE, dressed(A, hit)) == ["C"]
    fine = {**BALL_C, "bounce": [5.8, 12.0, 0.5]}
    assert markers.problems(VIEWED, SIZE, dressed(A, fine)) == []


def test_a_sender_is_a_letter() -> None:
    known = markers.shapes_of(services.Collection())
    assert markers.parse([{**A, "comes_from": "B"}], known)[0]["comes_from"] == "B"
    for bad in (None, "b", "AB", 3):
        with pytest.raises(ServiceError):
            markers.parse([{**A, "comes_from": bad}], known)


@pytest.mark.parametrize("bad", [None, [1, 2], [1, 2, 99], ["a", 1, 1]])
def test_a_wrong_bounce_is_refused(bad: Any) -> None:
    known = markers.shapes_of(services.Collection())
    assert markers.parse([{**A, "bounce": [1, 2, 0]}], known)[0]["bounce"] == [1, 2, 0]
    with pytest.raises(ServiceError):
        markers.parse([{**A, "bounce": bad}], known)


# --- in a generation ------------------------------------------------------------------


def test_sizes_that_cannot_be_corrected_ask_for_a_second_try(
    env, card, decor, fake, claude, run, monkeypatch
) -> None:
    fake.data = drawing()
    place(card, env[2], marker())
    answers = [(None, ["A"]), (jpeg(Image.new("RGB", (640, 360), "red")), [])]
    monkeypatch.setattr(resize, "true_sizes", lambda *a: answers.pop(0))
    monkeypatch.setattr(services.review, "field_problems", lambda *a: [])
    row = run(services.start_generation, card, env[2])
    assert len(fake.calls) == 2 and "Repères A" in fake.calls[1]["prompt"]
    assert row.problems == [] and row.state == "ready"
    with Image.open(row.file) as image:
        assert image.size == (640, 360)  # the corrected one is kept


def test_a_failure_never_loses_a_paid_image(
    env, card, decor, fake, claude, run, monkeypatch
) -> None:
    fake.data = drawing()
    place(card, env[2], marker())

    def broken(*args: Any) -> Any:
        raise ValueError

    monkeypatch.setattr(resize, "true_sizes", broken)
    assert run(services.start_generation, card, env[2]).state == "ready"
