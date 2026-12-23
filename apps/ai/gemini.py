"""One Gemini image call (Interactions API, « Nano Banana »). Knows nothing of cards.

The upstream message is only logged; the key travels in a header, never in the URL,
so it is in no log line and no exception.
"""

from __future__ import annotations

import base64
import binascii
import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx
from django.conf import settings

logger = logging.getLogger(__name__)

URL = "https://generativelanguage.googleapis.com/v1beta/interactions"
#: Refused before any work (rate limit, overload): not billed, worth one retry.
RETRYABLE = {429, 503}
RETRY_DELAY_SECONDS = 5.0


@dataclass(frozen=True)
class GeminiImage:
    data: bytes
    model: str
    input_tokens: int
    #: Image + text + thinking, all billed as output.
    output_tokens: int


class GeminiError(Exception):
    """`code` is the stable API code; `usage` is set when Gemini answered (billed)."""

    def __init__(self, code: str, *, usage: GeminiImage | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.usage = usage


def _client() -> httpx.Client:
    return httpx.Client(timeout=settings.GEMINI_TIMEOUT_SECONDS)


def generate(
    prompt: str,
    *,
    image: tuple[bytes, str] | None = None,
    plan: tuple[bytes, str] | None = None,
) -> GeminiImage:
    """An image from a text, an image to change and a reference plan, in that order
    (both optional: bytes, MIME type)."""
    if not settings.GEMINI_API_KEY:
        raise GeminiError("image_ai_not_configured")
    parts: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
    for attached in (image, plan):
        if attached is None:
            continue
        data, mime = attached
        encoded = base64.b64encode(data).decode("ascii")
        parts.append({"type": "image", "mime_type": mime, "data": encoded})
    response = _post(
        {
            "model": settings.GEMINI_IMAGE_MODEL,
            "input": parts,
            "response_format": {
                "type": "image",
                "mime_type": "image/jpeg",
                "aspect_ratio": "16:9",
                "image_size": settings.GEMINI_IMAGE_SIZE,
            },
            # Google keeps the exchange for 55 days otherwise.
            "store": False,
        }
    )
    return _image(_answer(response))


def _post(body: dict[str, Any]) -> httpx.Response:
    headers = {"x-goog-api-key": settings.GEMINI_API_KEY}
    try:
        with _client() as client:
            response = client.post(URL, json=body, headers=headers)
            if response.status_code in RETRYABLE:
                time.sleep(RETRY_DELAY_SECONDS)
                response = client.post(URL, json=body, headers=headers)
    except httpx.HTTPError as exc:
        # Never retried: a timed-out call may have been billed.
        logger.warning("Gemini call failed: %s", type(exc).__name__)
        raise GeminiError("image_ai_unavailable") from exc
    return response


def _loggable(text: str, limit: int) -> str:
    """Google may quote the key back: hide it before cutting, never after."""
    return text.replace(settings.GEMINI_API_KEY, "[key]")[:limit]


def _answer(response: httpx.Response) -> dict[str, Any]:
    status = response.status_code
    if status != 200:
        text = _loggable(response.text, 500)
        if status in (401, 403) or "API_KEY_INVALID" in text:
            logger.error("Gemini refused the key (%s): %s", status, text)
            raise GeminiError("image_ai_not_configured")
        logger.warning("Gemini answered %s: %s", status, text)
        # 400: the request itself is refused (content rules among others).
        raise GeminiError(
            "image_ai_refused" if status == 400 else "image_ai_unavailable"
        )
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        logger.warning("Gemini answered something else than a JSON object")
        raise GeminiError("image_ai_unavailable")
    return data


def _image(answer: dict[str, Any]) -> GeminiImage:
    usage = answer.get("usage") or {}

    def result(data: bytes) -> GeminiImage:
        return GeminiImage(
            data=data,
            model=answer.get("model") or settings.GEMINI_IMAGE_MODEL,
            input_tokens=usage.get("total_input_tokens") or 0,
            output_tokens=(usage.get("total_output_tokens") or 0)
            + (usage.get("total_thought_tokens") or 0),
        )

    blocks = [
        block["data"]
        for step in answer.get("steps") or []
        if step.get("type") == "model_output"
        for block in step.get("content") or []
        if block.get("type") == "image" and block.get("data")
    ]
    try:
        data = base64.b64decode(blocks[-1], validate=True) if blocks else b""
    except binascii.Error, ValueError:
        data = b""
    if not data:
        logger.warning(
            "Gemini returned no image (status %s, errors %s)",
            answer.get("status"),
            _loggable(str(answer.get("errors")), 300),
        )
        raise GeminiError("image_ai_refused", usage=result(b""))
    return result(data)
