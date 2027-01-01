"""Generate, retouch and adapt a card's illustration, on demand.

A generation is a `running` row created in the request, finished by a background
thread. The card itself never changes here: `cards.services.use_image` does that.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from django.core.files.base import ContentFile
from django.db import transaction

from apps.ai import images
from apps.ai.client import call_json
from apps.ai.image_types import ImageAIError
from apps.ai.usage import recorder
from apps.cards.images import clean_generated
from apps.cards.models import Flashcard
from apps.cards.services import IMAGE_PROMPT_MAX
from apps.collections_app.errors import ServiceError, forbidden
from apps.collections_app.models import Collection
from apps.collections_app.permissions import can_edit
from apps.illustrations import (
    decors,
    field,
    jobs,
    legend,
    markers,
    prompts,
    resize,
    review,
)
from apps.illustrations.models import CardImage, Decor, DecorImage
from apps.references.jobs import refresh_connection, spawn

LOGGER = logging.getLogger(__name__)

SCENE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"scene": {"type": "string"}},
    "required": ["scene"],
    "additionalProperties": False,
}
SCENE_CHECK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "problems": {"type": "array", "items": {"type": "string"}},
        "scene": {"type": "string"},
    },
    "required": ["problems", "scene"],
    "additionalProperties": False,
}


def _require_open(card: Flashcard, actor: Any) -> None:
    if not can_edit(actor, card.collection):
        raise forbidden()
    if card.archived_at is not None:
        raise ServiceError("card_archived", "This card is archived.")


def start_generation(card: Flashcard, actor: Any) -> CardImage:
    """An image of the card's saved scene, on its backdrop when it has one."""
    return _start(prepared(card, actor))


def draw_now(card: Flashcard, actor: Any) -> CardImage:
    """The same, on the caller's thread: the row comes back finished."""
    row = _reserve(prepared(card, actor))
    _run(row.pk)
    row.refresh_from_db()
    return row


def prepared(card: Flashcard, actor: Any) -> CardImage:
    """The row to draw, not saved; refuses what cannot be drawn."""
    _require_open(card, actor)
    scene = card.image_prompt
    decor = card.decor
    # Without a decor there is nowhere to place them.
    placed = card.markers if decor is not None else []
    if not scene.strip() and not placed:
        raise ServiceError("image_scene_missing", "Describe the scene first.")
    if decor is not None and decor.current is None:
        raise ServiceError("decor_not_ready", "This decor has no validated image yet.")
    version = decor.current if decor is not None else None
    if version is not None and placed:
        _check_markers(version, markers.shaped(card.collection, placed))
    return CardImage(
        card=card,
        origin=CardImage.GENERATED,
        scene=scene,
        decor_image=version,
        markers=placed,
        prompt=_scene_prompt(card.collection, version, scene, [], placed),
        created_by=actor,
    )


def _check_markers(version: DecorImage, placed: list[markers.Marker]) -> None:
    """Before the image is paid: every marker is explained and in the picture."""
    view = version.camera()
    if view is None:
        raise ServiceError(
            "markers_need_view", "Markers need a decor drawn from a viewpoint."
        )
    wrong = markers.problems(view, field.SIZE, placed)
    if wrong:
        raise ServiceError(
            "markers_incomplete", f"Not explained or out of frame: {', '.join(wrong)}."
        )


def _scene_prompt(
    collection: Collection,
    version: DecorImage | None,
    scene: str,
    problems: list[str],
    placed: list[markers.Marker],
) -> str:
    if version is None:
        return prompts.generation(collection, scene)
    return prompts.on_decor(
        collection,
        version.text,
        scene,
        problems,
        scaled=version.view is not None,
        markers=markers.legend(markers.shaped(collection, placed)),
        places=legend.words(legend.places(version.camera())),
    )


def start_retouch(image: CardImage, actor: Any, *, instruction: str) -> CardImage:
    """The same image with one change; the original stays."""
    card = image.card
    _require_open(card, actor)
    if not can_retouch(image):
        raise ServiceError(
            "image_not_retouchable", "Only a finished JPEG, PNG or WebP image."
        )
    version = image.decor_image
    return _start(
        CardImage(
            card=card,
            origin=CardImage.RETOUCHED,
            parent=image,
            scene=image.scene,
            instruction=instruction,
            decor_image=version,
            markers=image.markers,
            prompt=prompts.retouch(
                card.collection, instruction, with_plan=version is None
            ),
            created_by=actor,
        )
    )


def can_retouch(image: CardImage) -> bool:
    """Gemini does not read SVG."""
    return image.state == CardImage.READY and bool(image.file) and not image.is_svg


@transaction.atomic
def _start(row: CardImage) -> CardImage:
    pk = _reserve(row).pk
    transaction.on_commit(lambda: spawn("flashcards-image", lambda: _run(pk)))
    return row


@transaction.atomic
def _reserve(row: CardImage) -> CardImage:
    jobs.require_room(row.card.collection)
    if CardImage.objects.filter(card=row.card, state=CardImage.RUNNING).exists():
        raise jobs.already_running()
    row.state = CardImage.RUNNING
    row.model = images.model()
    row.save()
    return row


def _run(pk: int) -> None:
    row = CardImage.objects.select_related(
        "card__collection", "parent", "decor_image", "created_by"
    ).get(pk=pk)
    job = _draw if row.decor_image is None else _draw_on_decor
    jobs.guarded(row, lambda: job(row), kind=_kind(row))


def _kind(row: CardImage) -> str:
    retouched = row.origin == CardImage.RETOUCHED
    return "retouch_image" if retouched else "generate_image"


def _ask(row: CardImage, image: Any, plan: Any) -> tuple[Any, str]:
    """One billed call: the cleaned file and the model's name."""
    result = images.generate(row.prompt, image=image, plan=plan)
    # The call may last minutes: the database may have dropped the connection.
    refresh_connection()
    jobs.bill(row.created_by, row.card.collection, result, _kind(row), "ok")
    return jobs.cleaned(result, clean_generated), result.model[:80]


def _backdrop(version: DecorImage) -> tuple[bytes, str]:
    backdrop = jobs.attachment(version.file)
    if backdrop is None:
        raise ImageAIError("image_ai_refused")
    return backdrop


def sources(row: CardImage) -> tuple[Any, Any]:
    """The images sent with the prompt: the one to change or draw on, and the guide
    or the reference plan."""
    version = row.decor_image
    source = jobs.attachment(row.parent.file) if row.parent is not None else None
    if version is None:
        return source, jobs.attachment(row.card.collection.image_plan)
    if row.parent is not None:
        return source, None
    backdrop = _backdrop(version)
    view = version.camera()
    if row.markers and view is not None:
        placed = markers.shaped(row.card.collection, row.markers)
        return backdrop, markers.attachment(view, backdrop[0], placed)
    return backdrop, decors.scale_image(version)


def _draw(row: CardImage) -> None:
    content, row.model = _ask(row, *sources(row))
    jobs.finish(row, content)


def _draw_on_decor(row: CardImage) -> None:
    """Draw, check, and draw once more when the check finds an error; the better of
    the two is kept, with what is still wrong. A retouch is checked, never redone."""
    version = row.decor_image
    assert version is not None  # noqa: S101 - see `_run`
    if row.parent is not None:
        backdrop = _backdrop(version)
        content, row.model = _ask(row, *sources(row))
        _keep(row, content, _examined(row, content, backdrop[0]))
        return
    backdrop, guide = sources(row)
    content, row.model = _ask(row, backdrop, guide)
    content, verdict = _sized(row, content, backdrop[0])
    faults = review.errors(verdict.problems)
    if faults:
        first = (row.prompt, row.model)
        row.prompt = _scene_prompt(
            row.card.collection, version, row.scene, faults, row.markers
        )
        try:
            again, row.model = _ask(row, backdrop, guide)
        except ImageAIError as exc:
            # The first image is paid and usable: keep it.
            LOGGER.warning("Second try of card image %s: %s", row.pk, exc.code)
            refresh_connection()
            if exc.usage is not None:
                collection = row.card.collection
                jobs.bill(row.created_by, collection, exc.usage, _kind(row), "refused")
            row.prompt, row.model = first
        else:
            again, second = _sized(row, again, backdrop[0])
            # Faults nobody looked for are not absent.
            comparable = second.complete or not verdict.complete
            if comparable and len(review.errors(second.problems)) <= len(faults):
                content, verdict = again, second
            else:
                row.prompt, row.model = first
    _keep(row, content, verdict)


def _sized(row: CardImage, content: Any, backdrop: bytes) -> tuple[Any, review.Verdict]:
    """What is at the markers brought to its true size, then checked."""
    version = row.decor_image
    view = version.camera() if version is not None else None
    lost: list[str] = []
    if row.markers and view is not None:
        placed = markers.shaped(row.card.collection, row.markers)
        try:
            data, lost = resize.true_sizes(view, backdrop, content.read(), placed)
        except Exception:  # noqa: BLE001 - the image is paid: keep it as it is
            LOGGER.exception("Card image %s: sizes not corrected", row.pk)
            data = None
        content.seek(0)
        if data is not None:
            content = ContentFile(data, name=content.name)
    verdict = _examined(row, content, backdrop)
    if lost:
        problem = {
            "kind": "scale",
            "severity": review.ERROR,
            "detail": f"Repères {', '.join(lost)} : absents ou collés à autre chose, "
            "leur taille n'a pas pu être corrigée. Sépare-les nettement.",
        }
        problems = [problem, *verdict.problems]
        verdict = verdict._replace(review=CardImage.DOUBT, problems=problems)
    return content, verdict


def _examined(row: CardImage, content: Any, backdrop: bytes) -> review.Verdict:
    data = content.read()
    content.seek(0)
    out = review.examine(row, data, backdrop)
    refresh_connection()
    return out


def _keep(row: CardImage, content: Any, verdict: review.Verdict) -> None:
    row.review, row.problems = verdict.review, verdict.problems
    jobs.finish(row, content, ("review", "problems", "prompt"))


def check_scene(
    card: Flashcard, actor: Any, *, scene: str, decor_id: int | None
) -> dict[str, Any]:
    """What contradicts the guidelines, the backdrop or the card, and the scene
    corrected; nothing is saved."""
    _require_open(card, actor)
    collection = card.collection
    decor = collection.decors.filter(pk=decor_id).first()
    if decor_id is not None and decor is None:
        raise ServiceError(
            "decor_not_in_collection", "This decor does not belong to the collection."
        )
    data = {
        "scene": scene,
        "decor": (decor.current.text if decor.current else decor.prompt)
        if decor
        else "",
        "card": _card_texts(card),
        **_placed(card, decor),
    }

    def usable(answer: dict[str, Any]) -> bool:
        return 0 < len(answer["scene"].strip()) <= IMAGE_PROMPT_MAX

    answer = call_json(
        system=prompts.scene_check_system(collection),
        user=json.dumps(data, ensure_ascii=False),
        schema=SCENE_CHECK_SCHEMA,
        max_tokens=8000,
        record=recorder(actor, collection, "check_scene"),
        check=usable,
    )
    problems = [p.strip() for p in answer["problems"] if p.strip()]
    return {
        "problems": problems,
        "scene": answer["scene"].strip() if problems else scene,
    }


def _placed(card: Flashcard, decor: Decor | None) -> dict[str, Any]:
    """Who and what is where in the picture."""
    if decor is None:
        return {}
    view = (decor.current or decor).camera()
    out: dict[str, Any] = {}
    if places := legend.words(legend.places(view)):
        out["places"] = places
    if card.markers:
        placed = markers.shaped(card.collection, card.markers)
        out["markers"] = markers.described(view, placed)
    return out


def _card_texts(card: Flashcard) -> dict[str, str]:
    lang = card.collection.reference_language
    return {
        "title": card.title_in(lang),
        "content": card.safe_translation_getter("content", language_code=lang) or "",
        "explanation": card.safe_translation_getter("explanation", language_code=lang)
        or "",
    }


def adapt_scene(card: Flashcard, actor: Any, *, scene: str, instruction: str) -> str:
    """The scene rewritten by Claude as the instruction asks; nothing is saved."""
    _require_open(card, actor)
    collection = card.collection
    data = {
        "scene": scene,
        "instruction": instruction,
        "card": _card_texts(card),
        **_placed(card, card.decor),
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
