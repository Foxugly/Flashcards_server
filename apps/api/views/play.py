"""The player mode. Open to guests: every rule is in `apps.play.services`."""

from __future__ import annotations

import random
from typing import Any

from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import UserRateThrottle
from rest_framework.views import APIView

from apps.api.serializers import translated
from apps.cards import thumbs
from apps.collections_app.models import Collection
from apps.play import services


class PlayRateThrottle(UserRateThrottle):
    """Per account or address: a whole club may play behind one address."""

    scope = "play"


class PlayReportRateThrottle(UserRateThrottle):
    scope = "play_report"


class PlayGroupSerializer(serializers.Serializer[Any]):
    category = serializers.IntegerField(source="category_id", allow_null=True)
    level = serializers.IntegerField()
    count = serializers.IntegerField()
    #: Unpublished cards (the team only, 0 for a player).
    drafts = serializers.IntegerField()


class PlayGameSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    total = serializers.IntegerField()
    answered = serializers.IntegerField()
    right = serializers.IntegerField()
    created_at = serializers.DateTimeField()


class PlayCategorySerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    name = serializers.DictField(child=serializers.CharField())


class PlayedSerializer(serializers.Serializer[Any]):
    slug = serializers.SlugField()
    name = serializers.DictField(child=serializers.CharField())


class PlayOverviewSerializer(PlayedSerializer):
    description = serializers.DictField(child=serializers.CharField())
    languages = serializers.ListField(child=serializers.CharField())
    max_level = serializers.IntegerField()
    access = serializers.ChoiceField(choices=Collection.PLAY_ACCESS)
    #: The caller may also try the unpublished cards.
    can_preview = serializers.BooleanField()
    categories = PlayCategorySerializer(many=True)
    groups = PlayGroupSerializer(many=True)
    #: The account's last games here ([] without account).
    games = PlayGameSerializer(many=True)
    #: The codes of the questions the account marked ([] without account).
    marked = serializers.ListField(child=serializers.CharField())


class PlayStartSerializer(serializers.Serializer[Any]):
    categories = serializers.ListField(
        child=serializers.IntegerField(), required=False, max_length=200
    )
    levels = serializers.ListField(
        child=serializers.IntegerField(), required=False, max_length=10
    )
    #: None: every card of the choice.
    count = serializers.IntegerField(required=False, min_value=1, allow_null=True)
    #: Only these cards (« replay my mistakes »).
    codes = serializers.ListField(
        child=serializers.CharField(max_length=20), required=False, max_length=1000
    )
    drafts = serializers.BooleanField(required=False)


class PlayAnswerSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    text = serializers.DictField(child=serializers.CharField())


class PlayCardSerializer(serializers.Serializer[Any]):
    code = serializers.CharField()
    category = serializers.IntegerField(allow_null=True)
    level = serializers.IntegerField()
    image_url = serializers.CharField(allow_null=True)
    title = serializers.DictField(child=serializers.CharField())
    content = serializers.DictField(child=serializers.CharField())
    answers = PlayAnswerSerializer(many=True)


class PlayDealSerializer(serializers.Serializer[Any]):
    #: None: this game is not kept (no account, or drafts).
    id = serializers.IntegerField(allow_null=True)
    cards = PlayCardSerializer(many=True)


class PlayReplySerializer(serializers.Serializer[Any]):
    code = serializers.CharField(max_length=20)
    #: Every answer the player ticked.
    answers = serializers.ListField(
        child=serializers.IntegerField(), min_length=1, max_length=50, required=False
    )
    #: One answer: the previous release of the SPA, still open in a browser.
    answer = serializers.IntegerField(required=False)
    game = serializers.IntegerField(required=False, allow_null=True)

    def validate(self, attrs: dict[str, Any]) -> dict[str, Any]:
        if "answers" not in attrs:
            if "answer" not in attrs:
                raise serializers.ValidationError({"answers": "Choose an answer."})
            attrs["answers"] = [attrs["answer"]]
        return attrs


class PlayVerdictSerializer(serializers.Serializer[Any]):
    correct = serializers.BooleanField()
    #: The ids of the right answers.
    right = serializers.ListField(child=serializers.IntegerField())
    explanation = serializers.DictField(child=serializers.CharField())


class PlayReportSerializer(serializers.Serializer[Any]):
    code = serializers.CharField(max_length=20)
    comment = serializers.CharField(max_length=1000, allow_blank=True, default="")


class PlayedView(APIView):
    @extend_schema(operation_id="play_played", responses=PlayedSerializer(many=True))
    def get(self, request: Request) -> Response:
        return Response(
            [
                {"slug": c.slug, "name": translated(c, "name")}
                for c in services.played(request.user)
            ]
        )


class _PlayView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [PlayRateThrottle]

    def initial(self, request: Request, *args: Any, **kwargs: Any) -> None:
        super().initial(request, *args, **kwargs)
        self.collection = services.collection_for(request, kwargs["slug"])


class PlayView(_PlayView):
    @extend_schema(operation_id="play_overview", responses=PlayOverviewSerializer)
    def get(self, request: Request, slug: str) -> Response:
        c = self.collection
        preview = services.can_preview(request, c)
        data = {
            "slug": c.slug,
            "name": translated(c, "name"),
            "description": translated(c, "description"),
            "languages": c.languages,
            "max_level": c.max_level,
            "access": c.play_access,
            "can_preview": preview,
            "categories": [
                {"id": x.pk, "name": translated(x, "name")} for x in c.categories.all()
            ],
            "groups": services.groups(c, drafts=preview),
            "games": services.history(c, request.user),
            "marked": services.marked(c, request.user, drafts=preview),
        }
        return Response(PlayOverviewSerializer(data).data)


class PlayGamesView(_PlayView):
    @extend_schema(
        operation_id="play_start",
        request=PlayStartSerializer,
        responses={201: PlayDealSerializer},
    )
    def post(self, request: Request, slug: str) -> Response:
        s = PlayStartSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        game, cards = services.start(request, self.collection, s.validated_data)
        data = {
            "id": game.pk if game else None,
            "cards": [_card(request, card) for card in cards],
        }
        return Response(data, status=status.HTTP_201_CREATED)


class PlayAnswersView(_PlayView):
    @extend_schema(
        operation_id="play_answer",
        request=PlayReplySerializer,
        responses=PlayVerdictSerializer,
    )
    def post(self, request: Request, slug: str) -> Response:
        s = PlayReplySerializer(data=request.data)
        s.is_valid(raise_exception=True)
        result = services.answer(request, self.collection, s.validated_data)
        card = result.pop("card")
        return Response({**result, "explanation": translated(card, "explanation")})


class PlayMarkView(_PlayView):
    """A question to see again; a guest's marks stay on the device."""

    permission_classes = [IsAuthenticated]

    @extend_schema(operation_id="play_mark", request=None, responses={204: None})
    def put(self, request: Request, slug: str, code: str) -> Response:
        services.set_mark(request, self.collection, code, on=True)
        return Response(status=status.HTTP_204_NO_CONTENT)

    @extend_schema(operation_id="play_unmark", responses={204: None})
    def delete(self, request: Request, slug: str, code: str) -> Response:
        services.set_mark(request, self.collection, code, on=False)
        return Response(status=status.HTTP_204_NO_CONTENT)


class PlayReportsView(_PlayView):
    """A mistake on a card, from any player."""

    throttle_classes = [PlayReportRateThrottle]

    @extend_schema(
        operation_id="play_report", request=PlayReportSerializer, responses={204: None}
    )
    def post(self, request: Request, slug: str) -> Response:
        s = PlayReportSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        services.report(
            request, self.collection, s.validated_data["code"],
            s.validated_data["comment"],
        )  # fmt: skip
        return Response(status=status.HTTP_204_NO_CONTENT)


def _card(request: Request, card: Any) -> dict[str, Any]:
    image = thumbs.url(card.image.name or "", thumbs.PLAY)
    answers = [
        {"id": a.pk, "text": translated(a, "text")}
        for a in card.answers.all()
        if translated(a, "text")
    ]
    random.shuffle(answers)  # their order would tell the right one
    return {
        "code": card.code,
        "category": card.category_id,
        "level": card.level,
        "image_url": request.build_absolute_uri(image) if image else None,
        "title": translated(card, "title"),
        "content": translated(card, "content"),
        "answers": answers,
    }
