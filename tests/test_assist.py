"""Claude proposes an object, a marking or a shape; nothing is saved (Claude faked)."""

from __future__ import annotations

import io
import json
import math
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from apps.ai.client import AIBadOutput
from apps.audit.models import ChangeLog
from apps.illustrations import assist, curves, terrain
from tests.factories import client_for
from tests.test_illustrations_services import env  # noqa: F401 - fixture
from tests.test_terrain import volleyball

HOOP = {
    "name": "Panier",
    "color": "#1F5FC4",
    "parts": [
        {"kind": "bar", "points": [[0, -1, 0], [0, -1, 3]], "size": [0.1],
         "angle": 0, "color": None},
        {"kind": "ring", "points": [[0, 0.4, 3.05]], "size": [0.45, 0.02, 0],
         "angle": 0, "color": "#ee7a1b"},
    ],
    "note": "Le pied est une supposition.",
}  # fmt: skip


@pytest.fixture
def claude(monkeypatch) -> dict[str, Any]:
    """`answer` is what Claude says; `sent` what it was given."""
    talk: dict[str, Any] = {"answer": None, "sent": None}

    def call(**kw: Any) -> dict[str, Any]:
        talk["sent"] = kw
        if not kw["check"](talk["answer"]):
            raise AIBadOutput()
        return talk["answer"]

    monkeypatch.setattr(assist, "call_json", call)
    return talk


def ask(env: Any, **data: Any) -> Any:  # noqa: F811
    c, owner, _ = env
    url = f"/api/v1/collections/{c.slug}/terrain/assist/"
    return client_for(owner).post(url, data, format="multipart")


def words(claude: dict[str, Any]) -> dict[str, Any]:
    return json.loads(claude["sent"]["user"][-1]["text"])


def test_an_object_is_proposed_then_changed_and_nothing_is_saved(env, claude) -> None:  # noqa: F811
    before = ChangeLog.objects.count()
    claude["answer"] = HOOP
    out = ask(env, what="object", instruction="panier, cercle à 3,05 m").json()
    assert out["color"] == "#1f5fc4" and out["note"] == HOOP["note"]
    assert (out["lines"], out["shape"]) == (None, None)
    model = out["model"]
    assert [p["kind"] for p in model["parts"]] == ["bar", "ring"]
    assert terrain.model_of(model) == model
    assert words(claude) == {"instruction": "panier, cercle à 3,05 m"}

    draft = json.dumps({"model": model, "color": out["color"]})
    ask(env, what="object", instruction="plus haut", draft=draft)
    sent = words(claude)["draft"]
    assert sent["parts"][1]["points"] == [[0, 0.4, 3.05]]
    assert "ghost" not in sent["parts"][0]
    assert ChangeLog.objects.count() == before


def test_a_marking_is_made_of_exact_arcs(env, claude) -> None:  # noqa: F811
    c, _, _ = env
    c.terrain = terrain.parse(volleyball())
    c.save()
    arc = {"kind": "arc", "center": [9, 4.5], "radius": 2}
    parts = [{**arc, "from": 0, "to": 360}]
    row = {"name": "Rond", "style": "paint", "width": 0.05, "dash": 0, "gap": 0}
    lines = [{**row, "color": "#ffffff", "parts": parts}]
    claude["answer"] = {"lines": lines, "note": ""}
    out = ask(env, what="marking", instruction="rond central").json()
    segments = out["lines"][0]["segments"]
    assert segments[0]["start"] == segments[-1]["end"] == [11, 4.5]
    for s in segments:
        for t in (0, 0.3, 0.5, 1):
            at = curves.at(s["start"], s["end"], s["bend"], t)
            assert math.isclose(math.dist(at, (9, 4.5)), 2, abs_tol=0.005)
    assert words(claude)["terrain"]["size"] == [18, 9]

    ask(env, what="marking", instruction="plus grand", draft=json.dumps(out["lines"]))
    said = words(claude)["draft"][0]["parts"]
    assert [p["center"] for p in said] == [[9, 4.5]] * 3
    assert [p["radius"] for p in said] == [2, 2, 2]
    assert [round(p["to"] - p["from"]) for p in said] == [120, 120, 120]

    claude["answer"] = {
        "lines": [{**lines[0], "parts": [{**parts[0], "radius": 90}]}],
        "note": "",
    }  # out of the hall
    assert ask(env, what="marking", instruction="x").json()["code"] == "ai_bad_output"


def test_a_shape_is_measured_in_metres(env, claude) -> None:  # noqa: F811
    head = {"kind": "ellipse", "center": [0, 1.7], "width": 0.2, "height": 0.2}
    arm = {"kind": "limb", "start": [0.2, 1.4], "end": [0.8, 1.4], "width": 0.1}
    body = {"kind": "polygon", "points": [[-0.2, 0], [0.2, 0], [0.2, 1.5], [-0.2, 1.5]]}
    claude["answer"] = {"name": "Bras tendu", "parts": [head, arm, body], "note": ""}
    out = ask(env, what="shape", instruction="arbitre bras tendu").json()["shape"]
    assert out["size"] == 1.8
    assert max(y for part in out["parts"] for _, y in part) == 1
    assert max(x for x, _ in out["parts"][1]) == round(0.85 / 1.8, 3)
    ask(env, what="shape", instruction="l'autre bras", draft=json.dumps(out))
    assert words(claude)["draft"]["parts"][2]["points"][2] == [0.2, 1.499]


def test_a_photo_goes_with_the_words_or_alone(env, claude) -> None:  # noqa: F811
    claude["answer"] = HOOP
    data = io.BytesIO()
    Image.new("RGB", (40, 30), "#884422").save(data, "PNG")
    photo = SimpleUploadedFile("p.png", data.getvalue(), "image/png")
    assert ask(env, what="object", photo=photo).status_code == 200
    assert [b["type"] for b in claude["sent"]["user"]] == ["image", "text"]
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1 1"></svg>'
    photo = SimpleUploadedFile("p.svg", svg, "image/svg+xml")
    assert ask(env, what="object", photo=photo).json()["code"] == "image_format"


@pytest.mark.parametrize(
    "data",
    [
        {"what": "object"},  # neither words nor a photo
        {"what": "tree", "instruction": "x"},
        {"what": "object", "instruction": "x", "draft": "{"},
        {"what": "object", "instruction": "x", "draft": "[1]"},
        {"what": "marking", "instruction": "x", "draft": '{"a": 1}'},
        {"what": "shape", "instruction": "x", "draft": "[]"},
        {"what": "object", "instruction": "x" * 2001},
    ],
)
def test_a_wrong_request_costs_nothing(env, claude, data) -> None:  # noqa: F811
    assert ask(env, **data).status_code == 400
    assert claude["sent"] is None


def test_an_unusable_answer_is_refused(env, claude) -> None:  # noqa: F811
    claude["answer"] = {**HOOP, "parts": [{**HOOP["parts"][0], "size": [1, 2]}]}
    assert ask(env, what="object", instruction="x").json()["code"] == "ai_bad_output"


def test_only_the_owner_asks(env, claude) -> None:  # noqa: F811
    c, _, mod = env
    url = f"/api/v1/collections/{c.slug}/terrain/assist/"
    data = {"what": "object", "instruction": "x"}
    assert client_for(mod).post(url, data, format="multipart").status_code == 403
    assert claude["sent"] is None
