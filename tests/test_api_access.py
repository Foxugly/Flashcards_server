"""Who reaches which collection route (spec §3, Task 9)."""

from __future__ import annotations

import pytest

from apps.collections_app import services
from tests.factories import client_for, make_collection, make_member, make_user

BASE = "/api/v1/collections/reglement-wp"


@pytest.fixture
def env(db):
    c = make_collection()
    return {
        "c": c,
        "owner": make_member(c, "o@x.be", "owner"),
        "mod": make_member(c, "m@x.be"),
        "stranger": make_user("s@x.be"),
        "root": make_user("r@x.be", is_superuser=True),
    }


ROUTES = [  # (method, path, data, owner_only)
    ("get", "/", None, False),
    ("patch", "/", {"max_level": 4}, True),
    ("get", "/members/", None, False),
    ("post", "/members/", {"email": "nobody@x.be"}, True),
    ("get", "/categories/", None, False),
    ("post", "/categories/", {"translations": {"fr": {"name": "X"}}}, True),
    ("get", "/statuses/", None, False),
    ("post", "/statuses/", {"key": "x", "translations": {"fr": {"name": "X"}}}, True),
    ("get", "/transitions/", None, False),
    ("get", "/cards/", None, False),
    ("post", "/cards/", {"translations": {"fr": {"title": "t"}}}, False),
    ("get", "/changelog/", None, False),
]


@pytest.mark.parametrize(("method", "path", "data", "owner_only"), ROUTES)
def test_access_matrix(env, method, path, data, owner_only) -> None:
    def call(user):
        return getattr(client_for(user), method)(
            BASE + path, data, format="json"
        ).status_code

    assert call(env["stranger"]) == 404
    mod = call(env["mod"])
    assert (mod == 403) if owner_only else (mod in (200, 201)), mod
    assert call(env["owner"]) in (200, 201, 400)
    assert call(env["root"]) in (200, 201, 400)


def test_anonymous_is_401(env) -> None:
    from rest_framework.test import APIClient

    assert APIClient().get(BASE + "/cards/").status_code == 401


def test_member_token_without_mfa_claim_is_refused(env) -> None:
    resp = client_for(env["mod"], mfa=False).get(BASE + "/cards/")
    assert resp.status_code == 403 and resp.json()["code"] == "mfa_required"


def test_removed_moderator_gets_404_next_request(env) -> None:
    client = client_for(env["mod"])
    assert client.get(BASE + "/cards/").status_code == 200
    services.remove_member(
        env["c"], env["owner"], env["c"].members.get(user=env["mod"]).pk
    )
    assert client.get(BASE + "/cards/").status_code == 404


def test_collection_list_shows_only_mine(env) -> None:
    make_collection("other", "OT")
    body = client_for(env["mod"]).get("/api/v1/collections/").json()
    assert [(c["slug"], c["role"]) for c in body] == [("reglement-wp", "moderator")]
    assert len(client_for(env["root"]).get("/api/v1/collections/").json()) == 2


def test_only_superuser_creates_collections(env) -> None:
    data = {
        "slug": "rules-2",
        "code_prefix": "R",
        "owner_email": "m@x.be",
        "translations": {"fr": {"name": "Règles 2"}},
    }
    assert (
        client_for(env["owner"])
        .post("/api/v1/collections/", data, format="json")
        .status_code
        == 403
    )
    resp = client_for(env["root"]).post("/api/v1/collections/", data, format="json")
    assert resp.status_code == 201, resp.content
    assert resp.json()["slug"] == "rules-2"
    from apps.collections_app.models import Collection

    created = Collection.objects.get(slug="rules-2")
    assert created.statuses.count() == 3
    assert created.members.get().user.email == "m@x.be"


def test_me_lists_memberships(env) -> None:
    body = client_for(env["mod"]).get("/api/v1/auth/me/").json()["user"]
    assert body["memberships"] == [{"collection": "reglement-wp", "role": "moderator"}]
