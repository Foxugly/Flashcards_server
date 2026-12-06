from __future__ import annotations

from typing import Any

from django.db.models import Exists, OuterRef, Q
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework import status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.parsers import MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response

from apps.api.serializers import (
    CardDetailSerializer,
    CardInSerializer,
    CardListItemSerializer,
    TransitionRequestSerializer,
)
from apps.api.views.base import CollectionView, Pages, card_queryset
from apps.cards import services
from apps.cards.models import Flashcard

_BOOL = {"true": True, "1": True, "false": False, "0": False}

LIST_PARAMS = [
    OpenApiParameter(
        "status",
        OpenApiTypes.STR,
        many=True,
        description="Status key; repeat for several (OR).",
    ),
    OpenApiParameter("category", OpenApiTypes.INT),
    OpenApiParameter("level", OpenApiTypes.INT),
    OpenApiParameter("active", OpenApiTypes.BOOL),
    OpenApiParameter("archived", OpenApiTypes.BOOL, description="Default false."),
    OpenApiParameter("missing_language", OpenApiTypes.STR),
    OpenApiParameter("has_image", OpenApiTypes.BOOL),
    OpenApiParameter(
        "q", OpenApiTypes.STR, description="Code or title (any language)."
    ),
]


def _bool(request: Request, name: str) -> bool | None:
    raw = request.query_params.get(name)
    if raw is None or raw == "":
        return None
    if raw.lower() not in _BOOL:
        raise ValidationError({name: "true or false"})
    return _BOOL[raw.lower()]


def _int(request: Request, name: str) -> int | None:
    raw = request.query_params.get(name)
    if raw in (None, ""):
        return None
    try:
        return int(raw)
    except ValueError as exc:
        raise ValidationError({name: "an integer"}) from exc


def filter_cards(request: Request, qs: Any) -> Any:
    archived = _bool(request, "archived")
    qs = qs.filter(archived_at__isnull=not archived)
    statuses = [s for s in request.query_params.getlist("status") if s]
    if statuses:
        qs = qs.filter(status__key__in=statuses)
    if (category := _int(request, "category")) is not None:
        qs = qs.filter(category_id=category)
    if (level := _int(request, "level")) is not None:
        qs = qs.filter(level=level)
    if (active := _bool(request, "active")) is not None:
        qs = qs.filter(active=active)
    if (has_image := _bool(request, "has_image")) is not None:
        qs = qs.exclude(image="") if has_image else qs.filter(image="")
    if lang := request.query_params.get("missing_language"):
        titled = Flashcard.translations.field.model.objects.filter(
            master=OuterRef("pk"), language_code=lang
        ).exclude(title="")
        qs = qs.exclude(Exists(titled))
    if q := request.query_params.get("q", "").strip():
        qs = qs.filter(
            Q(code__icontains=q) | Q(translations__title__icontains=q)
        ).distinct()
    return qs


class CardListView(CollectionView):
    #: Declares the page envelope in the schema (the view paginates by hand).
    pagination_class = Pages

    @extend_schema(
        operation_id="cards_list",
        parameters=LIST_PARAMS,
        responses=CardListItemSerializer(many=True),
    )
    def get(self, request: Request, slug: str) -> Response:
        qs = filter_cards(request, card_queryset().filter(collection=self.collection))
        pager = Pages()
        page = pager.paginate_queryset(qs.order_by("code"), request, view=self)
        data = CardListItemSerializer(
            page, many=True, context={"request": request}
        ).data
        return pager.get_paginated_response(data)

    @extend_schema(
        operation_id="cards_create",
        request=CardInSerializer,
        responses={201: CardDetailSerializer},
    )
    def post(self, request: Request, slug: str) -> Response:
        s = CardInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        data = s.validated_data
        card = services.create_card(
            self.collection,
            request.user,
            category_id=data.get("category_id"),
            level=data.get("level", 1),
            translations=data.get("translations", {}),
            answers=data.get("answers", []),
            reference=data.get("reference", ""),
        )
        return Response(_detail(request, card.pk), status=status.HTTP_201_CREATED)


def _detail(request: Request, pk: int) -> Any:
    card = card_queryset().get(pk=pk)
    return CardDetailSerializer(card, context={"request": request}).data


class _CardView(CollectionView):
    def card(self, code: str) -> Flashcard:
        card = card_queryset().filter(collection=self.collection, code=code).first()
        if card is None:
            raise NotFound()
        return card


class CardDetailView(_CardView):
    @extend_schema(operation_id="cards_retrieve", responses=CardDetailSerializer)
    def get(self, request: Request, slug: str, code: str) -> Response:
        return Response(
            CardDetailSerializer(self.card(code), context={"request": request}).data
        )

    @extend_schema(
        operation_id="cards_update",
        request=CardInSerializer,
        responses=CardDetailSerializer,
    )
    def patch(self, request: Request, slug: str, code: str) -> Response:
        s = CardInSerializer(data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        card = services.update_card(
            self.card(code), request.user, data=dict(s.validated_data)
        )
        return Response(_detail(request, card.pk))


class CardTransitionView(_CardView):
    @extend_schema(
        operation_id="cards_transition",
        request=TransitionRequestSerializer,
        responses=CardDetailSerializer,
    )
    def post(self, request: Request, slug: str, code: str) -> Response:
        s = TransitionRequestSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        card = services.transition_card(
            self.card(code), request.user, s.validated_data["to"]
        )
        return Response(_detail(request, card.pk))


class CardImageView(_CardView):
    parser_classes = [MultiPartParser]

    @extend_schema(
        operation_id="cards_image_upload",
        request={
            "multipart/form-data": {
                "type": "object",
                "properties": {"image": {"type": "string", "format": "binary"}},
            }
        },
        responses=CardDetailSerializer,
    )
    def post(self, request: Request, slug: str, code: str) -> Response:
        upload = request.FILES.get("image")
        if upload is None:
            raise ValidationError({"image": "A file is required."})
        card = services.set_image(self.card(code), request.user, upload)
        return Response(_detail(request, card.pk))

    @extend_schema(operation_id="cards_image_delete", responses=CardDetailSerializer)
    def delete(self, request: Request, slug: str, code: str) -> Response:
        card = services.clear_image(self.card(code), request.user)
        return Response(_detail(request, card.pk))


class CardArchiveView(_CardView):
    @extend_schema(
        operation_id="cards_archive", request=None, responses=CardDetailSerializer
    )
    def post(self, request: Request, slug: str, code: str) -> Response:
        card = services.archive_card(self.card(code), request.user)
        return Response(_detail(request, card.pk))


class CardRestoreView(_CardView):
    @extend_schema(
        operation_id="cards_restore", request=None, responses=CardDetailSerializer
    )
    def post(self, request: Request, slug: str, code: str) -> Response:
        card = services.restore_card(self.card(code), request.user)
        return Response(_detail(request, card.pk))
