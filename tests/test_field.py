"""The to-scale field: what a view draws, and what the check of an image sees."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from apps.collections_app.errors import ServiceError
from apps.illustrations import field, review
from apps.illustrations.terrain import DEFAULT

FOLDER = Path(__file__).parents[1] / "data" / "image-prompts"
DECORS = json.loads((FOLDER / "reglement-wp.json").read_text(encoding="utf-8"))[
    "decors"
]
CORNER = field.View(-5.4, 21.6, 3.5, 3.0, 15.6, -0.4, 0.545)


def drawn(view: field.View = CORNER) -> Image.Image:
    return field.render(view, width=1376)


def line(image: Image.Image, a, b, color: str, width: int = 60) -> None:
    cam = field.Camera(CORNER, image.size)
    ends = [cam.project((*p, 0.03))[:2] for p in (a, b)]
    ImageDraw.Draw(image).line(ends, fill=color, width=width)


@pytest.mark.parametrize("ghosts", [False, True])
def test_a_drawing_shows_its_own_lines(ghosts: bool) -> None:
    for decor in DECORS:
        view = field.View.parse(decor["view"])
        image = field.render(view, ghosts=ghosts, width=1376)
        assert field.missing_lines(view, image) == [], decor["name"]


@pytest.mark.parametrize("decor", DECORS, ids=lambda d: d["image"])
def test_the_versioned_backdrops_have_the_right_field(decor) -> None:
    """The wide view is the owner's reference: every line, up to the pool's walls. The
    others were made before the outer lines."""
    with Image.open(FOLDER / decor["image"]) as image:
        wrong = field.missing_lines(field.View.parse(decor["view"]), image)
    old = {"Lignes extérieures"} if decor["name"] != "Vue générale" else set()
    assert {w.rsplit(" ", 1)[0] for w in wrong} <= old


def test_white_lines_go_on_to_the_walls_of_the_pool() -> None:
    outer = [ln for ln in field.lines() if ln.name.startswith("Lignes ext")]
    assert {ln.color for ln in outer} == {field.WHITE}
    ends = {p for ln in outer for p in (ln.start, ln.end)}
    (west, north), _, (east, south), _ = (c["at"] for c in DEFAULT["pool"]["corners"])
    for y in (0, 20):  # the touch lines
        assert {(west, y), (east, y)} <= ends
    for x in (0, -1, 25, 26):  # both goal lines
        assert {(x, north), (x, south)} <= ends


def test_an_outer_line_gone_is_named_and_is_not_another_field() -> None:
    view = field.View.parse(DECORS[0]["view"])
    image = drawn(view)
    cam, pen = field.Camera(view, image.size), ImageDraw.Draw(image)
    for ln in field.lines():
        if ln.name.startswith("Lignes ext"):
            ends = [cam.project((*p, 0.03))[:2] for p in (ln.start, ln.end)]
            pen.line(ends, fill="#35b5d6", width=14)
    wrong = field.missing_lines(view, image)
    assert wrong == ["Lignes extérieures gauches", "Lignes extérieures droites"]


def test_another_framing_is_seen() -> None:
    other = field.View.parse(DECORS[0]["view"])
    assert field.missing_lines(CORNER, drawn(other)) == ["framing"]


def test_a_line_gone_or_recoloured_is_seen() -> None:
    image = drawn()
    line(image, (0, 13.7), (0, 17.9), "#35b5d6")
    assert field.missing_lines(CORNER, image) == ["Ligne de but gauche"]
    image = drawn()
    line(image, (6.2, 20), (18.8, 20), field.RED)
    assert field.missing_lines(CORNER, image) == ["Ligne de touche côté bancs"]


def test_a_player_may_hide_a_little_of_a_line() -> None:
    image = drawn()
    line(image, (0, 15.0), (0, 16.0), "#e0a878", width=40)
    assert field.missing_lines(CORNER, image) == []


def test_lines_added_are_seen() -> None:
    view = field.View.parse(DECORS[0]["view"])
    image = drawn(view)
    cam, pen = field.Camera(view, image.size), ImageDraw.Draw(image)

    def add(a, b, color: str) -> None:
        pen.line([cam.project((*p, 0.03))[:2] for p in (a, b)], fill=color, width=4)

    add((-1, 20), (-5, 20), field.RED)
    add((-1, 0), (-5, 0), field.RED)
    said = [p["detail"] for p in review.field_problems(view, field.png(image))]
    assert (
        "Hors du champ de jeu, des flotteurs sont rouges au lieu d'être blancs." in said
    )
    image = drawn(view)
    pen = ImageDraw.Draw(image)
    for a, b in (((0, 2), (-1, 2)), ((-1, 2), (-1, 0)), ((-1, 0), (0, 0))):
        add(a, b, field.RED)
    assert field.missing_lines(view, image) == ["Zone de rentrée côté table gauche"]


def test_benches_are_turned_to_the_centre_behind_the_goal_lines() -> None:
    """45 degrees from the touch line, and never in front of the goal line."""
    left, right = (o for o in DEFAULT["objects"] if o["model"] == "bench")
    plank = next(m for m in DEFAULT["models"] if m["key"] == "bench")["parts"][4]
    reach = plank["size"][0] / 2 * 0.7071
    assert 0 < -left["x"] - reach < 1
    assert left["y"] - reach > DEFAULT["pool"]["corners"][2]["at"][1]
    assert (left["angle"], right["angle"]) == (315, 225)
    assert right["x"] - 25 == -left["x"] and right["y"] == left["y"]


@pytest.mark.parametrize(
    "change",
    [
        {"x": 99},
        {"zoom": 0},
        {"z": float("nan")},
        {"y": "3"},
        {"x": True},
        {"extra": 1},
        {"x": 3.0, "y": 15.6},
    ],
)
def test_views_are_checked(change) -> None:
    good = {
        "x": -5.4,
        "y": 21.6,
        "z": 3.5,
        "target_x": 3,
        "target_y": 15.6,
        "target_z": -0.4,
        "zoom": 0.545,
    }
    assert field.View.parse(good) == CORNER
    with pytest.raises(ServiceError) as exc:
        field.View.parse({**good, **change})
    assert exc.value.code == "invalid_view"
