"""Small versions of the cards' images, for the list. Made the first time they are
asked for, beside the image; a drawing (SVG) is already light."""

from __future__ import annotations

import io
import logging
import os

from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from PIL import Image

LOGGER = logging.getLogger(__name__)

SIZE = (320, 320)


def path(name: str) -> str:
    folder, file = os.path.split(name)
    return f"{folder}/thumb-{os.path.splitext(file)[0]}.jpg"


def url(name: str) -> str | None:
    if not name:
        return None
    if name.lower().endswith(".svg"):
        return default_storage.url(name)
    small = path(name)
    try:
        if not default_storage.exists(small):
            default_storage.save(small, ContentFile(_small(name)))
    except Exception:  # noqa: BLE001 - the list must open whatever a file holds
        LOGGER.warning("No thumbnail for %s", name, exc_info=True)
        return default_storage.url(name)
    return default_storage.url(small)


def _small(name: str) -> bytes:
    with default_storage.open(name, "rb") as f, Image.open(f) as image:
        image.draft("RGB", SIZE)  # a JPEG is decoded at a fraction of its size
        rgba = image.convert("RGBA")
    rgba.thumbnail(SIZE)
    flat = Image.new("RGB", rgba.size, "white")
    flat.paste(rgba, mask=rgba.getchannel("A"))
    out = io.BytesIO()
    flat.save(out, "JPEG", quality=80)
    return out.getvalue()


def delete_with(name: str) -> None:
    """The image and its small version."""
    default_storage.delete(name)
    default_storage.delete(path(name))
