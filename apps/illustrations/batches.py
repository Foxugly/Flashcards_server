"""Draw several cards' illustrations in the background, one owner's click.

Each card goes through what « Générer » does for one: Claude reads the scene, a
contradiction holds the card (nothing is paid to Gemini), else Gemini draws. The
images wait in the galleries: no card changes. Two threads share a batch; they die
with the worker (deploy), and a silent batch is marked failed.
"""

from __future__ import annotations

import logging
from typing import Any

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import APIException

from apps.cards.models import Flashcard
from apps.collections_app.errors import ServiceError, forbidden
from apps.collections_app.models import Collection
from apps.collections_app.permissions import is_owner
from apps.illustrations import jobs, services
from apps.illustrations.models import CardImage, ImageBatch, ImageBatchItem
from apps.references.jobs import refresh_connection, spawn

LOGGER = logging.getLogger(__name__)

CARDS_MAX = 100
#: Below `jobs.MAX_RUNNING`: room is left for an image asked by hand.
WORKERS = 2
#: As many failures in a row: the service is down or refuses, stop there.
FAILURES_MAX = 3


def _require_owner(actor: Any, collection: Collection) -> None:
    if not is_owner(actor, collection):
        raise forbidden("Only the collection owner can do this.")


def mark_stale(collection: Collection) -> None:
    now = timezone.now()
    ImageBatch.objects.filter(
        collection=collection,
        state=ImageBatch.RUNNING,
        heartbeat__lt=now - jobs.STALE_AFTER,
    ).update(state=ImageBatch.FAILED, finished_at=now)


@transaction.atomic
def start(collection: Collection, actor: Any, codes: list[str]) -> ImageBatch:
    _require_owner(actor, collection)
    if not settings.GEMINI_API_KEY:
        raise ServiceError(
            "image_ai_not_configured", "The image service is not configured.", 503
        )
    Collection.objects.select_for_update().get(pk=collection.pk)
    mark_stale(collection)
    if collection.image_batches.filter(state=ImageBatch.RUNNING).exists():
        raise ServiceError("batch_running", "A batch is already on its way.", 409)
    cards = collection.cards.filter(archived_at__isnull=True, code__in=codes)
    ids = list(cards.order_by("number").values_list("pk", flat=True))
    if not ids:
        raise ServiceError("batch_empty", "No card to illustrate.")
    batch = ImageBatch.objects.create(collection=collection, created_by=actor)
    ImageBatchItem.objects.bulk_create(
        ImageBatchItem(batch=batch, card_id=pk) for pk in ids
    )
    pk = batch.pk

    def go() -> None:
        for _ in range(min(WORKERS, len(ids))):
            spawn("flashcards-batch", lambda: _work(pk))

    transaction.on_commit(go)
    return batch


@transaction.atomic
def stop(collection: Collection, actor: Any) -> None:
    """The images being drawn are finished; the cards still waiting are left."""
    _require_owner(actor, collection)
    collection.image_batches.filter(state=ImageBatch.RUNNING).update(
        state=ImageBatch.STOPPED, finished_at=timezone.now()
    )


# --- the threads -------------------------------------------------------------


def _work(batch_id: int) -> None:
    while (item := _claim(batch_id)) is not None:
        try:
            outcome = _draw(item)
        except ServiceError as exc:
            outcome = {"state": ImageBatchItem.FAILED, "error": exc.code}
        except Exception:  # noqa: BLE001 - one card must not stop the others
            LOGGER.exception("Batch %s, card %s failed", batch_id, item.card_id)
            outcome = {
                "state": ImageBatchItem.FAILED,
                "error": "image_ai_unavailable",
            }
        refresh_connection()
        _record(item, outcome)


@transaction.atomic
def _claim(batch_id: int) -> ImageBatchItem | None:
    """The next card, for one thread only; the last thread out closes the batch."""
    batch = ImageBatch.objects.select_for_update().get(pk=batch_id)
    if batch.state != ImageBatch.RUNNING:
        return None
    item = batch.items.filter(state=ImageBatchItem.WAITING).first()
    now = timezone.now()
    if item is None:
        if not batch.items.filter(state=ImageBatchItem.RUNNING).exists():
            batch.state, batch.finished_at = ImageBatch.DONE, now
            batch.save()
        return None
    batch.heartbeat = now
    batch.save()
    item.state = ImageBatchItem.RUNNING
    item.save()
    return item


def _draw(item: ImageBatchItem) -> dict[str, Any]:
    actor = item.batch.created_by
    card = Flashcard.objects.select_related("collection", "decor__current").get(
        pk=item.card_id
    )
    services.prepared(card, actor)  # refused before Claude is paid
    if card.image_prompt.strip():
        problems = _objections(card, actor)
        if problems:
            return {"state": ImageBatchItem.HELD, "problems": problems}
        refresh_connection()
    if not ImageBatch.objects.filter(
        pk=item.batch_id, state=ImageBatch.RUNNING
    ).exists():
        return {"state": ImageBatchItem.WAITING}  # stopped meanwhile
    row = services.draw_now(card, actor)
    if row.state == CardImage.READY:
        return {"state": ImageBatchItem.DONE}
    return {"state": ImageBatchItem.FAILED, "error": row.error}


def _objections(card: Flashcard, actor: Any) -> list[str]:
    try:
        return services.check_scene(
            card, actor, scene=card.image_prompt, decor_id=card.decor_id
        )["problems"]
    except APIException as exc:
        # As in the editor: a check that cannot run stops nothing.
        LOGGER.warning("Scene of card %s not checked: %s", card.pk, exc)
        return []


@transaction.atomic
def _record(item: ImageBatchItem, outcome: dict[str, Any]) -> None:
    batch = ImageBatch.objects.select_for_update().get(pk=item.batch_id)
    now = timezone.now()
    ImageBatchItem.objects.filter(pk=item.pk).update(finished_at=now, **outcome)
    batch.heartbeat = now
    if batch.state == ImageBatch.RUNNING and _down(batch):
        batch.state, batch.finished_at = ImageBatch.FAILED, now
    batch.save()


def _down(batch: ImageBatch) -> bool:
    """The last cards all failed because of the image service."""
    last = batch.items.exclude(
        state__in=[ImageBatchItem.WAITING, ImageBatchItem.RUNNING]
    ).order_by("-finished_at", "-pk")[:FAILURES_MAX]
    return len(last) == FAILURES_MAX and all(
        i.state == ImageBatchItem.FAILED and i.error.startswith("image_ai_")
        for i in last
    )
