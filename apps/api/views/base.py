from __future__ import annotations

from typing import Any

from django.db.models import OuterRef, Prefetch, Subquery
from rest_framework.pagination import PageNumberPagination
from rest_framework.request import Request
from rest_framework.views import APIView

from apps.api.access import collection_for
from apps.cards.models import Answer, Flashcard
from apps.references.models import CardCheck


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


def card_queryset() -> Any:
    # An `error` (Claude unreachable) does not replace the last real verdict.
    last_check = (
        CardCheck.objects.filter(card=OuterRef("pk"))
        .exclude(verdict=CardCheck.ERROR)
        .order_by("-at", "-pk")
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
        .annotate(check_verdict=Subquery(last_check.values("verdict")[:1]))
    )
