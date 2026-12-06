"""Account writes that are not part of a sign-up flow."""

from __future__ import annotations

from django.contrib.auth import get_user_model


def set_collection_limit(user_id: int, limit: int) -> bool:
    """How many collections the account may own (spec §11). False if no such account.

    Not written to a collection's change log: it belongs to no collection.
    """
    if limit < 0:
        raise ValueError("The limit cannot be negative.")
    return bool(
        get_user_model().objects.filter(pk=user_id).update(max_collections=limit)
    )
