"""The collection's illustrations as a whole: progress, batch, stop."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.db.models import Count
from drf_spectacular.utils import extend_schema, extend_schema_field
from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import BaseThrottle, ScopedRateThrottle

from apps.api.views.base import ILLUSTRATION, CollectionView, illustration_state
from apps.illustrations import batches
from apps.illustrations.models import ImageBatch, ImageBatchItem


class IllustrationCountsSerializer(serializers.Serializer[Any]):
    todo = serializers.IntegerField()
    review = serializers.IntegerField()
    done = serializers.IntegerField()


class BatchProblemSerializer(serializers.Serializer[Any]):
    code = serializers.CharField(source="card.code")
    #: held: the scene contradicts its context (`details`); failed: see `error`.
    state = serializers.ChoiceField(choices=["held", "failed"])
    error = serializers.CharField()
    details = serializers.ListField(child=serializers.CharField(), source="problems")


class ImageBatchSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    state = serializers.ChoiceField(choices=ImageBatch.STATES)
    total = serializers.SerializerMethodField()
    finished = serializers.SerializerMethodField()
    drawn = serializers.SerializerMethodField()
    problems = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField()
    finished_at = serializers.DateTimeField(allow_null=True)

    def _in(self, obj: Any, *states: str) -> list[Any]:
        return [i for i in obj.items.all() if i.state in states]

    def get_total(self, obj: Any) -> int:
        return len(obj.items.all())

    def get_finished(self, obj: Any) -> int:
        I = ImageBatchItem  # noqa: E741, N806 - three names on one line
        return len(self._in(obj, I.DONE, I.HELD, I.FAILED))

    def get_drawn(self, obj: Any) -> int:
        return len(self._in(obj, ImageBatchItem.DONE))

    @extend_schema_field(BatchProblemSerializer(many=True))
    def get_problems(self, obj: Any) -> Any:
        rows = self._in(obj, ImageBatchItem.HELD, ImageBatchItem.FAILED)
        return BatchProblemSerializer(rows, many=True).data


class IllustrationsSerializer(serializers.Serializer[Any]):
    counts = IllustrationCountsSerializer()
    #: The latest one, running or not.
    batch = ImageBatchSerializer(allow_null=True)
    #: Per card, in dollars: drawn once, drawn twice.
    card_cost_usd = serializers.ListField(child=serializers.FloatField())


class BatchRequestSerializer(serializers.Serializer[dict[str, Any]]):
    codes = serializers.ListField(
        child=serializers.CharField(max_length=20),
        min_length=1,
        max_length=batches.CARDS_MAX,
    )


class _IllustrationsView(CollectionView):
    owner_writes = True

    def overview(self, code: int = status.HTTP_200_OK) -> Response:
        cards = self.collection.cards.filter(archived_at__isnull=True)
        found = dict(
            cards.annotate(stands=illustration_state())
            .order_by()
            .values_list("stands")
            .annotate(n=Count("pk"))
        )
        batch = self.collection.image_batches.prefetch_related("items__card").first()
        data = {
            "counts": {state: found.get(state, 0) for state in ILLUSTRATION},
            "batch": batch,
            "card_cost_usd": settings.ILLUSTRATION_COST_USD,
        }
        return Response(IllustrationsSerializer(data).data, status=code)


class IllustrationsView(_IllustrationsView):
    throttle_scope = "ai_image"

    def get_throttles(self) -> list[BaseThrottle]:
        # GET is polled while a batch runs.
        return [ScopedRateThrottle()] if self.request.method == "POST" else []

    @extend_schema(
        operation_id="illustrations_overview", responses=IllustrationsSerializer
    )
    def get(self, request: Request, slug: str) -> Response:
        batches.mark_stale(self.collection)
        return self.overview()

    @extend_schema(
        operation_id="illustrations_start",
        request=BatchRequestSerializer,
        responses={202: IllustrationsSerializer},
        description="Owner: draws the saved scene of each card in the background. A "
        "scene that contradicts its context is held. No card changes its image.",
    )
    def post(self, request: Request, slug: str) -> Response:
        s = BatchRequestSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        batches.start(self.collection, request.user, s.validated_data["codes"])
        return self.overview(status.HTTP_202_ACCEPTED)


class IllustrationsStopView(_IllustrationsView):
    @extend_schema(
        operation_id="illustrations_stop",
        request=None,
        responses=IllustrationsSerializer,
        description="Owner: the images being drawn are finished, no other is started.",
    )
    def post(self, request: Request, slug: str) -> Response:
        batches.stop(self.collection, request.user)
        return self.overview()
