"""The automatic check of an illustration drawn on a backdrop.

The lines of the field are checked by code (`field.missing_lines`), the people by
Claude. Nothing is refused: the faults are stored with the image and shown.
"""

from __future__ import annotations

import base64
import io
import json
import logging
from typing import Any, NamedTuple

from PIL import Image
from rest_framework.exceptions import APIException

from apps.ai.client import call_json
from apps.ai.usage import recorder
from apps.illustrations import field, markers, prompts
from apps.illustrations.models import CardImage

LOGGER = logging.getLogger(__name__)

Problem = dict[str, str]


class Verdict(NamedTuple):
    review: str
    problems: list[Problem]
    #: Claude looked at the people; False: only the lines were checked.
    complete: bool


ERROR, MINOR = "error", "minor"

FIELD_PROBLEMS = {
    "framing": "Le terrain ou le cadrage ne correspond plus au décor.",
    "goal line": "Une partie de la ligne de but manque ou n'a pas la bonne couleur.",
    "touch line (table side)": (
        "La ligne de touche côté table manque en partie ou n'a pas la bonne couleur."
    ),
    "touch line (bench side)": (
        "La ligne de touche côté bancs manque en partie ou n'a pas la bonne couleur."
    ),
    "re-entry area": "Une zone de rentrée est incomplète.",
    "re-entry area (table side)": (
        "Une zone de rentrée est dessinée du côté de la table."
    ),
    "outer line": (
        "Hors du champ de jeu, une ligne de flotteurs blancs n'est pas complète "
        "jusqu'au bord du bassin."
    ),
    "line past the corner": (
        "Hors du champ de jeu, des flotteurs sont rouges au lieu d'être blancs."
    ),
}


def check_schema(kinds: list[str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "problems": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": kinds},
                        "severity": {"type": "string", "enum": [ERROR, MINOR]},
                        "detail": {"type": "string"},
                    },
                    "required": ["kind", "severity", "detail"],
                    "additionalProperties": False,
                },
            }
        },
        "required": ["problems"],
        "additionalProperties": False,
    }


#: Wide enough to read a cap number, small enough to be cheap.
_CLAUDE_WIDTH = 1568
#: With one retry; two drawings and two checks must stay under `jobs.STALE_AFTER`.
TIMEOUT_SECONDS = 120


def field_problems(view: dict[str, Any] | None, data: bytes) -> list[Problem]:
    """What is wrong with the lines (nothing to compare with without a view)."""
    if view is None:
        return []
    with Image.open(io.BytesIO(data)) as image:
        names = field.missing_lines(field.View.parse(view), image)
    return [
        {"kind": "field", "severity": ERROR, "detail": FIELD_PROBLEMS[n]} for n in names
    ]


def _block(data: bytes) -> dict[str, Any]:
    with Image.open(io.BytesIO(data)) as image:
        frame = image.convert("RGB")
    frame.thumbnail((_CLAUDE_WIDTH, _CLAUDE_WIDTH))
    out = io.BytesIO()
    frame.save(out, "JPEG", quality=88)
    return {
        "type": "image",
        "source": {
            "type": "base64",
            "media_type": "image/jpeg",
            "data": base64.b64encode(out.getvalue()).decode("ascii"),
        },
    }


def examine(row: CardImage, data: bytes, decor: bytes) -> Verdict:
    """`review` is "" when Claude could not look at it and the field is right: the
    image is then simply not checked."""
    version = row.decor_image
    assert version is not None  # noqa: S101 - only called for a scene on a backdrop
    # What the backdrop itself lacks is not the scene's fault.
    known = field_problems(version.view, decor)
    problems = [p for p in field_problems(version.view, data) if p not in known]
    collection = row.card.collection
    request: dict[str, Any] = {"scene": row.scene, "decor": version.text}
    if row.markers:
        placed = markers.shaped(collection, row.markers)
        request["markers"] = markers.described(version.view, placed)
    if row.instruction:
        request["change_asked"] = row.instruction
    try:
        answer = call_json(
            system=prompts.check_system(collection),
            user=[
                _block(decor),
                _block(data),
                {"type": "text", "text": json.dumps(request, ensure_ascii=False)},
            ],
            schema=check_schema(prompts.problem_kinds(collection)),
            max_tokens=8000,
            record=recorder(row.created_by, collection, "check_image"),
            background=True,
            timeout=TIMEOUT_SECONDS,
        )
    except APIException as exc:
        LOGGER.warning("Card image %s not checked by Claude: %s", row.pk, exc)
        return Verdict(CardImage.DOUBT if problems else "", problems, complete=False)
    problems += [
        {k: str(p[k])[:500] for k in ("kind", "severity", "detail")}
        for p in answer["problems"]
    ]
    return Verdict(CardImage.DOUBT if problems else CardImage.OK, problems, True)


def errors(problems: list[Problem]) -> list[str]:
    return [p["detail"] for p in problems if p["severity"] == ERROR]
