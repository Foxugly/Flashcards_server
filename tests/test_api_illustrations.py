"""The routes of a card's illustrations."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.cards import services as card_services
from apps.illustrations.models import CardImage
from tests.factories import client_for, make_collection, make_member, make_user
from tests.test_illustrations_services import (  # noqa: F401 - fixtures
    SCENE,
    SVG,
    claude,
    fake,
    upload,
)


@pytest.fixture
def env(db):
    c = make_collection(image_guidelines="Style BD.")
    return c, make_member(c, "o@x.be", "owner"), make_member(c, "m@x.be")


@pytest.fixture
def card(env):
    c, _, mod = env
    return card_services.create_card(
        c, mod, translations={"fr": {"title": "Faute ?"}}, image_prompt=SCENE
    )


def url(card: Any, tail: str = "images/") -> str:
    return f"/api/v1/collections/reglement-wp/cards/{card.code}/{tail}"


def test_generate_then_choose(
    env,
    card,
    fake,  # noqa: F811
    django_capture_on_commit_callbacks,
) -> None:
    api = client_for(env[2])
    first = upload(card, env[2])
    with django_capture_on_commit_callbacks(execute=True):
        resp = api.post(url(card, "images/generate/"))
    assert resp.status_code == 202, resp.content
    assert (resp.json()["state"], resp.json()["url"]) == ("running", None)
    new = resp.json()["id"]

    resp = api.get(url(card))
    assert resp.status_code == 200
    rows = resp.json()
    assert [r["id"] for r in rows] == [new, first.pk]
    assert [r["in_use"] for r in rows] == [False, True]
    assert rows[0]["url"].startswith("http://testserver/media/cards/")
    assert set(rows[0]) == {
        "id", "url", "origin", "state", "error", "parent", "scene", "instruction",
        "in_use", "can_retouch", "created_by", "created_at",
        "review", "problems", "decor_outdated",
    }  # fmt: skip
    assert (rows[0]["origin"], rows[0]["scene"]) == ("generated", SCENE)
    assert (rows[0]["created_by"], rows[0]["can_retouch"]) == ("m@x.be", True)

    resp = api.post(url(card, f"images/{new}/use/"))
    assert resp.status_code == 200
    assert resp.json()["image_url"] == rows[0]["url"]
    assert [r["in_use"] for r in api.get(url(card)).json()] == [True, False]


def test_retouch(env, card, fake, django_capture_on_commit_callbacks) -> None:  # noqa: F811
    api = client_for(env[2])
    parent = upload(card, env[2])
    path = url(card, f"images/{parent.pk}/retouch/")
    with django_capture_on_commit_callbacks(execute=True):
        resp = api.post(path, {"instruction": " Plus loin "}, format="json")
    assert resp.status_code == 202, resp.content
    body = resp.json()
    assert (body["parent"], body["instruction"]) == (parent.pk, "Plus loin")
    for bad in ("", "  ", "x" * 1001):
        resp = api.post(path, {"instruction": bad}, format="json")
        assert resp.status_code == 400
    assert len(fake.calls) == 1


def test_delete_an_image(env, card) -> None:
    api = client_for(env[2])
    first = upload(card, env[2])
    second = upload(card, env[2])
    path = url(card, f"images/{first.pk}/")
    assert client_for(make_user("s@x.be")).delete(path).status_code in (403, 404)
    resp = api.delete(path)
    assert resp.status_code == 200, resp.content
    assert resp.json()["image_url"].endswith(second.file.name)
    assert [r["id"] for r in api.get(url(card)).json()] == [second.pk]
    assert api.delete(path).status_code == 404
    resp = api.delete(url(card, f"images/{second.pk}/"))
    assert resp.json()["image_url"] is None


def test_adapt_scene(env, card, claude) -> None:  # noqa: F811
    api = client_for(env[2])
    path = url(card, "image-scene/adapt/")
    resp = api.post(path, {"scene": SCENE, "instruction": "Plus loin"}, format="json")
    assert resp.status_code == 200, resp.content
    assert resp.json() == {"scene": "Le joueur bleu est loin."}
    assert api.post(path, {"scene": SCENE}, format="json").status_code == 400
    # A blank scene is allowed: Claude writes one from the card.
    resp = api.post(path, {"scene": "", "instruction": "Écris-la"}, format="json")
    assert resp.status_code == 200


def test_errors_keep_their_code(env, card, fake) -> None:  # noqa: F811
    api = client_for(env[2])
    svg = upload(card, env[2], "a.svg", SVG)
    resp = api.post(
        url(card, f"images/{svg.pk}/retouch/"), {"instruction": "x"}, format="json"
    )
    assert (resp.status_code, resp.json()["code"]) == (400, "image_not_retouchable")
    assert not api.get(url(card)).json()[0]["can_retouch"]
    assert api.post(url(card, "images/generate/")).status_code == 202
    resp = api.post(url(card, "images/generate/"))
    assert (resp.status_code, resp.json()["code"]) == (409, "image_running")


def test_gallery_works_without_a_key_and_frees_dead_rows(env, card) -> None:
    api = client_for(env[2])
    CardImage.objects.create(
        card=card,
        origin="generated",
        state="running",
        created_at=timezone.now() - timedelta(minutes=21),
    )
    row = api.get(url(card)).json()[0]
    assert (row["state"], row["error"]) == ("failed", "interrupted")
    resp = api.post(url(card, "images/generate/"))
    assert (resp.status_code, resp.json()["code"]) == (503, "image_ai_not_configured")


def test_strangers_and_other_cards_get_404(env, card, fake) -> None:  # noqa: F811
    c, _, mod = env
    image = upload(card, mod)
    stranger = client_for(make_user("s@x.be"))
    use = f"images/{image.pk}/use/"
    retouch = f"images/{image.pk}/retouch/"
    body = {"instruction": "x", "scene": ""}
    assert stranger.get(url(card)).status_code == 404
    for tail in ("images/generate/", use, retouch, "image-scene/adapt/"):
        resp = stranger.post(url(card, tail), body, format="json")
        assert resp.status_code == 404, tail
    other = card_services.create_card(c, mod)
    for tail in (use, retouch):
        resp = client_for(mod).post(url(other, tail), body, format="json")
        assert resp.status_code == 404, tail


def test_generate_and_retouch_share_one_throttle(
    env,
    card,
    fake,  # noqa: F811
    monkeypatch,
) -> None:
    from rest_framework.throttling import ScopedRateThrottle

    monkeypatch.setitem(ScopedRateThrottle.THROTTLE_RATES, "ai_image", "2/hour")
    api = client_for(env[2])
    image = upload(card, env[2])
    retouch = url(card, f"images/{image.pk}/retouch/")
    assert api.post(url(card, "images/generate/")).status_code == 202
    assert api.post(retouch, {"instruction": "x"}, format="json").status_code == 409
    assert api.post(url(card, "images/generate/")).status_code == 429
    assert api.post(retouch, {"instruction": "x"}, format="json").status_code == 429
    # Polling and choosing are free.
    assert api.get(url(card)).status_code == 200
    assert api.post(url(card, f"images/{image.pk}/use/")).status_code == 200


def test_the_gallery_costs_a_constant_number_of_queries(
    env, card, django_assert_num_queries
) -> None:
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    api = client_for(env[2])
    upload(card, env[2])
    with CaptureQueriesContext(connection) as one:
        api.get(url(card))
    for _ in range(4):
        upload(card, env[2])
    with django_assert_num_queries(len(one)):
        assert len(api.get(url(card)).json()) == 5
