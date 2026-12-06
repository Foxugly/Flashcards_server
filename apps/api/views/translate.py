"""POST /collections/<slug>/translate/: Claude translates the card being edited."""

from __future__ import annotations

from typing import Any

from drf_spectacular.utils import extend_schema
from rest_framework import serializers
from rest_framework.exceptions import ValidationError
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.ai.translate import translate_card
from apps.api.access import collection_for

MAX_ANSWERS = 10


class TranslateTextsSerializer(serializers.Serializer[dict[str, Any]]):
    title = serializers.CharField(
        max_length=250, allow_blank=True, required=False, default=""
    )
    content = serializers.CharField(
        max_length=20000, allow_blank=True, required=False, default=""
    )
    explanation = serializers.CharField(
        max_length=20000, allow_blank=True, required=False, default=""
    )
    sanction = serializers.CharField(
        max_length=2000, allow_blank=True, required=False, default=""
    )


class TranslateRequestSerializer(serializers.Serializer[dict[str, Any]]):
    source = serializers.CharField(max_length=2)
    target = serializers.CharField(max_length=2)
    texts = TranslateTextsSerializer()
    answers = serializers.ListField(
        child=serializers.CharField(max_length=500, allow_blank=True),
        max_length=MAX_ANSWERS,
        required=False,
        default=list,
    )


class TranslateResponseSerializer(serializers.Serializer[dict[str, Any]]):
    texts = TranslateTextsSerializer()
    answers = serializers.ListField(child=serializers.CharField(allow_blank=True))


class TranslateView(APIView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "ai_translate"

    @extend_schema(
        operation_id="cards_translate",
        request=TranslateRequestSerializer,
        responses=TranslateResponseSerializer,
        description="Translate a card's texts with Claude, in the context of the "
        "collection (its name and description). Nothing is saved.",
    )
    def post(self, request: Request, slug: str) -> Response:
        collection = collection_for(request, slug)
        s = TranslateRequestSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        data = s.validated_data
        langs = collection.languages
        if data["source"] not in langs or data["target"] not in langs:
            raise ValidationError({"target": "A language of this collection."})
        if data["source"] == data["target"]:
            raise ValidationError({"target": "Different from the source language."})
        result = translate_card(
            collection,
            request.user,
            source=data["source"],
            target=data["target"],
            texts=data["texts"],
            answers=data["answers"],
        )
        return Response(result)
