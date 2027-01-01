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
from apps.illustrations import field, legend, markers, prompts
from apps.illustrations.models import CardImage

LOGGER = logging.getLogger(__name__)

Problem = dict[str, str]


class Verdict(NamedTuple):
    review: str
    problems: list[Problem]
    #: Claude looked at the people; False: only the lines were checked.
    complete: bool


ERROR, MINOR = "error", "minor"

FRAMING = "Le terrain ou le cadrage ne correspond plus au décor."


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


def _said(line: dict[str, Any]) -> str:
    """The owner's words for a line that is wrong, or ready-made ones."""
    if line["problem"]:
        return str(line["problem"])
    if line["forbidden"]:
        return f"« {line['name']} » ne devrait pas être dessiné."
    return f"« {line['name']} » manque en partie ou n'a pas la bonne couleur."


def field_problems(view: field.View | None, data: bytes) -> list[Problem]:
    """What is wrong with the lines (nothing to compare with without a view)."""
    if view is None:
        return []
    with Image.open(io.BytesIO(data)) as image:
        names = field.missing_lines(view, image)
    # Several lines may have the same words (left and right): said once.
    said = [_said(ln) for ln in view.terrain["lines"] if ln["name"] in names]
    if field.FRAMING in names:
        said = [FRAMING]
    return [
        {"kind": "field", "severity": ERROR, "detail": words}
        for words in dict.fromkeys(said)
    ]


def picture(data: bytes) -> dict[str, Any]:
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
    view = version.camera()
    known = field_problems(view, decor)
    problems = [p for p in field_problems(view, data) if p not in known]
    collection = row.card.collection
    request: dict[str, Any] = {"scene": row.scene, "decor": version.text}
    if places := legend.words(legend.places(view)):
        request["places"] = places
    if row.markers:
        placed = markers.shaped(collection, row.markers)
        request["markers"] = markers.described(view, placed)
    if row.instruction:
        request["change_asked"] = row.instruction
    try:
        answer = call_json(
            system=prompts.check_system(collection),
            user=[
                picture(decor),
                picture(data),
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
