"""Re-runnable import of a card deck (`cards.json` + illustrations).

The deck is the source of truth for the reference-language texts and the
metadata; the other languages, the status and `active` belong to the app and
are never touched. Every write goes through the services (rules + change log);
an unchanged card is not written at all, so a re-run logs nothing.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction

from apps.cards import services
from apps.cards.codes import number_from_code
from apps.cards.images import clean_image
from apps.cards.models import Answer, Flashcard
from apps.cards.verso import merge_verso
from apps.collections_app import services as collection_services
from apps.collections_app.errors import ServiceError
from apps.collections_app.models import Category, Collection
from apps.collections_app.permissions import is_owner
from apps.illustrations.models import CardImage

IMAGE_EXTENSIONS = (".svg", ".png", ".jpg", ".jpeg", ".webp")
#: The deck's rule reference (`Art. 17.4.1`): merged into the explanation.
REFERENCE_MAX = 100


class DeckError(Exception):
    """The deck is refused; nothing was written."""


@dataclass
class Report:
    created: list[str] = field(default_factory=list)
    updated: dict[str, list[str]] = field(default_factory=dict)
    images: list[str] = field(default_factory=list)
    #: Cards whose image was chosen by hand: left alone.
    kept: list[str] = field(default_factory=list)
    #: Files written to the media storage by this run (removed if it fails).
    stored: list[str] = field(default_factory=list)
    skipped_archived: list[str] = field(default_factory=list)
    unchanged: int = 0
    categories_created: list[str] = field(default_factory=list)


class _DryRun(Exception):
    pass


# --- reading and checking the deck -------------------------------------------


def load_deck(
    deck: Path, collection: Collection
) -> tuple[dict[str, Any], dict[str, Path]]:
    """Parse and check everything; returns the document and each card's image."""
    try:
        doc = json.loads((deck / "cards.json").read_text(encoding="utf-8"))
        cards = doc["cards"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise DeckError(f"cards.json is unreadable: {exc}") from exc
    language = doc.get("language", collection.reference_language)
    if language not in collection.languages:
        raise DeckError(
            f"The deck language {language!r} is not used by the collection."
        )
    if doc.get("count") is not None and doc["count"] != len(cards):
        raise DeckError(f"count says {doc['count']} but there are {len(cards)} cards.")
    categories = doc.get("categories") or []
    seen: set[int | None] = set()
    images: dict[str, Path] = {}
    for card in cards:
        code = card.get("id")
        where = f"card {code!r}"
        prefix, _, _ = str(code).rpartition("-")
        if (
            not isinstance(code, str)
            or prefix != collection.code_prefix
            or not number_from_code(code)
        ):
            raise DeckError(
                f"{where}: invalid id (expected {collection.code_prefix}-<number>)."
            )
        if number_from_code(code) in seen:
            raise DeckError(f"{where}: duplicate id.")
        seen.add(number_from_code(code))
        if card.get("category") not in categories:
            raise DeckError(f"{where}: unknown category {card.get('category')!r}.")
        level = card.get("level")
        if (
            not isinstance(level, int)
            or isinstance(level, bool)
            or not (1 <= level <= collection.max_level)
        ):
            raise DeckError(f"{where}: level must be 1 to {collection.max_level}.")
        options = card.get("options")
        if not isinstance(options, list) or len(options) not in (2, 4):
            raise DeckError(f"{where}: a card has 2 or 4 options.")
        keys = [o.get("key") for o in options]
        if len(set(keys)) != len(keys):
            raise DeckError(f"{where}: option keys must be unique.")
        if card.get("correct") not in keys:
            raise DeckError(
                f"{where}: correct {card.get('correct')!r} is not an option."
            )
        texts = [
            card.get("question"),
            card.get("explanation", ""),
            card.get("sanction", ""),
        ]
        texts += [o.get("text") for o in options]
        if not all(isinstance(t, str) for t in texts) or not card["question"]:
            raise DeckError(f"{where}: question, options and texts must be text.")
        if len(card["question"]) > 250 or any(len(o["text"]) > 500 for o in options):
            raise DeckError(f"{where}: a question or option text is too long.")
        reference = card.get("reference", "")
        if not isinstance(reference, str) or len(reference) > REFERENCE_MAX:
            raise DeckError(f"{where}: invalid reference.")
        images[code] = _illustration(deck, card, where)
    return doc, images


def _illustration(deck: Path, card: dict[str, Any], where: str) -> Path:
    """The named file, else a file of the same base name in another format
    (`WP-12.png` replacing `WP-12.svg`). Never outside the deck directory."""
    name = card.get("illustration")
    if not isinstance(name, str) or not name:
        raise DeckError(f"{where}: no illustration.")
    root = deck.resolve()
    path = (deck / name).resolve()
    for candidate in (path, *(path.with_suffix(e) for e in IMAGE_EXTENSIONS)):
        real = candidate.resolve()
        if real == root or not real.is_relative_to(root):
            raise DeckError(f"{where}: the illustration is outside the deck.")
        if real.is_file():
            return real
    raise DeckError(f"{where}: illustration {name!r} not found.")


# --- applying it -------------------------------------------------------------


def import_deck(
    deck: Path, collection: Collection, actor: Any, *, dry_run: bool = False
) -> Report:
    if not is_owner(actor, collection):
        raise DeckError("Only the collection owner can import cards.")
    doc, images = load_deck(deck, collection)
    report = Report()
    try:
        with transaction.atomic():
            _apply(doc, images, collection, actor, report, dry_run=dry_run)
            if dry_run:
                raise _DryRun
    except _DryRun:
        pass
    except BaseException:
        # The rows rolled back; the files written meanwhile are referenced by nothing.
        for name in report.stored:
            default_storage.delete(name)
        raise
    return report


def _apply(
    doc: dict[str, Any],
    images: dict[str, Path],
    collection: Collection,
    actor: Any,
    report: Report,
    *,
    dry_run: bool,
) -> None:
    lang = doc.get("language", collection.reference_language)
    digits = _code_digits(doc["cards"], collection.code_prefix)
    if digits is not None and digits != collection.code_digits:
        collection_services.update_collection(
            collection, actor, data={"code_digits": digits}
        )
    categories = _categories(
        doc.get("categories") or [], collection, actor, lang, report
    )
    for src in doc["cards"]:
        code = src["id"]
        try:
            number = number_from_code(code)
            card = Flashcard.objects.filter(
                collection=collection, number=number
            ).first()
            if card is not None and card.archived_at is not None:
                report.skipped_archived.append(code)
                continue
            if card is None:
                card = services.create_card(
                    collection,
                    actor,
                    number=number,
                    category_id=categories[src["category"]],
                    level=src["level"],
                    translations={lang: _texts(src, lang)},
                    answers=_answers(src, lang, []),
                )
                report.created.append(code)
            else:
                data = _diff(card, src, categories, lang)
                if data:
                    services.update_card(card, actor, data=data)
                    report.updated[code] = sorted(data)
                else:
                    report.unchanged += 1
            _image(card, actor, images[code], report, dry_run=dry_run)
        except ServiceError as exc:
            raise DeckError(f"{code}: {exc.detail}") from exc


def _code_digits(cards: list[dict[str, Any]], prefix: str) -> int | None:
    """The common digit count when every id is `<prefix>-<digits>`, else None."""
    widths = set()
    for card in cards:
        head, _, number = card["id"].rpartition("-")
        if head != prefix or not number.isdigit():
            return None
        widths.add(len(number))
    return widths.pop() if len(widths) == 1 and 1 <= next(iter(widths)) <= 6 else None


def _categories(
    names: list[str], collection: Collection, actor: Any, lang: str, report: Report
) -> dict[str, int]:
    existing = {
        c.safe_translation_getter("name", language_code=lang, any_language=False): c.pk
        for c in Category.objects.filter(collection=collection)
    }
    out = {}
    for order, name in enumerate(names):
        if name not in existing:
            existing[name] = collection_services.create_category(
                collection, actor, translations={lang: {"name": name}}, sort_order=order
            ).pk
            report.categories_created.append(name)
        out[name] = existing[name]
    return out


def _texts(src: dict[str, Any], lang: str) -> dict[str, str]:
    """The card's texts: the back is one explanation (sanction + reference merged)."""
    return {
        "title": src["question"],
        "explanation": merge_verso(
            src.get("explanation", ""),
            src.get("sanction", ""),
            src.get("reference", ""),
            lang,
        ),
    }


def _answers(
    src: dict[str, Any], lang: str, existing_ids: list[int]
) -> list[dict[str, Any]]:
    out = []
    for i, option in enumerate(src["options"]):
        item: dict[str, Any] = {
            "is_correct": option["key"] == src["correct"],
            "sort_order": i + 1,
            "translations": {lang: {"text": option["text"]}},
        }
        if i < len(existing_ids):
            item["id"] = existing_ids[i]
        out.append(item)
    return out


def _diff(
    card: Flashcard, src: dict[str, Any], categories: dict[str, int], lang: str
) -> dict[str, Any]:
    data: dict[str, Any] = {}
    if card.category_id != categories[src["category"]]:
        data["category_id"] = categories[src["category"]]
    if card.level != src["level"]:
        data["level"] = src["level"]
    wanted = _texts(src, lang)
    # The rows, not parler's shared cache (filled at save time: a rolled-back
    # run could leave values the database never committed).
    row = card.translations.filter(language_code=lang).values(*wanted).first() or {}
    current = {f: row.get(f) or "" for f in wanted}
    changed = {f: v for f, v in wanted.items() if current[f] != v}
    if changed:
        data["translations"] = {lang: changed}
    answers = list(card.answers.order_by("sort_order", "pk"))
    answer_texts = dict(
        Answer._parler_meta.root_model.objects.filter(
            master__in=answers, language_code=lang
        ).values_list("master_id", "text")
    )
    now = [(answer_texts.get(a.pk) or "", a.is_correct, a.sort_order) for a in answers]
    target = _answers(src, lang, [a.pk for a in answers])
    goal = [
        (t["translations"][lang]["text"], t["is_correct"], t["sort_order"])
        for t in target
    ]
    if now != goal:
        data["answers"] = target
    return data


def _image(
    card: Flashcard, actor: Any, path: Path, report: Report, *, dry_run: bool
) -> None:
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    card.refresh_from_db(fields=["image", "image_source_sha256"])
    if card.image_source_sha256 == digest:
        return
    upload = SimpleUploadedFile(path.name, raw)
    if _chosen_by_hand(card):
        report.kept.append(card.code)
        if card.images.filter(origin=CardImage.DECK, source_sha256=digest).exists():
            return
        if dry_run:
            clean_image(upload)
        else:
            row = services.add_deck_image(card, actor, upload, source_sha256=digest)
            report.stored.append(row.file.name)
        return
    if dry_run:
        clean_image(upload)  # still checked, never stored
    else:
        services.set_image(card, actor, upload, source_sha256=digest)
        card.refresh_from_db(fields=["image"])
        report.stored.append(card.image.name)
    report.images.append(card.code)


def _chosen_by_hand(card: Flashcard) -> bool:
    """The current image was uploaded, generated or retouched: an import never
    replaces it."""
    if not card.image or card.image_source_sha256:
        return False
    row = card.images.filter(file=card.image.name).first()
    return row is None or row.origin != CardImage.DECK
