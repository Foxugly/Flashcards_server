"""Per-collection statuses and transitions (spec §4bis)."""

from __future__ import annotations

import pytest
from django.db import IntegrityError, transaction

from apps.collections_app.models import CardStatus, StatusTransition
from apps.collections_app.workflow import (
    can_take,
    initial_status,
    install_default_workflow,
)
from tests.factories import make_collection, make_member, make_user


@pytest.mark.django_db
def test_default_workflow() -> None:
    c = make_collection()
    keys = list(c.statuses.order_by("sort_order").values_list("key", flat=True))
    assert keys == ["draft", "to_validate", "validated"]
    assert initial_status(c).key == "draft"
    assert list(
        c.statuses.filter(allows_active=True).values_list("key", flat=True)
    ) == ["validated"]
    pairs = {(t.from_status.key, t.to_status.key) for t in c.transitions.all()}
    assert pairs == {
        ("draft", "to_validate"),
        ("to_validate", "validated"),
        ("to_validate", "draft"),
        ("validated", "draft"),
    }
    assert set(c.transitions.values_list("allowed_roles", flat=True)) == {
        "owner_moderator"
    }
    validated = c.statuses.get(key="validated")
    assert (
        validated.safe_translation_getter("name", language_code="nl") == "Gevalideerd"
    )
    assert validated.safe_translation_getter("name", language_code="en") == "Validated"


@pytest.mark.django_db
def test_install_is_idempotent() -> None:
    c = make_collection()
    install_default_workflow(c)
    assert c.statuses.count() == 3 and c.transitions.count() == 4


@pytest.mark.django_db
def test_only_one_initial_status() -> None:
    c = make_collection()
    with pytest.raises(IntegrityError), transaction.atomic():
        CardStatus.objects.create(collection=c, key="other", is_initial=True)


@pytest.mark.django_db
def test_transition_needs_two_distinct_statuses() -> None:
    c = make_collection()
    draft = c.statuses.get(key="draft")
    with pytest.raises(IntegrityError), transaction.atomic():
        StatusTransition.objects.create(
            collection=c, from_status=draft, to_status=draft
        )


@pytest.mark.django_db
def test_can_take_matrix() -> None:
    c = make_collection()
    owner = make_member(c, "o@x.be", "owner")
    mod = make_member(c, "m@x.be")
    stranger = make_user("s@x.be")
    root = make_user("r@x.be", is_superuser=True)
    t = c.transitions.get(from_status__key="to_validate", to_status__key="validated")
    assert [can_take(u, t) for u in (owner, mod, stranger, root)] == [
        True,
        True,
        False,
        True,
    ]
    t.allowed_roles = "owner"
    t.save()
    assert [can_take(u, t) for u in (owner, mod, stranger, root)] == [
        True,
        False,
        False,
        True,
    ]
