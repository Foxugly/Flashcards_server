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
        "dash": 0, "gap": 0,
        "checked": True, "framing": True, "surface": False, "forbidden": False, **kw,
        "segments": [
            {"start": a, "end": b, "bend": 0, "color": color}
            for a, b in zip(points, points[1:], strict=False)
        ],
    }  # fmt: skip


def part(kind: str, points: list[Any], *size: float, **kw: Any) -> dict[str, Any]:
    usual = {"angle": 0, "color": None, "top": None, "ghost": False}
    return {"kind": kind, "points": points, "size": list(size), **usual, **kw}


#: One part of every kind.
PARTS = [
    part("box", [[0, 0, 0]], 1, 0.6, 0.4),
    part("cylinder", [[0, 0, 0.4]], 0.5, 0.2, 0.6),
    part("cone", [[0, 0, 1]], 0.4, 0.5),
    part("ball", [[0, 0, 1.8]], 0.3),
    part("bar", [[-1, 0, 0], [-1, 0, 2]], 0.08),
    part("ring", [[0, 0.5, 1]], 0.6, 0.03, 0),
    part("panel", [[-1, 0, 1], [1, 0, 1], [1, 0, 2], [-1, 0, 2]], 0.3),
    part("net", [[-1, 0, 0], [1, 0, 0], [1, 0, 1], [-1, 0, 1]], 6, 4),
]


def model(key: str, *parts: dict[str, Any], **kw: Any) -> dict[str, Any]:
    return {"key": key, "name": key, "layered": False, "parts": list(parts), **kw}


def item(key: str, x: float, y: float, **kw: Any) -> dict[str, Any]:
    return {
        "model": key, "name": key, "x": x, "y": y, "z": 0, "angle": 0,
        "scale": 1, "color": "#ffffff", **kw,
    }  # fmt: skip


def corners(*points: Any) -> list[dict[str, Any]]:
    """Each one [x, y] or [x, y, bend]."""
    return [{"at": list(p[:2]), "bend": (*p, 0)[2]} for p in points]


FLOOR = corners([0, 0], [18, 0], [18, 9], [0, 9])
WHITE, BLUE, BLACK, RED = "#ffffff", "#1f5fc4", "#1c1c1c", "#d62828"


def volleyball(**kw: Any) -> dict[str, Any]:
    return {
        **copy.deepcopy(presets.load("blank")["terrain"]),
        "size": [18, 9],
        "zones": [{"name": "Sol", "corners": FLOOR, "color": "#E08A3C"}],
        "lines": [
            line("Contour", WHITE, [0, 0], [18, 0], [18, 9], [0, 9], [0, 0]),
            line("Attaque gauche", BLUE, [6, 0], [6, 9]),
            line("Attaque droite", BLACK, [12, 0], [12, 9]),
            line("Milieu", RED, [3, 0], [3, 9], forbidden=True),
        ],
        "models": [model("all", *PARTS), model("ball", PARTS[3])],
        "objects": [item("all", 4, 10.5), item("ball", 9, 10.5, z=1, scale=2)],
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
        {"pool": {"corners": corners([1, 1], [5, 5], [1, 1]), "depth": 2}},
        {"pool": {"corners": corners([1, 1], [5, 5]), "depth": 2}},  # flat
        {"zones": [{"name": "Z", "corners": corners([1, 1]), "color": RED}]},
        {"zones": [{"name": "Z", "corners": corners([0, 0, 9], [18, 0]),
                    "color": RED}]},  # goes out of the hall
        {"lines": [line("", WHITE, [0, 0], [1, 0])]},
        {"lines": [line("L", "pink", [0, 0], [1, 0])]},
        {"lines": [line("L", WHITE, [0, 0], [99, 0])]},
        {"lines": [line("L", WHITE, [0, 0], [0, 0])]},
        {"lines": [line("L", WHITE)]},
        {"lines": [line("L", WHITE, *[[i % 2 * 9, 0] for i in range(41)],
                        style="floats") for _ in range(6)]},
        {"lines": [line("L", WHITE, [0, 0], [1, 0], gap=1)]},  # no dash
        {"lines": [line("L", WHITE, [0, 0], [18, 0], dash=0.02, gap=0.02)] * 12},
        {"objects": [item("tree", 1, 1)]},
        {"objects": [item("ball", 1, 1, scale=0)]},
        {"objects": [item("ball", float("nan"), 1)]},
        {"objects": [item("big", 1, 1)] * 40, "models": [model("big", *PARTS * 9)]},
        {"models": [model("all", *PARTS)] * 2, "objects": []},
        {"models": [model("Not a key", PARTS[0])], "objects": []},
        {"models": [model("empty")], "objects": []},
        *[
            {"models": [model("m", {**PARTS[0], **change})], "objects": []}
            for change in (
                {"kind": "tree"}, {"kind": "bar"},
                {"size": [1, 1]}, {"size": [1, 1, 0]},
                {"points": [[0, 0]]}, {"points": [[0, 0, 99]]}, {"color": "red"},
                {"ghost": 1}, {"extra": 1},
            )
        ],
        {"models": [model("m", {**PARTS[7], "size": [2.5, 2]})], "objects": []},
        {"models": [model("m", {**PARTS[4], "points": [[0, 0, 1]] * 2})],
         "objects": []},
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


def test_a_basketball_hoop_is_made_of_simple_parts() -> None:
    glass = [[-0.9, 0, 2.9], [0.9, 0, 2.9], [0.9, 0, 3.95], [-0.9, 0, 3.95]]
    hoop = model(
        "hoop",
        part("bar", [[0, -1.2, 0], [0, -1.2, 3.2]], 0.15),
        part("bar", [[0, -1.2, 3.2], [0, 0, 3.2]], 0.1),
        part("panel", glass, 0.35),
        part("ring", [[0, 0.38, 3.05]], 0.45, 0.03, 0, color="#ee7a1b"),
    )
    land = volleyball(models=[hoop], objects=[item("hoop", 4, 4)], zones=[], lines=[])
    land = terrain.parse(land)
    eye = {"x": 14, "y": 4, "z": 2, "target_x": 4, "target_y": 4, "target_z": 2}
    view = field.View.parse({**eye, "zoom": 1}, land)
    drawn = field.render(view, width=1376)
    empty = field.render(
        field.View.parse({**eye, "zoom": 1}, {**land, "objects": []}), width=1376
    )
    cam = field.Camera(view, drawn.size)

    def at(x: float, y: float, z: float) -> tuple[int, int]:
        across, down, _ = cam.project((x, y, z))
        return round(across), round(down)

    rim = drawn.getpixel(at(4.605, 4, 3.05))
    assert field._is(rim, "#ee7a1b")
    # Glass: the wall behind stays visible, tinted.
    glass_seen, wall = (im.getpixel(at(4, 4.6, 3.6)) for im in (drawn, empty))
    assert glass_seen != wall and glass_seen != (255, 255, 255)
    assert drawn.getpixel(at(4, 6, 3.6)) == empty.getpixel(at(4, 6, 3.6))


def test_the_curves_of_a_handball_court_are_drawn_and_checked() -> None:
    def around(r: float) -> list[dict[str, Any]]:
        """Two quarters of a circle around the posts, joined by a straight line."""
        bend = r * (1 - 0.5**0.5)  # of a quarter
        ends = (
            [[0, 8.5 - r], [r, 8.5]],
            [[r, 8.5], [r, 11.5]],
            [[r, 11.5], [0, 11.5 + r]],
        )
        return [
            {"start": a, "end": b, "bend": k, "color": RED}
            for (a, b), k in zip(ends, (bend, 0, bend), strict=True)
        ]

    lines = [
        line("Contour", WHITE, [0, 0], [40, 0], [40, 20], [0, 20], [0, 0]),
        {**line("Six mètres", RED, width=0.15, framing=False), "segments": around(6)},
        {**line("Neuf mètres", RED, dash=0.5, gap=0.5), "segments": around(8.4)},
    ]
    land = volleyball(size=[40, 20], lines=lines, objects=[], zones=[])
    land["hall"] = {"low": [-5, -5], "high": [45, 25], "height": 8}
    land = terrain.parse(land)
    (quarter, *_) = [ln for ln in field.lines(land) if ln.of["name"] == "Six mètres"]
    for t in (0, 0.25, 0.5, 1):
        x, y, _ = quarter.at(t)
        assert abs(((x**2 + (y - 8.5) ** 2) ** 0.5) - 6) < 0.01
    eye = {"x": 9, "y": 24, "z": 14, "target_x": 5, "target_y": 9, "target_z": 0}
    view = field.View.parse({**eye, "zoom": 0.7}, land)
    assert field.missing_lines(view, field.render(view, width=1376)) == []
    straight = copy.deepcopy(land)
    for part_ in straight["lines"][1]["segments"]:
        part_["bend"] = 0
    wrong = field.render(field.View.load({**eye, "zoom": 0.7}, straight), width=1376)
    assert field.missing_lines(view, wrong) == ["Six mètres"]


def test_a_zone_or_a_pool_has_any_outline() -> None:
    ring = corners([9, 2, 2.5], [9, 7, 2.5])  # two halves of a circle
    pool = {"corners": ring, "depth": 1}
    ground = {"z": 0.4, "color": "#cccccc"}
    land = terrain.parse(volleyball(pool=pool, ground=ground, zones=[], objects=[]))
    assert terrain.ground_at(land, 9, 4.5) == terrain.ground_at(land, 7, 4.5) == 0
    assert terrain.ground_at(land, 7, 2.5) == 0.4  # the corner of its square
    field.render(seen(land), ghosts=True)


def test_an_old_terrain_is_read_as_it_is_written_now(env) -> None:  # noqa: F811
    c, owner, _ = env
    old = {
        **volleyball(),
        "pool": None,
        "zones": [{"name": "Sol", "low": [0, 0], "high": [18, 9], "color": "#e08a3c"}],
        "lines": [
            {
                "name": "L", "problem": "", "style": "paint", "width": 0.08,
                "checked": True, "framing": True, "surface": False, "forbidden": False,
                "segments": [{"start": [0, 0], "end": [18, 0], "color": "blue"}],
            }
        ],
        "objects": [
            {
                "kind": kind, "name": kind, "x": 2 * i, "y": 10.5, "angle": 30,
                "width": 1, "depth": 1, "height": 1, "seats": 3, "color": "#ffffff",
            }
            for i, kind in enumerate(
                ("goal", "bench", "bench", "table", "cone", "box", "post", "net")
            )
        ],
    }  # fmt: skip
    del old["models"]
    c.terrain = old
    c.save()
    land = terrain.of(c)
    assert terrain.parse(land) == land
    assert land["zones"][0]["corners"] == FLOOR
    assert land["lines"][0]["segments"][0]["color"] == BLUE
    assert [m["key"] for m in land["models"]] == [
        "goal", "bench", "table", "sitting", "cone", "box", "post", "net",
    ]  # fmt: skip
    assert len(land["objects"]) == 8 + 3  # the people of the table stand alone
    field.render(seen(land), ghosts=True)
    url = f"/api/v1/collections/{c.slug}/"
    assert client_for(owner).get(url).json()["terrain"] == land


def test_an_old_decor_does_not_look_changed(env) -> None:  # noqa: F811
    image = decors.DecorImage(terrain=None)
    assert terrain.same(image.land(), terrain.DEFAULT)
