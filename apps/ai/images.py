"""The image service in use: OpenAI or Gemini (`IMAGE_AI_PROVIDER`).

With OpenAI, Gemini draws when OpenAI cannot (down, out of credit, key refused). A
refused request is not sent to the other one: the scene is to be changed.
"""

from __future__ import annotations

import logging

from django.conf import settings

from apps.ai import gemini, openai_images
from apps.ai.image_types import AIImage, ImageAIError

logger = logging.getLogger(__name__)

Attached = tuple[bytes, str] | None


def _openai(provider: str | None) -> bool:
    return (provider or settings.IMAGE_AI_PROVIDER) == "openai"


def configured() -> bool:
    """Somebody can draw."""
    openai = _openai(None) and settings.OPENAI_API_KEY
    return bool(openai or settings.GEMINI_API_KEY)


def model() -> str:
    """The model asked first; the answer names the one that drew."""
    if _openai(None) and settings.OPENAI_API_KEY:
        return settings.OPENAI_IMAGE_MODEL
    return settings.GEMINI_IMAGE_MODEL


def generate(
    prompt: str,
    *,
    image: Attached = None,
    plan: Attached = None,
    provider: str | None = None,
) -> AIImage:
    """`provider`: this one only, without the other as a fallback."""
    if not _openai(provider):
        return gemini.generate(prompt, image=image, plan=plan)
    try:
        return openai_images.generate(prompt, image=image, plan=plan)
    except ImageAIError as exc:
        down = exc.code != "image_ai_refused"
        if provider or not down or not settings.GEMINI_API_KEY:
            raise
        logger.warning("OpenAI could not draw (%s): Gemini does", exc.code)
    return gemini.generate(prompt, image=image, plan=plan)
