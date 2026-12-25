"""Append-only change log (spec §5).

One row per changed field. Rows are never updated nor deleted: the model and
its queryset refuse it, and on PostgreSQL a trigger refuses any UPDATE or
DELETE on the table (migration 0002). That is also why no column is a
nullable FK with SET_NULL: the database would have to rewrite rows.
"""

from __future__ import annotations

import uuid
from typing import Any

from django.conf import settings
from django.db import models


class ChangeLogImmutable(Exception):
    """Raised on any attempt to modify or delete a change-log row."""


class ChangeLogQuerySet(models.QuerySet["ChangeLog"]):
    def update(self, **kwargs: Any) -> int:
        raise ChangeLogImmutable("The change log is append-only.")

    def delete(self) -> tuple[int, dict[str, int]]:
        raise ChangeLogImmutable("The change log is append-only.")


class ChangeLog(models.Model):
    OBJECT_TYPES = [
        ("flashcard", "flashcard"),
        ("answer", "answer"),
        ("category", "category"),
        ("collection", "collection"),
        ("member", "member"),
        ("status", "status"),
        ("document", "document"),
        ("decor", "decor"),
    ]
    ACTIONS = [
        ("create", "create"),
        ("update", "update"),
        ("archive", "archive"),
        ("restore", "restore"),
        ("delete", "delete"),
    ]

    at = models.DateTimeField(auto_now_add=True, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    collection = models.ForeignKey(
        "collections_app.Collection", on_delete=models.PROTECT, related_name="+"
    )
    #: Card concerned (plain id, not an FK: see the module docstring).
    flashcard_id = models.PositiveBigIntegerField(null=True, blank=True, db_index=True)
    #: Card code at the time of the change, readable even after a code edit.
    flashcard_code = models.CharField(max_length=20, blank=True)
    object_type = models.CharField(max_length=12, choices=OBJECT_TYPES)
    object_id = models.PositiveBigIntegerField()
    action = models.CharField(max_length=8, choices=ACTIONS)
    language = models.CharField(max_length=2, blank=True)
    field = models.CharField(max_length=50, blank=True)
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)
    #: Groups the rows written by one save.
    request_id = models.UUIDField(default=uuid.uuid4, db_index=True)

    objects = ChangeLogQuerySet.as_manager()

    class Meta:
        ordering = ["-at", "-id"]
        indexes = [models.Index(fields=["collection", "-at"], name="changelog_coll_at")]

    def __str__(self) -> str:
        return f"{self.action} {self.object_type}#{self.object_id} {self.field}".strip()

    def save(self, *args: Any, **kwargs: Any) -> None:
        if self.pk is not None:
            raise ChangeLogImmutable("The change log is append-only.")
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        raise ChangeLogImmutable("The change log is append-only.")
