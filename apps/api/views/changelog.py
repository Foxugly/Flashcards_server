from __future__ import annotations

from datetime import datetime, time
from typing import Any

from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiParameter, extend_schema
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.request import Request
from rest_framework.response import Response

from apps.api.serializers import ChangeLogOutSerializer
from apps.api.views.base import CollectionView, LogPages
from apps.audit.models import ChangeLog
from apps.cards.models import Flashcard

PARAMS = [
    OpenApiParameter("card", OpenApiTypes.STR, description="Card code."),
    OpenApiParameter("actor", OpenApiTypes.STR, description="Actor email."),
    OpenApiParameter("field", OpenApiTypes.STR),
    OpenApiParameter("since", OpenApiTypes.STR, description="ISO date or datetime."),
    OpenApiParameter("until", OpenApiTypes.STR, description="ISO date or datetime."),
]


def _moment(raw: str, name: str, *, end: bool) -> datetime:
    value = parse_datetime(raw)
    if value is None:
        day = parse_date(raw)
        if day is None:
            raise ValidationError({name: "An ISO date or datetime."})
        value = datetime.combine(day, time.max if end else time.min)
    if timezone.is_naive(value):
        value = timezone.make_aware(value, timezone.UTC)
    return value


class _LogView(CollectionView):
    """Read-only: only GET is defined, every other method is 405."""

    #: Declares the page envelope in the schema (the view paginates by hand).
    pagination_class = LogPages

    def page(self, request: Request, qs: Any) -> Response:
        p = request.query_params
        if card := p.get("card"):
            ids = Flashcard.objects.filter(
                collection=self.collection, code=card
            ).values("pk")
            qs = qs.filter(flashcard_id__in=ids) | qs.filter(flashcard_code=card)
        if actor := p.get("actor"):
            qs = qs.filter(actor__email=actor.strip().lower())
        if field := p.get("field"):
            qs = qs.filter(field=field)
        if since := p.get("since"):
            qs = qs.filter(at__gte=_moment(since, "since", end=False))
        if until := p.get("until"):
            qs = qs.filter(at__lte=_moment(until, "until", end=True))
        pager = LogPages()
        page = pager.paginate_queryset(
            qs.select_related("actor").order_by("-at", "-id"), request, view=self
        )
        return pager.get_paginated_response(
            ChangeLogOutSerializer(page, many=True).data
        )


class CollectionChangeLogView(_LogView):
    @extend_schema(
        operation_id="changelog_list",
        parameters=PARAMS,
        responses=ChangeLogOutSerializer(many=True),
    )
    def get(self, request: Request, slug: str) -> Response:
        return self.page(request, ChangeLog.objects.filter(collection=self.collection))


class CardChangeLogView(_LogView):
    @extend_schema(
        operation_id="card_changelog_list",
        parameters=PARAMS[1:],
        responses=ChangeLogOutSerializer(many=True),
    )
    def get(self, request: Request, slug: str, code: str) -> Response:
        card = Flashcard.objects.filter(collection=self.collection, code=code).first()
        if card is None:
            raise NotFound()
        return self.page(
            request,
            ChangeLog.objects.filter(collection=self.collection, flashcard_id=card.pk),
        )
