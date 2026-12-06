"""Readable card codes: `<prefix>-<n:03d>`, never reused (spec §4)."""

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
        while taken.filter(code=f"{locked.code_prefix}-{number:03d}").exists():
            number += 1
        Collection.objects.filter(pk=locked.pk).update(next_number=number + 1)
    return f"{locked.code_prefix}-{number:03d}"
