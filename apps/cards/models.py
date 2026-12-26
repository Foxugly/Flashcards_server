"""Flashcards and their answers (spec §4)."""

from __future__ import annotations

import os
import uuid
from typing import Any

from django.conf import settings
from django.db import models
from django.db.models import Q, Value
from parler.models import TranslatableModel, TranslatedFields

ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".svg"}


def card_image_path(instance: Flashcard, filename: str) -> str:
    """A fresh name per upload: older files stay for the change log."""
    ext = os.path.splitext(filename or "")[1].lower()
    if ext not in ALLOWED_IMAGE_EXTENSIONS:
        ext = ""
    return f"cards/{instance.collection_id}/{uuid.uuid4().hex}{ext}"


class Flashcard(TranslatableModel):
    collection = models.ForeignKey(
        "collections_app.Collection", on_delete=models.PROTECT, related_name="cards"
    )
    #: Unique in the collection, from 1, never reused (`codes.assign_number`).
    number = models.PositiveIntegerField()
    #: `<prefix>-<number padded to code_digits>`, rebuilt by the services when the
    #: collection's prefix or digits change (`codes.rebuild_codes`); used in URLs.
    code = models.CharField(max_length=20)
    category = models.ForeignKey(
        "collections_app.Category",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="cards",
    )
    level = models.PositiveSmallIntegerField(default=1)
    #: FileField, not ImageField: SVG is accepted (checked by `images.clean_image`).
    image = models.FileField(upload_to=card_image_path, blank=True, max_length=200)
    #: SHA-256 of the file an import took the image from ("" otherwise): a re-run
    #: skips an unchanged image and replaces it when the source file changes.
    image_source_sha256 = models.CharField(max_length=64, blank=True, default="")
    #: The scene to illustrate; the collection's guidelines are added around it.
    image_prompt = models.TextField(blank=True, default="")
    #: The backdrop the scene is drawn on.
    decor = models.ForeignKey(
        "illustrations.Decor",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cards",
    )
    #: Who and what is where on the decor (`illustrations.markers`).
    #: `db_default`: the previous release still inserts rows during a deploy.
    markers = models.JSONField(
        default=list, blank=True, db_default=Value([], models.JSONField())
    )
    status = models.ForeignKey(
        "collections_app.CardStatus", on_delete=models.PROTECT, related_name="cards"
    )
    #: Copy of `status.allows_active`, kept in sync by the services, so that the
    #: database itself can refuse an active card in a non-publishable status.
    status_allows_active = models.BooleanField(default=False)
    active = models.BooleanField(default=False)
    archived_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    translations = TranslatedFields(
        title=models.CharField(max_length=250, blank=True),
        content=models.TextField(blank=True),
        #: Why the answer is right (shown after answering, in the player mode).
        explanation=models.TextField(blank=True),
        #: What the referee does (shown with the answer).
    )

    class Meta:
        ordering = ["collection_id", "number"]
        constraints = [
            models.UniqueConstraint(
                fields=["collection", "code"], name="card_code_unique"
            ),
            models.UniqueConstraint(
                fields=["collection", "number"], name="card_number_unique"
            ),
            models.CheckConstraint(
                condition=Q(number__gte=1), name="card_number_min_1"
            ),
            models.CheckConstraint(
                condition=Q(active=False) | Q(status_allows_active=True),
                name="active_requires_publishable_status",
            ),
            models.CheckConstraint(condition=Q(level__gte=1), name="card_level_min_1"),
        ]
        indexes = [
            models.Index(fields=["collection", "status"], name="card_coll_status"),
            models.Index(
                fields=["collection", "archived_at"], name="card_coll_archived"
            ),
        ]

    def __str__(self) -> str:
        return self.code

    def save(self, *args: Any, **kwargs: Any) -> None:
        # On creation the copy follows the status; afterwards only the
        # services change status / allows_active, and they keep it in sync.
        if self._state.adding and self.status_id is not None:
            self.status_allows_active = self.status.allows_active
        super().save(*args, **kwargs)

    def title_in(self, language: str) -> str:
        return self.safe_translation_getter("title", language_code=language) or ""

    def missing_languages(self) -> list[str]:
        """Collection languages without a non-empty title."""
        present = {
            t.language_code for t in self.translations.all() if (t.title or "").strip()
        }
        return [lang for lang in self.collection.languages if lang not in present]

    def correct_answer_count(self) -> int:
        return sum(1 for a in self.answers.all() if a.is_correct)


class Answer(TranslatableModel):
    flashcard = models.ForeignKey(
        Flashcard, on_delete=models.CASCADE, related_name="answers"
    )
    is_correct = models.BooleanField(default=False)
    sort_order = models.PositiveIntegerField(default=0)
    translations = TranslatedFields(text=models.CharField(max_length=500, blank=True))

    class Meta:
        ordering = ["sort_order", "id"]

    def __str__(self) -> str:
        return f"Answer#{self.pk} of {self.flashcard_id}"
