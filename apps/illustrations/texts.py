"""The texts of the prompts that a collection can change.

The template is the collection's preset (`presets/`); it keeps only what it changed
(`Collection.ai_texts`). What depends on the code (the JSON sent and answered) stays in
`prompts.py` and `references/checker.py`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from apps.collections_app.errors import ServiceError
from apps.illustrations import presets

if TYPE_CHECKING:
    from apps.collections_app.models import Collection

TEXT_MAX = 6000


def template(collection: Collection) -> dict[str, str]:
    return presets.load(collection.preset)["texts"]


def text(collection: Collection, key: str) -> str:
    own = collection.ai_texts or {}
    return (own[key] if key in own else template(collection)[key]).strip()


def audience(collection: Collection) -> str:
    """Who learns with the cards, inside a sentence."""
    return " ".join(text(collection, "audience").split()) or "learners"


def all_of(collection: Collection) -> list[dict[str, Any]]:
    own = collection.ai_texts or {}
    return [
        {"key": key, "text": own.get(key, words), "changed": key in own}
        for key, words in template(collection).items()
    ]


def merged(collection: Collection, changes: Any) -> dict[str, str]:
    """The collection's texts after `changes`; null = back to the template."""

    def bad(detail: str) -> ServiceError:
        return ServiceError("invalid_ai_texts", detail)

    if not isinstance(changes, dict):
        raise bad("The texts are an object: key, text or null.")
    out, usual = dict(collection.ai_texts or {}), template(collection)
    for key, value in changes.items():
        if key not in usual:
            raise bad(f"Unknown text: {key}.")
        if value is None or value == usual[key]:
            out.pop(key, None)
        elif not isinstance(value, str) or len(value) > TEXT_MAX:
            raise bad(f"A text has {TEXT_MAX} characters at most.")
        else:
            out[key] = value
    return out
