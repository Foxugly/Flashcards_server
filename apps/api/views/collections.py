from __future__ import annotations

from typing import Any

from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.exceptions import PermissionDenied
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.api.access import MfaRequired
from apps.api.serializers import (
    CollectionCreateSerializer,
    CollectionOutSerializer,
    CollectionPatchSerializer,
)
from apps.api.views.base import CollectionView
from apps.api_auth.policy import mfa_required, token_has_mfa
from apps.collections_app import services
from apps.collections_app.models import Collection, CollectionMember


def _out(request: Request, collections: Any) -> Any:
    roles = dict(
        CollectionMember.objects.filter(user=request.user).values_list(
            "collection_id", "role"
        )
    )
    return CollectionOutSerializer(
        collections, many=True, context={"roles": roles}
    ).data


class CollectionListView(APIView):
    @extend_schema(
        operation_id="collections_list", responses=CollectionOutSerializer(many=True)
    )
    def get(self, request: Request) -> Response:
        if mfa_required(request.user) and not token_has_mfa(request):
            raise MfaRequired()
        qs = Collection.objects.prefetch_related("translations")
        if not request.user.is_superuser:
            qs = qs.filter(members__user=request.user)
        return Response(_out(request, qs))

    @extend_schema(
        operation_id="collections_create",
        request=CollectionCreateSerializer,
        responses={201: CollectionOutSerializer},
    )
    def post(self, request: Request) -> Response:
        if not request.user.is_superuser:
            raise PermissionDenied("Only the superadmin creates collections.")
        if not token_has_mfa(request):
            raise MfaRequired()
        s = CollectionCreateSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        collection = services.create_collection(request.user, **s.validated_data)
        return Response(_out(request, [collection])[0], status=status.HTTP_201_CREATED)


class CollectionDetailView(CollectionView):
    owner_writes = True

    @extend_schema(
        operation_id="collections_retrieve", responses=CollectionOutSerializer
    )
    def get(self, request: Request, slug: str) -> Response:
        return Response(_out(request, [self.collection])[0])

    @extend_schema(
        operation_id="collections_update",
        request=CollectionPatchSerializer,
        responses=CollectionOutSerializer,
    )
    def patch(self, request: Request, slug: str) -> Response:
        s = CollectionPatchSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        services.update_collection(self.collection, request.user, data=s.validated_data)
        fresh = Collection.objects.prefetch_related("translations").get(
            pk=self.collection.pk
        )
        return Response(_out(request, [fresh])[0])
