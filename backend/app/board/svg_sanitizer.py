"""Safe, backend-side validation of text-model generated SVG illustrations.

Ported from Avelut's ``LlmSvgObjectCache`` sanitizer but implemented with the
Python standard library (no browser DOMParser). The SVG is stored as data and
rendered as a picture by the Flutter client; scripts, foreign objects, event
handlers and external resources are never allowed through.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET

SVG_NS = "http://www.w3.org/2000/svg"
MAX_SVG_BYTES = 150 * 1024
DEFAULT_VIEWBOX = "0 0 800 500"

_FENCE_RE = re.compile(r"^\s*```(?:xml|svg)?\s*|\s*```\s*$", re.IGNORECASE)
_BARE_AMP_RE = re.compile(r"&(?!(?:[A-Za-z][A-Za-z0-9]+|#[0-9]+|#x[0-9a-fA-F]+);)")
_EVENT_HANDLER_RE = re.compile(r"\s+on[a-z]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", re.IGNORECASE)
_ALLOWED_TAGS = frozenset(
    {
        "svg", "g", "a", "rect", "circle", "ellipse", "line", "polyline",
        "polygon", "path", "text", "tspan", "defs", "marker", "linearGradient",
        "radialGradient", "stop", "title", "desc",
    }
)
_DENY_TAGS = frozenset({"script", "foreignObject", "image", "use", "iframe", "object", "embed"})


def _strip_markdown_and_extract(raw: str) -> str:
    text = (raw or "").strip()
    text = _FENCE_RE.sub("", text).strip()
    start = text.lower().find("<svg")
    end = text.lower().find("</svg>", start)
    if start < 0:
        raise ValueError("no <svg> root element was returned")
    if end < 0:
        # A truncated illustration must be sent back to the text model rather
        # than silently patched here.
        raise ValueError("svg is incomplete: missing closing </svg>")
    text = text[start : end + len("</svg>")]
    return _BARE_AMP_RE.sub("&amp;", text)


def _svg_number(value: str | None) -> float | None:
    if not value:
        return None
    m = re.match(r"\s*([0-9]+(?:\.[0-9]+)?)", value)
    return float(m.group(1)) if m else None


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def sanitize_svg(candidate: str, *, max_bytes: int = MAX_SVG_BYTES) -> str:
    """Validate and sanitize one SVG document.

    Raises ``ValueError`` with a short, model-actionable message on failure.
    """
    text = _strip_markdown_and_extract(candidate if isinstance(candidate, str) else "")
    if len(text.encode("utf-8")) > max_bytes:
        raise ValueError("svg is too large")
    text = re.sub(r"<script\b[^>]*>.*?</script\s*>", "", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<foreignObject\b[^>]*>.*?</foreignObject\s*>", "", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<script\b[^>]*/?>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<foreignObject\b[^>]*/?>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<image\b[^>]*>.*?</image\s*>", "", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<image\b[^>]*/?>", "", text, flags=re.IGNORECASE)
    text = _EVENT_HANDLER_RE.sub("", text)
    text = re.sub(r"(?:xlink:)?href\s*=\s*(?:\"[^\"]*\"|'[^']*')", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\bsrc\s*=\s*(?:\"[^\"]*\"|'[^']*')", "", text, flags=re.IGNORECASE)
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"invalid svg xml: {exc}") from None
    if _local_name(root.tag) != "svg":
        raise ValueError("root element must be svg")

    ET.register_namespace("", SVG_NS)
    for element in list(root.iter()):
        name = _local_name(element.tag)
        if name in _DENY_TAGS:
            raise ValueError(f"svg contains forbidden element {name!r}")
        if name not in _ALLOWED_TAGS:
            raise ValueError(f"unsupported svg element {name!r}")
        # Drop any literal namespace declarations: ElementTree re-emits the
        # namespace itself, and a duplicate `xmlns` produces invalid XML that
        # no SVG renderer can parse.
        element.attrib.pop("xmlns", None)
        for key in list(element.attrib):
            local_key = _local_name(key)
            if local_key == "xmlns":
                del element.attrib[key]
                continue
            if local_key.startswith("on") or local_key in {"href", "src"}:
                del element.attrib[key]
                continue
            value = element.attrib[key].lower()
            if ("url(" in value and "url(#" not in value) or "//" in value:
                del element.attrib[key]

    if "viewBox" not in root.attrib:
        # derive a viewBox from explicit width/height; else default. Then let the
        # renderer scale it to fit its (full-screen-or-larger) box without cropping.
        w = _svg_number(root.attrib.get("width"))
        h = _svg_number(root.attrib.get("height"))
        if w and h:
            root.attrib["viewBox"] = f"0 0 {w} {h}"
        else:
            root.attrib["viewBox"] = DEFAULT_VIEWBOX
    # scale to contain fully (no crop); let board size it big.
    root.attrib["preserveAspectRatio"] = "xMidYMid meet"
    root.attrib["width"] = "100%"
    root.attrib["height"] = "100%"

    # Ensure exactly one default SVG namespace on the root. ElementTree adds
    # `xmlns` itself for namespaced roots; for a bare `<svg>` we namespaced it
    # above. Never add a second literal `xmlns` attribute.
    if _local_name(root.tag) == "svg" and not root.tag.startswith("{"):
        root.tag = f"{{{SVG_NS}}}svg"

    serialized = ET.tostring(root, encoding="unicode", short_empty_elements=True).strip()
    # A large number of elements is a sign of a runaway generation; cap it.
    if sum(1 for _ in root.iter()) > 600:
        raise ValueError("svg contains too many elements")
    if len(serialized.encode("utf-8")) > max_bytes:
        raise ValueError("svg is too large")
    return serialized


__all__ = ["sanitize_svg", "MAX_SVG_BYTES", "DEFAULT_VIEWBOX"]
