"""Card numbers (2026-12-07): each card has a number unique in its collection,
from 1; the collection keeps the last one given; the code shown is rebuilt as
<prefix>-<number zero-padded to code_digits>."""

from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction

from apps.audit.models import ChangeLog
from apps.cards import services
from apps.cards.codes import number_from_code
from apps.cards.models import Flashcard
from apps.collections_app import services as coll_services
from apps.collections_app.errors import ServiceError
from tests.factories import client_for, make_collection, make_member


@pytest.fixture
def env(db):
    c = make_collection()
    return c, make_member(c, "o@x.be", "owner"), make_member(c, "m@x.be")


def test_new_cards_take_last_number_plus_one(env) -> None:
    c, owner, mod = env
    cards = [services.create_card(c, mod) for _ in range(3)]
    assert [(k.number, k.code) for k in cards] == [
        (1, "WP-001"),
        (2, "WP-002"),
        (3, "WP-003"),
    ]
    c.refresh_from_db()
    assert c.last_number == 3


def test_numbers_are_unique_per_collection_only(env) -> None:
    c, owner, mod = env
    other = make_collection(slug="autre", prefix="AU")
    other_owner = make_member(other, "a@x.be", "owner")
    services.create_card(c, mod)
    assert services.create_card(other, other_owner).number == 1
    with pytest.raises(IntegrityError), transaction.atomic():
        Flashcard.objects.create(
            collection=c, number=1, code="X-1", status=c.statuses.first()
        )


def test_a_chosen_number_must_be_free_and_raises_the_last_number(env) -> None:
    c, owner, mod = env
    services.create_card(c, owner, number=7)
    c.refresh_from_db()
    assert c.last_number == 7
    with pytest.raises(ServiceError) as exc:
        services.create_card(c, owner, number=7)
    assert exc.value.code == "number_taken"
    assert services.create_card(c, mod).number == 8
    with pytest.raises(ServiceError) as exc:
        services.create_card(c, mod, number=20)
    assert exc.value.code == "forbidden"


def test_a_lower_free_number_keeps_the_last_number(env) -> None:
    c, owner, _ = env
    services.create_card(c, owner, number=5)
    services.create_card(c, owner, number=2)
    c.refresh_from_db()
    assert c.last_number == 5


def test_changing_the_prefix_or_the_digits_rebuilds_every_code(env) -> None:
    c, owner, mod = env
    card = services.create_card(c, mod)
    coll_services.update_collection(
        c, owner, data={"code_prefix": "RWP", "code_digits": 2}
    )
    card.refresh_from_db()
    assert card.code == "RWP-01"
    assert (
        ChangeLog.objects.filter(object_type="collection", field="code_prefix").count()
        == 1
    )
    resp = client_for(owner).get(f"/api/v1/collections/{c.slug}/cards/RWP-01/")
    assert resp.status_code == 200 and resp.json()["number"] == 1


def test_the_prefix_is_checked_and_owner_only(env) -> None:
    c, owner, mod = env
    with pytest.raises(ServiceError) as exc:
        coll_services.update_collection(c, owner, data={"code_prefix": "wp x"})
    assert exc.value.code == "invalid_code_prefix"
    with pytest.raises(ServiceError) as exc:
        coll_services.update_collection(c, mod, data={"code_prefix": "AB"})
    assert exc.value.code == "forbidden"


def test_a_card_code_can_no_longer_be_edited(env) -> None:
    c, owner, _ = env
    card = services.create_card(c, owner)
    resp = client_for(owner).patch(
        f"/api/v1/collections/{c.slug}/cards/{card.code}/",
        {"code": "WP-999"},
        format="json",
    )
    card.refresh_from_db()
    assert card.code == "WP-001"
    assert resp.status_code in (200, 400)


@pytest.mark.parametrize(
    "code, number",
    [("WP-01", 1), ("WP-086", 86), ("RWP-7", 7), ("nope", None), ("WP-", None)],
)
def test_number_from_code(code, number) -> None:
    assert number_from_code(code) == number
