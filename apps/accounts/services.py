"""Account writes that are not part of a sign-up flow."""

from __future__ import annotations

from typing import Any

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


def set_active(user_id: int, active: bool) -> bool:
    """Superadmin: (re)activate an account. False if no such account."""
    return bool(get_user_model().objects.filter(pk=user_id).update(is_active=active))


def deactivate_account(user: Any, password: str) -> None:
    """The account leaves (deploy plan A1): it keeps its email and name, as decided.

    Refused while it owns a collection (transfer it first). Its memberships are
    removed (logged like a removal), pending transfers dropped, sessions revoked.
    """
    from django.db import transaction

    from apps.api_auth.sessions import revoke_refresh_tokens
    from apps.audit.recorder import ChangeRecorder
    from apps.collections_app.errors import ServiceError
    from apps.collections_app.models import CollectionMember, OwnershipTransfer

    if not user.check_password(password):
        raise ServiceError("invalid_password", "The password is not correct.")
    with transaction.atomic():
        locked = get_user_model().objects.select_for_update().get(pk=user.pk)
        if CollectionMember.objects.filter(
            user=locked, role=CollectionMember.OWNER
        ).exists():
            raise ServiceError(
                "owner_must_transfer",
                "Hand your collections over to a moderator before leaving.",
            )
        for member in CollectionMember.objects.select_related("collection").filter(
            user=locked
        ):
            rec = ChangeRecorder(locked, member.collection)
            rec.action(
                member,
                "delete",
                object_type="member",
                before={
                    "user": locked.email,
                    "role": member.role,
                    "reason": "deactivated",
                },
            )
            rec.flush()
            member.delete()
        OwnershipTransfer.objects.filter(to_user=locked).delete()
        locked.is_active = False
        locked.save(update_fields=["is_active"])
        revoke_refresh_tokens(locked.pk)
