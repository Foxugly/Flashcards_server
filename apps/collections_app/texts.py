"""Write parler translations from `{lang: {field: text}}`, logging each change."""

from __future__ import annotations

from typing import Any

from apps.collections_app.errors import ServiceError


def texts(obj: Any, fields: tuple[str, ...]) -> dict[str, dict[str, str]]:
    return {
        t.language_code: {f: getattr(t, f) or "" for f in fields}
        for t in obj.translations.all()
    }


def check_languages(allowed: list[str], translations: dict[str, Any]) -> None:
    if not isinstance(translations, dict):
        raise ServiceError("invalid_translations", "Translations must be an object.")
    unknown = sorted(set(translations) - set(allowed))
    if unknown:
        raise ServiceError(
            "language_not_in_collection",
            f"Languages not used by this collection: {', '.join(unknown)}.",
        )


def write_texts(
    obj: Any,
    fields: tuple[str, ...],
    translations: dict[str, Any],
    rec: Any,
    *,
    object_type: str,
    flashcard: Any = None,
) -> None:
    """Apply the texts; fields left out keep their value. `rec` may be None."""
    current = texts(obj, fields)
    for lang, values in translations.items():
        if not isinstance(values, dict):
            raise ServiceError("invalid_translations", "Translations must be objects.")
        obj.set_current_language(lang)
        for name in fields:
            if name not in values:
                continue
            new = values[name] or ""
            if not isinstance(new, str):
                raise ServiceError("invalid_translations", f"{name} must be text.")
            old = current.get(lang, {}).get(name, "")
            if rec is not None:
                rec.field(
                    obj,
                    name,
                    old,
                    new,
                    object_type=object_type,
                    language=lang,
                    flashcard=flashcard,
                )
            setattr(obj, name, new)
        obj.save_translations()
