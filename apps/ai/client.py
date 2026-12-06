"""The Claude client (ported from trainingmanager's tools/ai.py) and its errors.

Errors become `{code, detail}` API answers; the upstream message is only logged.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from typing import Any

import anthropic
from django.conf import settings
from rest_framework.exceptions import APIException

logger = logging.getLogger(__name__)

#: Server-side fallback when the model declines (routed by refusal category).
FALLBACK_BETA = "server-side-fallback-2026-07-01"


class AINotConfigured(APIException):
    status_code = 503
    default_code = "ai_not_configured"
    default_detail = "The AI service is not configured."


class AIUnavailable(APIException):
    status_code = 502
    default_code = "ai_unavailable"
    default_detail = "The AI service is unavailable. Please retry later."


class AIRefused(APIException):
    status_code = 502
    default_code = "ai_refused"
    default_detail = "The AI service declined this request."


class AIBadOutput(APIException):
    status_code = 502
    default_code = "ai_bad_output"
    default_detail = "The AI service returned an unusable answer. Please retry."


def _client() -> Any:
    return anthropic.Anthropic(
        api_key=settings.ANTHROPIC_API_KEY,
        timeout=settings.ANTHROPIC_TIMEOUT_SECONDS,
        # Retries would outlast the worker timeout: the user retries instead.
        max_retries=0,
    )


def tokens(response: Any) -> tuple[int, int]:
    """Input / output tokens, including a declined attempt before a fallback."""
    usage = getattr(response, "usage", None)
    iterations = getattr(usage, "iterations", None) or []
    if iterations:
        return (
            sum(getattr(i, "input_tokens", 0) or 0 for i in iterations),
            sum(getattr(i, "output_tokens", 0) or 0 for i in iterations),
        )
    return (
        getattr(usage, "input_tokens", 0) or 0,
        getattr(usage, "output_tokens", 0) or 0,
    )


def call_json(
    *,
    system: str,
    user: str,
    schema: dict[str, Any],
    max_tokens: int,
    record: Callable[[Any, str], None],
    check: Callable[[dict[str, Any]], bool] = lambda _data: True,
) -> dict[str, Any]:
    """One Messages call whose answer must match `schema` (and pass `check`).

    `record(response, outcome)` runs once for every call Anthropic answered: it is
    billed, whatever the outcome."""
    if not settings.ANTHROPIC_API_KEY:
        raise AINotConfigured()
    try:
        response = _client().beta.messages.create(
            model=settings.ANTHROPIC_MODEL,
            max_tokens=max_tokens,
            betas=[FALLBACK_BETA],
            fallbacks="default",
            output_config={
                "effort": settings.ANTHROPIC_EFFORT,
                "format": {"type": "json_schema", "schema": schema},
            },
            system=system,
            messages=[{"role": "user", "content": user}],
        )
    except anthropic.AuthenticationError as exc:
        logger.error("Claude authentication failed: %s", exc)
        raise AINotConfigured() from exc
    except (anthropic.APIStatusError, anthropic.APIConnectionError) as exc:
        logger.warning("Claude call failed: %s", exc)
        raise AIUnavailable() from exc
    if response.stop_reason == "refusal":
        record(response, "refused")
        raise AIRefused()
    if response.stop_reason == "max_tokens":
        record(response, "max_tokens")
        raise AIBadOutput()
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        data = json.loads(text)
    except ValueError:
        data = None
    if not isinstance(data, dict) or not check(data):
        record(response, "bad_output")
        raise AIBadOutput()
    record(response, "ok")
    return data
