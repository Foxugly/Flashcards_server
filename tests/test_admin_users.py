"""Superadmin accounts API: search and edit max_collections (spec §11)."""

from __future__ import annotations

import pytest

from tests.factories import client_for, make_collection, make_member, make_user

URL = "/api/v1/admin/users/"


@pytest.fixture
def env(db):
    root = make_user("root@x.be", is_superuser=True)
    c = make_collection()
    owner = make_member(c, "ann@x.be", "owner")
    make_user("bob@x.be")
    return root, owner


def test_non_superuser_is_refused(env) -> None:
    _, owner = env
    assert client_for(owner).get(URL).status_code == 403


def test_search_by_email_with_usage(env) -> None:
    root, _ = env
    body = client_for(root).get(URL + "?q=ann").json()
    assert [
        (u["email"], u["owned_collections"], u["max_collections"])
        for u in body["results"]
    ] == [("ann@x.be", 1, 0)]


def test_patch_the_limit(env) -> None:
    root, owner = env
    resp = client_for(root).patch(
        f"{URL}{owner.pk}/", {"max_collections": 3}, format="json"
    )
    assert resp.status_code == 200 and resp.json()["max_collections"] == 3
    bad = client_for(root).patch(
        f"{URL}{owner.pk}/", {"max_collections": -1}, format="json"
    )
    assert bad.status_code == 400


def test_superuser_token_needs_mfa(env) -> None:
    root, _ = env
    resp = client_for(root, mfa=False).get(URL)
    assert resp.status_code == 403 and resp.json()["code"] == "mfa_required"
