from __future__ import annotations

from typing import Any

from django.db.models import Prefetch
from rest_framework.pagination import PageNumberPagination
from rest_framework.request import Request
from rest_framework.views import APIView

from apps.api.access import collection_for
from apps.cards.models import Answer, Flashcard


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
    return Flashcard.objects.select_related(
        "collection", "status", "created_by", "updated_by"
    ).prefetch_related(
        "translations",
        "status__translations",
        Prefetch("answers", queryset=Answer.objects.prefetch_related("translations")),
    )
