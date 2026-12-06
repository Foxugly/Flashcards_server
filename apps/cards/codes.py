"""Readable card codes: `<prefix>-<n>` zero-padded to `code_digits`, never reused."""

from __future__ import annotations

from django.db import transaction

from apps.collections_app.models import Collection


def next_code(collection: Collection) -> str:
    """Reserve the next free code. The row lock serialises concurrent creators;
    numbers already taken (an owner renamed a card to `WP-002`) are skipped."""
    from apps.cards.models import Flashcard

    with transaction.atomic():
        locked = Collection.objects.select_for_update().get(pk=collection.pk)
        number = locked.next_number
        taken = Flashcard.objects.filter(collection_id=locked.pk)
        while taken.filter(code=format_code(locked, number)).exists():
            number += 1
        Collection.objects.filter(pk=locked.pk).update(next_number=number + 1)
    return format_code(locked, number)


def format_code(collection: Collection, number: int) -> str:
    return f"{collection.code_prefix}-{number:0{collection.code_digits}d}"
