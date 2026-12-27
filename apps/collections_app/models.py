"""Collections, their members and categories (spec §3-4)."""

from __future__ import annotations

import os
import uuid
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.db.models import Q, Value
from parler.models import TranslatableModel, TranslatedFields

DEFAULT_LANGUAGES = ["fr", "nl", "en"]


def _default_languages() -> list[str]:
    return list(DEFAULT_LANGUAGES)


def validate_languages(value: Any) -> None:
    allowed = {code for code, _ in settings.LANGUAGES}
    if (
        not isinstance(value, list)
        or not value
        or len(set(value)) != len(value)
        or any(not isinstance(v, str) or v not in allowed for v in value)
    ):
        raise ValidationError(
            "languages must be a non-empty list of distinct codes among %(allowed)s.",
            params={"allowed": ", ".join(sorted(allowed))},
            code="invalid_languages",
        )


def image_plan_path(instance: Collection, filename: str) -> str:
    """A fresh name per upload: older files stay for the change log."""
    ext = os.path.splitext(filename or "")[1].lower()
    return f"plans/{instance.pk}/{uuid.uuid4().hex}{ext}"


class Collection(TranslatableModel):
    PLAY_CLOSED, PLAY_ACCOUNT, PLAY_PUBLIC = "closed", "account", "public"
    PLAY_ACCESS = [
        (PLAY_CLOSED, "Closed"),
        (PLAY_ACCOUNT, "Players with an account"),
        (PLAY_PUBLIC, "Everyone with the link"),
    ]

    slug = models.SlugField(max_length=80, unique=True)
    code_prefix = models.CharField(
        max_length=10,
        validators=[
            RegexValidator(r"^[A-Z0-9]{1,10}$", "1-10 uppercase letters or digits.")
        ],
    )
    #: Ordered; the first one is the reference language.
    languages = models.JSONField(
        default=_default_languages, validators=[validate_languages]
    )
    max_level = models.PositiveSmallIntegerField(
        default=3, validators=[MinValueValidator(1), MaxValueValidator(10)]
    )
    #: Digits of the card number in a code (`WP-001` = 3, `WP-01` = 2).
    code_digits = models.PositiveSmallIntegerField(
        default=3, validators=[MinValueValidator(1), MaxValueValidator(6)]
    )
    #: Last card number given (`cards.codes.assign_number`); never goes down.
    last_number = models.PositiveIntegerField(default=0)
    #: Illustration guidelines shared by every card (style, framing, anatomy...).
    image_guidelines = models.TextField(blank=True, default="")
    #: What no illustration of the collection may show.
    image_avoid = models.TextField(blank=True, default="")
    #: What the settings below start from (`illustrations.presets`).
    preset = models.CharField(
        max_length=40, default="water-polo", db_default="water-polo"
    )
    #: The prompt texts this collection changed (`illustrations.texts`).
    ai_texts = models.JSONField(
        default=dict, blank=True, db_default=Value({}, models.JSONField())
    )
    #: The terrain once changed (`illustrations.terrain`); None: the preset's.
    terrain = models.JSONField(null=True, blank=True)
    #: What can be placed on a decor (`illustrations.markers`); None: the preset's.
    marker_elements = models.JSONField(null=True, blank=True)
    #: The heights where they stand (`illustrations.shapes`); None: the preset's.
    marker_levels = models.JSONField(null=True, blank=True)
    #: Their outlines (`illustrations.shapes`); None: the preset's.
    marker_shapes = models.JSONField(null=True, blank=True)
    #: Reference plan (JPEG, PNG or WebP) sent to Gemini with every illustration.
    image_plan = models.FileField(upload_to=image_plan_path, blank=True, max_length=200)
    #: Who may play its published cards (`apps.play`).
    play_access = models.CharField(
        max_length=10,
        choices=PLAY_ACCESS,
        default=PLAY_PUBLIC,
        db_default=PLAY_PUBLIC,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    translations = TranslatedFields(
        name=models.CharField(max_length=200),
        description=models.TextField(blank=True),
    )

    class Meta:
        ordering = ["slug"]

    def __str__(self) -> str:
        return self.slug

    @property
    def reference_language(self) -> str:
        return self.languages[0]


class CollectionMember(models.Model):
    OWNER = "owner"
    MODERATOR = "moderator"
    ROLES = [(OWNER, "Owner"), (MODERATOR, "Moderator")]

    collection = models.ForeignKey(
        Collection, on_delete=models.CASCADE, related_name="members"
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="memberships"
    )
    role = models.CharField(max_length=10, choices=ROLES)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["collection", "user"], name="member_unique"
            ),
            models.UniqueConstraint(
                fields=["collection"],
                condition=Q(role="owner"),
                name="one_owner_per_collection",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.user_id}@{self.collection_id} ({self.role})"


class Category(TranslatableModel):
    collection = models.ForeignKey(
        Collection, on_delete=models.CASCADE, related_name="categories"
    )
    sort_order = models.PositiveIntegerField(default=0)
    translations = TranslatedFields(name=models.CharField(max_length=120))

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self) -> str:
        return (
            self.safe_translation_getter("name", any_language=True)
            or f"Category#{self.pk}"
        )


class CardStatus(TranslatableModel):
    """A workflow status of a collection (spec §4bis)."""

    collection = models.ForeignKey(
        Collection, on_delete=models.CASCADE, related_name="statuses"
    )
    key = models.SlugField(max_length=40)
    sort_order = models.PositiveIntegerField(default=0)
    color = models.CharField(
        max_length=7,
        default="#64748B",
        validators=[RegexValidator(r"^#[0-9A-Fa-f]{6}$", "A #RRGGBB colour.")],
    )
    #: New cards start here; exactly one per collection.
    is_initial = models.BooleanField(default=False)
    #: A card in this status may be active (it then needs a correct answer).
    allows_active = models.BooleanField(default=False)
    translations = TranslatedFields(name=models.CharField(max_length=80))

    class Meta:
        ordering = ["sort_order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["collection", "key"], name="status_key_unique"
            ),
            models.UniqueConstraint(
                fields=["collection"],
                condition=Q(is_initial=True),
                name="one_initial_status_per_collection",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.collection_id}:{self.key}"


class StatusTransition(TranslatableModel):
    """A permitted move between two statuses, and who may make it."""

    OWNER = "owner"
    OWNER_MODERATOR = "owner_moderator"
    ROLES = [(OWNER, "Owner only"), (OWNER_MODERATOR, "Owner and moderators")]

    collection = models.ForeignKey(
        Collection, on_delete=models.CASCADE, related_name="transitions"
    )
    from_status = models.ForeignKey(
        CardStatus, on_delete=models.CASCADE, related_name="+"
    )
    to_status = models.ForeignKey(
        CardStatus, on_delete=models.CASCADE, related_name="+"
    )
    allowed_roles = models.CharField(
        max_length=16, choices=ROLES, default=OWNER_MODERATOR
    )
    #: Button text; blank = the target status name.
    translations = TranslatedFields(label=models.CharField(max_length=80, blank=True))

    class Meta:
        ordering = ["from_status__sort_order", "to_status__sort_order", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["from_status", "to_status"], name="transition_unique"
            ),
            models.CheckConstraint(
                condition=~Q(from_status=models.F("to_status")),
                name="transition_distinct_statuses",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.from_status_id}->{self.to_status_id}"


class OwnershipTransfer(models.Model):
    """The owner's pending offer to hand the collection over to a moderator."""

    collection = models.OneToOneField(
        Collection, on_delete=models.CASCADE, related_name="pending_transfer"
    )
    from_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+"
    )
    to_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="incoming_transfers",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"{self.collection_id}: {self.from_user_id} -> {self.to_user_id}"
