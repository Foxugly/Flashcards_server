"""The back of a card is one translated text: the explanation.

The former sanction and rule reference fields were merged into it (2026-12-07); the
deck importer composes the explanation the same way, so a re-import changes nothing."""

from __future__ import annotations

#: (sanction label, reference label, label separator) per language.
LABELS = {
    "fr": ("Sanction", "Référence", " : "),
    "nl": ("Sanctie", "Referentie", ": "),
    "en": ("Sanction", "Reference", ": "),
}


def merge_verso(explanation: str, sanction: str, reference: str, lang: str) -> str:
    """`explanation` + a last paragraph `Sanction : <sanction> (<reference>)`."""
    sanction_label, reference_label, sep = LABELS.get(lang, LABELS["en"])
    sanction, reference = (sanction or "").strip(), (reference or "").strip()
    if sanction:
        line = f"{sanction_label}{sep}{sanction}"
        if reference:
            line += f" ({reference})"
    elif reference:
        line = f"{reference_label}{sep}{reference}"
    else:
        return explanation or ""
    body = (explanation or "").strip()
    return f"{body}\n\n{line}" if body else line
