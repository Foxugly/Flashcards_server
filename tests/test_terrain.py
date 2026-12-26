"""The terrain of a collection: data, drawn and checked by the same code for all."""

from __future__ import annotations

import copy
import hashlib
from typing import Any

import pytest

from apps.audit.models import ChangeLog
from apps.collections_app import services
from apps.collections_app.errors import ServiceError
from apps.illustrations import decors, field, presets, review, terrain
from tests.factories import client_for
from tests.test_illustrations_services import env  # noqa: F401 - fixture

#: Drawings of the water-polo field before it became data (Pillow, 1376 px wide).
GOLDEN = {
    False: "763853bb35e37efee76220a7ab7b21dd75e30ef2f7e3b4a98facde12bc2d8bb8",
    True: "da4958772e4e5fe1d272f1876b373f82cc50c533496c92719e352ed1445cbbf3",
}


def line(name: str, color: str, *points: list[float], **kw: Any) -> dict[str, Any]:
    return {
        "name": name, "problem": "", "style": "paint", "width": 0.08,
        "checked": True, "framing": True, "surface": False, "forbidden": False, **kw,
        "segments": [
            {"start": a, "end": b, "color": color}
            for a, b in zip(points, points[1:], strict=False)
        ],
    }  # fmt: skip


def item(kind: str, x: float, y: float, **kw: Any) -> dict[str, Any]:
    return {
        "kind": kind, "name": kind, "x": x, "y": y, "angle": 0, "width": 1,
        "depth": 1, "height": 1, "seats": 0, "color": "#ffffff", **kw,
    }  # fmt: skip


def volleyball(**kw: Any) -> dict[str, Any]:
    return {
        **copy.deepcopy(presets.load("blank")["terrain"]),
        "size": [18, 9],
        "zones": [{"name": "Sol", "low": [0, 0], "high": [18, 9], "color": "#E08A3C"}],
        "lines": [
            line("Contour", "white", [0, 0], [18, 0], [18, 9], [0, 9], [0, 0]),
            line("Attaque gauche", "blue", [6, 0], [6, 9]),
            line("Attaque droite", "black", [12, 0], [12, 9]),
            line("Milieu", "red", [3, 0], [3, 9], forbidden=True),
        ],
        "objects": [
            item(kind, 2 * i, 10.5, seats=2) for i, kind in enumerate(terrain.KINDS)
        ],
        **kw,
    }


def seen(land: dict[str, Any]) -> field.View:
    return field.View.parse(terrain.default_view(land), land)


def test_the_water_polo_drawings_do_not_change() -> None:
    view = seen(terrain.DEFAULT)
    assert view.y == 33.9 and view.z == 17.5  # the owner's wide view
    for ghosts, wanted in GOLDEN.items():
        drawn = field.render(view, ghosts=ghosts, width=1376)
        assert hashlib.sha256(drawn.tobytes()).hexdigest() == wanted


@pytest.mark.parametrize("name", presets.NAMES)
def test_every_preset_has_a_valid_terrain(name: str) -> None:
    land = presets.load(name)["terrain"]
    assert terrain.parse(land) == land


def test_another_sport_is_drawn_and_checked() -> None:
    land = terrain.parse(volleyball())
    assert land["zones"][0]["color"] == "#e08a3c"
    view = seen(land)
    good = field.render(view, width=1376)
    assert field.missing_lines(view, good) == []
    assert not field.View(1, 2, 0.1, 9, 5, 1, 1, land).split  # no water, no surface

    def said(**kw: Any) -> list[str]:
        other = terrain.parse(volleyball(**kw))
        image = field.png(field.render(seen(other), width=1376))
        return [p["detail"] for p in review.field_problems(view, image)]

    lines = volleyball()["lines"]
    lost = "« Attaque gauche » manque en partie ou n'a pas la bonne couleur."
    assert said(lines=[lines[0], lines[2]]) == [lost]
    extra = {**lines[3], "forbidden": False}
    assert said(lines=[*lines[:3], extra]) == [
        "« Milieu » ne devrait pas être dessiné."
    ]
    assert said(size=[9, 4], lines=[]) == [review.FRAMING]


def test_objects_stand_on_the_water_or_on_the_ground() -> None:
    assert terrain.ground_at(terrain.DEFAULT, 0, 10) == 0
    assert terrain.ground_at(terrain.DEFAULT, 12.5, -4) == 0.3
    assert terrain.ground_at(presets.load("blank")["terrain"], 1, 1) == 0


@pytest.mark.parametrize(
    "change",
    [
        {"extra": 1},
        {"locked": "yes"},
        {"size": [0, 9]},
        {"size": [40, 9]},  # outside the hall
        {"hall": {"low": [0, 0], "high": [1, 1], "height": 3}},
        {"ground": {"z": 0.3, "color": "#ffffff"}},  # a raised ground, no pool
        {"ground": {"z": 0, "color": "red"}},
        {"pool": {"low": [5, 5], "high": [1, 1], "depth": 2}},
        {"lines": [line("", "white", [0, 0], [1, 0])]},
        {"lines": [line("L", "pink", [0, 0], [1, 0])]},
        {"lines": [line("L", "white", [0, 0], [99, 0])]},
        {"lines": [line("L", "white", [0, 0], [0, 0])]},
        {"lines": [line("L", "white")]},
        {"lines": [line("L", "white", *[[i % 2 * 9, 0] for i in range(41)],
                        style="floats") for _ in range(6)]},
        {"objects": [item("tree", 1, 1)]},
        {"objects": [item("box", 1, 1, height=0)]},
        {"objects": [item("table", 1, 1, seats=2.5)]},
        {"objects": [item("box", float("nan"), 1)]},
    ],
)  # fmt: skip
def test_a_wrong_terrain_is_refused(change: dict[str, Any]) -> None:
    with pytest.raises(ServiceError) as exc:
        terrain.parse(volleyball(**change))
    assert exc.value.code == "invalid_terrain"


def test_a_locked_terrain_is_unlocked_first(env) -> None:  # noqa: F811
    c, owner, mod = env
    url = f"/api/v1/collections/{c.slug}/"
    api = client_for(owner)
    land = api.get(url).json()["terrain"]
    assert land == terrain.DEFAULT and land["locked"]
    moved = copy.deepcopy(land)
    moved["objects"][0]["x"] = 1
    refused = api.patch(url, {"terrain": moved}, format="json")
    assert refused.json()["code"] == "terrain_locked"
    moved["locked"] = False
    refused = api.patch(url, {"terrain": moved}, format="json")
    assert refused.json()["code"] == "terrain_locked"  # not both at once
    free = {**land, "locked": False}
    assert (
        client_for(mod).patch(url, {"terrain": free}, format="json").status_code == 403
    )
    assert api.patch(url, {"terrain": free}, format="json").json()["terrain"] == free
    out = api.patch(url, {"terrain": moved}, format="json")
    assert out.status_code == 200 and out.json()["terrain"] == moved
    log = ChangeLog.objects.latest("pk")
    assert (log.field, log.after) == ("terrain", moved)
    # Back to the preset, locked again.
    assert api.patch(url, {"terrain": None}, format="json").json()["terrain"] == land
    c.refresh_from_db()
    assert c.terrain is None


def test_a_validated_decor_keeps_its_terrain(env) -> None:  # noqa: F811
    c, owner, _ = env
    d = decors.create_decor(c, owner, name="Large")
    assert d.view == terrain.default_view(terrain.DEFAULT)

    def version() -> Any:
        from io import BytesIO

        from django.core.files.uploadedfile import SimpleUploadedFile

        out = BytesIO()
        field.render(d.camera()).save(out, "PNG")
        upload = SimpleUploadedFile("d.png", out.getvalue(), "image/png")
        return decors.add_image(d, owner, upload)

    first = version()
    assert first.terrain is None and first.problems == []
    decors.validate_image(first, owner)
    url = f"/api/v1/collections/{c.slug}/decors/"

    def row() -> dict[str, Any]:
        return client_for(owner).get(url).json()[0]

    assert (row()["outdated"], row()["image_terrain"]) == (False, None)
    free = {**terrain.DEFAULT, "locked": False}
    services.update_collection(c, owner, data={"terrain": free})
    assert row()["outdated"] is False  # unlocked: the same terrain
    services.update_collection(c, owner, data={"terrain": volleyball()})
    assert row()["outdated"] is True
    assert row()["image_terrain"] == terrain.DEFAULT
    first.refresh_from_db()
    assert first.camera().terrain == terrain.DEFAULT
    d.refresh_from_db()
    second = version()
    assert second.terrain == c.terrain and second.camera().terrain["size"] == [18, 9]


def test_a_terrain_is_seen_before_it_is_saved(env) -> None:  # noqa: F811
    c, owner, mod = env
    url = f"/api/v1/collections/{c.slug}/terrain/preview/"
    body = {"terrain": volleyball()}
    seen = client_for(owner).post(url, body, format="json", HTTP_ACCEPT="image/jpeg")
    assert seen.status_code == 200 and seen.content[:2] == b"\xff\xd8"
    assert client_for(mod).post(url, body, format="json").status_code == 403
    bad = {"terrain": volleyball(size=[0, 0])}
    assert client_for(owner).post(url, bad, format="json").status_code == 400
