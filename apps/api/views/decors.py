"""The collection's backdrops: list, texts, view, versions, validation."""

from __future__ import annotations

import json
from typing import Any

from django.http import HttpResponse
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import OpenApiResponse, extend_schema, extend_schema_field
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.negotiation import DefaultContentNegotiation
from rest_framework.parsers import MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle

from apps.api.serializers import (
    MarkerShapeSerializer,
    TerrainLineSerializer,
    TerrainModelSerializer,
    TerrainSerializer,
    _file_url,
)
from apps.api.views.base import CollectionView
from apps.illustrations import assist, decors, jobs, legend, photo, terrain
from apps.illustrations.models import Decor, DecorImage


class ImageProblemSerializer(serializers.Serializer[Any]):
    kind = serializers.CharField()
    severity = serializers.CharField()
    detail = serializers.CharField()


class DecorViewSerializer(serializers.Serializer[Any]):
    """A camera on the field, in metres (`apps.illustrations.field.View`)."""

    x = serializers.FloatField()
    y = serializers.FloatField()
    z = serializers.FloatField()
    target_x = serializers.FloatField()
    target_y = serializers.FloatField()
    target_z = serializers.FloatField()
    zoom = serializers.FloatField()


class LandmarksSerializer(serializers.Serializer[Any]):
    """How the owner's picture is measured (`apps.illustrations.photo`): a flat
    `width`, or the `corners` of a rectangle on the ground and its `size`."""

    width = serializers.FloatField(required=False)
    #: [across, down] in parts of the picture: far left, far right, near right, left.
    corners = serializers.ListField(
        child=serializers.ListField(child=serializers.FloatField()), required=False
    )
    #: Metres across and away.
    size = serializers.ListField(child=serializers.FloatField(), required=False)


class PlaceSerializer(serializers.Serializer[Any]):
    view = DecorViewSerializer()
    terrain = TerrainSerializer()


class ImagePlaceSerializer(serializers.Serializer[Any]):
    """Objects of one kind in the picture (`apps.illustrations.legend`)."""

    name = serializers.CharField()
    count = serializers.IntegerField()
    side = serializers.ChoiceField(choices=legend.SIDES)
    height = serializers.ChoiceField(choices=legend.HEIGHTS)
    #: Percent from the left edge.
    left = serializers.IntegerField()


class DecorImageSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    url = serializers.SerializerMethodField()
    state = serializers.ChoiceField(choices=DecorImage.STATES)
    error = serializers.CharField()
    problems = ImageProblemSerializer(many=True)
    #: The version in service.
    current = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField()

    def get_url(self, obj: Any) -> str | None:
        return _file_url(self.context.get("request"), obj.file)

    def get_current(self, obj: Any) -> bool:
        return obj.pk == obj.decor.current_id


class DecorOutSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    name = serializers.CharField()
    prompt = serializers.CharField()
    view = DecorViewSerializer(allow_null=True)
    #: The owner's own drawing, used instead of the view.
    base_url = serializers.SerializerMethodField()
    #: None: nothing can be placed on that drawing.
    landmarks = LandmarksSerializer(allow_null=True)
    #: The validated image; None: the decor cannot be used yet.
    image_url = serializers.SerializerMethodField()
    #: The camera of that image: markers are placed on it (None: impossible).
    image_view = DecorViewSerializer(
        source="current.view", default=None, allow_null=True
    )
    #: Its terrain, when it is not the collection's any more.
    image_terrain = serializers.SerializerMethodField()
    #: Where its objects are, from its camera; empty for a picture without one.
    image_places = serializers.SerializerMethodField()
    #: The text, the view or the terrain changed since the validated image was made.
    outdated = serializers.SerializerMethodField()
    cards = serializers.SerializerMethodField()
    images = serializers.SerializerMethodField()

    def get_base_url(self, obj: Any) -> str | None:
        return _file_url(self.context.get("request"), obj.base)

    def get_image_url(self, obj: Any) -> str | None:
        file = obj.current.file if obj.current else None
        return _file_url(self.context.get("request"), file)

    @extend_schema_field(TerrainSerializer(allow_null=True))
    def get_image_terrain(self, obj: Any) -> dict[str, Any] | None:
        if obj.current is None:
            return None
        shown = obj.current.land()
        return None if terrain.same(shown, terrain.of(obj.collection)) else shown

    @extend_schema_field(ImagePlaceSerializer(many=True))
    def get_image_places(self, obj: Any) -> Any:
        return legend.places(obj.current.camera()) if obj.current else []

    def get_outdated(self, obj: Any) -> bool:
        return bool(obj.current) and obj.current.outdated()

    def get_cards(self, obj: Any) -> int:
        return obj.cards.count()

    @extend_schema_field(DecorImageSerializer(many=True))
    def get_images(self, obj: Any) -> Any:
        rows = obj.images.select_related("decor")
        return DecorImageSerializer(rows, many=True, context=self.context).data


class DecorInSerializer(serializers.Serializer[dict[str, Any]]):
    name = serializers.CharField(max_length=decors.NAME_MAX)
    prompt = serializers.CharField(
        max_length=decors.PROMPT_MAX,
        allow_blank=True,
        required=False,
        trim_whitespace=False,
    )
    view = DecorViewSerializer(required=False)


class DecorPatchSerializer(DecorInSerializer):
    landmarks = LandmarksSerializer(required=False, allow_null=True)


class _DecorView(CollectionView):
    owner_writes = True

    def decor(self, decor_id: int) -> Decor:
        decor = (
            self.collection.decors.select_related("collection", "current")
            .filter(pk=decor_id)
            .first()
        )
        if decor is None:
            raise NotFound()
        return decor

    def out(self, request: Request, pk: int, code: int = 200) -> Response:
        return Response(
            DecorOutSerializer(self.decor(pk), context={"request": request}).data,
            status=code,
        )


class DecorListView(_DecorView):
    @extend_schema(operation_id="decors_list", responses=DecorOutSerializer(many=True))
    def get(self, request: Request, slug: str) -> Response:
        jobs.mark_stale(self.collection)
        rows = self.collection.decors.select_related("current")
        context = {"request": request}
        return Response(DecorOutSerializer(rows, many=True, context=context).data)

    @extend_schema(
        operation_id="decors_create",
        request=DecorInSerializer,
        responses={201: DecorOutSerializer},
    )
    def post(self, request: Request, slug: str) -> Response:
        s = DecorInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        decor = decors.create_decor(self.collection, request.user, **s.validated_data)
        return self.out(request, decor.pk, status.HTTP_201_CREATED)


class DecorDetailView(_DecorView):
    @extend_schema(
        operation_id="decors_update",
        request=DecorPatchSerializer,
        responses=DecorOutSerializer,
    )
    def patch(self, request: Request, slug: str, decor_id: int) -> Response:
        s = DecorPatchSerializer(data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        decors.update_decor(
            self.decor(decor_id), request.user, data=dict(s.validated_data)
        )
        return self.out(request, decor_id)

    @extend_schema(operation_id="decors_delete", responses={204: None})
    def delete(self, request: Request, slug: str, decor_id: int) -> Response:
        decors.delete_decor(self.decor(decor_id), request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class DecorBaseView(_DecorView):
    parser_classes = [MultiPartParser]

    @extend_schema(
        operation_id="decors_base_upload",
        request={
            "multipart/form-data": {
                "type": "object",
                "properties": {"image": {"type": "string", "format": "binary"}},
            }
        },
        responses=DecorOutSerializer,
        description="The owner's own drawing, used instead of the view.",
    )
    def post(self, request: Request, slug: str, decor_id: int) -> Response:
        upload = request.FILES.get("image")
        if upload is None:
            raise ValidationError({"image": "A file is required."})
        decors.set_base(self.decor(decor_id), request.user, upload)
        return self.out(request, decor_id)

    @extend_schema(operation_id="decors_base_delete", responses=DecorOutSerializer)
    def delete(self, request: Request, slug: str, decor_id: int) -> Response:
        decors.set_base(self.decor(decor_id), request.user, None)
        return self.out(request, decor_id)


class DecorBaseUseView(_DecorView):
    @extend_schema(
        operation_id="decors_base_use",
        request=None,
        responses={201: DecorOutSerializer},
        description="The owner's picture as it is becomes a version, to validate.",
    )
    def post(self, request: Request, slug: str, decor_id: int) -> Response:
        decors.use_base(self.decor(decor_id), request.user)
        return self.out(request, decor_id, status.HTTP_201_CREATED)


class LandmarksView(_DecorView):
    @extend_schema(
        operation_id="decors_landmarks",
        request=LandmarksSerializer,
        responses=PlaceSerializer,
        description="The camera of a picture, while its marks are being placed.",
    )
    def post(self, request: Request, slug: str) -> Response:
        s = LandmarksSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        marks = photo.parse(dict(s.validated_data)) or photo.FLAT
        view, land = photo.placed(marks)
        return Response(PlaceSerializer({"view": view, "terrain": land}).data)


class DecorGenerateView(_DecorView):
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "ai_image"

    @extend_schema(
        operation_id="decors_generate",
        request=None,
        responses={202: DecorOutSerializer},
        description="Gemini draws the decor's saved text and view in the background. "
        "The validated image stays in service until another one is validated.",
    )
    def post(self, request: Request, slug: str, decor_id: int) -> Response:
        decors.start_decor(self.decor(decor_id), request.user)
        return self.out(request, decor_id, status.HTTP_202_ACCEPTED)


class DecorImageItemView(_DecorView):
    @extend_schema(
        operation_id="decors_image_delete",
        responses={200: DecorOutSerializer},
        description="Deletes this version and its file for good. Without its version "
        "in service, the decor waits for another one to be validated.",
    )
    def delete(
        self, request: Request, slug: str, decor_id: int, image_id: int
    ) -> Response:
        image = self.decor(decor_id).images.filter(pk=image_id).first()
        if image is None:
            raise NotFound()
        decors.delete_image(image, request.user)
        return self.out(request, decor_id)


class DecorValidateView(_DecorView):
    @extend_schema(
        operation_id="decors_validate", request=None, responses=DecorOutSerializer
    )
    def post(
        self, request: Request, slug: str, decor_id: int, image_id: int
    ) -> Response:
        image = self.decor(decor_id).images.filter(pk=image_id).first()
        if image is None:
            raise NotFound()
        decors.validate_image(image, request.user)
        return self.out(request, decor_id)


class _AnyAccept(DefaultContentNegotiation):
    """The view answers an image itself; `Accept: image/jpeg` is not a 406."""

    def select_renderer(
        self, request: Request, renderers: Any, format_suffix: str | None = None
    ) -> Any:
        return renderers[0], renderers[0].media_type


class DecorPreviewView(_DecorView):
    content_negotiation_class = _AnyAccept

    @extend_schema(
        operation_id="decors_preview",
        request=DecorViewSerializer,
        responses={
            (200, "image/jpeg"): OpenApiResponse(OpenApiTypes.BINARY, "The drawing")
        },
        description="The to-scale drawing of a view, while it is being chosen.",
    )
    def post(self, request: Request, slug: str) -> HttpResponse:
        s = DecorViewSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        data = decors.preview(self.collection, dict(s.validated_data))
        return HttpResponse(data, content_type="image/jpeg")


class TerrainPreviewSerializer(serializers.Serializer[Any]):
    terrain = TerrainSerializer()
    #: None: the whole terrain.
    view = DecorViewSerializer(required=False, allow_null=True)


class TerrainPreviewView(_DecorView):
    content_negotiation_class = _AnyAccept

    @extend_schema(
        operation_id="terrain_preview",
        request=TerrainPreviewSerializer,
        responses={
            (200, "image/jpeg"): OpenApiResponse(OpenApiTypes.BINARY, "The drawing")
        },
        description="A terrain in perspective, while it is being changed.",
    )
    def post(self, request: Request, slug: str) -> HttpResponse:
        s = TerrainPreviewSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        view = s.validated_data.get("view")
        data = decors.preview(self.collection, view, s.validated_data["terrain"])
        return HttpResponse(data, content_type="image/jpeg")


class AssistInSerializer(serializers.Serializer[Any]):
    what = serializers.ChoiceField(choices=assist.WHATS)
    instruction = serializers.CharField(
        max_length=assist.INSTRUCTION_MAX, allow_blank=True, default=""
    )
    #: JSON of what to change: an object `{model, color}`, lines, or a shape.
    draft = serializers.CharField(
        max_length=assist.DRAFT_MAX, allow_blank=True, default=""
    )
    photo = serializers.FileField(required=False)

    def validate_draft(self, value: str) -> Any:
        try:
            return json.loads(value) if value else None
        except (ValueError, RecursionError) as exc:
            raise serializers.ValidationError("Not JSON.") from exc


class AssistOutSerializer(serializers.Serializer[Any]):
    """Only what was asked for is not null."""

    model = TerrainModelSerializer(allow_null=True)
    #: The main colour of the object.
    color = serializers.CharField(allow_null=True)
    lines = TerrainLineSerializer(many=True, allow_null=True)
    shape = MarkerShapeSerializer(allow_null=True)
    #: What Claude had to choose, in French.
    note = serializers.CharField(allow_blank=True)


class AssistView(_DecorView):
    parser_classes = [MultiPartParser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "ai_assist"

    @extend_schema(
        operation_id="terrain_assist",
        request={
            "multipart/form-data": {
                "type": "object",
                "properties": {
                    "what": {"type": "string", "enum": list(assist.WHATS)},
                    "instruction": {"type": "string"},
                    "draft": {"type": "string"},
                    "photo": {"type": "string", "format": "binary"},
                },
                "required": ["what"],
            }
        },
        responses=AssistOutSerializer,
        description="Claude proposes an object, a marking or a shape from words or a "
        "photo, or changes the draft. Nothing is saved.",
    )
    def post(self, request: Request, slug: str) -> Response:
        s = AssistInSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        found = assist.propose(self.collection, request.user, **s.validated_data)
        return Response(AssistOutSerializer(found).data)
