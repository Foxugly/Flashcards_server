"""Change log endpoints: read-only, scoped (spec §5)."""

from __future__ import annotations

import pytest

from apps.cards import services
from tests.factories import client_for, make_collection, make_member

BASE = "/api/v1/collections/reglement-wp"


@pytest.fixture
def env(db):
    c = make_collection()
    mod = make_member(c, "m@x.be")
    card = services.create_card(c, mod, translations={"fr": {"title": "t"}})
    services.update_card(card, mod, data={"level": 2})
    other = make_collection("other", "OT")
    other_mod = make_member(other, "x@x.be")
    services.create_card(other, other_mod, translations={"fr": {"title": "secret"}})
    return c, mod, card


def test_collection_changelog(env) -> None:
    _, mod, _ = env
    body = client_for(mod).get(f"{BASE}/changelog/").json()
    rows = body["results"]
    assert [(r["action"], r["field"]) for r in rows] == [
        ("update", "level"),
        ("create", ""),
    ]
    assert rows[0]["actor_email"] == "m@x.be" and rows[0]["flashcard_code"] == "WP-001"


def test_card_changelog_and_filters(env) -> None:
    _, mod, _ = env
    client = client_for(mod)
    assert len(client.get(f"{BASE}/cards/WP-001/changelog/").json()["results"]) == 2
    assert [
        r["field"]
        for r in client.get(f"{BASE}/changelog/?field=level").json()["results"]
    ] == ["level"]
    assert client.get(f"{BASE}/changelog/?actor=nobody@x.be").json()["results"] == []
    assert len(client.get(f"{BASE}/changelog/?card=WP-001").json()["results"]) == 2
    assert client.get(f"{BASE}/changelog/?since=2999-01-01").json()["results"] == []


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_changelog_is_read_only(env, method) -> None:
    _, mod, _ = env
    resp = getattr(client_for(mod), method)(f"{BASE}/changelog/", {}, format="json")
    assert resp.status_code == 405
