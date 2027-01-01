"""Request validation and response shapes of the collection API.

Translated names are returned as `{lang: text}` objects: the SPA picks the
UI language itself.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from apps.cards import thumbs
from apps.illustrations import markers, objects, presets, shapes, terrain, texts

LANG_CODES = [code for code, _ in settings.LANGUAGES]


def translated(obj: Any, field: str) -> dict[str, str]:
    """`{lang: value}` from prefetched parler translations (non-empty only)."""
    return {
        t.language_code: getattr(t, field)
        for t in obj.translations.all()
        if getattr(t, field, "")
    }


def _lang_map(child: serializers.Field) -> serializers.DictField:
    return serializers.DictField(child=child, required=False)


# --- input -------------------------------------------------------------------


class CardTextSerializer(serializers.Serializer[dict[str, Any]]):
    title = serializers.CharField(max_length=250, allow_blank=True, required=False)
    content = serializers.CharField(allow_blank=True, required=False, max_length=20000)
    explanation = serializers.CharField(
        allow_blank=True, required=False, max_length=20000
    )


class AnswerTextSerializer(serializers.Serializer[dict[str, Any]]):
    text = serializers.CharField(max_length=500, allow_blank=True, required=False)


class AnswerInSerializer(serializers.Serializer[dict[str, Any]]):
    id = serializers.IntegerField(required=False)
    is_correct = serializers.BooleanField(default=False)
    sort_order = serializers.IntegerField(min_value=0, default=0)
    translations = _lang_map(AnswerTextSerializer())


class MarkerSerializer(serializers.Serializer[Any]):
    """Somebody or something placed on the decor (`apps.illustrations.markers`)."""

    ref = serializers.CharField(max_length=1)
    #: The `key` of a shape of the collection.
    kind = serializers.CharField(max_length=40)
    #: Metres on the field; `z`: above the level of its shape.
    x = serializers.FloatField()
    y = serializers.FloatField()
    z = serializers.FloatField()
    #: Metres from its foot to its top; its shape's when absent.
    size = serializers.FloatField(required=False)
    text = serializers.CharField(max_length=markers.TEXT_MAX, allow_blank=True)
    #: `#rrggbb` of its figure in the editor (pink when absent); never in the image.
    color = serializers.CharField(max_length=7, required=False)
    #: [x, y, z] where it hit something: the image shows it there, and an arrow from
    #: there to the marker.
    bounce = serializers.ListField(
        child=serializers.FloatField(), min_length=3, max_length=3, required=False
    )
    #: The `ref` of whoever sent it: an arrow goes from them to it in the image.
    comes_from = serializers.CharField(max_length=1, required=False)


class MarkerShapeSerializer(serializers.Serializer[Any]):
    """The outline of what is placed on a decor (`apps.illustrations.shapes`)."""

    key = serializers.CharField(max_length=40)
    #: What the prompt calls it.
    name = serializers.CharField(max_length=shapes.NAME_MAX)
    #: The `key` of the level where it stands.
    level = serializers.CharField(max_length=40)
    #: Usual height in metres.
    size = serializers.FloatField()
    #: Polygons of [x, y] in heights: y 0 = its foot, 1 = its top.
    parts = serializers.ListField(
        child=serializers.ListField(
            child=serializers.ListField(child=serializers.FloatField())
        )
    )


class MarkerLevelSerializer(serializers.Serializer[Any]):
    """A height where shapes stand (`apps.illustrations.shapes`)."""

    key = serializers.CharField(max_length=40)
    name = serializers.CharField(max_length=shapes.NAME_MAX)
    #: Metres; None: the ground of the terrain (the edge of the pool).
    z = serializers.FloatField(allow_null=True)
    #: What is below it is not seen (the water, a floor).
    hides = serializers.BooleanField()


class MarkerElementSerializer(serializers.Serializer[Any]):
    """Something the collection offers to place on a decor."""

    name = serializers.CharField(max_length=shapes.NAME_MAX)
    #: The `key` of a shape of the collection.
    kind = serializers.CharField(max_length=40)
    size = serializers.FloatField()
    text = serializers.CharField(max_length=markers.TEXT_MAX, allow_blank=True)
    #: `#rrggbb`, copied by the markers; pink when absent.
    color = serializers.CharField(max_length=7, required=False)


def _place(**kw: Any) -> serializers.ListField:
    """[x, y] in metres."""
    return serializers.ListField(child=serializers.FloatField(), **kw)


class _BoxSerializer(serializers.Serializer[Any]):
    low = _place()
    high = _place()


class TerrainHallSerializer(_BoxSerializer):
    height = serializers.FloatField()


class TerrainCornerSerializer(serializers.Serializer[Any]):
    at = _place()
    #: How far the middle of the side after it leaves the straight line.
    bend = serializers.FloatField()


class TerrainPoolSerializer(serializers.Serializer[Any]):
    corners = TerrainCornerSerializer(many=True)
    depth = serializers.FloatField()


class TerrainZoneSerializer(serializers.Serializer[Any]):
    name = serializers.CharField(max_length=terrain.NAME_MAX)
    corners = TerrainCornerSerializer(many=True)
    color = serializers.CharField()


class TerrainGroundSerializer(serializers.Serializer[Any]):
    z = serializers.FloatField()
    color = serializers.CharField()


class TerrainSegmentSerializer(serializers.Serializer[Any]):
    start = _place()
    end = _place()
    #: 0 = straight; positive: to the left from start to end (`curves`).
    bend = serializers.FloatField()
    color = serializers.CharField()


class TerrainLineSerializer(serializers.Serializer[Any]):
    name = serializers.CharField(max_length=terrain.NAME_MAX)
    #: What the check says when it is wrong; empty: ready-made words.
    problem = serializers.CharField(max_length=terrain.PROBLEM_MAX, allow_blank=True)
    style = serializers.ChoiceField(choices=terrain.STYLES)
    width = serializers.FloatField()
    #: Metres drawn, then left empty; no gap: a solid line.
    dash = serializers.FloatField()
    gap = serializers.FloatField()
    #: Looked for in the generated images.
    checked = serializers.BooleanField()
    #: Counts to tell whether the framing is right.
    framing = serializers.BooleanField()
    #: Also looked for from the surface of the water.
    surface = serializers.BooleanField()
    #: Never drawn: what must not be there.
    forbidden = serializers.BooleanField()
    segments = TerrainSegmentSerializer(many=True)


class ModelPartSerializer(serializers.Serializer[Any]):
    """A simple piece of an object (`apps.illustrations.objects`)."""

    kind = serializers.ChoiceField(choices=objects.KINDS)
    #: [along, ahead, up] in metres, from the middle of the foot of the object.
    points = serializers.ListField(child=_place())
    #: What it measures depends on the kind (`objects.PARTS`).
    size = serializers.ListField(child=serializers.FloatField())
    angle = serializers.FloatField()
    #: None: the colour of the object.
    color = serializers.CharField(allow_null=True)
    #: The colour of its top; None: a lighter one.
    top = serializers.CharField(allow_null=True)
    #: A grey figure: only on the plan, never on the final decor.
    ghost = serializers.BooleanField()


class TerrainModelSerializer(serializers.Serializer[Any]):
    key = serializers.CharField(max_length=40)
    name = serializers.CharField(max_length=objects.NAME_MAX)
    #: Its parts are painted in their order, not from the farthest.
    layered = serializers.BooleanField()
    parts = ModelPartSerializer(many=True)


class TerrainObjectSerializer(serializers.Serializer[Any]):
    #: The `key` of a model of the terrain.
    model = serializers.CharField(max_length=40)
    name = serializers.CharField(max_length=terrain.NAME_MAX)
    x = serializers.FloatField()
    y = serializers.FloatField()
    #: Above what it stands on.
    z = serializers.FloatField()
    #: Where it looks, in degrees: 0 = along x, 90 = along y.
    angle = serializers.FloatField()
    scale = serializers.FloatField()
    color = serializers.CharField()


class TerrainSerializer(serializers.Serializer[Any]):
    """In metres, seen from above (`apps.illustrations.terrain`)."""

    locked = serializers.BooleanField()
    size = _place()
    hall = TerrainHallSerializer()
    ground = TerrainGroundSerializer()
    pool = TerrainPoolSerializer(allow_null=True)
    zones = TerrainZoneSerializer(many=True)
    lines = TerrainLineSerializer(many=True)
    models = TerrainModelSerializer(many=True)
    objects = TerrainObjectSerializer(many=True)
    #: Where the grey figures of the scale stand; empty: spread over the field.
    figures = serializers.ListField(child=_place())


class AiTextSerializer(serializers.Serializer[Any]):
    """A text of the prompts (`apps.illustrations.texts`)."""

    key = serializers.CharField()
    text = serializers.CharField(allow_blank=True)
    #: The collection's own; otherwise the template.
    changed = serializers.BooleanField()


class CardInSerializer(serializers.Serializer[dict[str, Any]]):
    category_id = serializers.IntegerField(required=False, allow_null=True)
    level = serializers.IntegerField(required=False)
    translations = _lang_map(CardTextSerializer())
    answers = AnswerInSerializer(many=True, required=False)
    active = serializers.BooleanField(required=False)
    image_prompt = serializers.CharField(
        max_length=4000, allow_blank=True, required=False, trim_whitespace=False
    )
    #: The backdrop its illustration is drawn on.
    decor = serializers.IntegerField(required=False, allow_null=True)
    markers = MarkerSerializer(many=True, required=False)


class TransitionRequestSerializer(serializers.Serializer[dict[str, Any]]):
    to = serializers.SlugField(max_length=40)


class NameTextSerializer(serializers.Serializer[dict[str, Any]]):
    name = serializers.CharField(max_length=200, required=False, allow_blank=True)
    description = serializers.CharField(
        required=False, allow_blank=True, max_length=5000
    )


class CollectionCreateSerializer(serializers.Serializer[dict[str, Any]]):
    slug = serializers.SlugField(max_length=80)
    code_prefix = serializers.CharField(max_length=10)
    languages = serializers.ListField(
        child=serializers.ChoiceField(LANG_CODES), required=False
    )
    max_level = serializers.IntegerField(required=False, min_value=1, max_value=10)
    #: Superadmin only (another account as owner); others create for themselves.
    owner_email = serializers.EmailField(required=False)
    preset = serializers.ChoiceField(choices=presets.NAMES, required=False)
    #: The slug of an own collection: its illustration settings, not a preset.
    copy_from = serializers.CharField(max_length=80, required=False)
    translations = _lang_map(NameTextSerializer())


class CollectionPatchSerializer(serializers.Serializer[dict[str, Any]]):
    slug = serializers.CharField(required=False, allow_blank=True, max_length=80)
    languages = serializers.ListField(
        child=serializers.CharField(max_length=2), required=False
    )
    max_level = serializers.IntegerField(required=False)
    code_digits = serializers.IntegerField(required=False)
    play_access = serializers.CharField(required=False, max_length=10)
    code_prefix = serializers.CharField(required=False, max_length=10)
    image_guidelines = serializers.CharField(
        required=False, allow_blank=True, max_length=12000, trim_whitespace=False
    )
    image_avoid = serializers.CharField(
        required=False, allow_blank=True, max_length=2000, trim_whitespace=False
    )
    marker_elements = MarkerElementSerializer(many=True, required=False)
    marker_levels = MarkerLevelSerializer(many=True, required=False)
    marker_shapes = MarkerShapeSerializer(many=True, required=False)
    preset = serializers.ChoiceField(choices=presets.NAMES, required=False)
    #: None: back to the preset's.
    terrain = TerrainSerializer(required=False, allow_null=True)
    #: Only the texts to change; null = back to the template.
    ai_texts = serializers.DictField(
        child=serializers.CharField(
            max_length=texts.TEXT_MAX,
            allow_blank=True,
            allow_null=True,
            trim_whitespace=False,
        ),
        required=False,
    )
    translations = _lang_map(NameTextSerializer())


class EmailInSerializer(serializers.Serializer[dict[str, Any]]):
    email = serializers.EmailField()


class LabelTextSerializer(serializers.Serializer[dict[str, Any]]):
    name = serializers.CharField(max_length=120, required=False, allow_blank=True)


class CategoryInSerializer(serializers.Serializer[dict[str, Any]]):
    sort_order = serializers.IntegerField(min_value=0, required=False)
    translations = _lang_map(LabelTextSerializer())


class StatusNameSerializer(serializers.Serializer[dict[str, Any]]):
    name = serializers.CharField(max_length=80, required=False, allow_blank=True)


class StatusInSerializer(serializers.Serializer[dict[str, Any]]):
    key = serializers.SlugField(max_length=40, required=False)
    sort_order = serializers.IntegerField(min_value=0, required=False)
    color = serializers.RegexField(r"^#[0-9A-Fa-f]{6}$", required=False)
    allows_active = serializers.BooleanField(required=False)
    is_initial = serializers.BooleanField(required=False)
    translations = _lang_map(StatusNameSerializer())


class TransitionTextSerializer(serializers.Serializer[dict[str, Any]]):
    label = serializers.CharField(max_length=80, required=False, allow_blank=True)


class TransitionInSerializer(serializers.Serializer[dict[str, Any]]):
    allowed_roles = serializers.ChoiceField(
        ["owner", "owner_moderator"], required=False
    )
    translations = _lang_map(TransitionTextSerializer())

    def get_fields(self) -> dict[str, serializers.Field]:
        # `from` is a Python keyword: declared here, so the schema names it too.
        fields = super().get_fields()
        fields["from"] = serializers.SlugField(max_length=40, required=False)
        fields["to"] = serializers.SlugField(max_length=40, required=False)
        return fields


# --- output ------------------------------------------------------------------


class StatusOutSerializer(serializers.Serializer[Any]):
    key = serializers.CharField()
    name = serializers.SerializerMethodField()
    color = serializers.CharField()
    sort_order = serializers.IntegerField()
    is_initial = serializers.BooleanField()
    allows_active = serializers.BooleanField()

    def get_name(self, obj: Any) -> dict[str, str]:
        return translated(obj, "name")


class StatusBriefSerializer(serializers.Serializer[Any]):
    key = serializers.CharField()
    name = serializers.SerializerMethodField()
    color = serializers.CharField()
    allows_active = serializers.BooleanField()

    def get_name(self, obj: Any) -> dict[str, str]:
        return translated(obj, "name")


class TransitionOutSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    to = serializers.CharField(source="to_status.key")
    allowed_roles = serializers.CharField()
    label = serializers.SerializerMethodField()

    def get_fields(self) -> dict[str, serializers.Field]:
        fields = super().get_fields()
        fields["from"] = serializers.CharField(source="from_status.key")
        return fields

    def get_label(self, obj: Any) -> dict[str, str]:
        return translated(obj, "label")


class CategoryOutSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    sort_order = serializers.IntegerField()
    name = serializers.SerializerMethodField()

    def get_name(self, obj: Any) -> dict[str, str]:
        return translated(obj, "name")


def _file_url(request: Any, file: Any) -> str | None:
    if not file:
        return None
    return request.build_absolute_uri(file.url) if request else file.url


class MemberOutSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    email = serializers.EmailField(source="user.email")
    first_name = serializers.CharField(source="user.first_name")
    last_name = serializers.CharField(source="user.last_name")
    role = serializers.CharField()
    created_at = serializers.DateTimeField()


class TransferBriefSerializer(serializers.Serializer[Any]):
    to_email = serializers.EmailField()
    created_at = serializers.DateTimeField()


class CollectionOutSerializer(serializers.Serializer[Any]):
    slug = serializers.SlugField()
    code_prefix = serializers.CharField()
    languages = serializers.ListField(child=serializers.CharField())
    max_level = serializers.IntegerField()
    code_digits = serializers.IntegerField()
    #: closed / account / public: who may play the published cards.
    play_access = serializers.CharField()
    #: Last card number given; the next card gets last_number + 1.
    last_number = serializers.IntegerField()
    image_guidelines = serializers.CharField()
    image_avoid = serializers.CharField()
    marker_elements = serializers.SerializerMethodField()
    marker_shapes = serializers.SerializerMethodField()
    marker_levels = serializers.SerializerMethodField()
    preset = serializers.CharField()
    ai_texts = serializers.SerializerMethodField()
    terrain = serializers.SerializerMethodField()
    #: Reference plan sent with every illustration.
    image_plan_url = serializers.SerializerMethodField()
    name = serializers.SerializerMethodField()
    description = serializers.SerializerMethodField()
    role = serializers.SerializerMethodField()
    pending_transfer = serializers.SerializerMethodField()

    @extend_schema_field(MarkerElementSerializer(many=True))
    def get_marker_elements(self, obj: Any) -> list[dict[str, Any]]:
        return markers.elements_of(obj)

    @extend_schema_field(AiTextSerializer(many=True))
    def get_ai_texts(self, obj: Any) -> list[dict[str, Any]]:
        return texts.all_of(obj)

    @extend_schema_field(TerrainSerializer)
    def get_terrain(self, obj: Any) -> dict[str, Any]:
        return terrain.of(obj)

    @extend_schema_field(MarkerLevelSerializer(many=True))
    def get_marker_levels(self, obj: Any) -> list[dict[str, Any]]:
        return markers.levels_of(obj)

    @extend_schema_field(MarkerShapeSerializer(many=True))
    def get_marker_shapes(self, obj: Any) -> list[dict[str, Any]]:
        return markers.shapes_of(obj)

    def get_image_plan_url(self, obj: Any) -> str | None:
        return _file_url(self.context.get("request"), obj.image_plan)

    def get_name(self, obj: Any) -> dict[str, str]:
        return translated(obj, "name")

    def get_description(self, obj: Any) -> dict[str, str]:
        return translated(obj, "description")

    def get_role(self, obj: Any) -> str:
        return self.context.get("roles", {}).get(obj.pk, "owner")

    @extend_schema_field(TransferBriefSerializer(allow_null=True))
    def get_pending_transfer(self, obj: Any) -> dict[str, Any] | None:
        from apps.collections_app.models import OwnershipTransfer

        t = (
            OwnershipTransfer.objects.filter(collection=obj)
            .select_related("to_user")
            .first()
        )
        return {"to_email": t.to_user.email, "created_at": t.created_at} if t else None


def _image_url(request: Any, card: Any) -> str | None:
    return _file_url(request, card.image)


class CardListItemSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    number = serializers.IntegerField()
    code = serializers.CharField()
    category = serializers.IntegerField(source="category_id", allow_null=True)
    level = serializers.IntegerField()
    status = StatusBriefSerializer()
    active = serializers.BooleanField()
    archived = serializers.SerializerMethodField()
    has_image = serializers.SerializerMethodField()
    title = serializers.SerializerMethodField()
    languages_complete = serializers.SerializerMethodField()
    correct_answers = serializers.SerializerMethodField()
    #: Verdict of the latest reference check (ok / doubt / error), None if never.
    check = serializers.CharField(
        source="check_verdict", allow_null=True, read_only=True, default=None
    )
    #: Where its illustration stands (`base.illustration_state`).
    illustration = serializers.ChoiceField(
        choices=["todo", "review", "done"], read_only=True
    )
    decor = serializers.IntegerField(source="decor_id", allow_null=True)
    #: Mistakes reported by players, not handled yet.
    open_reports = serializers.IntegerField(read_only=True)
    #: A small version of the image.
    thumb_url = serializers.SerializerMethodField()
    updated_at = serializers.DateTimeField()

    def get_thumb_url(self, obj: Any) -> str | None:
        url = thumbs.url(obj.image.name or "")
        return self.context["request"].build_absolute_uri(url) if url else None

    def get_archived(self, obj: Any) -> bool:
        return obj.archived_at is not None

    def get_has_image(self, obj: Any) -> bool:
        return bool(obj.image)

    def get_title(self, obj: Any) -> dict[str, str]:
        return translated(obj, "title")

    def get_languages_complete(self, obj: Any) -> dict[str, bool]:
        missing = set(obj.missing_languages())
        return {lang: lang not in missing for lang in obj.collection.languages}

    def get_correct_answers(self, obj: Any) -> int:
        return obj.correct_answer_count()


class BulkTransitionRequestSerializer(serializers.Serializer[dict[str, Any]]):
    codes = serializers.ListField(
        child=serializers.CharField(max_length=20), min_length=1, max_length=500
    )
    to = serializers.CharField()


class BulkActiveRequestSerializer(serializers.Serializer[dict[str, Any]]):
    codes = serializers.ListField(
        child=serializers.CharField(max_length=20), min_length=1, max_length=500
    )
    active = serializers.BooleanField()


class BulkRefusedSerializer(serializers.Serializer[dict[str, Any]]):
    code = serializers.CharField()
    error = serializers.CharField()


class BulkTransitionResponseSerializer(serializers.Serializer[dict[str, Any]]):
    moved = serializers.ListField(child=serializers.CharField())
    refused = BulkRefusedSerializer(many=True)


class AnswerOutSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    is_correct = serializers.BooleanField()
    sort_order = serializers.IntegerField()
    translations = serializers.SerializerMethodField()

    def get_translations(self, obj: Any) -> dict[str, dict[str, str]]:
        return {t.language_code: {"text": t.text} for t in obj.translations.all()}


class CheckIssueSerializer(serializers.Serializer[Any]):
    language = serializers.CharField()
    field = serializers.CharField()
    article = serializers.CharField()
    problem = serializers.CharField()


class CardCheckSerializer(serializers.Serializer[Any]):
    at = serializers.DateTimeField()
    verdict = serializers.CharField()
    issues = CheckIssueSerializer(many=True)
    moved_to_draft = serializers.BooleanField()
    by = serializers.EmailField(source="run.created_by.email")


class CardReportSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    comment = serializers.CharField()
    created_at = serializers.DateTimeField()


class ReportsHandledRequestSerializer(serializers.Serializer[dict[str, Any]]):
    ids = serializers.ListField(
        child=serializers.IntegerField(), min_length=1, max_length=100
    )


class CardDetailSerializer(CardListItemSerializer):
    #: The reports not handled yet; who wrote them is never shown.
    reports = serializers.SerializerMethodField()
    image_prompt = serializers.CharField()
    markers = MarkerSerializer(many=True)
    last_check = serializers.SerializerMethodField()
    translations = serializers.SerializerMethodField()
    answers = AnswerOutSerializer(many=True)
    image_url = serializers.SerializerMethodField()
    available_transitions = serializers.SerializerMethodField()
    created_at = serializers.DateTimeField()
    created_by = serializers.EmailField(
        source="created_by.email", allow_null=True, default=None
    )
    updated_by = serializers.EmailField(
        source="updated_by.email", allow_null=True, default=None
    )

    @extend_schema_field(CardReportSerializer(many=True))
    def get_reports(self, obj: Any) -> Any:
        waiting = obj.reports.filter(handled_at__isnull=True)
        return CardReportSerializer(waiting, many=True).data

    @extend_schema_field(CardCheckSerializer(allow_null=True))
    def get_last_check(self, obj: Any) -> dict[str, Any] | None:
        # An `error` (Claude unreachable) does not replace the last real verdict.
        check = (
            obj.checks.exclude(verdict="error")
            .select_related("run__created_by")
            .order_by("-at", "-pk")
            .first()
        )
        return CardCheckSerializer(check).data if check else None

    def get_translations(self, obj: Any) -> dict[str, dict[str, str]]:
        return {
            t.language_code: {
                "title": t.title,
                "content": t.content,
                "explanation": t.explanation,
            }
            for t in obj.translations.all()
        }

    def get_image_url(self, obj: Any) -> str | None:
        return _image_url(self.context.get("request"), obj)

    def get_available_transitions(self, obj: Any) -> list[dict[str, Any]]:
        from apps.collections_app.workflow import allowed_transitions

        user = self.context["request"].user
        return (
            [
                {"id": t.pk, "to": t.to_status.key, "label": translated(t, "label")}
                for t in allowed_transitions(user, obj)
            ]
            if obj.archived_at is None
            else []
        )


class ChangeLogOutSerializer(serializers.Serializer[Any]):
    id = serializers.IntegerField()
    at = serializers.DateTimeField()
    actor_email = serializers.EmailField(source="actor.email")
    flashcard_id = serializers.IntegerField(allow_null=True)
    flashcard_code = serializers.CharField()
    object_type = serializers.CharField()
    object_id = serializers.IntegerField()
    action = serializers.CharField()
    language = serializers.CharField()
    field = serializers.CharField()
    before = serializers.JSONField(allow_null=True)
    after = serializers.JSONField(allow_null=True)
    request_id = serializers.UUIDField()


class TransferOutSerializer(serializers.Serializer[Any]):
    collection = serializers.SlugField(source="collection.slug")
    collection_name = serializers.SerializerMethodField()
    from_email = serializers.EmailField(source="from_user.email")
    to_email = serializers.EmailField(source="to_user.email")
    created_at = serializers.DateTimeField()

    def get_collection_name(self, obj: Any) -> dict[str, str]:
        return translated(obj.collection, "name")


class TransferProposeSerializer(serializers.Serializer[dict[str, Any]]):
    member_id = serializers.IntegerField()
