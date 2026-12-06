"""Flashcard / Answer models and code allocation (spec §4)."""

from __future__ import annotations

import threading

import pytest
from django.db import IntegrityError, connection, connections, transaction

from apps.cards.codes import assign_number, format_code, number_from_code
from apps.cards.models import Answer, Flashcard
from apps.collections_app.workflow import initial_status
from tests.factories import make_collection


def _card(c, code: str, **kw) -> Flashcard:
    kw.setdefault("number", number_from_code(code))
    card = Flashcard(collection=c, code=code, status=initial_status(c), **kw)
    card.set_current_language("fr")
    card.title = f"Titre {code}"
    card.save()
    return card


@pytest.mark.django_db
def test_numbers_sequence() -> None:
    c = make_collection()
    numbers = [assign_number(c), assign_number(c)]
    assert [format_code(c, n) for n in numbers] == ["WP-001", "WP-002"]
    c.refresh_from_db()
    assert c.last_number == 2


@pytest.mark.django_db
def test_code_unique_per_collection_only() -> None:
    a, b = make_collection("a", "A"), make_collection("b", "B")
    _card(a, "X-001")
    _card(b, "X-001")
    with pytest.raises(IntegrityError), transaction.atomic():
        _card(a, "X-001")


@pytest.mark.django_db
def test_active_requires_publishable_status_db_constraint() -> None:
    c = make_collection()
    card = _card(c, "WP-001")
    assert card.status_allows_active is False
    with pytest.raises(IntegrityError), transaction.atomic():
        Flashcard.objects.filter(pk=card.pk).update(active=True)


@pytest.mark.django_db
def test_level_at_least_one() -> None:
    c = make_collection()
    with pytest.raises(IntegrityError), transaction.atomic():
        _card(c, "WP-001", level=0)


@pytest.mark.django_db
def test_missing_languages_and_correct_answers() -> None:
    c = make_collection()
    card = _card(c, "WP-001")
    card.set_current_language("en")
    card.title = "Title"
    card.save()
    assert card.missing_languages() == ["nl"]
    Answer.objects.create(flashcard=card, is_correct=True)
    Answer.objects.create(flashcard=card, is_correct=False)
    assert card.correct_answer_count() == 1


@pytest.mark.django_db
def test_image_path_never_reuses_a_name() -> None:
    from apps.cards.models import card_image_path

    c = make_collection()
    card = _card(c, "WP-001")
    first, second = card_image_path(card, "a.PNG"), card_image_path(card, "a.png")
    assert first != second
    assert first.startswith(f"cards/{c.pk}/") and first.endswith(".png")


@pytest.mark.skipif(
    connection.vendor != "postgresql", reason="row lock needs PostgreSQL"
)
@pytest.mark.django_db(transaction=True)
def test_assign_number_is_serialised() -> None:
    c = make_collection()
    codes: list[int] = []

    def worker() -> None:
        try:
            codes.append(assign_number(c))
        finally:
            connections.close_all()

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(codes) == [1, 2, 3, 4]
