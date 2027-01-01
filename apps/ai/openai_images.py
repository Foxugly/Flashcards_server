"""One OpenAI image call (Images API). Knows nothing of cards.

Same rules as `gemini`: the upstream message is only logged, the key travels in a
header and is in no log line and no exception.
"""

from __future__ import annotations

import base64
import binascii
import logging
import time
from typing import Any

import httpx
from django.conf import settings

from apps.ai.image_types import AIImage, ImageAIError

logger = logging.getLogger(__name__)

URL = "https://api.openai.com/v1/images/"
#: Refused before any work (rate limit, overload): not billed, worth one retry.
RETRYABLE = {429, 503}
RETRY_DELAY_SECONDS = 5.0


def _client() -> httpx.Client:
    return httpx.Client(timeout=settings.OPENAI_IMAGE_TIMEOUT_SECONDS)


def generate(
    prompt: str,
    *,
    image: tuple[bytes, str] | None = None,
    plan: tuple[bytes, str] | None = None,
) -> AIImage:
    """An image from a text, an image to change and a reference plan, in that order
    (both optional: bytes, MIME type)."""
    if not settings.OPENAI_API_KEY:
        raise ImageAIError("image_ai_not_configured")
    body: dict[str, Any] = {
        "model": settings.OPENAI_IMAGE_MODEL,
        "prompt": prompt,
        "size": settings.OPENAI_IMAGE_SIZE,
        "quality": settings.OPENAI_IMAGE_QUALITY,
        "output_format": "jpeg",
    }
    attached = [a for a in (image, plan) if a is not None]
    if attached:
        body["images"] = [{"image_url": _data_url(*a)} for a in attached]
        # An edit is kept for 30 days otherwise.
        body["store"] = False
    return _image(_answer(_post("edits" if attached else "generations", body)))


def _data_url(data: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def _post(action: str, body: dict[str, Any]) -> httpx.Response:
    headers = {"Authorization": f"Bearer {settings.OPENAI_API_KEY}"}
    try:
        with _client() as client:
            response = client.post(URL + action, json=body, headers=headers)
            again = response.headers.get("x-should-retry") != "false"
            if response.status_code in RETRYABLE and again:
                time.sleep(RETRY_DELAY_SECONDS)
                response = client.post(URL + action, json=body, headers=headers)
    except httpx.HTTPError as exc:
        # Never retried: a timed-out call may have been billed.
        logger.warning("OpenAI call failed: %s", type(exc).__name__)
        raise ImageAIError("image_ai_unavailable") from exc
    return response


def _loggable(text: str, limit: int) -> str:
    """Hide the key before cutting, never after."""
    return text.replace(settings.OPENAI_API_KEY, "[key]")[:limit]


def _answer(response: httpx.Response) -> dict[str, Any]:
    status = response.status_code
    if status != 200:
        text = _loggable(response.text, 500)
        if status in (401, 403):
            # A wrong key, or an organisation that is not verified.
            logger.error("OpenAI refused the key (%s): %s", status, text)
            raise ImageAIError("image_ai_not_configured")
        logger.warning("OpenAI answered %s: %s", status, text)
        # 400: the request itself is refused (content rules among others).
        raise ImageAIError(
            "image_ai_refused" if status == 400 else "image_ai_unavailable"
        )
    try:
        data = response.json()
    except ValueError:
        data = None
    if not isinstance(data, dict):
        logger.warning("OpenAI answered something else than a JSON object")
        raise ImageAIError("image_ai_unavailable")
    return data


def _image(answer: dict[str, Any]) -> AIImage:
    usage = answer.get("usage") or {}
    rows = answer.get("data") or [{}]
    try:
        data = base64.b64decode(rows[0].get("b64_json") or "", validate=True)
    except binascii.Error, ValueError:
        data = b""
    image = AIImage(
        data=data,
        model=answer.get("model") or settings.OPENAI_IMAGE_MODEL,
        input_tokens=usage.get("input_tokens") or 0,
        output_tokens=usage.get("output_tokens") or 0,
    )
    if not data:
        logger.warning("OpenAI returned no image")
        raise ImageAIError("image_ai_refused", usage=image)
    return image
