"""Card image validation and re-encoding (spec §8)."""

from __future__ import annotations

import io
import warnings
from typing import Any

from django.conf import settings
from django.core.files.base import ContentFile
from PIL import Image, PngImagePlugin, UnidentifiedImageError

from apps.cards.svg import clean_svg, looks_like_svg
from apps.collections_app.errors import ServiceError

#: Pillow format -> (extension, save kwargs)
FORMATS = {
    "JPEG": (".jpg", {"quality": 88, "optimize": True}),
    "PNG": (".png", {"optimize": True}),
    "WEBP": (".webp", {"quality": 88}),
}


#: Editors and AI tools write large compressed PNG text chunks (XMP, prompts…); the
#: default 1 MB cap refused such images although their metadata is dropped anyway.
#: Still bounded: a chunk cannot inflate past this.
PngImagePlugin.MAX_TEXT_CHUNK = max(PngImagePlugin.MAX_TEXT_CHUNK, 16 * 1024 * 1024)


def _invalid(detail: str, code: str = "invalid_image") -> ServiceError:
    return ServiceError(code, detail)


def clean_image(upload: Any) -> ContentFile:
    """Check size, format and pixel count, then re-encode (metadata dropped).

    SVG goes through ``clean_svg`` (allow-list, re-serialised) instead of Pillow.
    """
    if upload.size is None or upload.size > settings.FLASHCARDS_IMAGE_MAX_BYTES:
        raise _invalid("The image is too large (5 MB at most).", "image_too_large")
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
                    raise _invalid(
                        f"{fmt} images are not accepted: JPEG, PNG, WebP or SVG.",
                        "image_format",
                    )
                if width * height > settings.FLASHCARDS_IMAGE_MAX_PIXELS:
                    raise _invalid(
                        "The image has too many pixels.", "image_too_many_pixels"
                    )
                probe.verify()
            # verify() leaves the image unusable: decode again for real.
            with Image.open(io.BytesIO(data)) as img:
                img.seek(0)  # first frame of an animated image
                img.load()
                frame = img.copy()
    except ServiceError:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise _invalid(
            "The image has too many pixels.", "image_too_many_pixels"
        ) from exc
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
        raise _invalid("The file is not a readable image.") from exc
    if fmt == "JPEG" and frame.mode not in ("RGB", "L"):
        frame = frame.convert("RGB")
    ext, options = FORMATS[fmt]
    out = io.BytesIO()
    frame.save(out, fmt, **options)  # no exif= / icc: metadata is not copied
    return ContentFile(out.getvalue(), name=f"image{ext}")
