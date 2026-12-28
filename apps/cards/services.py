"""Every write on cards (spec §4-5, §4bis).

Each public function runs in one transaction and records its change-log rows
with one `ChangeRecorder`, flushed last: a refused write raises
`ServiceError`, rolls back, and leaves no log row behind.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable
from functools import partial
from typing import Any

from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.audit.recorder import ChangeRecorder
from apps.cards import thumbs
from apps.cards.codes import assign_number, format_code
from apps.cards.images import clean_image
from apps.cards.models import Answer, Flashcard
from apps.collections_app.errors import ServiceError, forbidden
from apps.collections_app.models import (
    CardStatus,
    Category,
    Collection,
    StatusTransition,
)
from apps.collections_app.permissions import can_edit, is_owner
from apps.collections_app.texts import check_languages, texts, write_texts
from apps.collections_app.workflow import can_take, initial_status
from apps.illustrations.markers import parse as parse_markers
from apps.illustrations.markers import shapes_of
from apps.illustrations.models import CardImage, Decor

__all__ = [
    "ServiceError",
    "add_deck_image",
    "archive_card",
    "clear_image",
    "create_card",
    "delete_gallery_image",
    "restore_card",
    "set_image",
    "transition_card",
    "transition_cards",
    "update_card",
    "use_image",
]

CARD_TEXT_FIELDS = ("title", "content", "explanation")
REFERENCE_MAX = 100
IMAGE_PROMPT_MAX = 4000
#: Card codes appear in URLs: keep them path-safe.
CODE_RE = re.compile(r"[A-Za-z0-9._-]{1,20}")


# --- helpers -----------------------------------------------------------------


def _require_editor(actor: Any, collection: Collection) -> None:
    if not can_edit(actor, collection):
        raise forbidden()


def _check_languages(collection: Collection, translations: dict[str, Any]) -> None:
    check_languages(collection.languages, translations)


def _check_level(collection: Collection, level: Any) -> int:
    if (
        not isinstance(level, int)
        or isinstance(level, bool)
        or not (1 <= level <= collection.max_level)
    ):
        raise ServiceError(
            "level_out_of_range",
            f"The level must be between 1 and {collection.max_level}.",
        )
    return level


def _category(collection: Collection, category_id: Any) -> Category | None:
    if category_id is None:
        return None
    category = Category.objects.filter(pk=category_id, collection=collection).first()
    if category is None:
        raise ServiceError(
            "category_not_in_collection",
            "This category does not belong to the collection.",
        )
    return category


def _decor(collection: Collection, decor_id: Any) -> Decor | None:
    if decor_id is None:
        return None
    decor = Decor.objects.filter(pk=decor_id, collection=collection).first()
    if decor is None:
        raise ServiceError(
            "decor_not_in_collection", "This decor does not belong to the collection."
        )
    return decor


def _write_texts(
    obj: Any,
    fields: tuple[str, ...],
    translations: dict[str, Any],
    rec: ChangeRecorder | None,
    *,
    object_type: str,
    card: Flashcard,
) -> None:
    write_texts(obj, fields, translations, rec, object_type=object_type, flashcard=card)


def _check_image_prompt(value: Any) -> str:
    if not isinstance(value, str) or len(value) > IMAGE_PROMPT_MAX:
        raise ServiceError(
            "invalid_image_prompt",
            f"An image prompt is text of {IMAGE_PROMPT_MAX} characters at most.",
        )
    return value


def _check_owner_number(actor: Any, collection: Collection, number: Any) -> int:
    if not is_owner(actor, collection):
        raise forbidden("Only the owner can choose a card number.")
    if not isinstance(number, int) or isinstance(number, bool):
        raise ServiceError("invalid_number", "A card number is an integer.")
    return number


def _answer_snapshot(answer: Answer) -> dict[str, Any]:
    return {
        "is_correct": answer.is_correct,
        "sort_order": answer.sort_order,
        "text": {lang: v["text"] for lang, v in texts(answer, ("text",)).items()},
    }


def _card_snapshot(card: Flashcard) -> dict[str, Any]:
    return {
        "number": card.number,
        "code": card.code,
        "category": card.category_id,
        "level": card.level,
        "image_prompt": card.image_prompt,
        "decor": card.decor_id,
        "markers": card.markers,
        "status": card.status.key,
        "active": card.active,
        "translations": texts(card, CARD_TEXT_FIELDS),
        "answers": [_answer_snapshot(a) for a in card.answers.all()],
    }


def _create_answers(
    card: Flashcard, answers: list[dict[str, Any]], rec: ChangeRecorder | None
) -> None:
    for item in answers:
        _check_languages(card.collection, item.get("translations") or {})
        answer = Answer.objects.create(
            flashcard=card,
            is_correct=bool(item.get("is_correct")),
            sort_order=int(item.get("sort_order") or 0),
        )
        _write_texts(
            answer,
            ("text",),
            item.get("translations") or {},
            None,
            object_type="answer",
            card=card,
        )
        if rec is not None:
            rec.created(
                answer, _answer_snapshot(answer), object_type="answer", flashcard=card
            )


def _sync_answers(
    card: Flashcard, answers: list[dict[str, Any]], rec: ChangeRecorder
) -> None:
    """Full list: items with `id` update, without create; missing ids delete."""
    existing = {a.pk: a for a in card.answers.all()}
    kept: set[int] = set()
    new_items = []
    for item in answers:
        answer_id = item.get("id")
        if answer_id is None:
            new_items.append(item)
            continue
        answer = existing.get(answer_id)
        if answer is None:
            raise ServiceError(
                "answer_not_found", f"Answer {answer_id} is not on this card."
            )
        kept.add(answer_id)
        _check_languages(card.collection, item.get("translations") or {})
        for name in ("is_correct", "sort_order"):
            if name in item:
                value = (
                    bool(item[name]) if name == "is_correct" else int(item[name] or 0)
                )
                rec.field(
                    answer,
                    name,
                    getattr(answer, name),
                    value,
                    object_type="answer",
                    flashcard=card,
                )
                setattr(answer, name, value)
        answer.save()
        _write_texts(
            answer,
            ("text",),
            item.get("translations") or {},
            rec,
            object_type="answer",
            card=card,
        )
    for answer_id, answer in existing.items():
        if answer_id not in kept:
            rec.action(
                answer,
                "delete",
                object_type="answer",
                flashcard=card,
                before=_answer_snapshot(answer),
            )
            answer.delete()
    _create_answers(card, new_items, rec)


def _check_publishable(card: Flashcard) -> None:
    if card.status.allows_active and not card.answers.filter(is_correct=True).exists():
        raise ServiceError(
            "status_needs_correct_answer",
            "A card in this status needs at least one correct answer.",
        )


def _locked(card: Flashcard) -> Flashcard:
    fresh = (
        Flashcard.objects.select_for_update()
        .select_related("collection", "status")
        .get(pk=card.pk)
    )
    if fresh.archived_at is not None:
        raise ServiceError("card_archived", "This card is archived.")
    return fresh


def _refresh_into(card: Flashcard, fresh: Flashcard) -> Flashcard:
    card.refresh_from_db()
    return card


def _add_to_gallery(card: Flashcard, actor: Any, source_sha256: str = "") -> None:
    """The gallery row of the image the card just got (same file, no copy)."""
    CardImage.objects.create(
        card=card,
        file=card.image.name,
        origin=CardImage.DECK if source_sha256 else CardImage.UPLOAD,
        source_sha256=source_sha256,
        created_by=actor,
        finished_at=timezone.now(),
    )


# --- public API --------------------------------------------------------------


@transaction.atomic
def create_card(
    collection: Collection,
    actor: Any,
    *,
    category_id: Any = None,
    level: int = 1,
    translations: dict[str, Any] | None = None,
    answers: list[dict[str, Any]] | None = None,
    number: int | None = None,
    image_prompt: str = "",
    decor: Any = None,
    markers: Any = None,
) -> Flashcard:
    """`number`: owner only (an import keeps its ids); otherwise last_number + 1."""
    _require_editor(actor, collection)
    translations = translations or {}
    _check_languages(collection, translations)
    image_prompt = _check_image_prompt(image_prompt)
    if number is not None:
        number = _check_owner_number(actor, collection, number)
    number = assign_number(collection, number)
    card = Flashcard(
        collection=collection,
        number=number,
        code=format_code(collection, number),
        image_prompt=image_prompt,
        decor=_decor(collection, decor),
        markers=parse_markers(markers or [], shapes_of(collection)),
        category=_category(collection, category_id),
        level=_check_level(collection, level),
        status=initial_status(collection),
        created_by=actor,
        updated_by=actor,
    )
    card.save()
    _write_texts(
        card, CARD_TEXT_FIELDS, translations, None, object_type="flashcard", card=card
    )
    _create_answers(card, answers or [], None)
    _check_publishable(card)
    rec = ChangeRecorder(actor, collection)
    rec.created(card, _card_snapshot(card), object_type="flashcard", flashcard=card)
    rec.flush()
    return card


@transaction.atomic
def clone_card(card: Flashcard, actor: Any) -> Flashcard:
    """A new card (next number, initial status, inactive) with the texts of every
    language, the answers, category, level, illustration prompt and a copy of the
    image. One « create » log row, which names the source card."""
    collection = card.collection
    _require_editor(actor, collection)
    src = Flashcard.objects.select_related("collection").get(pk=card.pk)
    number = assign_number(collection, None)
    clone = Flashcard(
        collection=collection,
        number=number,
        code=format_code(collection, number),
        image_prompt=src.image_prompt,
        decor_id=src.decor_id,
        markers=src.markers,
        category_id=src.category_id,
        level=src.level,
        status=initial_status(collection),
        created_by=actor,
        updated_by=actor,
    )
    if src.image:
        with src.image.open("rb") as f:
            name = os.path.basename(src.image.name)
            clone.image.save(name, ContentFile(f.read(), name=name), save=False)
    clone.save()
    if clone.image:
        _add_to_gallery(clone, actor)
    _write_texts(
        clone,
        CARD_TEXT_FIELDS,
        texts(src, CARD_TEXT_FIELDS),
        None,
        object_type="flashcard",
        card=clone,
    )
    _create_answers(
        clone,
        [
            {
                "is_correct": a.is_correct,
                "sort_order": a.sort_order,
                "translations": texts(a, ("text",)),
            }
            for a in src.answers.order_by("sort_order", "pk")
        ],
        None,
    )
    rec = ChangeRecorder(actor, collection)
    snapshot = {
        **_card_snapshot(clone),
        "image": clone.image.name or None,
        "cloned_from": src.code,
    }
    rec.created(clone, snapshot, object_type="flashcard", flashcard=clone)
    rec.flush()
    return clone


@transaction.atomic
def update_card(card: Flashcard, actor: Any, *, data: dict[str, Any]) -> Flashcard:
    collection = card.collection
    _require_editor(actor, collection)
    fresh = _locked(card)
    rec = ChangeRecorder(actor, collection)
    if "category_id" in data:
        category = _category(collection, data["category_id"])
        rec.field(
            fresh,
            "category",
            fresh.category_id,
            getattr(category, "pk", None),
            object_type="flashcard",
            flashcard=fresh,
        )
        fresh.category = category
    if "image_prompt" in data:
        image_prompt = _check_image_prompt(data["image_prompt"])
        rec.field(
            fresh,
            "image_prompt",
            fresh.image_prompt,
            image_prompt,
            object_type="flashcard",
            flashcard=fresh,
        )
        fresh.image_prompt = image_prompt
    if "decor" in data:
        decor = _decor(collection, data["decor"])
        rec.field(
            fresh,
            "decor",
            fresh.decor_id,
            getattr(decor, "pk", None),
            object_type="flashcard",
            flashcard=fresh,
        )
        fresh.decor = decor
    if "markers" in data:
        markers = parse_markers(data["markers"], shapes_of(collection))
        rec.field(
            fresh,
            "markers",
            fresh.markers,
            markers,
            object_type="flashcard",
            flashcard=fresh,
        )
        fresh.markers = markers
    if "level" in data:
        level = _check_level(collection, data["level"])
        rec.field(
            fresh, "level", fresh.level, level, object_type="flashcard", flashcard=fresh
        )
        fresh.level = level
    if "translations" in data:
        _check_languages(collection, data["translations"] or {})
        _write_texts(
            fresh,
            CARD_TEXT_FIELDS,
            data["translations"] or {},
            rec,
            object_type="flashcard",
            card=fresh,
        )
    if "answers" in data:
        _sync_answers(fresh, data["answers"] or [], rec)
    if "active" in data:
        active = bool(data["active"])
        if active and not fresh.status_allows_active:
            raise ServiceError(
                "card_not_publishable", "This card's status does not allow activation."
            )
        rec.field(
            fresh,
            "active",
            fresh.active,
            active,
            object_type="flashcard",
            flashcard=fresh,
        )
        fresh.active = active
    # Only when answers or activation change: a status made publishable later
    # must not freeze the edits of its cards that have no correct answer yet.
    if "answers" in data or data.get("active"):
        _check_publishable(fresh)
    fresh.updated_by = actor
    fresh.save()
    rec.flush()
    return _refresh_into(card, fresh)


@transaction.atomic
def transition_card(card: Flashcard, actor: Any, to_key: str) -> Flashcard:
    collection = card.collection
    _require_editor(actor, collection)
    fresh = _locked(card)
    transition = (
        StatusTransition.objects.filter(
            collection=collection, from_status_id=fresh.status_id, to_status__key=to_key
        )
        .select_related("to_status", "collection")
        .first()
    )
    if transition is None or not can_take(actor, transition):
        raise ServiceError(
            "transition_not_allowed", "You cannot move this card to that status.", 403
        )
    target: CardStatus = transition.to_status
    rec = ChangeRecorder(actor, collection)
    rec.field(
        fresh,
        "status",
        fresh.status.key,
        target.key,
        object_type="flashcard",
        flashcard=fresh,
    )
    if fresh.active and not target.allows_active:
        rec.field(
            fresh, "active", True, False, object_type="flashcard", flashcard=fresh
        )
        fresh.active = False
    fresh.status = target
    fresh.status_allows_active = target.allows_active
    _check_publishable(fresh)
    fresh.updated_by = actor
    fresh.save()
    rec.flush()
    return _refresh_into(card, fresh)


def _each(
    collection: Collection,
    actor: Any,
    codes: list[str],
    act: Callable[[Flashcard], Any],
) -> tuple[list[str], list[dict[str, str]]]:
    """Each card on its own: one that is refused does not hold the others back."""
    _require_editor(actor, collection)
    cards = {c.code: c for c in collection.cards.filter(code__in=codes)}
    moved: list[str] = []
    refused: list[dict[str, str]] = []
    for code in dict.fromkeys(codes):
        if code not in cards:
            refused.append({"code": code, "error": "not_found"})
            continue
        try:
            act(cards[code])
            moved.append(code)
        except ServiceError as exc:
            refused.append({"code": code, "error": exc.code})
    return moved, refused


def transition_cards(
    collection: Collection, actor: Any, codes: list[str], to_key: str
) -> tuple[list[str], list[dict[str, str]]]:
    return _each(collection, actor, codes, lambda c: transition_card(c, actor, to_key))


def set_active_many(
    collection: Collection, actor: Any, codes: list[str], active: bool
) -> tuple[list[str], list[dict[str, str]]]:
    data = {"active": active}
    return _each(collection, actor, codes, lambda c: update_card(c, actor, data=data))


@transaction.atomic
def send_back_to_initial(card: Flashcard, actor: Any) -> bool:
    """A reference check had a doubt: back to the initial status, inactive, whatever
    the workflow's transitions (a system move, logged under `actor`). Returns
    whether anything changed."""
    collection = card.collection
    fresh = _locked(card)
    target = initial_status(collection)
    rec = ChangeRecorder(actor, collection)
    changed = rec.field(
        fresh, "status", fresh.status.key, target.key,
        object_type="flashcard", flashcard=fresh,
    )  # fmt: skip
    if fresh.active:
        rec.field(
            fresh, "active", True, False, object_type="flashcard", flashcard=fresh
        )
        fresh.active = False
        changed = True
    if not changed:
        return False
    fresh.status = target
    fresh.status_allows_active = target.allows_active
    fresh.updated_by = actor
    fresh.save()
    rec.flush()
    _refresh_into(card, fresh)
    return True


@transaction.atomic
def set_image(
    card: Flashcard, actor: Any, upload: Any, *, source_sha256: str = ""
) -> Flashcard:
    """`source_sha256`: fingerprint of the imported source file (import only)."""
    _require_editor(actor, card.collection)
    fresh = _locked(card)
    content = clean_image(upload)
    old = fresh.image.name or None
    fresh.image.save(
        content.name, content, save=False
    )  # new unique name, old file kept
    rec = ChangeRecorder(actor, card.collection)
    rec.field(
        fresh, "image", old, fresh.image.name, object_type="flashcard", flashcard=fresh
    )
    fresh.image_source_sha256 = source_sha256
    fresh.updated_by = actor
    fresh.save()
    _add_to_gallery(fresh, actor, source_sha256)
    rec.flush()
    return _refresh_into(card, fresh)


@transaction.atomic
def use_image(card: Flashcard, actor: Any, image: CardImage) -> Flashcard:
    """The card shows this image of its gallery."""
    _require_editor(actor, card.collection)
    fresh = _locked(card)
    row = fresh.images.filter(pk=image.pk, state=CardImage.READY).first()
    if row is None or not row.file:
        raise ServiceError("image_not_ready", "This image cannot be used.", 409)
    rec = ChangeRecorder(actor, card.collection)
    if rec.field(
        fresh,
        "image",
        fresh.image.name or None,
        row.file.name,
        object_type="flashcard",
        flashcard=fresh,
    ):
        fresh.image = row.file.name
        # Empty unless it comes from the deck: the next import then leaves it alone.
        fresh.image_source_sha256 = row.source_sha256
        fresh.updated_by = actor
        fresh.save()
        rec.flush()
    return _refresh_into(card, fresh)


@transaction.atomic
def delete_gallery_image(card: Flashcard, actor: Any, image: CardImage) -> Flashcard:
    """For good: the row and its file. A card showing this image is left without one."""
    _require_editor(actor, card.collection)
    fresh = _locked(card)
    row = fresh.images.filter(pk=image.pk).first()
    if row is None:
        raise ServiceError("image_not_ready", "This image cannot be deleted.", 409)
    running = fresh.images.filter(state=CardImage.RUNNING)
    if running.filter(Q(pk=row.pk) | Q(parent=row)).exists():
        raise ServiceError("image_running", "An image is still being made.", 409)
    name = row.file.name
    row.delete()
    if name:
        rec = ChangeRecorder(actor, card.collection)
        rec.field(
            fresh, "gallery", name, None, object_type="flashcard", flashcard=fresh
        )
        in_use = fresh.image.name == name and not fresh.images.filter(file=name)
        if in_use:
            rec.field(
                fresh, "image", name, None, object_type="flashcard", flashcard=fresh
            )
            fresh.image = None
            fresh.image_source_sha256 = ""
            fresh.updated_by = actor
            fresh.save()
        rec.flush()
        if not (
            CardImage.objects.filter(file=name).exists()
            or Flashcard.objects.filter(image=name).exists()
        ):
            # After the commit; an error there must not fail a deletion already made.
            transaction.on_commit(partial(thumbs.delete_with, name), robust=True)
    return _refresh_into(card, fresh)


@transaction.atomic
def add_deck_image(
    card: Flashcard, actor: Any, upload: Any, *, source_sha256: str
) -> CardImage:
    """The deck's image joins the gallery; the card keeps the one chosen by hand."""
    _require_editor(actor, card.collection)
    fresh = _locked(card)
    content = clean_image(upload)
    row = CardImage(
        card=fresh,
        origin=CardImage.DECK,
        source_sha256=source_sha256,
        created_by=actor,
        finished_at=timezone.now(),
    )
    row.file.save(content.name, content, save=True)
    return row


@transaction.atomic
def clear_image(card: Flashcard, actor: Any) -> Flashcard:
    _require_editor(actor, card.collection)
    fresh = _locked(card)
    rec = ChangeRecorder(actor, card.collection)
    if rec.field(
        fresh,
        "image",
        fresh.image.name or None,
        None,
        object_type="flashcard",
        flashcard=fresh,
    ):
        fresh.image = None  # the file itself stays (history)
        fresh.image_source_sha256 = ""
        fresh.updated_by = actor
        fresh.save()
        rec.flush()
    return _refresh_into(card, fresh)


@transaction.atomic
def archive_card(card: Flashcard, actor: Any) -> Flashcard:
    _require_editor(actor, card.collection)
    fresh = _locked(card)
    rec = ChangeRecorder(actor, card.collection)
    if fresh.active:
        rec.field(
            fresh, "active", True, False, object_type="flashcard", flashcard=fresh
        )
        fresh.active = False
    rec.action(fresh, "archive", object_type="flashcard", flashcard=fresh)
    fresh.archived_at = timezone.now()
    fresh.updated_by = actor
    fresh.save()
    rec.flush()
    return _refresh_into(card, fresh)


@transaction.atomic
def restore_card(card: Flashcard, actor: Any) -> Flashcard:
    if not is_owner(actor, card.collection):
        raise forbidden("Only the owner can restore a card.")
    fresh = Flashcard.objects.select_for_update().get(pk=card.pk)
    if fresh.archived_at is None:
        return _refresh_into(card, fresh)
    rec = ChangeRecorder(actor, card.collection)
    rec.action(fresh, "restore", object_type="flashcard", flashcard=fresh)
    fresh.archived_at = None
    fresh.updated_by = actor
    fresh.save()
    rec.flush()
    return _refresh_into(card, fresh)
