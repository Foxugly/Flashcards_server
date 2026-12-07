"""SVG card images: strict allow-list, refused rather than cleaned (import plan)."""

from __future__ import annotations

from pathlib import Path

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.cards.images import clean_image
from apps.cards.svg import looks_like_svg
from apps.collections_app.errors import ServiceError

DATA = (
    Path(__file__).resolve().parent.parent
    / "data"
    / "flashcards-water-polo"
    / "illustrations"
)
NS = b'xmlns="http://www.w3.org/2000/svg"'
OK = b"<svg " + NS + b' viewBox="0 0 10 10"><rect width="10" fill="url(#p)"/></svg>'


def _svg(body: bytes, name: str = "x.svg") -> SimpleUploadedFile:
    return SimpleUploadedFile(name, body)


def test_a_plain_svg_is_kept_as_svg() -> None:
    out = clean_image(_svg(OK))
    assert out.name.endswith(".svg")
    assert b"<rect" in out.read()


@pytest.mark.parametrize(
    "body",
    [
        b"<svg " + NS + b"><script>alert(1)</script></svg>",
        b"<svg " + NS + b' onload="alert(1)"></svg>',
        b"<svg " + NS + b' xmlns:x="http://www.w3.org/1999/xlink">'
        b'<image x:href="https://evil.example/a.png"/></svg>',
        b"<svg " + NS + b'><rect fill="url(https://evil.example/x)"/></svg>',
        b"<svg " + NS + b"><foreignObject><div/></foreignObject></svg>",
        b"<svg "
        + NS
        + b"><style>@import url(https://evil.example/a.css);</style></svg>",
        b'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
        b"<svg " + NS + b"><text>&x;</text></svg>",
        b"not xml at all",
        b'<html xmlns="http://www.w3.org/1999/xhtml"/>',
    ],
    ids=[
        "script",
        "onload",
        "external-href",
        "external-url",
        "foreignObject",
        "style",
        "xxe",
        "garbage",
        "not-svg",
    ],
)
def test_dangerous_or_foreign_svg_is_refused(body: bytes) -> None:
    with pytest.raises(ServiceError) as exc:
        clean_image(_svg(body))
    assert exc.value.code == "invalid_image"


def test_every_real_illustration_passes() -> None:
    files = sorted(DATA.glob("WP-*.svg"))
    assert len(files) == 86
    for f in files:
        out = clean_image(SimpleUploadedFile(f.name, f.read_bytes()))
        assert out.name.endswith(".svg"), f.name


def test_deep_nesting_is_refused_not_a_crash() -> None:
    body = b"<svg " + NS + b">" + b"<g>" * 1200 + b"</g>" * 1200 + b"</svg>"
    with pytest.raises(ServiceError) as exc:
        clean_image(_svg(body))
    assert exc.value.code == "invalid_image"


def test_css_escapes_in_attributes_are_refused() -> None:
    body = b"<svg " + NS + b'><rect fill="\\75 rl(https://evil.example/x)"/></svg>'
    with pytest.raises(ServiceError):
        clean_image(_svg(body))


def test_binary_image_containing_svg_bytes_is_not_svg() -> None:
    """Compressed PNG data can hold « <svg » by chance (a real upload did)."""
    png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 200 + b"<SvG" + b"\x00" * 100
    assert not looks_like_svg(png)
    assert looks_like_svg(
        b"\xef\xbb\xbf  <!-- c --><svg xmlns='http://www.w3.org/2000/svg'/>"
    )
    assert looks_like_svg(b"<!DOCTYPE svg><svg/>")
