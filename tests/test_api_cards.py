"""Card endpoints (Task 9)."""

from __future__ import annotations

import io

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from PIL import Image

from apps.cards import services
from apps.collections_app.services import create_category
from tests.factories import client_for, make_collection, make_member

BASE = "/api/v1/collections/reglement-wp/cards/"
YES = {"is_correct": True, "sort_order": 1, "translations": {"fr": {"text": "Oui"}}}


@pytest.fixture
def env(db):
    c = make_collection()
    owner = make_member(c, "o@x.be", "owner")
    mod = make_member(c, "m@x.be")
    return c, owner, mod, client_for(mod)


def _create(client, **extra):
    data = {
        "translations": {"fr": {"title": "Faute", "content": "…"}},
        "answers": [YES],
        **extra,
    }
    resp = client.post(BASE, data, format="json")
    assert resp.status_code == 201, resp.content
    return resp.json()


def test_create_and_roundtrip(env) -> None:
    _, _, _, client = env
    card = _create(client, level=2)
    assert card["code"] == "WP-001" and card["status"]["key"] == "draft"
    assert card["status"]["name"]["nl"] == "Concept"
    assert [t["to"] for t in card["available_transitions"]] == ["to_validate"]
    patch = {
        "translations": {"nl": {"title": "Fout"}},
        "answers": [
            {**YES, "id": card["answers"][0]["id"]},
            {"is_correct": False, "translations": {"fr": {"text": "Non"}}},
        ],
    }
    resp = client.patch(BASE + "WP-001/", patch, format="json")
    assert resp.status_code == 200, resp.content
    body = client.get(BASE + "WP-001/").json()
    assert body["translations"]["nl"]["title"] == "Fout"
    assert body["translations"]["fr"]["title"] == "Faute"
    assert len(body["answers"]) == 2


def test_service_errors_are_coded(env) -> None:
    _, _, _, client = env
    _create(client)
    resp = client.patch(BASE + "WP-001/", {"active": True}, format="json")
    assert resp.status_code == 400 and resp.json()["code"] == "card_not_publishable"
    resp = client.post(BASE + "WP-001/transition/", {"to": "validated"}, format="json")
    assert resp.status_code == 403 and resp.json()["code"] == "transition_not_allowed"


def test_title_too_long_is_400(env) -> None:
    _, _, _, client = env
    resp = client.post(
        BASE, {"translations": {"fr": {"title": "x" * 251}}}, format="json"
    )
    assert resp.status_code == 400


def test_transition_and_activate(env) -> None:
    _, _, _, client = env
    _create(client)
    for target in ("to_validate", "validated"):
        resp = client.post(BASE + "WP-001/transition/", {"to": target}, format="json")
        assert resp.status_code == 200, resp.content
    assert (
        client.patch(BASE + "WP-001/", {"active": True}, format="json").json()["active"]
        is True
    )


def _list(client, query=""):
    resp = client.get(BASE + query)
    assert resp.status_code == 200, resp.content
    return [item["code"] for item in resp.json()["results"]]


def test_list_filters(env) -> None:
    c, owner, mod, client = env
    cat = create_category(c, owner, translations={"fr": {"name": "Exclusions"}})
    a = services.create_card(
        c,
        mod,
        level=1,
        category_id=cat.pk,
        translations={"fr": {"title": "Alpha"}, "nl": {"title": "A"}},
        answers=[YES],
    )
    b = services.create_card(
        c, mod, level=2, translations={"fr": {"title": "Bravo"}}, answers=[YES]
    )
    d = services.create_card(
        c, mod, level=3, translations={"fr": {"title": "Delta"}}, answers=[YES]
    )
    services.transition_card(b, mod, "to_validate")
    services.transition_card(d, mod, "to_validate")
    services.transition_card(d, mod, "validated")
    services.update_card(d, mod, data={"active": True})
    buf = io.BytesIO()
    Image.new("RGB", (2, 2)).save(buf, "PNG")
    from django.core.files.uploadedfile import SimpleUploadedFile

    services.set_image(a, mod, SimpleUploadedFile("a.png", buf.getvalue()))
    e = services.create_card(c, mod, translations={"fr": {"title": "Echo"}})
    services.archive_card(e, mod)

    assert _list(client) == ["WP-001", "WP-002", "WP-003"]
    assert _list(client, "?status=draft") == ["WP-001"]
    assert _list(client, "?status=draft&status=validated") == ["WP-001", "WP-003"]
    assert _list(client, f"?category={cat.pk}") == ["WP-001"]
    assert _list(client, "?level=2") == ["WP-002"]
    assert _list(client, "?active=true") == ["WP-003"]
    assert _list(client, "?missing_language=nl") == ["WP-002", "WP-003"]
    assert _list(client, "?has_image=true") == ["WP-001"]
    assert _list(client, "?q=bravo") == ["WP-002"]
    assert _list(client, "?q=WP-003") == ["WP-003"]
    assert _list(client, "?archived=true") == ["WP-004"]
    # Every filter repeats (OR between its values), filters combine (AND).
    assert _list(client, "?level=1&level=3") == ["WP-001", "WP-003"]
    assert _list(client, f"?category={cat.pk}&category=none") == [
        "WP-001",
        "WP-002",
        "WP-003",
    ]
    assert _list(client, "?category=none") == ["WP-002", "WP-003"]
    assert _list(client, "?active=true&active=false") == ["WP-001", "WP-002", "WP-003"]
    assert _list(client, "?has_image=true&has_image=false&level=2") == ["WP-002"]
    assert _list(client, "?missing_language=nl&missing_language=en") == [
        "WP-001",
        "WP-002",
        "WP-003",
    ]
    assert _list(client, "?level=2&level=3&status=validated") == ["WP-003"]
    assert client.get(BASE + "?level=x").status_code == 400
    assert client.get(BASE + "?category=abc").status_code == 400
    item = client.get(BASE + "?q=alpha").json()["results"][0]
    assert item["languages_complete"] == {"fr": True, "nl": True, "en": False}
    assert item["has_image"] is True and item["correct_answers"] == 1
    assert item["title"] == {"fr": "Alpha", "nl": "A"}


def test_list_query_count_is_bounded(env) -> None:
    c, _, mod, client = env
    for i in range(30):
        services.create_card(
            c, mod, translations={"fr": {"title": f"t{i}"}}, answers=[YES]
        )
    with CaptureQueriesContext(connection) as ctx:
        assert client.get(BASE).status_code == 200
    assert len(ctx.captured_queries) <= 12, [q["sql"] for q in ctx.captured_queries]


def test_image_upload_and_delete(env) -> None:
    _, _, _, client = env
    _create(client)
    buf = io.BytesIO()
    Image.new("RGB", (3, 3)).save(buf, "PNG")
    buf.name = "x.png"
    buf.seek(0)
    resp = client.post(BASE + "WP-001/image/", {"image": buf}, format="multipart")
    assert resp.status_code == 200, resp.content
    assert resp.json()["image_url"].startswith("http://testserver/media/cards/")
    bad = client.post(
        BASE + "WP-001/image/", {"image": io.BytesIO(b"nope")}, format="multipart"
    )
    assert bad.status_code == 400
    assert client.delete(BASE + "WP-001/image/").json()["image_url"] is None


def test_archive_restore_routes(env) -> None:
    _, owner, _, client = env
    _create(client)
    assert client.post(BASE + "WP-001/archive/").status_code == 200
    assert client.post(BASE + "WP-001/restore/").status_code == 403
    assert client_for(owner).post(BASE + "WP-001/restore/").status_code == 200


def test_unknown_card_is_404(env) -> None:
    assert env[3].get(BASE + "WP-999/").status_code == 404


def test_clone_route(env) -> None:
    _, _, _, client = env
    _create(client)
    resp = client.post(BASE + "WP-001/clone/")
    assert resp.status_code == 201, resp.content
    body = resp.json()
    assert body["code"] == "WP-002"
    assert body["translations"]["fr"]["title"] == "Faute"
    assert client.post(BASE + "WP-999/clone/").status_code == 404
