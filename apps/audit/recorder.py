"""Collects the change-log rows of one write and inserts them together."""

from __future__ import annotations

import uuid
from typing import Any

from django.db.models.fields.files import FieldFile

from apps.audit.models import ChangeLog


def to_json(value: Any) -> Any:
    """JSON-safe snapshot of a field value (files → storage name, models → pk)."""
    if isinstance(value, FieldFile):
        return value.name or None
    if hasattr(value, "_meta") and hasattr(value, "pk"):
        return value.pk
    if isinstance(value, (list, tuple)):
        return [to_json(v) for v in value]
    if isinstance(value, dict):
        return {str(k): to_json(v) for k, v in value.items()}
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


class ChangeRecorder:
    """One per service call: every row shares `request_id`. Call `flush()`
    inside the same transaction as the change it describes."""

    def __init__(self, actor: Any, collection: Any) -> None:
        self.actor = actor
        self.collection = collection
        self.request_id = uuid.uuid4()
        self._rows: list[ChangeLog] = []

    def _add(
        self,
        obj: Any,
        *,
        object_type: str,
        action: str,
        flashcard: Any = None,
        language: str = "",
        field: str = "",
        before: Any = None,
        after: Any = None,
    ) -> None:
        self._rows.append(
            ChangeLog(
                actor=self.actor,
                collection=self.collection,
                flashcard_id=getattr(flashcard, "pk", None),
                flashcard_code=getattr(flashcard, "code", "") or "",
                object_type=object_type,
                object_id=obj.pk,
                action=action,
                language=language,
                field=field,
                before=to_json(before),
                after=to_json(after),
                request_id=self.request_id,
            )
        )

    def field(
        self,
        obj: Any,
        field: str,
        before: Any,
        after: Any,
        *,
        object_type: str,
        language: str = "",
        flashcard: Any = None,
    ) -> bool:
        """Record a changed field; returns False (nothing recorded) when equal."""
        if to_json(before) == to_json(after):
            return False
        self._add(
            obj,
            object_type=object_type,
            action="update",
            flashcard=flashcard,
            language=language,
            field=field,
            before=before,
            after=after,
        )
        return True

    def created(
        self,
        obj: Any,
        snapshot: dict[str, Any],
        *,
        object_type: str,
        flashcard: Any = None,
    ) -> None:
        self._add(
            obj,
            object_type=object_type,
            action="create",
            flashcard=flashcard,
            after=snapshot,
        )

    def action(
        self,
        obj: Any,
        action: str,
        *,
        object_type: str,
        flashcard: Any = None,
        before: Any = None,
    ) -> None:
        self._add(
            obj,
            object_type=object_type,
            action=action,
            flashcard=flashcard,
            before=before,
        )

    @property
    def rows(self) -> list[ChangeLog]:
        return list(self._rows)

    def flush(self) -> None:
        if self._rows:
            ChangeLog.objects.bulk_create(self._rows)
            self._rows = []
