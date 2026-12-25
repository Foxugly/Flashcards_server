"""What the background jobs of cards and backdrops share: limits, bills, outcomes."""

from __future__ import annotations

import logging
import mimetypes
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.utils import timezone

from apps.ai import gemini
from apps.ai.models import AIUsage
from apps.collections_app.errors import ServiceError
from apps.collections_app.models import Collection
from apps.illustrations.models import CardImage, DecorImage
from apps.references.jobs import refresh_connection

LOGGER = logging.getLogger(__name__)

#: Longer than two drawings and their checks: past it, the worker died (deploy).
STALE_AFTER = timedelta(minutes=20)
MAX_RUNNING = 4


def _rows(collection: Collection) -> list[Any]:
    return [
        CardImage.objects.filter(card__collection=collection, state=CardImage.RUNNING),
        DecorImage.objects.filter(
            decor__collection=collection, state=DecorImage.RUNNING
        ),
    ]


def mark_stale(collection: Collection) -> None:
    now = timezone.now()
    for rows in _rows(collection):
        rows.filter(created_at__lt=now - STALE_AFTER).update(
            state=CardImage.FAILED, error="interrupted", finished_at=now
        )


def already_running() -> ServiceError:
    return ServiceError("image_running", "An image is already on its way.", 409)


def require_room(collection: Collection) -> None:
    """Inside a transaction. One start at a time per collection: a double click must
    not bill twice."""
    if not settings.GEMINI_API_KEY:
        raise ServiceError(
            "image_ai_not_configured", "The image service is not configured.", 503
        )
    Collection.objects.select_for_update().get(pk=collection.pk)
    mark_stale(collection)
    if sum(rows.count() for rows in _rows(collection)) >= MAX_RUNNING:
        raise already_running()


def attachment(file: Any) -> tuple[bytes, str] | None:
    if not file:
        return None
    with file.open("rb") as f:
        return f.read(), mimetypes.guess_type(file.name)[0] or "image/jpeg"


def bill(
    user: Any, collection: Any, usage: gemini.GeminiImage, kind: str, outcome: str
) -> None:
    AIUsage.objects.create(
        user=user,
        collection=collection,
        kind=kind,
        model=usage.model[:80],
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        outcome=outcome,
    )


def cleaned(result: gemini.GeminiImage, clean: Callable[[bytes], Any]) -> Any:
    try:
        return clean(result.data)
    except ServiceError as exc:
        LOGGER.warning("Gemini returned an unusable image: %s", exc.detail)
        raise gemini.GeminiError("image_ai_refused") from exc


def finish(row: Any, content: Any, fields: tuple[str, ...] = ()) -> None:
    """Written even if the row was marked stale meanwhile: the image is paid."""
    row.file.save(content.name, content, save=False)
    row.state, row.error = CardImage.READY, ""
    row.finished_at = timezone.now()
    row.save(update_fields=["file", "state", "error", "model", "finished_at", *fields])


def guarded(row: Any, job: Callable[[], None], *, kind: str) -> None:
    """Run the job; whatever happens, never a row stuck running."""
    try:
        job()
    except gemini.GeminiError as exc:
        refresh_connection()
        if exc.usage is not None:
            owner = row.card if isinstance(row, CardImage) else row.decor
            bill(row.created_by, owner.collection, exc.usage, kind, "refused")
        fail(row, exc.code)
    except Exception:  # noqa: BLE001 - see the docstring
        LOGGER.exception("%s %s failed", type(row).__name__, row.pk)
        refresh_connection()
        fail(row, "image_ai_unavailable")


def fail(row: Any, code: str) -> None:
    type(row).objects.filter(pk=row.pk).update(
        state=CardImage.FAILED, error=code, finished_at=timezone.now()
    )
