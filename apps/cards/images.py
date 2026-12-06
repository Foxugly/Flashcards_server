"""Card image validation and re-encoding (spec §8)."""

from __future__ import annotations

import io
import warnings
from typing import Any

from django.conf import settings
from django.core.files.base import ContentFile
from PIL import Image, UnidentifiedImageError

from apps.cards.svg import clean_svg, looks_like_svg
from apps.collections_app.errors import ServiceError

#: Pillow format -> (extension, save kwargs)
FORMATS = {
    "JPEG": (".jpg", {"quality": 88, "optimize": True}),
    "PNG": (".png", {"optimize": True}),
    "WEBP": (".webp", {"quality": 88}),
}


def _invalid(detail: str) -> ServiceError:
    return ServiceError("invalid_image", detail)


def clean_image(upload: Any) -> ContentFile:
    """Check size, format and pixel count, then re-encode (metadata dropped).

    SVG goes through ``clean_svg`` (allow-list, re-serialised) instead of Pillow.
    """
    if upload.size is None or upload.size > settings.FLASHCARDS_IMAGE_MAX_BYTES:
        raise _invalid("The image is too large (5 MB at most).")
    data = upload.read()
    if looks_like_svg(data):
        return ContentFile(clean_svg(data), name="image.svg")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data)) as probe:
                fmt = probe.format
                width, height = probe.size
                if fmt not in FORMATS:
                    raise _invalid("Only JPEG, PNG, WebP and SVG images are accepted.")
                if width * height > settings.FLASHCARDS_IMAGE_MAX_PIXELS:
                    raise _invalid("The image has too many pixels.")
                probe.verify()
            # verify() leaves the image unusable: decode again for real.
            with Image.open(io.BytesIO(data)) as img:
                img.seek(0)  # first frame of an animated image
                img.load()
                frame = img.copy()
    except ServiceError:
        raise
    except (
        UnidentifiedImageError,
        OSError,
        ValueError,
        SyntaxError,
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
    ) as exc:
        raise _invalid("The file is not a readable image.") from exc
    if fmt == "JPEG" and frame.mode not in ("RGB", "L"):
        frame = frame.convert("RGB")
    ext, options = FORMATS[fmt]
    out = io.BytesIO()
    frame.save(out, fmt, **options)  # no exif= / icc: metadata is not copied
    return ContentFile(out.getvalue(), name=f"image{ext}")
