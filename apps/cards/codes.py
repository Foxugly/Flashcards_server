"""Readable card codes: `<prefix>-<n:03d>`, never reused (spec §4)."""

from __future__ import annotations

from django.db import transaction
from django.db.models import F

from apps.collections_app.models import Collection


def next_code(collection: Collection) -> str:
    """Reserve the next code. The row lock serialises concurrent creators."""
    with transaction.atomic():
        locked = Collection.objects.select_for_update().get(pk=collection.pk)
        number = locked.next_number
        Collection.objects.filter(pk=locked.pk).update(next_number=F("next_number") + 1)
    return f"{locked.code_prefix}-{number:03d}"
