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
    BulkActiveRequestSerializer,
    BulkTransitionRequestSerializer,
    BulkTransitionResponseSerializer,
    CardDetailSerializer,
    CardInSerializer,
    CardListItemSerializer,
    ReportsHandledRequestSerializer,
    TransitionRequestSerializer,
)
from apps.api.views.base import ILLUSTRATION, CollectionView, Pages, card_queryset
from apps.cards import services
from apps.cards.models import Flashcard
from apps.play import services as play_services

_BOOL = {"true": True, "1": True, "false": False, "0": False}

LIST_PARAMS = [
    OpenApiParameter(
        "status",
        OpenApiTypes.STR,
        many=True,
        description="Status key; repeat for several (OR).",
    ),
    OpenApiParameter(
        "category",
        OpenApiTypes.STR,
        many=True,
        description="Category id, or `none` (no category); repeat (OR).",
    ),
    OpenApiParameter("level", OpenApiTypes.INT, many=True, description="Repeat (OR)."),
    OpenApiParameter(
        "check",
        OpenApiTypes.STR,
        many=True,
        description="Latest reference check: ok, doubt, error or none; repeat (OR).",
    ),
    OpenApiParameter(
        "active", OpenApiTypes.BOOL, many=True, description="Both values = no filter."
    ),
    OpenApiParameter("archived", OpenApiTypes.BOOL, description="Default false."),
    OpenApiParameter(
        "missing_language",
        OpenApiTypes.STR,
        many=True,
        description="Cards without a title in any of these languages (OR).",
    ),
    OpenApiParameter(
        "has_image",
        OpenApiTypes.BOOL,
        many=True,
        description="Both values = no filter.",
    ),
    OpenApiParameter(
        "illustration",
        OpenApiTypes.STR,
        many=True,
        enum=ILLUSTRATION,
        description="todo (nothing but the deck's drawing), review (a generated image "
        "waits for a choice) or done; repeat (OR).",
    ),
    OpenApiParameter(
        "reported", OpenApiTypes.BOOL, description="A player's report is waiting."
    ),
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


def _values(request: Request, name: str) -> list[str]:
    return [v for v in request.query_params.getlist(name) if v != ""]


def _ints(request: Request, name: str, *, allow_none: bool = False) -> list[int | None]:
    out: list[int | None] = []
    for raw in _values(request, name):
        if allow_none and raw == "none":
            out.append(None)
            continue
        try:
            out.append(int(raw))
        except ValueError as exc:
            raise ValidationError({name: "integers"}) from exc
    return out


def _bools(request: Request, name: str) -> set[bool]:
    out = set()
    for raw in _values(request, name):
        if raw.lower() not in _BOOL:
            raise ValidationError({name: "true or false"})
        out.add(_BOOL[raw.lower()])
    return out


def filter_cards(request: Request, qs: Any) -> Any:
    archived = _bool(request, "archived")
    qs = qs.filter(archived_at__isnull=not archived)
    statuses = [s for s in request.query_params.getlist("status") if s]
    if statuses:
        qs = qs.filter(status__key__in=statuses)
    # Each filter repeats (OR between its values); filters combine (AND).
    if categories := _ints(request, "category", allow_none=True):
        ids = [c for c in categories if c is not None]
        cond = Q(category_id__in=ids)
        if None in categories:
            cond |= Q(category__isnull=True)
        qs = qs.filter(cond)
    if levels := _ints(request, "level"):
        qs = qs.filter(level__in=levels)
    if len(active := _bools(request, "active")) == 1:
        qs = qs.filter(active=active.pop())
    if len(has_image := _bools(request, "has_image")) == 1:
        qs = qs.exclude(image="") if has_image.pop() else qs.filter(image="")
    if langs := _values(request, "missing_language"):
        missing = Q()
        for lang in langs:
            titled = Flashcard.translations.field.model.objects.filter(
                master=OuterRef("pk"), language_code=lang
            ).exclude(title="")
            missing |= ~Exists(titled)
        qs = qs.filter(missing)
    if checks := _values(request, "check"):
        cond = Q(check_verdict__in=[c for c in checks if c != "none"])
        if "none" in checks:
            cond |= Q(check_verdict__isnull=True)
        qs = qs.filter(cond)
    if stands := _values(request, "illustration"):
        if not set(stands) <= set(ILLUSTRATION):
            raise ValidationError({"illustration": "todo, review or done"})
        qs = qs.filter(illustration__in=stands)
    if (reported := _bool(request, "reported")) is not None:
        qs = qs.filter(open_reports__gt=0) if reported else qs.filter(open_reports=0)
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
            image_prompt=data.get("image_prompt", ""),
            decor=data.get("decor"),
            markers=data.get("markers"),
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


class BulkTransitionView(CollectionView):
    @extend_schema(
        operation_id="cards_transition_many",
        request=BulkTransitionRequestSerializer,
        responses=BulkTransitionResponseSerializer,
        description="Moves each card that may go to this status; says why for the "
        "others.",
    )
    def post(self, request: Request, slug: str) -> Response:
        s = BulkTransitionRequestSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        moved, refused = services.transition_cards(
            self.collection, request.user, s.validated_data["codes"],
            s.validated_data["to"],
        )  # fmt: skip
        return Response({"moved": moved, "refused": refused})


class BulkActiveView(CollectionView):
    @extend_schema(
        operation_id="cards_active_many",
        request=BulkActiveRequestSerializer,
        responses=BulkTransitionResponseSerializer,
        description="Shows each card to the players, or hides it; says why for those "
        "that cannot be.",
    )
    def post(self, request: Request, slug: str) -> Response:
        s = BulkActiveRequestSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        moved, refused = services.set_active_many(
            self.collection, request.user, s.validated_data["codes"],
            s.validated_data["active"],
        )  # fmt: skip
        return Response({"moved": moved, "refused": refused})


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


class CardReportsHandledView(_CardView):
    @extend_schema(
        operation_id="cards_reports_handled",
        request=ReportsHandledRequestSerializer,
        responses=CardDetailSerializer,
    )
    def post(self, request: Request, slug: str, code: str) -> Response:
        s = ReportsHandledRequestSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        card = self.card(code)
        play_services.handle_reports(card, s.validated_data["ids"])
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


class CardCloneView(_CardView):
    @extend_schema(
        operation_id="cards_clone",
        request=None,
        responses={201: CardDetailSerializer},
        description="New card (next code, initial status, inactive) with the texts, "
        "answers, category, level, illustration prompt and image of this one.",
    )
    def post(self, request: Request, slug: str, code: str) -> Response:
        card = services.clone_card(self.card(code), request.user)
        return Response(_detail(request, card.pk), status=status.HTTP_201_CREATED)
