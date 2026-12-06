"""Card numbers and codes.

Every card has a number, unique in its collection, from 1. The collection keeps
the last number given (`last_number`); a new card takes the next one. The code
shown and used in URLs is rebuilt from the collection settings:
`<code_prefix>-<number zero-padded to code_digits>` (`WP-01`). Numbers are never
reused; changing the prefix or the digits rebuilds every code (`rebuild_codes`).
"""

from __future__ import annotations

from django.db import transaction

from apps.collections_app.errors import ServiceError
from apps.collections_app.models import Collection


def format_code(collection: Collection, number: int) -> str:
    return f"{collection.code_prefix}-{number:0{collection.code_digits}d}"


def number_from_code(code: str) -> int | None:
    """`WP-086` → 86; None when the code does not end in `-<digits>`."""
    _, sep, digits = str(code).rpartition("-")
    return int(digits) if sep and digits.isdigit() else None


def assign_number(collection: Collection, wanted: int | None = None) -> int:
    """Reserve a number under the collection row lock: `wanted` if free, else
    last_number + 1 (skipping any number an import already took)."""
    from apps.cards.models import Flashcard

    with transaction.atomic():
        locked = Collection.objects.select_for_update().get(pk=collection.pk)
        taken = Flashcard.objects.filter(collection_id=locked.pk)
        if wanted is not None:
            if wanted < 1:
                raise ServiceError("invalid_number", "A card number starts at 1.")
            if taken.filter(number=wanted).exists():
                raise ServiceError(
                    "number_taken", f"The number {wanted} is already used."
                )
            number = wanted
        else:
            number = locked.last_number + 1
            while taken.filter(number=number).exists():
                number += 1
        Collection.objects.filter(pk=locked.pk).update(
            last_number=max(locked.last_number, number)
        )
        collection.last_number = max(locked.last_number, number)
    return number


def rebuild_codes(collection: Collection) -> None:
    """After a prefix / digits change. The new codes cannot collide with the old
    ones of other cards: a code always parses back to its own number."""
    from apps.cards.models import Flashcard

    for pk, number in Flashcard.objects.filter(collection=collection).values_list(
        "pk", "number"
    ):
        Flashcard.objects.filter(pk=pk).update(code=format_code(collection, number))
