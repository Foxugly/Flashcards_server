"""Superadmin: find accounts and set how many collections they may own (spec §11)."""

from __future__ import annotations

from typing import Any

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import Count, Q
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import serializers
from rest_framework.exceptions import NotFound, PermissionDenied
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.services import set_active, set_collection_limit
from apps.api.access import MfaRequired
from apps.api.views.base import Pages
from apps.api_auth.policy import token_has_mfa


class AccountOutSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    email = serializers.EmailField()
    first_name = serializers.CharField()
    last_name = serializers.CharField()
    email_confirmed = serializers.BooleanField()
    is_active = serializers.BooleanField()
    is_superuser = serializers.BooleanField()
    max_collections = serializers.IntegerField()
    owned_collections = serializers.IntegerField()


class AccountLimitSerializer(serializers.Serializer[dict[str, Any]]):
    max_collections = serializers.IntegerField(
        min_value=0, max_value=1000, required=False
    )
    #: Reactivate a deactivated account (or deactivate one).
    is_active = serializers.BooleanField(required=False)


def _accounts() -> Any:
    return get_user_model().objects.annotate(
        owned_collections=Count("memberships", filter=Q(memberships__role="owner"))
    )


class _SuperadminView(APIView):
    def initial(self, request: Request, *args: Any, **kwargs: Any) -> None:
        super().initial(request, *args, **kwargs)
        if not request.user.is_superuser:
            raise PermissionDenied("Superadmin only.")
        if not token_has_mfa(request):
            raise MfaRequired()


class AccountListView(_SuperadminView):
    pagination_class = Pages

    @extend_schema(
        operation_id="admin_users_list",
        parameters=[
            OpenApiParameter("q", OpenApiTypes.STR, description="Email contains")
        ],
        responses=AccountOutSerializer(many=True),
    )
    def get(self, request: Request) -> Response:
        qs = _accounts().order_by("email")
        if q := request.query_params.get("q", "").strip():
            qs = qs.filter(email__icontains=q)
        pager = Pages()
        page = pager.paginate_queryset(qs, request, view=self)
        return pager.get_paginated_response(AccountOutSerializer(page, many=True).data)


class AccountDetailView(_SuperadminView):
    @extend_schema(
        operation_id="admin_users_update",
        request=AccountLimitSerializer,
        responses=AccountOutSerializer,
    )
    def patch(self, request: Request, user_id: int) -> Response:
        s = AccountLimitSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        data = s.validated_data
        if not get_user_model().objects.filter(pk=user_id).exists():
            raise NotFound()
        # All or nothing: a refused deactivation leaves the limit as it was.
        with transaction.atomic():
            if "max_collections" in data:
                set_collection_limit(user_id, data["max_collections"])
            if "is_active" in data:
                set_active(request.user, user_id, data["is_active"])
        return Response(AccountOutSerializer(_accounts().get(pk=user_id)).data)
