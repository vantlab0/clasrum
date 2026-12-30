"""Strict, backend-side validation of model-generated SVG illustrations.

The SVG is data: it is rendered by Flutter as a picture and is never allowed
to execute.  Validation is deliberately conservative and model-actionable:

* XML is parsed with the standard library (no external entities / DTD).
* Only SVG-namespaced elements from a fixed allow-list survive.
* Only allow-listed attributes survive; ``on*`` handlers, ``href``/``src``,
  ``style`` expressions, external ``url()`` references and embedded HTML are
  removed or rejected.
* Colours, dimensions, text length, element count and path complexity are
  bounded before anything reaches the board.

``sanitize_svg`` keeps the historical ``str -> str`` signature; the richer
:func:`validate_svg` returns :class:`SvgInfo` for persistence metadata.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass

SVG_NS = "http://www.w3.org/2000/svg"
MAX_SVG_BYTES = 150 * 1024
DEFAULT_VIEWBOX = "0 0 800 500"
MAX_ELEMENTS = 600
MAX_DIMENSION = 4096.0
MIN_DIMENSION = 1.0
MAX_TEXT_CHARS = 2000
MAX_TEXT_NODE_CHARS = 300
MAX_PATH_COMMANDS = 400
MAX_TOTAL_PATH_COMMANDS = 4000
MAX_ATTRIBUTE_CHARS = 4000

_FENCE_RE = re.compile(r"^\s*```(?:xml|svg)?\s*|\s*```\s*$", re.IGNORECASE)
_BARE_AMP_RE = re.compile(r"&(?!(?:[A-Za-z][A-Za-z0-9]+|#[0-9]+|#x[0-9a-fA-F]+);)")
_DTD_RE = re.compile(r"<!(?:DOCTYPE|ENTITY)", re.IGNORECASE)

_ALLOWED_TAGS = frozenset(
    {
        "svg", "g", "a", "rect", "circle", "ellipse", "line", "polyline",
        "polygon", "path", "text", "tspan", "defs", "marker", "linearGradient",
        "radialGradient", "stop", "title", "desc", "symbol", "pattern",
    }
)
_DENY_TAGS = frozenset(
    {"script", "foreignObject", "image", "use", "iframe", "object", "embed", "style", "animate", "set"}
)

#: Attributes allowed on any element (structure/geometry/presentation).
_GLOBAL_ATTRS = frozenset(
    {
        "id", "class", "transform", "fill", "stroke", "stroke-width",
        "stroke-linecap", "stroke-linejoin", "stroke-dasharray", "opacity",
        "fill-opacity", "stroke-opacity", "marker-start", "marker-mid",
        "marker-end", "font-size", "font-family", "font-weight", "font-style",
        "text-anchor", "dominant-baseline", "letter-spacing", "dx", "dy",
        "rotate", "clip-path", "mask",
    }
)
_TAG_ATTRS: dict[str, frozenset[str]] = {
    "svg": frozenset({"viewBox", "preserveAspectRatio", "width", "height", "role", "aria-label"}),
    "rect": frozenset({"x", "y", "width", "height", "rx", "ry"}),
    "circle": frozenset({"cx", "cy", "r"}),
    "ellipse": frozenset({"cx", "cy", "rx", "ry"}),
    "line": frozenset({"x1", "y1", "x2", "y2"}),
    "polyline": frozenset({"points"}),
    "polygon": frozenset({"points"}),
    "path": frozenset({"d", "pathLength"}),
    "text": frozenset({"x", "y", "textLength", "lengthAdjust"}),
    "tspan": frozenset({"x", "y"}),
    "marker": frozenset(
        {"markerWidth", "markerHeight", "refX", "refY", "orient", "markerUnits", "viewBox"}
    ),
    "linearGradient": frozenset({"x1", "y1", "x2", "y2", "gradientUnits", "gradientTransform"}),
    "radialGradient": frozenset({"cx", "cy", "r", "fx", "fy", "gradientUnits", "gradientTransform"}),
    "stop": frozenset({"offset", "stop-color", "stop-opacity"}),
    "pattern": frozenset({"x", "y", "width", "height", "patternUnits", "patternContentUnits", "patternTransform", "viewBox", "preserveAspectRatio"}),
    "a": frozenset(),
    "symbol": frozenset({"viewBox", "preserveAspectRatio"}),
}

_COLOR_ATTRS = frozenset({"fill", "stroke", "stop-color"})
_URL_ATTRS = frozenset({"marker-start", "marker-mid", "marker-end", "clip-path", "mask"})
_SAFE_STYLE_PROPS = frozenset(
    {
        "fill", "stroke", "stroke-width", "stroke-linecap", "stroke-linejoin",
        "stroke-dasharray", "opacity", "fill-opacity", "stroke-opacity",
        "font-size", "font-family", "font-weight", "font-style", "text-anchor",
        "letter-spacing", "paint-order",
    }
)
_NAMED_COLORS = frozenset(
    {
        "none", "currentcolor", "transparent", "black", "white", "red", "green",
        "blue", "yellow", "orange", "purple", "brown", "pink", "gray", "grey",
        "cyan", "magenta", "lime", "navy", "teal", "olive", "maroon", "silver",
        "gold", "coral", "salmon", "khaki", "violet", "indigo", "turquoise",
        "beige", "ivory", "azure", "lavender", "crimson", "darkblue", "darkgreen",
        "darkred", "darkorange", "lightblue", "lightgreen", "lightgray",
        "lightgrey", "darkgray", "darkgrey",
    }
)
_HEX_COLOR_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")
_FUNC_COLOR_RE = re.compile(
    r"^(?:rgb|rgba|hsl|hsla)\(\s*[-0-9.%]+(?:\s*[, ]\s*[-0-9.%]+){2,3}\s*\)$",
    re.IGNORECASE,
)
_LOCAL_URL_RE = re.compile(r"^url\(\s*#([A-Za-z0-9_.:-]+)\s*\)$")
_NUMBER_RE = re.compile(r"^\s*(-?[0-9]+(?:\.[0-9]+)?)")
_PATH_COMMAND_RE = re.compile(r"[A-Za-z]")


@dataclass(frozen=True)
class SvgInfo:
    svg: str
    view_box: str
    element_count: int
    path_commands: int
    text_chars: int


def _strip_markdown_and_extract(raw: str) -> str:
    text = (raw or "").strip()
    text = _FENCE_RE.sub("", text).strip()
    start = text.lower().find("<svg")
    end = text.lower().find("</svg>", start)
    if start < 0:
        raise ValueError("no <svg> root element was returned")
    if end < 0:
        raise ValueError("svg is incomplete: missing closing </svg>")
    text = text[start : end + len("</svg>")]
    return _BARE_AMP_RE.sub("&amp;", text)


def _svg_number(value: str | None) -> float | None:
    if not value:
        return None
    match = _NUMBER_RE.match(value)
    return float(match.group(1)) if match else None


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _validate_color(value: str) -> bool:
    candidate = value.strip()
    lowered = candidate.lower()
    if lowered in _NAMED_COLORS:
        return True
    if _HEX_COLOR_RE.match(candidate):
        return True
    if _FUNC_COLOR_RE.match(candidate):
        return True
    return bool(_LOCAL_URL_RE.match(candidate))


def _validate_dimensions(root: ET.Element) -> None:
    for key in ("width", "height"):
        value = root.attrib.get(key)
        if value is None or value.endswith("%"):
            continue
        number = _svg_number(value)
        if number is None:
            raise ValueError(f"svg {key} must be a number or percentage")
        if number < MIN_DIMENSION or number > MAX_DIMENSION:
            raise ValueError(f"svg {key} must be between {MIN_DIMENSION:g} and {MAX_DIMENSION:g}")
    view_box = root.attrib.get("viewBox")
    if view_box is not None:
        parts = [p for p in re.split(r"[\s,]+", view_box.strip()) if p]
        if len(parts) != 4:
            raise ValueError("svg viewBox must have exactly four numbers")
        try:
            numbers = [float(p) for p in parts]
        except ValueError:
            raise ValueError("svg viewBox must contain numbers") from None
        if numbers[2] < MIN_DIMENSION or numbers[3] < MIN_DIMENSION:
            raise ValueError("svg viewBox width and height must be positive")
        if numbers[2] > 100000 or numbers[3] > 100000:
            raise ValueError("svg viewBox is unbounded")


def _sanitize_style(value: str) -> str:
    kept: list[str] = []
    for declaration in value.split(";"):
        if ":" not in declaration:
            continue
        prop, _, raw_value = declaration.partition(":")
        prop = prop.strip().lower()
        raw_value = raw_value.strip()
        if prop not in _SAFE_STYLE_PROPS or not raw_value:
            continue
        lowered = raw_value.lower()
        if any(token in lowered for token in ("url(", "expression", "@import", "javascript:", "behavior")):
            continue
        if prop in {"fill", "stroke"} and not _validate_color(raw_value):
            continue
        kept.append(f"{prop}:{raw_value}")
    return ";".join(kept)


def _sanitize_attributes(element: ET.Element, known_ids: set[str]) -> None:
    name = _local_name(element.tag)
    allowed = _GLOBAL_ATTRS | _TAG_ATTRS.get(name, frozenset())
    for key in list(element.attrib):
        local_key = _local_name(key)
        value = element.attrib[key]
        if local_key == "xmlns":
            del element.attrib[key]
            continue
        if local_key.startswith("on") or local_key in {"href", "src"}:
            del element.attrib[key]
            continue
        if local_key == "style":
            cleaned = _sanitize_style(value)
            if cleaned:
                element.attrib[key] = cleaned
            else:
                del element.attrib[key]
            continue
        if local_key not in allowed:
            del element.attrib[key]
            continue
        if len(value) > MAX_ATTRIBUTE_CHARS:
            del element.attrib[key]
            continue
        lowered = value.lower()
        if "javascript:" in lowered or "data:" in lowered or "//" in lowered:
            del element.attrib[key]
            continue
        if local_key in _COLOR_ATTRS and not _validate_color(value):
            del element.attrib[key]
            continue
        if local_key in _URL_ATTRS:
            match = _LOCAL_URL_RE.match(value.strip())
            if not match or match.group(1) not in known_ids:
                del element.attrib[key]
            continue


def _check_path(element: ET.Element) -> int:
    data = element.attrib.get("d") or ""
    commands = len(_PATH_COMMAND_RE.findall(data))
    if commands > MAX_PATH_COMMANDS:
        raise ValueError(f"svg path has too many commands ({commands} > {MAX_PATH_COMMANDS})")
    return commands


def validate_svg(candidate: str, *, max_bytes: int = MAX_SVG_BYTES) -> SvgInfo:
    """Validate, sanitize and describe one SVG document.

    Raises ``ValueError`` with a short, model-actionable message on failure.
    The returned ``svg`` is the only form that may be persisted or rendered.
    """
    text = _strip_markdown_and_extract(candidate if isinstance(candidate, str) else "")
    if _DTD_RE.search(text):
        raise ValueError("svg must not contain a DTD or entity declarations")
    if len(text.encode("utf-8")) > max_bytes:
        raise ValueError("svg is too large")
    text = re.sub(r"<script\b[^>]*>.*?</script\s*>", "", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<foreignObject\b[^>]*>.*?</foreignObject\s*>", "", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<script\b[^>]*/?>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<foreignObject\b[^>]*/?>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<image\b[^>]*>.*?</image\s*>", "", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(r"<image\b[^>]*/?>", "", text, flags=re.IGNORECASE)
    text = re.sub(r"<style\b[^>]*>.*?</style\s*>", "", text, flags=re.IGNORECASE | re.DOTALL)
    text = re.sub(
        r"\s+on[a-z]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", "", text, flags=re.IGNORECASE
    )
    text = re.sub(r"(?:xlink:)?href\s*=\s*(?:\"[^\"]*\"|'[^']*')", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\bsrc\s*=\s*(?:\"[^\"]*\"|'[^']*')", "", text, flags=re.IGNORECASE)

    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValueError(f"invalid svg xml: {exc}") from None
    if _local_name(root.tag) != "svg":
        raise ValueError("root element must be svg")

    elements = list(root.iter())
    if len(elements) > MAX_ELEMENTS:
        raise ValueError(f"svg contains too many elements (>{MAX_ELEMENTS})")
    for element in elements:
        name = _local_name(element.tag)
        if name in _DENY_TAGS:
            raise ValueError(f"svg contains forbidden element {name!r}")
        if name not in _ALLOWED_TAGS:
            raise ValueError(f"unsupported svg element {name!r}")

    _validate_dimensions(root)
    known_ids = {
        str(element.attrib["id"])
        for element in elements
        if element.attrib.get("id")
    }
    total_path_commands = 0
    text_chars = 0
    for element in elements:
        # Drop literal namespace declarations: ElementTree re-emits the
        # namespace itself and a duplicate `xmlns` is invalid XML.
        element.attrib.pop("xmlns", None)
        _sanitize_attributes(element, known_ids)
        if _local_name(element.tag) == "path":
            total_path_commands += _check_path(element)
        if _local_name(element.tag) in {"text", "tspan", "title", "desc"}:
            content = element.text or ""
            if len(content) > MAX_TEXT_NODE_CHARS:
                raise ValueError("svg text node is too long")
            text_chars += len(content)
    if total_path_commands > MAX_TOTAL_PATH_COMMANDS:
        raise ValueError("svg contains too much path complexity")
    if text_chars > MAX_TEXT_CHARS:
        raise ValueError("svg contains too much text")

    if "viewBox" not in root.attrib:
        width = _svg_number(root.attrib.get("width"))
        height = _svg_number(root.attrib.get("height"))
        if width and height:
            root.attrib["viewBox"] = f"0 0 {width:g} {height:g}"
        else:
            root.attrib["viewBox"] = DEFAULT_VIEWBOX
    root.attrib["preserveAspectRatio"] = "xMidYMid meet"
    root.attrib["width"] = "100%"
    root.attrib["height"] = "100%"

    ET.register_namespace("", SVG_NS)
    if not root.tag.startswith("{"):
        root.tag = f"{{{SVG_NS}}}svg"

    serialized = ET.tostring(root, encoding="unicode", short_empty_elements=True).strip()
    if len(serialized.encode("utf-8")) > max_bytes:
        raise ValueError("svg is too large")
    return SvgInfo(
        svg=serialized,
        view_box=str(root.attrib.get("viewBox") or DEFAULT_VIEWBOX),
        element_count=len(elements),
        path_commands=total_path_commands,
        text_chars=text_chars,
    )


def sanitize_svg(candidate: str, *, max_bytes: int = MAX_SVG_BYTES) -> str:
    """Validate and sanitize one SVG document, returning the safe SVG string."""
    return validate_svg(candidate, max_bytes=max_bytes).svg


__all__ = [
    "DEFAULT_VIEWBOX",
    "MAX_ELEMENTS",
    "MAX_SVG_BYTES",
    "SVG_NS",
    "SvgInfo",
    "sanitize_svg",
    "validate_svg",
]
