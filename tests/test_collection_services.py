"""Owner-side writes: collection, members, categories, statuses, transitions."""

from __future__ import annotations

import pytest
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken
from rest_framework_simplejwt.tokens import RefreshToken

from apps.audit.models import ChangeLog
from apps.cards import services as cards
from apps.collections_app import services
from apps.collections_app.errors import ServiceError
from tests.factories import make_collection, make_member, make_user


@pytest.fixture
def env(db):
    c = make_collection()
    return c, make_member(c, "o@x.be", "owner"), make_member(c, "m@x.be")


def _code(fn, *a, **kw) -> str:
    with pytest.raises(ServiceError) as exc:
        fn(*a, **kw)
    return exc.value.code


def test_owner_only(env) -> None:
    c, _, mod = env
    assert (
        _code(services.update_collection, c, mod, data={"max_level": 4}) == "forbidden"
    )
    assert (
        _code(services.create_category, c, mod, translations={"fr": {"name": "X"}})
        == "forbidden"
    )
    assert (
        _code(
            services.create_status, c, mod, key="x", translations={"fr": {"name": "X"}}
        )
        == "forbidden"
    )


def test_update_collection_logged(env) -> None:
    c, owner, _ = env
    services.update_collection(
        c,
        owner,
        data={"max_level": 5, "translations": {"nl": {"name": "WP-reglement"}}},
    )
    assert {(r.field, r.language) for r in ChangeLog.objects.all()} == {
        ("max_level", ""),
        ("name", "nl"),
    }


def test_languages_change_validated_and_kept_data(env) -> None:
    c, owner, mod = env
    assert (
        _code(services.update_collection, c, owner, data={"languages": ["fr", "de"]})
        == "invalid_languages"
    )
    services.update_collection(c, owner, data={"languages": ["fr", "en"]})
    c.refresh_from_db()
    assert c.languages == ["fr", "en"]


def test_max_level_below_used_level_refused(env) -> None:
    c, owner, mod = env
    cards.create_card(c, mod, level=3, translations={"fr": {"title": "t"}})
    assert (
        _code(services.update_collection, c, owner, data={"max_level": 2})
        == "level_in_use"
    )


def test_add_member_requires_confirmed_account_and_revokes_sessions(env) -> None:
    c, owner, _ = env
    make_user("unconfirmed@x.be", email_confirmed=False)
    assert _code(services.add_member, c, owner, "unconfirmed@x.be") == "user_not_found"
    assert _code(services.add_member, c, owner, "ghost@x.be") == "user_not_found"
    player = make_user("p@x.be")
    token = RefreshToken.for_user(player)
    services.add_member(c, owner, "P@x.be")
    assert c.members.filter(user=player, role="moderator").exists()
    assert BlacklistedToken.objects.filter(token__jti=token["jti"]).exists()
    assert ChangeLog.objects.filter(object_type="member", action="create").count() == 1
    assert _code(services.add_member, c, owner, "p@x.be") == "already_member"


def test_remove_member(env) -> None:
    c, owner, mod = env
    m = c.members.get(user=mod)
    services.remove_member(c, owner, m.pk)
    assert not c.members.filter(user=mod).exists()
    assert (
        _code(services.remove_member, c, owner, c.members.get(user=owner).pk)
        == "cannot_remove_owner"
    )


def test_category_lifecycle(env) -> None:
    c, owner, mod = env
    cat = services.create_category(c, owner, translations={"fr": {"name": "Fautes"}})
    services.update_category(
        cat, owner, data={"sort_order": 5, "translations": {"nl": {"name": "Fouten"}}}
    )
    card = cards.create_card(
        c, mod, category_id=cat.pk, translations={"fr": {"title": "t"}}
    )
    assert _code(services.delete_category, cat, owner) == "category_in_use"
    cards.update_card(card, mod, data={"category_id": None})
    services.delete_category(cat, owner)
    assert list(
        ChangeLog.objects.filter(object_type="category")
        .values_list("action", flat=True)
        .order_by("id")
    ) == ["create", "update", "update", "delete"]


def test_status_lifecycle(env) -> None:
    c, owner, mod = env
    st = services.create_status(
        c,
        owner,
        key="review",
        translations={"fr": {"name": "Relecture"}},
        sort_order=25,
    )
    assert (
        _code(services.create_status, c, owner, key="review", translations={})
        == "status_key_taken"
    )
    t = services.create_transition(
        c, owner, from_key="to_validate", to_key="review", allowed_roles="owner"
    )
    assert (
        _code(
            services.create_transition,
            c,
            owner,
            from_key="to_validate",
            to_key="review",
        )
        == "transition_exists"
    )
    assert (
        _code(services.create_transition, c, owner, from_key="review", to_key="review")
        == "invalid_transition"
    )
    services.update_transition(t, owner, data={"allowed_roles": "owner_moderator"})
    services.delete_transition(t, owner)
    services.delete_status(st, owner)
    draft = c.statuses.get(key="draft")
    assert _code(services.delete_status, draft, owner) == "status_in_use_or_initial"


def test_status_in_use_cannot_be_deleted(env) -> None:
    c, owner, mod = env
    card = cards.create_card(c, mod, translations={"fr": {"title": "t"}})
    cards.transition_card(card, mod, "to_validate")
    assert (
        _code(services.delete_status, c.statuses.get(key="to_validate"), owner)
        == "status_in_use_or_initial"
    )


def test_set_initial_status(env) -> None:
    c, owner, _ = env
    services.set_initial_status(c, owner, "to_validate")
    assert c.statuses.get(is_initial=True).key == "to_validate"


def test_disallowing_activation_deactivates_cards(env) -> None:
    c, owner, mod = env
    card = cards.create_card(
        c,
        mod,
        translations={"fr": {"title": "t"}},
        answers=[{"is_correct": True, "translations": {}}],
    )
    cards.transition_card(card, mod, "to_validate")
    cards.transition_card(card, mod, "validated")
    cards.update_card(card, mod, data={"active": True})
    services.update_status(
        c.statuses.get(key="validated"), owner, data={"allows_active": False}
    )
    card.refresh_from_db()
    assert (card.active, card.status_allows_active) == (False, False)
    assert (
        ChangeLog.objects.filter(field="active", flashcard_id=card.pk)
        .order_by("-id")
        .first()
        .after
        is False
    )
    services.update_status(
        c.statuses.get(key="validated"), owner, data={"allows_active": True}
    )
    card.refresh_from_db()
    assert card.status_allows_active is True and card.active is False
