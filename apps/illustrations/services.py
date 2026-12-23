"""Generate, retouch and adapt a card's illustration, on demand.

A generation is a `running` row created in the request, finished by a background
thread. The card itself never changes here: `cards.services.use_image` does that.
"""

from __future__ import annotations

import json
import logging
import mimetypes
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from apps.ai import gemini
from apps.ai.client import call_json
from apps.ai.models import AIUsage
from apps.ai.usage import recorder
from apps.cards.images import clean_generated
from apps.cards.models import Flashcard
from apps.cards.services import IMAGE_PROMPT_MAX
from apps.collections_app.errors import ServiceError, forbidden
from apps.collections_app.models import Collection
from apps.collections_app.permissions import can_edit
from apps.illustrations import prompts
from apps.illustrations.models import CardImage
from apps.references.jobs import refresh_connection, spawn

LOGGER = logging.getLogger(__name__)

#: Longer than two calls at their timeout: past it, the worker died (deploy).
STALE_AFTER = timedelta(minutes=10)
MAX_RUNNING = 4

SCENE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"scene": {"type": "string"}},
    "required": ["scene"],
    "additionalProperties": False,
}


def mark_stale(collection: Collection) -> None:
    CardImage.objects.filter(
        card__collection=collection,
        state=CardImage.RUNNING,
        created_at__lt=timezone.now() - STALE_AFTER,
    ).update(state=CardImage.FAILED, error="interrupted", finished_at=timezone.now())


def _require_open(card: Flashcard, actor: Any) -> None:
    if not can_edit(actor, card.collection):
        raise forbidden()
    if card.archived_at is not None:
        raise ServiceError("card_archived", "This card is archived.")


def start_generation(card: Flashcard, actor: Any) -> CardImage:
    """An image of the card's saved scene."""
    _require_open(card, actor)
    scene = card.image_prompt
    if not scene.strip():
        raise ServiceError("image_scene_missing", "Describe the scene first.")
    return _start(
        CardImage(
            card=card,
            origin=CardImage.GENERATED,
            scene=scene,
            prompt=prompts.generation(card.collection, scene),
            created_by=actor,
        )
    )


def start_retouch(image: CardImage, actor: Any, *, instruction: str) -> CardImage:
    """The same image with one change; the original stays."""
    card = image.card
    _require_open(card, actor)
    if not can_retouch(image):
        raise ServiceError(
            "image_not_retouchable", "Only a finished JPEG, PNG or WebP image."
        )
    return _start(
        CardImage(
            card=card,
            origin=CardImage.RETOUCHED,
            parent=image,
            scene=image.scene,
            instruction=instruction,
            prompt=prompts.retouch(card.collection, instruction),
            created_by=actor,
        )
    )


def can_retouch(image: CardImage) -> bool:
    """Gemini does not read SVG."""
    return image.state == CardImage.READY and bool(image.file) and not image.is_svg


@transaction.atomic
def _start(row: CardImage) -> CardImage:
    if not settings.GEMINI_API_KEY:
        raise ServiceError(
            "image_ai_not_configured", "The image service is not configured.", 503
        )
    collection = row.card.collection
    # One start at a time per collection: a double click must not bill twice.
    Collection.objects.select_for_update().get(pk=collection.pk)
    mark_stale(collection)
    running = CardImage.objects.filter(
        card__collection=collection, state=CardImage.RUNNING
    )
    if running.filter(card=row.card).exists() or running.count() >= MAX_RUNNING:
        raise ServiceError("image_running", "An image is already on its way.", 409)
    row.state = CardImage.RUNNING
    row.model = settings.GEMINI_IMAGE_MODEL
    row.save()
    pk = row.pk
    transaction.on_commit(lambda: spawn("flashcards-image", lambda: _run(pk)))
    return row


def _run(pk: int) -> None:
    row = CardImage.objects.select_related("card__collection", "parent").get(pk=pk)
    try:
        _generate(row)
    except gemini.GeminiError as exc:
        refresh_connection()
        if exc.usage is not None:
            _bill(row, exc.usage, "refused")
        _fail(row, exc.code)
    except Exception:  # noqa: BLE001 - whatever happens, never a row stuck running
        LOGGER.exception("Card image %s failed", pk)
        refresh_connection()
        _fail(row, "image_ai_unavailable")


def _generate(row: CardImage) -> None:
    source = _attachment(row.parent.file) if row.parent is not None else None
    plan = _attachment(row.card.collection.image_plan)
    result = gemini.generate(row.prompt, image=source, plan=plan)
    # The call may last minutes: the database may have dropped the connection.
    refresh_connection()
    _bill(row, result, "ok")
    try:
        content = clean_generated(result.data)
    except ServiceError as exc:
        LOGGER.warning("Gemini returned an unusable image: %s", exc.detail)
        raise gemini.GeminiError("image_ai_refused") from exc
    # Written even if the row was marked stale meanwhile: the image is paid.
    row.file.save(content.name, content, save=False)
    row.state, row.error, row.model = CardImage.READY, "", result.model[:80]
    row.finished_at = timezone.now()
    row.save(update_fields=["file", "state", "error", "model", "finished_at"])


def _attachment(file: Any) -> tuple[bytes, str] | None:
    if not file:
        return None
    with file.open("rb") as f:
        return f.read(), mimetypes.guess_type(file.name)[0] or "image/jpeg"


def _bill(row: CardImage, usage: gemini.GeminiImage, outcome: str) -> None:
    retouched = row.origin == CardImage.RETOUCHED
    AIUsage.objects.create(
        user=row.created_by,
        collection=row.card.collection,
        kind="retouch_image" if retouched else "generate_image",
        model=usage.model[:80],
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        outcome=outcome,
    )


def _fail(row: CardImage, code: str) -> None:
    CardImage.objects.filter(pk=row.pk).update(
        state=CardImage.FAILED, error=code, finished_at=timezone.now()
    )


def adapt_scene(card: Flashcard, actor: Any, *, scene: str, instruction: str) -> str:
    """The scene rewritten by Claude as the instruction asks; nothing is saved."""
    _require_open(card, actor)
    collection = card.collection
    lang = collection.reference_language
    data = {
        "scene": scene,
        "instruction": instruction,
        "card": {
            "title": card.title_in(lang),
            "content": card.safe_translation_getter("content", language_code=lang)
            or "",
            "explanation": card.safe_translation_getter(
                "explanation", language_code=lang
            )
            or "",
        },
    }

    def usable(answer: dict[str, Any]) -> bool:
        text = answer.get("scene")
        return isinstance(text, str) and 0 < len(text.strip()) <= IMAGE_PROMPT_MAX

    answer = call_json(
        system=prompts.adapt_system(collection),
        user=json.dumps(data, ensure_ascii=False),
        schema=SCENE_SCHEMA,
        max_tokens=8000,
        record=recorder(actor, collection, "adapt_scene"),
        check=usable,
    )
    return answer["scene"].strip()
