"""Ownership transfer routes (spec §11)."""

from __future__ import annotations

from drf_spectacular.utils import extend_schema
from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.api.access import MfaRequired
from apps.api.serializers import TransferOutSerializer, TransferProposeSerializer
from apps.api.views.base import CollectionView
from apps.api_auth.policy import mfa_required, token_has_mfa
from apps.collections_app import services
from apps.collections_app.models import OwnershipTransfer


def _related():  # noqa: ANN202
    return OwnershipTransfer.objects.select_related(
        "collection", "from_user", "to_user"
    ).prefetch_related("collection__translations")


class TransferView(CollectionView):
    """Owner: see, propose (`{member_id}`) or cancel the pending transfer."""

    owner_writes = True

    @extend_schema(
        operation_id="transfer_retrieve",
        responses={200: TransferOutSerializer, 204: None},
    )
    def get(self, request: Request, slug: str) -> Response:
        t = _related().filter(collection=self.collection).first()
        if t is None:
            return Response(status=status.HTTP_204_NO_CONTENT)
        return Response(TransferOutSerializer(t).data)

    @extend_schema(
        operation_id="transfer_propose",
        request=TransferProposeSerializer,
        responses={201: TransferOutSerializer},
    )
    def post(self, request: Request, slug: str) -> Response:
        s = TransferProposeSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        services.propose_transfer(
            self.collection, request.user, s.validated_data["member_id"]
        )
        t = _related().get(collection=self.collection)
        return Response(TransferOutSerializer(t).data, status=status.HTTP_201_CREATED)

    @extend_schema(operation_id="transfer_cancel", responses={204: None})
    def delete(self, request: Request, slug: str) -> Response:
        services.cancel_transfer(self.collection, request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class TransferAcceptView(CollectionView):
    @extend_schema(operation_id="transfer_accept", request=None, responses={200: None})
    def post(self, request: Request, slug: str) -> Response:
        services.accept_transfer(self.collection, request.user)
        return Response({"detail": "You are now the owner."})


class TransferDeclineView(CollectionView):
    @extend_schema(operation_id="transfer_decline", request=None, responses={204: None})
    def post(self, request: Request, slug: str) -> Response:
        services.decline_transfer(self.collection, request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class IncomingTransfersView(APIView):
    """Proposals waiting for the caller (shown on « Mes collections »)."""

    @extend_schema(
        operation_id="transfers_incoming", responses=TransferOutSerializer(many=True)
    )
    def get(self, request: Request) -> Response:
        # Same gate as the collection list: members must have passed TOTP.
        if mfa_required(request.user) and not token_has_mfa(request):
            raise MfaRequired()
        rows = _related().filter(to_user=request.user).order_by("created_at")
        return Response(TransferOutSerializer(rows, many=True).data)
