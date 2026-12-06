"""Collections, their members and categories (spec §3-4)."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.db.models import Q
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


class Collection(TranslatableModel):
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
    #: Next card number (`cards.codes.next_code`); codes are never reused.
    next_number = models.PositiveIntegerField(default=1)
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
