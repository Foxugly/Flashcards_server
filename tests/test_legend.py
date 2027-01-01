# ruff: noqa: F811 - fixtures imported from another test module
"""Where the objects of a decor are in the picture, whatever the texts say."""

from __future__ import annotations

import copy
import json

import pytest

from apps.illustrations import field, legend, prompts, services, terrain
from tests.factories import client_for
from tests.test_decors import VIEW, claude, decor  # noqa: F401 - fixtures
from tests.test_illustrations_services import (  # noqa: F401 - fixtures
    card,
    env,
    fake,
    run,
)

#: The side view of an attack on the goal at x = 25.
SIDE = {
    "x": 15.5, "y": 34.0, "z": 5.2,
    "target_x": 19.5, "target_y": 0.5, "target_z": -1.1, "zoom": 1.1,
}  # fmt: skip


def seen(land: terrain.Terrain = terrain.DEFAULT, **change: float) -> dict[str, list]:
    view = field.View.load({**SIDE, **change}, land)
    out: dict[str, list] = {}
    for row in legend.places(view):
        out.setdefault(row["name"], []).append(row)
    return out


@pytest.mark.parametrize(
    ("change", "side"),
    [
        ({}, "right"),
        # From the middle of the field.
        ({"x": 8, "y": 10, "z": 6, "target_x": 25, "target_y": 10}, "centre"),
        # The same goal from the other bank.
        ({"y": -14, "target_y": 19.5}, "left"),
    ],
)
def test_the_same_goal_changes_side_with_the_camera(change, side) -> None:
    (goal,) = seen(**change)["But"]
    assert (goal["side"], goal["count"]) == (side, 1)


def test_objects_are_named_by_their_model_and_grouped() -> None:
    rows = seen()
    assert rows["Table"][0]["side"] == "left"
    assert rows["Personne assise à table"][0]["count"] == 4
    assert "Plot" not in rows  # on every side: says nothing
    said = legend.words([r for group in rows.values() for r in group])
    assert "- But : à droite, à mi-hauteur (vers 81 %" in said
    assert "- Personne assise à table × 4 : à gauche" in said
    assert "But droit" not in said  # its name on the plan


def test_what_is_out_of_the_picture_or_behind_is_not_listed() -> None:
    assert "Banc" not in seen()
    away = seen(x=12, y=10, z=6, target_x=0, target_y=10)
    assert len(away["But"]) == 1 and away["But"][0]["side"] == "centre"


def test_every_kind_of_part_has_an_outline() -> None:
    land = copy.deepcopy(terrain.DEFAULT)
    (goal,) = (m for m in land["models"] if m["key"] == "goal")
    sizes = {
        "box": [3, 1, 1], "cylinder": [1, 1, 1], "cone": [1, 1], "ball": [1],
        "ring": [1, 0.1, 90],
    }  # fmt: skip
    part = {"points": [[0, 0, 0]], "angle": 0, "color": "", "top": "", "ghost": False}
    for kind, size in sizes.items():
        goal["parts"] = [{**part, "kind": kind, "size": size}]
        assert seen(land)["But"][0]["side"] == "right", kind
    goal["parts"] = [{**part, "kind": "ball", "size": [1], "ghost": True}]
    assert "But" not in seen(land)


def test_without_a_camera_there_is_no_legend(db) -> None:
    assert legend.places(None) == [] and legend.words([]) == ""


def test_gemini_and_claude_receive_it(env, card, decor, fake, run, claude) -> None:
    _, _, mod = env
    words = legend.words(legend.places(decor.current.camera()))
    assert words
    row = run(services.start_generation, card, mod)
    assert words in row.prompt and prompts.SIDES in row.prompt
    checked = json.loads(claude.calls[-1]["messages"][0]["content"][-1]["text"])
    assert checked["places"] == words
    claude.answers = [{"problems": [], "scene": "S"}]
    services.check_scene(card, mod, scene="S", decor_id=decor.pk)
    services.adapt_scene(card, mod, scene="S", instruction="I")
    for call in claude.calls[-2:]:
        assert json.loads(call["messages"][0]["content"])["places"] == words


def test_the_api_gives_it_for_the_image_in_service(env, decor) -> None:
    c, owner, _ = env
    url = f"/api/v1/collections/{c.slug}/decors/"
    (row,) = client_for(owner).get(url).json()
    assert row["image_places"] == legend.places(field.View.load(VIEW, terrain.DEFAULT))
    client_for(owner).post(url, {"name": "Neuf"}, format="json")
    new = client_for(owner).get(url).json()[-1]
    assert new["name"] == "Neuf" and new["image_places"] == []
