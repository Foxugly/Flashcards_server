"""Resolve a collection for the caller (spec §3).

A non-member gets 404 (the collection's existence is not revealed); a member
whose token skipped the second factor gets 403 `mfa_required`.
"""

from __future__ import annotations

from typing import Any

from django.http import Http404
from rest_framework.exceptions import APIException
from rest_framework.request import Request

from apps.api_auth.policy import mfa_required, token_has_mfa
from apps.collections_app.errors import ServiceError, forbidden
from apps.collections_app.models import Collection
from apps.collections_app.permissions import can_edit, is_owner


class MfaRequired(APIException):
    status_code = 403
    default_code = "mfa_required"
    default_detail = "Sign in again with your second factor."


def collection_for(request: Request, slug: str, *, owner: bool = False) -> Collection:
    collection = Collection.objects.filter(slug=slug).first()
    user = request.user
    if collection is None or not can_edit(user, collection):
        raise Http404
    if mfa_required(user) and not token_has_mfa(request):
        raise MfaRequired()
    if owner and not is_owner(user, collection):
        raise forbidden("Only the collection owner can do this.")
    return collection


def role_in(user: Any, collection: Collection) -> str:
    if is_owner(user, collection):
        return "owner"
    return "moderator"


__all__ = ["MfaRequired", "ServiceError", "collection_for", "role_in"]
