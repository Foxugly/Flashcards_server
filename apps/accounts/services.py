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


def set_active(actor: Any, user_id: int, active: bool) -> bool:
    """Superadmin: (re)activate or deactivate an account. False if no such account.

    Deactivating goes through the same path as self-deactivation (memberships
    removed, sessions revoked; refused while the account owns a collection).
    """
    user = get_user_model().objects.filter(pk=user_id).first()
    if user is None:
        return False
    if active:
        get_user_model().objects.filter(pk=user_id).update(is_active=True)
    else:
        _leave(user, actor)
    return True


def deactivate_account(user: Any, password: str) -> None:
    """The account leaves (deploy plan A1): it keeps its email and name, as decided.

    Refused while it owns a collection (transfer it first). Its memberships are
    removed (logged like a removal), pending transfers dropped, sessions revoked.
    """

    from apps.collections_app.errors import ServiceError
    from apps.collections_app.models import CollectionMember as _Member

    # Superadmin and ownership first: same answer whatever password was sent.
    if user.is_superuser:
        raise ServiceError(
            "superadmin_cannot_deactivate",
            "A superadmin account cannot be deactivated.",
        )
    if _Member.objects.filter(user=user, role=_Member.OWNER).exists():
        raise ServiceError(
            "owner_must_transfer",
            "Hand your collections over to a moderator before leaving.",
        )
    if not user.check_password(password):
        raise ServiceError("invalid_password", "The password is not correct.")
    _leave(user, user)


def _leave(user: Any, actor: Any) -> None:
    """Leave all collections (logged), drop transfers, disable, revoke sessions."""
    from django.db import transaction

    from apps.api_auth.sessions import revoke_refresh_tokens
    from apps.audit.recorder import ChangeRecorder
    from apps.collections_app.errors import ServiceError
    from apps.collections_app.models import CollectionMember, OwnershipTransfer

    if user.is_superuser:
        # Review I2: deactivating a superadmin could leave nobody to reactivate.
        raise ServiceError(
            "superadmin_cannot_deactivate",
            "A superadmin account cannot be deactivated.",
        )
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
            rec = ChangeRecorder(actor, member.collection)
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
