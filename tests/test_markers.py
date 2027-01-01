# ruff: noqa: F811 - fixtures imported from another test module
"""Markers: people and objects placed on a card's decor, each explained in words."""

from __future__ import annotations

import io
import json
from typing import Any

import pytest
from PIL import Image

from apps.audit.models import ChangeLog
from apps.cards import services as card_services
from apps.cards.models import Flashcard
from apps.collections_app import services as collection_services
from apps.collections_app.errors import ServiceError
from apps.collections_app.models import Collection
from apps.illustrations import decors, field, markers, services, shapes
from apps.illustrations.models import CardImage
from apps.illustrations.presets import load as load_preset
from tests.factories import client_for
from tests.test_decors import RED_CAP, VIEW, claude, decor, drawing  # noqa: F401
from tests.test_illustrations_services import (  # noqa: F401 - fixtures
    SCENE,
    card,
    env,
    fake,
    refused,
    run,
)

WATER_POLO = load_preset("water-polo")["texts"]

PRESET = load_preset("water-polo")


def marker(ref: str = "A", **kw: Any) -> dict[str, Any]:
    base = {"ref": ref, "kind": "water", "x": 3.0, "y": 15.6, "z": 0.0}
    return {**base, "text": "Gardien, bonnet rouge n° 1", **kw}


def dressed(*placed: dict[str, Any]) -> list[dict[str, Any]]:
    return markers.shaped(Collection(), list(placed))


def is_pink(pixel: tuple[int, ...]) -> bool:
    r, g, b = pixel[:3]
    return r > 180 and g < 110 and b > 140


# --- what a card accepts -----------------------------------------------------------


@pytest.mark.parametrize(
    "bad",
    [
        "x",
        [1],
        [{"ref": "A"}],
        [marker(ref="a")],
        [marker(ref="AA")],
        [marker(), marker()],
        [marker(kind="fish")],
        [marker(x=float("nan"))],
        [marker(x=True)],
        [marker(x=999)],
        [marker(z=11)],
        [marker(text="a" * 301)],
        [marker(text=None)],
        [marker(more=1)],
        [marker(size=0)],
        [marker(size="1")],
        [marker(color="red")],
        [marker(color=None)],
    ],
)
def test_a_wrong_marker_is_refused(bad: Any) -> None:
    with pytest.raises(ServiceError) as exc:
        markers.parse(bad, shapes.DEFAULTS)
    assert exc.value.code == "invalid_markers"


def test_a_card_keeps_its_markers_and_logs_them(env, card) -> None:
    mod = env[2]
    placed = [marker(size=0.38), marker("C", kind="object", text="", size=2.0)]
    card_services.update_card(card, mod, data={"markers": placed})
    card.refresh_from_db()
    assert card.markers == placed
    log = ChangeLog.objects.latest("pk")
    assert (log.field, log.before, log.after) == ("markers", [], placed)
    assert card_services.clone_card(card, mod).markers == placed


def test_the_previous_release_can_still_insert_rows() -> None:
    """Old workers do not name the new columns during a deploy."""
    for model in (Flashcard, CardImage):
        assert model._meta.get_field("markers").has_db_default()


# --- the picture sent to Gemini ----------------------------------------------------


@pytest.mark.parametrize("kind", [s["key"] for s in shapes.DEFAULTS])
def test_a_marker_is_drawn_at_its_place(kind: str) -> None:
    view = field.View.parse(VIEW)
    (m,) = dressed(marker(kind=kind))
    white = Image.new("RGB", field.SIZE, "white")
    before = white.copy()
    out = markers.draw(view, white, [m])
    assert white.tobytes() == before.tobytes()  # the backdrop is not modified
    x, y, _ = markers.place(view, out.size, m)
    assert is_pink(out.getpixel((round(x), round(y) - 12)))


def test_a_marker_has_the_colour_of_its_element(env, card) -> None:
    c, owner, mod = env
    saved = collection_services.update_collection(
        c, owner, data={"marker_elements": [element(color="#1565C0")]}
    )
    assert saved.marker_elements == [element(color="#1565c0")]
    place(card, mod, marker(size=0.38, color="#1565C0"))
    assert card.markers == [marker(size=0.38, color="#1565c0")]
    # Gemini leaves traces of figures in natural colours: its picture stays pink.
    view = field.View.parse(VIEW)
    white = Image.new("RGB", field.SIZE, "white")
    pink = markers.draw(view, white, dressed(marker(size=0.38)))
    placed = dressed(*card.markers)
    assert markers.draw(view, white, placed).tobytes() == pink.tobytes()
    assert "#1565c0" not in markers.legend(placed)


def test_a_marker_is_larger_when_nearer() -> None:
    view = field.View.parse(VIEW)
    near = markers.place(view, field.SIZE, *dressed(marker(x=0, y=18)))[2]
    assert near > markers.place(view, field.SIZE, *dressed(marker(x=12, y=8)))[2] * 1.5


#: The backdrop half under water.
SPLIT = {"x": 8.2, "y": 8, "z": 0.12, "zoom": 0.6}
SPLIT |= {"target_x": 0, "target_y": 10.8, "target_z": -0.05}


def test_from_under_the_water_the_whole_body_shows() -> None:
    m = marker(x=3, y=10)
    (seen,) = dressed(m)
    x, y, metre = markers.place(field.View.parse(SPLIT), field.SIZE, seen)
    image = markers.draw(field.View.parse(SPLIT), Image.new("RGB", field.SIZE), [seen])
    assert is_pink(image.getpixel((round(x), round(y + metre))))


def pink(m: dict[str, Any]) -> int:
    image = markers.draw(
        field.View.parse(VIEW), Image.new("RGB", field.SIZE), dressed(m)
    )
    return sum(is_pink(p) for p in image.resize((688, 384)).get_flattened_data())


def test_a_size_enlarges_the_figure_and_a_jump_shows_the_body() -> None:
    assert pink(marker(kind="object", size=0.9)) > 4 * pink(marker(kind="object"))
    assert pink(marker(z=0.8)) > 1.5 * pink(marker())


# --- the elements of the collection ------------------------------------------------


def element(**kw: Any) -> dict[str, Any]:
    return {"name": "Banc", "kind": "object", "size": 0.5, "text": "un banc", **kw}


def test_the_owner_chooses_what_can_be_placed(env) -> None:
    c, owner, mod = env
    url = f"/api/v1/collections/{c.slug}/"
    api = client_for(owner)
    assert api.get(url).json()["marker_elements"] == PRESET["elements"]
    body = {"marker_elements": [element()]}
    assert client_for(mod).patch(url, body, format="json").status_code == 403
    assert api.patch(url, body, format="json").json()["marker_elements"] == [element()]
    log = ChangeLog.objects.latest("pk")
    assert (log.field, log.after) == ("marker_elements", [element()])
    empty = api.patch(url, {"marker_elements": []}, format="json")
    assert empty.json()["marker_elements"] == []  # not the defaults again


@pytest.mark.parametrize(
    "bad",
    [
        "x",
        [element(name=" ")],
        [element(name="a" * 61)],
        [element(kind="fish")],
        [element(size=30)],
        [element(text="a" * 301)],
        [element(color="#12345")],
        [{"name": "A"}],
        [element()] * 41,
    ],
)
def test_a_wrong_element_is_refused(env, bad: Any) -> None:
    c, owner, _ = env
    data = {"marker_elements": bad}
    code, _ = refused(collection_services.update_collection, c, owner, data=data)
    assert code == "invalid_marker_elements"


def test_the_defaults_are_valid() -> None:
    assert shapes.parse(shapes.DEFAULTS, PRESET["levels"]) == shapes.DEFAULTS
    offered = PRESET["elements"]
    assert markers.parse_elements(offered, shapes.DEFAULTS) == offered


# --- the shapes of the collection --------------------------------------------------

SQUARE = [[-0.5, 0.0], [0.5, 0.0], [0.5, 1.0], [-0.5, 1.0]]


def shape(**kw: Any) -> dict[str, Any]:
    base = {"key": "board", "name": "Panneau", "level": "water", "size": 1.0}
    return {**base, "parts": [SQUARE], **kw}


def test_the_owner_draws_a_shape_and_a_marker_takes_it(env, card) -> None:
    c, owner, mod = env
    url = f"/api/v1/collections/{c.slug}/"
    api = client_for(owner)
    assert api.get(url).json()["marker_shapes"] == shapes.DEFAULTS
    half = shape(parts=[[[x, y / 2] for x, y in SQUARE]])
    body = {"marker_shapes": [*shapes.DEFAULTS, half]}
    assert client_for(mod).patch(url, body, format="json").status_code == 403
    out = api.patch(url, body, format="json").json()["marker_shapes"]
    # As high as its size says, whatever the scale of the drawing.
    assert out[-1]["parts"] == [[[2 * x, y] for x, y in SQUARE]]
    assert ChangeLog.objects.latest("pk").field == "marker_shapes"
    card = Flashcard.objects.get(pk=card.pk)
    card_services.update_card(
        card, mod, data={"markers": [marker(kind="board", text="score")]}
    )
    card.refresh_from_db()
    assert card.markers[0]["size"] == 1.0
    placed = markers.shaped(Collection.objects.get(pk=c.pk), card.markers)
    assert markers.legend(placed) == "- A (panneau) = score"


def test_a_shape_in_use_is_not_deleted(env, card) -> None:
    c, owner, mod = env
    card_services.update_card(card, mod, data={"markers": [marker()]})
    others = shapes.DEFAULTS[1:]

    def save(**data: Any) -> Any:
        return collection_services.update_collection(c, owner, data=data)

    with pytest.raises(ServiceError) as exc:
        save(marker_shapes=others)
    code = exc.value.code
    assert code == "shape_in_use"
    assert exc.value.detail.startswith("Used by: Joueur blanc, ")
    assert exc.value.detail.endswith(f", {card.code}")
    # Its elements gone, the card still has it.
    assert refused(save, marker_shapes=others, marker_elements=[])[0] == code
    card_services.update_card(card, mod, data={"markers": []})
    assert save(marker_shapes=others, marker_elements=[]).marker_shapes == others
    assert refused(save, marker_elements=[element(kind="water")])[0] == (
        "invalid_marker_elements"
    )


@pytest.mark.parametrize(
    "bad",
    [
        "x",
        [],
        [shape(), shape()],
        [shape(key=f"k{i}") for i in range(31)],
        [shape(key="A b")],
        [shape(name=" ")],
        [shape(level="sky")],
        [shape(size=30)],
        [shape(more=1)],
        [shape(parts=[])],
        [shape(parts=[SQUARE[:2]])],
        [shape(parts=[[[0, 0], [1, 1], [2]]])],
        [shape(parts=[[[0, 0], [1, 1], [float("nan"), 0]]])],
        [shape(parts=[[[0, -1], [1, -1], [1, 0]]])],  # nothing above its foot
        [shape(parts=[[[-9, 0], [9, 0], [0, 0.1]]])],  # too wide for its height
        [shape(parts=[SQUARE * 300])],
    ],
)
def test_a_wrong_shape_is_refused(bad: Any) -> None:
    with pytest.raises(ServiceError) as exc:
        shapes.parse(bad, PRESET["levels"])
    assert exc.value.code == "invalid_marker_shapes"


def test_the_water_hides_what_is_below_it() -> None:
    assert shapes.above(SQUARE, 0.5) == [
        [0.5, 0.5],
        [0.5, 1.0],
        [-0.5, 1.0],
        [-0.5, 0.5],
    ]
    assert shapes.above(SQUARE, 2) == []


def test_an_image_outlives_its_shape() -> None:
    (m,) = markers.shaped(Collection(), [marker(kind="gone")])
    assert m["shape"] == shapes.UNKNOWN


def test_what_cannot_be_drawn_is_named() -> None:
    view = field.View.parse(VIEW)
    placed = dressed(marker("A"), marker("B", text=" "), marker("C", x=-12, y=33))
    assert markers.problems(view, field.SIZE, placed) == ["B", "C"]


# --- generation --------------------------------------------------------------------


def place(card: Any, actor: Any, *placed: dict[str, Any], **data: Any) -> None:
    card_services.update_card(card, actor, data={"markers": list(placed), **data})
    card.refresh_from_db()


def test_the_markers_replace_the_grey_figures(
    env, card, decor, fake, claude, run
) -> None:
    fake.data = drawing()
    a = marker(size=0.38)
    b = marker("B", kind="standing", text="Arbitre", size=1.8)
    place(card, env[2], a, b)
    row = run(services.start_generation, card, env[2])
    assert (row.state, row.markers) == ("ready", [a, b])
    (call,) = fake.calls
    with Image.open(io.BytesIO(call["plan"][0])) as plan:
        x, y, _ = markers.place(field.View.parse(VIEW), plan.size, *dressed(a))
        assert is_pink(plan.convert("RGB").getpixel((round(x), round(y) - 12)))
    for text in ("- A (dans l'eau) = Gardien, bonnet rouge n° 1", "= Arbitre", SCENE):
        assert text in call["prompt"]
    # They would contradict the markers.
    assert WATER_POLO["scale"] not in call["prompt"]
    assert "mets-les au loin" not in call["prompt"]
    asked = json.loads(claude.calls[0]["messages"][0]["content"][2]["text"])
    assert [m["ref"] for m in asked["markers"]] == ["A", "B"]
    assert all(0 <= m["left"] <= 100 and 0 <= m["top"] <= 100 for m in asked["markers"])


def test_the_second_try_keeps_the_markers(env, card, decor, fake, claude, run) -> None:
    fake.data = drawing()
    place(card, env[2], marker())
    claude.answers = [{"problems": [RED_CAP]}, {"problems": []}]
    # Moved while the first image is on its way: the job keeps what it started with.
    fake.during = lambda: place(card, env[2])
    run(services.start_generation, card, env[2])
    assert "- A (dans l'eau) =" in fake.calls[1]["prompt"]
    assert fake.calls[1]["plan"] == fake.calls[0]["plan"]


def test_markers_are_enough_without_a_scene(
    env, card, decor, fake, claude, run
) -> None:
    fake.data = drawing()
    place(card, env[2], marker(), image_prompt="")
    assert run(services.start_generation, card, env[2]).state == "ready"
    assert "Scène à illustrer" not in fake.calls[0]["prompt"]


@pytest.mark.parametrize("wrong", [{"text": ""}, {"x": -12.0, "y": 33.0}])
def test_an_incomplete_marker_is_not_paid_for(env, card, decor, fake, wrong) -> None:
    place(card, env[2], marker(**wrong))
    assert refused(services.start_generation, card, env[2])[0] == "markers_incomplete"
    assert fake.calls == []


def test_without_a_decor_markers_are_ignored(env, card, fake, run) -> None:
    place(card, env[2], marker(text=""))
    row = run(services.start_generation, card, env[2])
    assert row.markers == [] and fake.calls[0]["plan"] is None


def test_markers_need_a_decor_with_a_view(env, card, decor, fake) -> None:
    place(card, env[2], marker())
    type(decor.current).objects.update(view=None)
    card.refresh_from_db()
    assert refused(services.start_generation, card, env[2])[0] == "markers_need_view"


def test_a_retouch_is_checked_with_the_markers(
    env, card, decor, fake, claude, run
) -> None:
    fake.data = drawing()
    place(card, env[2], marker())
    row = run(services.start_generation, card, env[2])
    again = run(services.start_retouch, row, env[2], instruction="Plus clair")
    assert again.markers == row.markers
    asked = json.loads(claude.calls[1]["messages"][0]["content"][2]["text"])
    assert asked["markers"][0]["ref"] == "A"


def test_the_scene_is_read_with_the_markers(env, card, decor, claude) -> None:
    place(card, env[2], marker())
    claude.answers = [{"problems": [], "scene": "S"}]
    services.check_scene(card, env[2], scene="S", decor_id=decor.pk)
    services.adapt_scene(card, env[2], scene="S", instruction="I")
    for call in claude.calls:
        sent = json.loads(call["messages"][0]["content"])
        assert sent["markers"][0]["text"] == marker()["text"]


# --- routes ------------------------------------------------------------------------


def test_routes(env, card, decor) -> None:
    c, owner, mod = env
    api = client_for(mod)
    url = f"/api/v1/collections/{c.slug}/cards/{card.code}/"
    assert api.get(url).json()["markers"] == []
    out = api.patch(url, {"markers": [marker()]}, format="json")
    assert out.json()["markers"] == [marker(size=0.38)]
    bad = api.patch(url, {"markers": [marker(x=999)]}, format="json")
    assert (bad.status_code, bad.json()["code"]) == (400, "invalid_markers")
    # The camera of the picture on which they are placed, not the one being edited.
    decors.update_decor(decor, owner, data={"view": {**VIEW, "zoom": 1.0}})
    (row,) = api.get(f"/api/v1/collections/{c.slug}/decors/").json()
    assert row["image_view"] == VIEW
