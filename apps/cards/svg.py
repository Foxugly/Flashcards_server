"""SVG card images: parsed safely, checked against an allow-list, re-serialised.

A SVG can carry scripts, event handlers, external fetches and XML entities. Rather than
cleaning a hostile file, anything outside the allow-list is refused; what passes is
re-serialised from the parsed tree (comments, processing instructions and the XML
declaration are dropped). nginx also serves /media/ with a sandbox CSP.
"""

from __future__ import annotations

import codecs
import re
import xml.etree.ElementTree as ET  # noqa: S405 - only for serialising an already-safe tree

from defusedxml import DefusedXmlException
from defusedxml.ElementTree import fromstring

from apps.collections_app.errors import ServiceError

SVG_NS = "http://www.w3.org/2000/svg"
ET.register_namespace("", SVG_NS)

TAGS = frozenset(
    {
        "svg",
        "g",
        "defs",
        "title",
        "desc",
        "pattern",
        "clipPath",
        "mask",
        "linearGradient",
        "radialGradient",
        "stop",
        "path",
        "rect",
        "circle",
        "ellipse",
        "line",
        "polyline",
        "polygon",
        "text",
        "tspan",
    }
)
ATTRS = frozenset(
    {
        "id",
        "class",
        "role",
        "aria-label",
        "aria-hidden",
        "viewBox",
        "width",
        "height",
        "x",
        "y",
        "x1",
        "x2",
        "y1",
        "y2",
        "cx",
        "cy",
        "r",
        "rx",
        "ry",
        "fx",
        "fy",
        "d",
        "points",
        "transform",
        "fill",
        "fill-opacity",
        "fill-rule",
        "opacity",
        "stroke",
        "stroke-width",
        "stroke-opacity",
        "stroke-dasharray",
        "stroke-linecap",
        "stroke-linejoin",
        "stroke-miterlimit",
        "font-family",
        "font-size",
        "font-weight",
        "font-style",
        "letter-spacing",
        "text-anchor",
        "dominant-baseline",
        "dx",
        "dy",
        "patternUnits",
        "patternTransform",
        "patternContentUnits",
        "gradientUnits",
        "gradientTransform",
        "offset",
        "stop-color",
        "stop-opacity",
        "clip-path",
        "clip-rule",
        "mask",
        "preserveAspectRatio",
        "version",
    }
)
#: url(...) may only point inside the document (url(#id)).
_URL = re.compile(r"url\(\s*([^)]*)\)", re.IGNORECASE)
_LOCAL = re.compile(r"#[A-Za-z_][\w.-]*")
#: Deeper trees are refused (serialising them would overflow the stack).
MAX_DEPTH = 64


def _invalid(detail: str) -> ServiceError:
    return ServiceError("invalid_image", detail)


def _local_name(name: str) -> tuple[str | None, str]:
    if name.startswith("{"):
        ns, _, local = name[1:].partition("}")
        return ns, local
    return None, name


def looks_like_svg(data: bytes) -> bool:
    """SVG is text starting with « < » (after a BOM / blanks). A binary image can
    hold the bytes « <svg » by chance in its compressed data: it is not SVG."""
    head = data[:512].removeprefix(codecs.BOM_UTF8).lstrip().lower()
    return head.startswith(b"<") and b"<svg" in head


def _check_depth(root: ET.Element) -> None:
    stack = [(root, 1)]
    while stack:
        el, depth = stack.pop()
        if depth > MAX_DEPTH:
            raise _invalid("The SVG file is nested too deeply.")
        stack.extend((child, depth + 1) for child in el)


def clean_svg(data: bytes) -> bytes:
    """Return the re-serialised SVG, or raise ServiceError("invalid_image")."""
    try:
        root = fromstring(
            data, forbid_dtd=True, forbid_entities=True, forbid_external=True
        )
    except (DefusedXmlException, ET.ParseError, ValueError) as exc:
        raise _invalid(
            "The SVG file is not readable or uses forbidden XML features."
        ) from exc
    if root.tag != f"{{{SVG_NS}}}svg":
        raise _invalid("The file is not an SVG image.")
    _check_depth(root)
    for el in root.iter():
        if not isinstance(
            el.tag, str
        ):  # comments / PIs are not kept by the parser anyway
            raise _invalid("The SVG file contains forbidden content.")
        ns, tag = _local_name(el.tag)
        if ns != SVG_NS or tag not in TAGS:
            raise _invalid(f"The SVG element <{tag}> is not allowed.")
        for name, value in el.attrib.items():
            ans, attr = _local_name(name)
            if ans is not None or attr not in ATTRS:
                raise _invalid(f"The SVG attribute {attr!r} is not allowed.")
            if "\\" in value:  # CSS escapes could hide a url(...)
                raise _invalid("The SVG file contains forbidden content.")
            for target in _URL.findall(value):
                if not _LOCAL.fullmatch(target.strip().strip("'\"")):
                    raise _invalid("The SVG file refers to an external resource.")
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)
