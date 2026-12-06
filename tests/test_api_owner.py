"""Owner routes: settings, members, categories, statuses, transitions (Task 9)."""

from __future__ import annotations

import pytest

from tests.factories import client_for, make_collection, make_member, make_user

BASE = "/api/v1/collections/reglement-wp"


@pytest.fixture
def env(db):
    c = make_collection()
    owner = make_member(c, "o@x.be", "owner")
    make_member(c, "m@x.be")
    return c, client_for(owner)


def test_members(env) -> None:
    c, client = env
    make_user("new@x.be")
    resp = client.post(f"{BASE}/members/", {"email": "new@x.be"}, format="json")
    assert resp.status_code == 201, resp.content
    members = client.get(f"{BASE}/members/").json()
    assert {m["email"]: m["role"] for m in members} == {
        "o@x.be": "owner",
        "m@x.be": "moderator",
        "new@x.be": "moderator",
    }
    member_id = next(m["id"] for m in members if m["email"] == "new@x.be")
    assert client.delete(f"{BASE}/members/{member_id}/").status_code == 204
    assert (
        client.post(f"{BASE}/members/", {"email": "ghost@x.be"}, format="json").json()[
            "code"
        ]
        == "user_not_found"
    )


def test_categories(env) -> None:
    _, client = env
    cat = client.post(
        f"{BASE}/categories/",
        {"translations": {"fr": {"name": "Fautes"}}},
        format="json",
    ).json()
    assert cat["name"] == {"fr": "Fautes"}
    resp = client.patch(
        f"{BASE}/categories/{cat['id']}/",
        {"translations": {"nl": {"name": "Fouten"}}},
        format="json",
    )
    assert resp.json()["name"] == {"fr": "Fautes", "nl": "Fouten"}
    assert client.delete(f"{BASE}/categories/{cat['id']}/").status_code == 204


def test_statuses_and_transitions(env) -> None:
    _, client = env
    st = client.post(
        f"{BASE}/statuses/",
        {
            "key": "review",
            "translations": {"fr": {"name": "Relecture"}},
            "sort_order": 25,
        },
        format="json",
    )
    assert st.status_code == 201, st.content
    keys = [s["key"] for s in client.get(f"{BASE}/statuses/").json()]
    assert keys == ["draft", "to_validate", "review", "validated"]
    t = client.post(
        f"{BASE}/transitions/",
        {"from": "to_validate", "to": "review", "allowed_roles": "owner"},
        format="json",
    )
    assert t.status_code == 201, t.content
    tid = t.json()["id"]
    assert (
        client.patch(
            f"{BASE}/transitions/{tid}/",
            {"allowed_roles": "owner_moderator"},
            format="json",
        ).json()["allowed_roles"]
        == "owner_moderator"
    )
    assert (
        client.patch(
            f"{BASE}/statuses/review/",
            {"color": "#112233", "is_initial": True},
            format="json",
        ).json()["is_initial"]
        is True
    )
    assert (
        client.delete(f"{BASE}/statuses/review/").json()["code"]
        == "status_in_use_or_initial"
    )
    assert client.delete(f"{BASE}/transitions/{tid}/").status_code == 204


def test_patch_collection(env) -> None:
    _, client = env
    body = client.patch(
        f"{BASE}/",
        {"max_level": 5, "translations": {"en": {"name": "WP rules"}}},
        format="json",
    ).json()
    assert body["max_level"] == 5 and body["name"]["en"] == "WP rules"
