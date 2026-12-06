"""Regression tests for the final whole-branch review (2026-12-06)."""

from __future__ import annotations

import pytest

from apps.audit.models import ChangeLog
from apps.cards import services
from apps.cards.services import ServiceError
from apps.collections_app import services as coll
from tests.factories import client_for, make_collection, make_member

BASE = "/api/v1/collections/reglement-wp"


@pytest.fixture
def env(db):
    c = make_collection()
    return c, make_member(c, "o@x.be", "owner"), make_member(c, "m@x.be")


def test_c1_create_skips_a_code_taken_by_a_rename(env) -> None:
    c, owner, mod = env
    card = services.create_card(c, mod, translations={"fr": {"title": "a"}})
    services.update_card(card, owner, data={"code": "WP-002"})
    nxt = services.create_card(c, mod, translations={"fr": {"title": "b"}})
    assert nxt.code == "WP-003"
    assert (
        services.create_card(c, mod, translations={"fr": {"title": "c"}}).code
        == "WP-004"
    )


@pytest.mark.parametrize("code", ["a/b", "a b", "", "x" * 21, "é"])
def test_i2_card_code_must_be_url_safe(env, code) -> None:
    c, owner, mod = env
    card = services.create_card(c, mod, translations={"fr": {"title": "a"}})
    with pytest.raises(ServiceError) as exc:
        services.update_card(card, owner, data={"code": code})
    assert exc.value.code == "invalid_code"


def test_i3_refused_status_patch_changes_nothing(env) -> None:
    c, owner, _ = env
    before = ChangeLog.objects.count()
    resp = client_for(owner).patch(
        f"{BASE}/statuses/to_validate/",
        {"is_initial": True, "translations": {"de": {"name": "x"}}},
        format="json",
    )
    assert resp.status_code == 400
    assert c.statuses.get(is_initial=True).key == "draft"
    assert ChangeLog.objects.count() == before


def test_i3_refused_status_create_changes_nothing(env) -> None:
    c, owner, _ = env
    client = client_for(owner)
    resp = client.post(
        f"{BASE}/statuses/",
        {"key": "draft", "is_initial": True, "translations": {"fr": {"name": "x"}}},
        format="json",
    )
    assert resp.status_code == 400
    assert c.statuses.count() == 3


def test_i4_editing_a_card_without_answers_in_a_newly_publishable_status(env) -> None:
    c, owner, mod = env
    card = services.create_card(c, mod, translations={"fr": {"title": "a"}})
    coll.update_status(c.statuses.get(key="draft"), owner, data={"allows_active": True})
    services.update_card(card, mod, data={"level": 2})  # must not be refused
    with pytest.raises(ServiceError) as exc:
        services.update_card(card, mod, data={"active": True})
    assert exc.value.code == "status_needs_correct_answer"


def test_m2_status_name_longer_than_80_is_400(env) -> None:
    _, owner, _ = env
    resp = client_for(owner).post(
        f"{BASE}/statuses/",
        {"key": "long", "translations": {"fr": {"name": "x" * 81}}},
        format="json",
    )
    assert resp.status_code == 400
