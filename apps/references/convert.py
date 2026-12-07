"""Uploaded reference document -> Markdown, transcribed by Claude page range by
page range (a PDF is cut in chunks so each answer stays well under max_tokens)."""

from __future__ import annotations

import base64
import io
import logging
from collections.abc import Iterator
from typing import Any

from django.utils import timezone
from pypdf import PdfReader, PdfWriter

from apps.ai.client import call_text
from apps.ai.usage import recorder
from apps.references.jobs import refresh_connection
from apps.references.models import ReferenceDocument

LOGGER = logging.getLogger(__name__)

PAGES_PER_CHUNK = 8
MAX_PAGES = 600
MAX_TOKENS = 32000
#: The API takes PDFs of 32 MB at most; a chunk must stay well under it.
MAX_CHUNK_BYTES = 20 * 1024 * 1024

SYSTEM = """You transcribe a reference document (rules of a sport) into Markdown.
Rules:
- Reproduce the complete text verbatim, in its original language: do not summarise,
  translate, correct, reorder or comment. Every sentence of the pages must be there.
- Article and rule numbers are essential: keep every number exactly as printed
  (e.g. « 17.4.1 », « WP 21.2 », « Art. 5 »). Put each numbered article or rule at
  the start of its own line, as a Markdown heading when the document shows it as a
  heading. Never renumber, merge or split articles.
- Tables become Markdown tables; lists stay lists.
- Leave out running headers, footers and page numbers.
- If a passage is unreadable, write [illisible] instead of guessing.
- Output only the Markdown, nothing before or after it."""


class DocumentError(Exception):
    """The upload is refused (message for the user)."""


def pdf_pages(data: bytes) -> int:
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise DocumentError("The PDF is encrypted.")
        pages = len(reader.pages)
    except Exception as exc:  # noqa: BLE001 - pypdf raises many kinds on bad files
        if isinstance(exc, DocumentError):
            raise
        raise DocumentError("The file is not a readable PDF.") from exc
    if not 1 <= pages <= MAX_PAGES:
        raise DocumentError(f"A PDF has 1 to {MAX_PAGES} pages.")
    return pages


def pdf_chunks(
    data: bytes, size: int = PAGES_PER_CHUNK
) -> Iterator[tuple[int, int, bytes]]:
    """(first page, last page, PDF bytes), pages counted from 1; one chunk in memory
    at a time."""
    reader = PdfReader(io.BytesIO(data))
    for start in range(0, len(reader.pages), size):
        writer = PdfWriter()
        end = min(start + size, len(reader.pages))
        for i in range(start, end):
            writer.add_page(reader.pages[i])
        buf = io.BytesIO()
        writer.write(buf)
        chunk = buf.getvalue()
        if len(chunk) > MAX_CHUNK_BYTES:
            raise DocumentError(f"Pages {start + 1}-{end} are too large to transcribe.")
        yield start + 1, end, chunk


def _chunk_markdown(doc: ReferenceDocument, first: int, last: int, data: bytes) -> str:
    content: list[dict[str, Any]] = [
        {
            "type": "document",
            "source": {
                "type": "base64",
                "media_type": "application/pdf",
                "data": base64.standard_b64encode(data).decode("ascii"),
            },
        },
        {
            "type": "text",
            "text": f"Pages {first} to {last} of {doc.pages} of « {doc.title} ». "
            "Transcribe them.",
        },
    ]
    return call_text(
        system=SYSTEM,
        user=content,
        max_tokens=MAX_TOKENS,
        record=recorder(doc.created_by, doc.collection, "convert_document"),
    ).strip()


def convert(doc_id: int, data: bytes) -> None:
    """Fill `doc.markdown` from the PDF bytes; the document ends ready or failed."""
    doc = ReferenceDocument.objects.select_related("collection", "created_by").get(
        pk=doc_id
    )
    parts: list[str] = []
    converting = ReferenceDocument.objects.filter(
        pk=doc.pk, state=ReferenceDocument.CONVERTING
    )
    try:
        for first, last, chunk in pdf_chunks(data):
            refresh_connection()
            if not converting.exists():
                return  # deleted (or marked stale) meanwhile: stop paying for it
            parts.append(_chunk_markdown(doc, first, last, chunk))
            ReferenceDocument.objects.filter(pk=doc.pk).update(
                pages_done=last, updated_at=timezone.now()
            )
    except Exception as exc:  # noqa: BLE001 - the document says why it failed
        LOGGER.warning("conversion of document %s failed: %s", doc.pk, exc)
        detail = getattr(exc, "detail", None) or "The conversion failed."
        converting.update(state=ReferenceDocument.FAILED, error=str(detail)[:500])
        return
    if not any(p.strip() for p in parts):
        converting.update(
            state=ReferenceDocument.FAILED, error="No text could be read from the file."
        )
        return
    converting.update(
        state=ReferenceDocument.READY,
        markdown="\n\n".join(p for p in parts if p),
        error="",
    )
