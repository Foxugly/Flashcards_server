"""Reference documents of a collection and the checks of its cards against them."""

from __future__ import annotations

from typing import Any

from django.db.models.functions import Length
from drf_spectacular.utils import extend_schema
from rest_framework import serializers, status
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.throttling import BaseThrottle, ScopedRateThrottle

from apps.api.views.base import CollectionView
from apps.references import services
from apps.references.models import CheckRun, ReferenceDocument


class DocumentOutSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    title = serializers.CharField()
    language = serializers.CharField()
    source_name = serializers.CharField()
    pages = serializers.IntegerField()
    pages_done = serializers.IntegerField()
    state = serializers.ChoiceField(choices=ReferenceDocument.STATES)
    error = serializers.CharField()
    length = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField()
    updated_at = serializers.DateTimeField()

    def get_length(self, obj: Any) -> int:
        """Characters of Markdown."""
        length = getattr(obj, "markdown_length", None)
        return len(obj.markdown) if length is None else length


class DocumentDetailSerializer(DocumentOutSerializer):
    markdown = serializers.CharField()


class DocumentPatchSerializer(serializers.Serializer[dict[str, Any]]):
    title = serializers.CharField(required=False, max_length=200)
    markdown = serializers.CharField(
        required=False, allow_blank=True, trim_whitespace=False
    )


class CheckRequestSerializer(serializers.Serializer[dict[str, Any]]):
    #: Card codes; omitted = every card that is not archived (owner).
    codes = serializers.ListField(
        child=serializers.CharField(max_length=20), required=False, max_length=500
    )


class CheckRunSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    state = serializers.ChoiceField(choices=CheckRun.STATES)
    total = serializers.IntegerField()
    done = serializers.IntegerField()
    ok = serializers.IntegerField()
    doubts = serializers.IntegerField()
    errors = serializers.IntegerField()
    created_at = serializers.DateTimeField()
    finished_at = serializers.DateTimeField(allow_null=True)
    created_by = serializers.EmailField(source="created_by.email")


class _PostThrottled(CollectionView):
    """POST starts Claude calls (throttled); GET is polled (not throttled)."""

    throttle_scope = ""

    def get_throttles(self) -> list[BaseThrottle]:
        if self.request.method == "POST":
            return [ScopedRateThrottle()]
        return []


class DocumentListView(_PostThrottled):
    owner_writes = True
    parser_classes = [MultiPartParser]
    throttle_scope = "ai_convert"

    @extend_schema(
        operation_id="documents_list", responses=DocumentOutSerializer(many=True)
    )
    def get(self, request: Request, slug: str) -> Response:
        services.mark_stale(self.collection)
        # Polled while converting: never load the (big) Markdown for the list.
        docs = (
            ReferenceDocument.objects.filter(collection=self.collection)
            .defer("markdown")
            .annotate(markdown_length=Length("markdown"))
        )
        return Response(DocumentOutSerializer(docs, many=True).data)

    @extend_schema(
        operation_id="documents_create",
        request={
            "multipart/form-data": {
                "type": "object",
                "properties": {
                    "file": {"type": "string", "format": "binary"},
                    "title": {"type": "string"},
                    "language": {"type": "string"},
                },
                "required": ["file", "title", "language"],
            }
        },
        responses={201: DocumentOutSerializer},
        description="A PDF is transcribed to Markdown by Claude in the background "
        "(state `converting`); a .md or .txt file is ready at once.",
    )
    def post(self, request: Request, slug: str) -> Response:
        upload = request.FILES.get("file")
        if upload is None:
            raise ValidationError({"file": "A file is required."})
        doc = services.add_document(
            self.collection,
            request.user,
            upload=upload,
            title=request.data.get("title", ""),
            language=request.data.get("language", ""),
        )
        return Response(DocumentOutSerializer(doc).data, status=status.HTTP_201_CREATED)


class DocumentDetailView(CollectionView):
    owner_writes = True
    parser_classes = [JSONParser]

    def document(self, doc_id: int) -> ReferenceDocument:
        doc = ReferenceDocument.objects.filter(
            collection=self.collection, pk=doc_id
        ).first()
        if doc is None:
            raise NotFound()
        return doc

    @extend_schema(
        operation_id="documents_retrieve", responses=DocumentDetailSerializer
    )
    def get(self, request: Request, slug: str, doc_id: int) -> Response:
        return Response(DocumentDetailSerializer(self.document(doc_id)).data)

    @extend_schema(
        operation_id="documents_update",
        request=DocumentPatchSerializer,
        responses=DocumentDetailSerializer,
    )
    def patch(self, request: Request, slug: str, doc_id: int) -> Response:
        s = DocumentPatchSerializer(data=request.data, partial=True)
        s.is_valid(raise_exception=True)
        doc = services.update_document(
            self.document(doc_id), request.user, data=dict(s.validated_data)
        )
        return Response(DocumentDetailSerializer(doc).data)

    @extend_schema(operation_id="documents_delete", responses={204: None})
    def delete(self, request: Request, slug: str, doc_id: int) -> Response:
        services.delete_document(self.document(doc_id), request.user)
        return Response(status=status.HTTP_204_NO_CONTENT)


class CheckListView(_PostThrottled):
    throttle_scope = "ai_check"

    @extend_schema(
        operation_id="checks_latest",
        responses=CheckRunSerializer(allow_null=True),
        description="The latest check run of the collection (progress), or null.",
    )
    def get(self, request: Request, slug: str) -> Response:
        services.mark_stale(self.collection)
        run = (
            CheckRun.objects.filter(collection=self.collection)
            .select_related("created_by")
            .first()
        )
        return Response(CheckRunSerializer(run).data if run else None)

    @extend_schema(
        operation_id="checks_start",
        request=CheckRequestSerializer,
        responses={202: CheckRunSerializer},
        description="Check cards against the reference documents with Claude, in the "
        "background. A card in doubt goes back to the initial status, inactive.",
    )
    def post(self, request: Request, slug: str) -> Response:
        s = CheckRequestSerializer(data=request.data)
        s.is_valid(raise_exception=True)
        run = services.start_check(
            self.collection, request.user, codes=s.validated_data.get("codes")
        )
        run.refresh_from_db()
        return Response(CheckRunSerializer(run).data, status=status.HTTP_202_ACCEPTED)
