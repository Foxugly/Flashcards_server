from __future__ import annotations

from typing import Any

from django.db.models import (
    Case,
    CharField,
    Count,
    Exists,
    IntegerField,
    OuterRef,
    Prefetch,
    Q,
    Subquery,
    Value,
    When,
)
from django.db.models.functions import Coalesce
from rest_framework.pagination import PageNumberPagination
from rest_framework.request import Request
from rest_framework.views import APIView

from apps.api.access import collection_for
from apps.cards.models import Answer, Flashcard
from apps.illustrations.models import CardImage
from apps.play.models import CardReport
from apps.references.models import CardCheck

TODO, REVIEW, DONE = "todo", "review", "done"
#: Nothing but the deck's drawing / a generated image waits for a choice / chosen.
ILLUSTRATION = (TODO, REVIEW, DONE)


class CollectionView(APIView):
    """Base view: `self.collection` is resolved (and access checked) first."""

    #: Writes (non-GET) need the owner.
    owner_writes = False

    def initial(self, request: Request, *args: Any, **kwargs: Any) -> None:
        super().initial(request, *args, **kwargs)
        owner = self.owner_writes and request.method not in ("GET", "HEAD", "OPTIONS")
        self.collection = collection_for(request, kwargs["slug"], owner=owner)


class Pages(PageNumberPagination):
    page_size = 50
    max_page_size = 200
    page_size_query_param = "page_size"


class LogPages(Pages):
    page_size = 100


def illustration_state() -> Case:
    rows = CardImage.objects.filter(card=OuterRef("pk"))
    from_deck = rows.filter(origin=CardImage.DECK, file=OuterRef("image"))
    drawn = rows.filter(
        origin__in=[CardImage.GENERATED, CardImage.RETOUCHED], state=CardImage.READY
    )
    return Case(
        When(~Q(image="") & ~Exists(from_deck), then=Value(DONE)),
        When(Exists(drawn), then=Value(REVIEW)),
        default=Value(TODO),
        output_field=CharField(),
    )


def card_queryset() -> Any:
    # An `error` (Claude unreachable) does not replace the last real verdict.
    last_check = (
        CardCheck.objects.filter(card=OuterRef("pk"))
        .exclude(verdict=CardCheck.ERROR)
        .order_by("-at", "-pk")
    )
    reports = (
        CardReport.objects.filter(card=OuterRef("pk"), handled_at__isnull=True)
        .order_by()
        .values("card")
        .annotate(n=Count("pk"))
        .values("n")
    )
    return (
        Flashcard.objects.select_related(
            "collection", "status", "created_by", "updated_by"
        )
        .prefetch_related(
            "translations",
            "status__translations",
            Prefetch(
                "answers", queryset=Answer.objects.prefetch_related("translations")
            ),
        )
        # The verdict of the latest reference check (ok / doubt / error), or None.
        .annotate(
            check_verdict=Subquery(last_check.values("verdict")[:1]),
            illustration=illustration_state(),
            open_reports=Coalesce(
                Subquery(reports, output_field=IntegerField()), Value(0)
            ),
        )
    )
