"""Every write on reference documents and check runs (logged like the rest)."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from typing import Any

from django.db import transaction
from django.db.models import Sum
from django.db.models.functions import Length
from django.utils import timezone

from apps.audit.recorder import ChangeRecorder
from apps.cards.models import Flashcard
from apps.collections_app.errors import ServiceError, forbidden
from apps.collections_app.models import Collection
from apps.collections_app.permissions import can_edit, is_owner
from apps.references.convert import DocumentError, convert, pdf_pages
from apps.references.jobs import spawn
from apps.references.models import CheckRun, ReferenceDocument

MAX_UPLOAD = 30 * 1024 * 1024
TITLE_MAX = 200
MARKDOWN_MAX = 3_000_000
#: Every ready document goes into each check (cached): it must fit Claude's context.
CORPUS_MAX = 2_000_000
#: A run or a conversion silent for this long died with its worker (deploy).
STALE_AFTER = timedelta(minutes=20)


def _require_owner(actor: Any, collection: Collection) -> None:
    if not is_owner(actor, collection):
        raise forbidden("Only the collection owner can do this.")


def _title(value: Any) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > TITLE_MAX:
        raise ServiceError("invalid_title", f"A title has 1 to {TITLE_MAX} characters.")
    return value.strip()


def _digest(text: str) -> dict[str, Any]:
    """What the log keeps of a Markdown text: too big to copy at every edit."""
    return {
        "length": len(text),
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
    }


def mark_stale(collection: Collection) -> None:
    limit = timezone.now() - STALE_AFTER
    CheckRun.objects.filter(
        collection=collection, state=CheckRun.RUNNING, heartbeat__lt=limit
    ).update(state=CheckRun.FAILED, finished_at=timezone.now())
    ReferenceDocument.objects.filter(
        collection=collection, state=ReferenceDocument.CONVERTING, updated_at__lt=limit
    ).update(state=ReferenceDocument.FAILED, error="The conversion was interrupted.")


@transaction.atomic
def add_document(
    collection: Collection, actor: Any, *, upload: Any, title: Any, language: Any
) -> ReferenceDocument:
    """A PDF is transcribed to Markdown by Claude (background); a .md / .txt file is
    taken as it is. The uploaded file itself is not kept."""
    _require_owner(actor, collection)
    # One upload at a time per collection (a double click must not bill twice).
    Collection.objects.select_for_update().get(pk=collection.pk)
    title = _title(title)
    if language not in collection.languages:
        raise ServiceError(
            "language_not_in_collection", "A language of this collection."
        )
    name = str(getattr(upload, "name", "") or "")
    kind = name.lower().rsplit(".", 1)[-1] if "." in name else ""
    if kind not in ("pdf", "md", "txt"):
        raise ServiceError("invalid_document", "A PDF, Markdown or text file.")
    if (upload.size or 0) > MAX_UPLOAD:
        raise ServiceError("document_too_large", "A document is 30 MB at most.")
    data = upload.read()
    digest = hashlib.sha256(data).hexdigest()
    same = ReferenceDocument.objects.filter(collection=collection, source_sha256=digest)
    if same.exclude(state=ReferenceDocument.FAILED).exists():
        raise ServiceError("document_exists", "This file is already a document.")
    same.delete()  # a failed attempt at the same file: try again
    doc = ReferenceDocument(
        collection=collection,
        title=title,
        language=language,
        source_name=name[:255],
        source_sha256=digest,
        created_by=actor,
    )
    if kind == "pdf":
        try:
            doc.pages = pdf_pages(data)
        except DocumentError as exc:
            raise ServiceError("invalid_document", str(exc)) from exc
    else:
        try:
            doc.markdown = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ServiceError("invalid_document", "Text must be UTF-8.") from exc
        if len(doc.markdown) > MARKDOWN_MAX:
            raise ServiceError("document_too_large", "The text is too long.")
        if not doc.markdown.strip():
            raise ServiceError("invalid_document", "The file is empty.")
        doc.state = ReferenceDocument.READY
    doc.save()
    rec = ChangeRecorder(actor, collection)
    rec.created(
        doc,
        {"title": doc.title, "language": language, "source": doc.source_name,
         "sha256": digest, "pages": doc.pages},
        object_type="document",
    )  # fmt: skip
    rec.flush()
    if kind == "pdf":
        doc_id = doc.pk
        transaction.on_commit(
            lambda: spawn("flashcards-convert", lambda: convert(doc_id, data))
        )
    return doc


@transaction.atomic
def update_document(
    doc: ReferenceDocument, actor: Any, *, data: dict[str, Any]
) -> ReferenceDocument:
    """Fix the title or the Markdown (Claude's transcription can be corrected)."""
    _require_owner(actor, doc.collection)
    fresh = ReferenceDocument.objects.select_for_update().get(pk=doc.pk)
    if fresh.state == ReferenceDocument.CONVERTING:
        raise ServiceError("document_converting", "Wait for the conversion.", 409)
    rec = ChangeRecorder(actor, doc.collection)
    if "title" in data:
        title = _title(data["title"])
        rec.field(fresh, "title", fresh.title, title, object_type="document")
        fresh.title = title
    if "markdown" in data:
        markdown = data["markdown"]
        if not isinstance(markdown, str) or len(markdown) > MARKDOWN_MAX:
            raise ServiceError("document_too_large", "The text is too long.")
        rec.field(
            fresh, "markdown", _digest(fresh.markdown), _digest(markdown),
            object_type="document",
        )  # fmt: skip
        fresh.markdown = markdown
    fresh.save()
    rec.flush()
    return fresh


@transaction.atomic
def delete_document(doc: ReferenceDocument, actor: Any) -> None:
    _require_owner(actor, doc.collection)
    rec = ChangeRecorder(actor, doc.collection)
    rec.action(
        doc, "delete", object_type="document",
        before={"title": doc.title, "language": doc.language,
                "markdown": _digest(doc.markdown)},
    )  # fmt: skip
    rec.flush()
    doc.delete()


@transaction.atomic
def start_check(
    collection: Collection, actor: Any, *, codes: list[str] | None
) -> CheckRun:
    """Check some cards (`codes`, any editor) or every live card (owner)."""
    # A moderator checks one card at a time; several (or all) is the owner's call.
    if codes is None or len(codes) != 1:
        _require_owner(actor, collection)
    elif not can_edit(actor, collection):
        raise forbidden()
    Collection.objects.select_for_update().get(pk=collection.pk)
    mark_stale(collection)
    ready = ReferenceDocument.objects.filter(
        collection=collection, state=ReferenceDocument.READY
    )
    if not ready.exists():
        raise ServiceError(
            "no_reference_documents", "Add a reference document first.", 409
        )
    size = ready.aggregate(n=Sum(Length("markdown")))["n"] or 0
    if size > CORPUS_MAX:
        raise ServiceError(
            "documents_too_large",
            "The reference documents are too long to be checked together.",
            409,
        )
    if CheckRun.objects.filter(collection=collection, state=CheckRun.RUNNING).exists():
        raise ServiceError("check_running", "A check is already running.", 409)
    cards = Flashcard.objects.filter(collection=collection, archived_at__isnull=True)
    if codes is not None:
        cards = cards.filter(code__in=codes)
    ids = list(cards.order_by("number").values_list("pk", flat=True))
    if not ids:
        raise ServiceError("no_cards", "No card to check.")
    run = CheckRun.objects.create(
        collection=collection, created_by=actor, card_ids=ids, total=len(ids)
    )
    run_id = run.pk

    def job() -> None:
        from apps.references.checker import run_checks

        run_checks(run_id)

    transaction.on_commit(lambda: spawn("flashcards-check", job))
    return run
