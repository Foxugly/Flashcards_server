"""Who may do what on a collection (spec §3). Single source of truth."""

from __future__ import annotations

from typing import Any

from apps.collections_app.models import Collection, CollectionMember


def membership(user: Any, collection: Collection) -> CollectionMember | None:
    if not getattr(user, "is_authenticated", False):
        return None
    return CollectionMember.objects.filter(collection=collection, user=user).first()


def can_edit(user: Any, collection: Collection) -> bool:
    """Owner, moderator or superadmin: edit cards, read the change log."""
    if getattr(user, "is_superuser", False):
        return True
    return membership(user, collection) is not None


def is_owner(user: Any, collection: Collection) -> bool:
    """Owner or superadmin: settings, members, categories, statuses."""
    if getattr(user, "is_superuser", False):
        return True
    m = membership(user, collection)
    return m is not None and m.role == CollectionMember.OWNER
