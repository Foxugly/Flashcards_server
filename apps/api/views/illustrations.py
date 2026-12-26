"""A card's illustrations: gallery, generation, retouch, choice, deletion, scene."""

from __future__ import annotations

from typing import Any

from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from apps.api.serializers import CardDetailSerializer
from apps.api.views.cards import _CardView, _detail
from apps.api.views.decors import ImageProblemSerializer
from apps.cards import services as card_services
from apps.illustrations import jobs, services
from apps.illustrations.models import CardImage

INSTRUCTION_MAX = 1000


class CardImageOutSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    url = serializers.SerializerMethodField()
    origin = serializers.ChoiceField(choices=CardImage.ORIGINS)
    state = serializers.ChoiceField(choices=CardImage.STATES)
    error = serializers.CharField()
    parent = serializers.IntegerField(source="parent_id", allow_null=True)
    scene = serializers.CharField()
    instruction = serializers.CharField()
    in_use = serializers.SerializerMethodField()
    can_retouch = serializers.SerializerMethodField()
    #: Automatic check: "" (not checked), ok, or doubt with its problems.
    review = serializers.CharField()
    problems = ImageProblemSerializer(many=True)
    #: Drawn on a version of its decor that is no longer the one in service.
    decor_outdated = serializers.SerializerMethodField()
    created_by = serializers.EmailField(
        source="created_by.email", allow_null=True, default=None
    )
    created_at = serializers.DateTimeField()

    def get_url(self, obj: Any) -> str | None:
        if not obj.file:
            return None
        return self.context["request"].build_absolute_uri(obj.file.url)

    def get_in_use(self, obj: Any) -> bool:
        return bool(obj.file) and obj.file.name == self.context["card"].image.name

    def get_decor_outdated(self, obj: Any) -> bool:
        version = obj.decor_image
        return version is not None and version.decor.current_id != version.pk

    def get_can_retouch(self, obj: Any) -> bool:
        return services.can_retouch(obj)


class RetouchRequestSerializer(serializers.Serializer[dict[str, Any]]):
    instruction = serializers.CharField(max_length=INSTRUCTION_MAX)


class SceneAdaptRequestSerializer(serializers.Serializer[dict[str, Any]]):
    scene = serializers.CharField(
        max_length=card_services.IMAGE_PROMPT_MAX, allow_blank=True
    )
    instruction = serializers.CharField(max_length=INSTRUCTION_MAX)


class SceneAdaptResponseSerializer(serializers.Serializer[dict[str, Any]]):
    scene = serializers.CharField()


class SceneCheckRequestSerializer(serializers.Serializer[dict[str, Any]]):
    scene = serializers.CharField(max_length=card_services.IMAGE_PROMPT_MAX)
    decor = serializers.IntegerField(allow_null=True, required=False)


class SceneCheckResponseSerializer(serializers.Serializer[dict[str, Any]]):
    problems = serializers.ListField(child=serializers.CharField())
    #: The scene corrected (unchanged without a problem).
    scene = serializers.CharField()


class _ImagesView(_CardView):
    def image(self, code: str, image_id: int) -> CardImage:
        image = (
            CardImage.objects.select_related("card__collection")
            .filter(card=self.card(code), pk=image_id)
            .first()
        )
        if image is None:
            raise NotFound()
        return image

    def row(self, request: Request, image: CardImage) -> Response:
        context = {"request": request, "card": image.card}
        return Response(
            CardImageOutSerializer(image, context=context).data,
            status=status.HTTP_202_ACCEPTED,
        )


class CardImageListView(_ImagesView):
    #: Polled every few seconds while an image is on its way.
    throttle_classes = []

    @extend_schema(
        operation_id="cards_images_list", responses=CardImageOutSerializer(many=True)
    )
    def get(self, request: Request, slug: str, code: str) -> Response:
        jobs.mark_stale(self.collection)
        card = self.card(code)
        rows = card.images.select_related("created_by", "decor_image__decor")
        context = {"request": request, "card": card}
        return Response(CardImageOutSerializer(rows, many=True, context=context).data)


class CardImageGenerateView(_ImagesView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "ai_image"

    @extend_schema(
        operation_id="cards_images_generate",
        request=None,
        responses={202: CardImageOutSerializer},
        description="Gemini draws the card's saved scene in the background (state "
        "`running`). The card keeps its image until `use`.",
    )
    def post(self, request: Request, slug: str, code: str) -> Response:
        return self.row(
            request, services.start_generation(self.card(code), request.user)
        )


class CardImageRetouchView(_ImagesView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "ai_image"

    @extend_schema(
        operation_id="cards_images_retouch",
        request=RetouchRequestSerializer,
        responses={202: CardImageOutSerializer},
        description="Gemini changes this image as the instruction asks, in the "
        "background; the original stays. Not available for an SVG.",
    )
    def post(self, request: Request, slug: str, code: str, image_id: int) -> Response:
        image = self.image(code, image_id)
        s = RetouchRequestSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        return self.row(
            request, services.start_retouch(image, request.user, **s.validated_data)
        )


class CardImageUseView(_ImagesView):
    @extend_schema(
        operation_id="cards_images_use", request=None, responses=CardDetailSerializer
    )
    def post(self, request: Request, slug: str, code: str, image_id: int) -> Response:
        image = self.image(code, image_id)
        card = card_services.use_image(image.card, request.user, image)
        return Response(_detail(request, card.pk))


class CardImageItemView(_ImagesView):
    @extend_schema(
        operation_id="cards_images_delete",
        responses={200: CardDetailSerializer},
        description="Deletes this image and its file for good. A card that shows it "
        "is left without an image.",
    )
    def delete(self, request: Request, slug: str, code: str, image_id: int) -> Response:
        image = self.image(code, image_id)
        card = card_services.delete_gallery_image(image.card, request.user, image)
        return Response(_detail(request, card.pk))


class SceneAdaptView(_ImagesView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "ai_translate"

    @extend_schema(
        operation_id="cards_scene_adapt",
        request=SceneAdaptRequestSerializer,
        responses=SceneAdaptResponseSerializer,
        description="Claude rewrites the scene to illustrate as the instruction asks. "
        "Nothing is saved.",
    )
    def post(self, request: Request, slug: str, code: str) -> Response:
        card = self.card(code)
        s = SceneAdaptRequestSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        return Response(
            {"scene": services.adapt_scene(card, request.user, **s.validated_data)}
        )


class SceneCheckView(_ImagesView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "ai_translate"

    @extend_schema(
        operation_id="cards_scene_check",
        request=SceneCheckRequestSerializer,
        responses=SceneCheckResponseSerializer,
        description="Claude looks for what contradicts the guidelines, the decor or "
        "the card, and proposes the scene corrected. Nothing is saved.",
    )
    def post(self, request: Request, slug: str, code: str) -> Response:
        card = self.card(code)
        s = SceneCheckRequestSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        data = s.validated_data
        return Response(
            services.check_scene(
                card, request.user, scene=data["scene"], decor_id=data.get("decor")
            )
        )
