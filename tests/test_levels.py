"""The levels: the heights where what is placed on a decor stands."""

from __future__ import annotations

from typing import Any

import pytest
from PIL import Image

from apps.collections_app import services
from apps.collections_app.errors import ServiceError
from apps.collections_app.models import Collection
from apps.illustrations import field, markers, presets, shapes, terrain
from tests.factories import client_for
from tests.test_illustrations_services import card, env  # noqa: F401 - fixtures
from tests.test_markers import SQUARE, element, marker, shape

LEVELS = presets.load("water-polo")["levels"]
STAGE = {"key": "stage", "name": "Podium", "z": 1.2, "hides": False}
VIEW = field.View.parse(terrain.default_view(terrain.DEFAULT))


def drawn(**kw: Any) -> Any:
    c = Collection(marker_levels=[*LEVELS, STAGE], marker_shapes=[shape(**kw)])
    return markers.shaped(c, [marker(kind="board")])[0]


def height(level: str) -> float:
    m = drawn(level=level)
    cam = field.Camera(VIEW, field.SIZE)
    found = markers.place(VIEW, field.SIZE, m)
    for z in (0, 0.3, 1.2):
        if cam.project((m["x"], m["y"], z)) == found:
            return z
    raise AssertionError(found)


def test_a_shape_stands_at_the_height_of_its_level() -> None:
    assert [height(k) for k in ("water", "deck", "stage")] == [0, 0.3, 1.2]


def test_only_a_level_that_hides_hides() -> None:
    deep = [[x, 2 * y - 1] for x, y in SQUARE]  # half of it below its foot

    def pink(level: str) -> int:
        blank = Image.new("RGB", field.SIZE)
        image = markers.draw(VIEW, blank, [drawn(level=level, parts=[deep])])
        return sum(n for n, c in image.getcolors(1 << 24) if c == (255, 47, 208))

    assert pink("stage") > 1.7 * pink("deck")


def test_shapes_drawn_before_the_levels() -> None:
    old = {k: v for k, v in shape().items() if k != "level"}
    c = Collection(marker_shapes=[{**old, "deck": True}, {**old, "deck": False}])
    assert markers.shapes_of(c) == [shape(level="deck"), shape(level="water")]


@pytest.mark.parametrize("name", presets.NAMES)
def test_every_preset_holds_together(name: str) -> None:
    preset = presets.load(name)
    assert shapes.parse_levels(preset["levels"]) == preset["levels"]
    assert shapes.parse(preset["shapes"], preset["levels"]) == preset["shapes"]
    elements = preset["elements"]
    assert markers.parse_elements(elements, preset["shapes"]) == elements


@pytest.mark.parametrize(
    "bad",
    [
        [],
        [STAGE, STAGE],
        [{**STAGE, "key": "A b"}],
        [{**STAGE, "name": " "}],
        [{**STAGE, "z": 99}],
        [{**STAGE, "hides": 1}],
        [{**STAGE, "more": 1}],
    ],
)
def test_a_wrong_level_is_refused(bad: Any) -> None:
    with pytest.raises(ServiceError) as exc:
        shapes.parse_levels(bad)
    assert exc.value.code == "invalid_marker_levels"


def test_the_owner_adds_a_level_and_cannot_remove_a_used_one(env) -> None:  # noqa: F811
    c, owner, mod = env
    url = f"/api/v1/collections/{c.slug}/"
    api = client_for(owner)
    assert api.get(url).json()["marker_levels"] == LEVELS
    body = {"marker_levels": [*LEVELS, STAGE]}
    assert client_for(mod).patch(url, body, format="json").status_code == 403
    assert api.patch(url, body, format="json").json()["marker_levels"][-1] == STAGE
    on_stage = {"marker_shapes": [*shapes.DEFAULTS, shape(level="stage")]}
    assert api.patch(url, on_stage, format="json").status_code == 200
    out = api.patch(url, {"marker_levels": LEVELS}, format="json").json()
    assert (out["code"], out["detail"]) == ("level_in_use", "Used by: Panneau")


def test_another_preset_brings_its_own_things(env, card) -> None:  # noqa: F811
    from apps.cards import services as card_services

    c, owner, _ = env
    card_services.update_card(card, owner, data={"markers": [marker()]})
    with pytest.raises(ServiceError) as exc:
        services.update_collection(c, owner, data={"preset": "blank"})
    assert (exc.value.code, exc.value.detail) == (
        "shape_in_use",
        f"Used by: {card.code}",
    )
    card_services.update_card(card, owner, data={"markers": []})
    services.update_collection(c, owner, data={"preset": "blank"})
    blank = presets.load("blank")
    assert markers.levels_of(c) == blank["levels"]
    assert markers.elements_of(c) == blank["elements"]
    assert terrain.of(c) == blank["terrain"]


def test_a_collection_starts_from_a_preset_or_from_another(env) -> None:  # noqa: F811
    c, owner, mod = env
    mine = [element(kind="water")]
    services.update_collection(
        c, owner, data={"marker_elements": mine, "ai_texts": {"audience": "coaches"}}
    )

    def create(actor: Any, slug: str, **kw: Any) -> Any:
        type(actor).objects.filter(pk=actor.pk).update(
            max_collections=9, email_confirmed=True
        )
        actor.refresh_from_db()
        body = {"slug": slug, "code_prefix": "AB", **kw}
        body["translations"] = {"fr": {"name": "Autre"}}
        return client_for(actor).post("/api/v1/collections/", body, format="json")

    out = create(owner, "zero", preset="blank")
    assert out.status_code == 201, out.json()
    assert (out.json()["preset"], out.json()["terrain"]["lines"]) == ("blank", [])
    copied = Collection.objects.get(
        slug=create(owner, "two", copy_from=c.slug).json()["slug"]
    )
    assert copied.marker_elements == mine and copied.ai_texts == {"audience": "coaches"}
    refused = create(mod, "three", copy_from=c.slug)
    assert (refused.status_code, refused.json()["code"]) == (400, "invalid_preset")
