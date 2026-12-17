"""Independent SVG Drawing Service (DRAW execution).

Pipeline::

    DrawingRequest -> Qwen 3.7 Flash (own request) -> validate/sanitize ->
    one controlled correction attempt -> DrawingResult

The service never touches speech, playback or the teaching request: a slow
illustration can never block the tutor's voice, and a finished illustration is
returned immediately even if its original speech anchor has already passed
(callers publish ``board.svg.ready`` the moment this returns).

Placement is deterministic and backend-owned: the model may *suggest* a
region, but :func:`allocate_region` decides the final normalized bounds from
the current board occupancy.
"""
from __future__ import annotations

import hashlib
import logging
from collections import OrderedDict
from dataclasses import dataclass
from typing import Iterable
from xml.etree import ElementTree as ET

from app.board.svg_sanitizer import SVG_NS, SvgInfo, validate_svg
from app.config import Settings, get_settings
from app.teaching.contracts import (
    DrawingRequest,
    DrawingResult,
)
from app.teaching.errors import DrawingGenerationError, ProviderError
from app.teaching.prompts import DRAW_SYSTEM_PROMPT, correction_prompt, draw_user_prompt
from app.teaching.providers import ModelRequest, TeachingModelProvider

logger = logging.getLogger(__name__)

#: Board margins (normalized) and minimum illustration size.
BOARD_MARGIN = 0.03
MIN_REGION_W = 0.22
MIN_REGION_H = 0.18
DEFAULT_REGION_W = 0.46
DEFAULT_REGION_H = 0.38
REGION_GAP = 0.02


def _overlaps(a: dict[str, float], b: dict[str, float]) -> bool:
    return (
        a["x"] < b["x"] + b["w"]
        and b["x"] < a["x"] + a["w"]
        and a["y"] < b["y"] + b["h"]
        and b["y"] < a["y"] + a["h"]
    )


def _bounds_of(item: dict) -> dict[str, float] | None:
    raw = item.get("bounds") if isinstance(item, dict) else None
    if isinstance(raw, dict):
        try:
            return {
                "x": float(raw.get("x", 0.0)),
                "y": float(raw.get("y", 0.0)),
                "w": float(raw.get("w", 0.0)),
                "h": float(raw.get("h", 0.0)),
            }
        except (TypeError, ValueError):
            return None
    position = item.get("position") if isinstance(item, dict) else None
    size = item.get("size") if isinstance(item, dict) else None
    if isinstance(position, dict) and isinstance(size, dict):
        try:
            return {
                "x": float(position.get("x", 0.0)),
                "y": float(position.get("y", 0.0)),
                "w": float(size.get("w", 0.0)),
                "h": float(size.get("h", 0.0)),
            }
        except (TypeError, ValueError):
            return None
    return None


def _candidate_slots(w: float, h: float) -> list[dict[str, float]]:
    """Preferred-first deterministic slots on a 2400x1350 normalized board.

    The first slot is the classic "diagram under the written line" area; the
    remaining slots tile the board top-to-bottom, left-to-right so repeated
    drawings never stack on top of each other.
    """
    left = BOARD_MARGIN
    right = 1.0 - BOARD_MARGIN - w
    top = BOARD_MARGIN
    bottom = 1.0 - BOARD_MARGIN - h
    slots: list[dict[str, float]] = [
        # Lower-right teaching area (keeps upper-left for writing).
        {"x": max(left, right - 0.04), "y": max(top, bottom - 0.10), "w": w, "h": h},
        # Upper-right.
        {"x": max(left, right - 0.04), "y": top, "w": w, "h": h},
        # Lower-left (below writing).
        {"x": left, "y": max(top, bottom - 0.10), "w": w, "h": h},
        # Center.
        {"x": max(left, (1.0 - w) / 2), "y": max(top, (1.0 - h) / 2), "w": w, "h": h},
    ]
    # Full deterministic tiling as a last resort.
    step_x = max(0.05, w * 0.55)
    step_y = max(0.05, h * 0.55)
    y = top
    while y <= bottom + 1e-6:
        x = left
        while x <= right + 1e-6:
            slots.append({"x": round(x, 4), "y": round(y, 4), "w": w, "h": h})
            x += step_x
        y += step_y
    return slots


def allocate_region(
    *,
    existing_objects: Iterable[dict] = (),
    available_region: dict[str, float] | None = None,
    preferred: str = "auto",
    width: float = DEFAULT_REGION_W,
    height: float = DEFAULT_REGION_H,
) -> dict[str, float]:
    """Choose non-overlapping normalized bounds for one illustration.

    ``available_region`` (if given) is the hard constraint; existing objects
    are obstacles.  Raises :class:`DrawingGenerationError` when the board has
    no room (the orchestrator then allocates a fresh page).
    """
    w = min(max(float(width), MIN_REGION_W), 1.0 - 2 * BOARD_MARGIN)
    h = min(max(float(height), MIN_REGION_H), 1.0 - 2 * BOARD_MARGIN)
    area = available_region or {}
    try:
        constraint = {
            "x": float(area.get("x", BOARD_MARGIN)),
            "y": float(area.get("y", BOARD_MARGIN)),
            "w": float(area.get("w", 1.0 - 2 * BOARD_MARGIN)),
            "h": float(area.get("h", 1.0 - 2 * BOARD_MARGIN)),
        }
    except (TypeError, ValueError):
        constraint = {
            "x": BOARD_MARGIN,
            "y": BOARD_MARGIN,
            "w": 1.0 - 2 * BOARD_MARGIN,
            "h": 1.0 - 2 * BOARD_MARGIN,
        }
    w = min(w, constraint["w"])
    h = min(h, constraint["h"])
    obstacles = [bounds for item in existing_objects if (bounds := _bounds_of(item))]

    if preferred in {"auto", "center"}:
        beside = region_beside_text(
            existing_objects, width=w, height=h, margin=BOARD_MARGIN
        )
        if beside is not None:
            return beside
        below = region_below_text(
            existing_objects, width=w, height=h, margin=BOARD_MARGIN
        )
        if below is not None:
            return below

    slots = _candidate_slots(w, h)
    if preferred in {"top", "bottom", "left", "right", "center"}:
        def rank(slot: dict[str, float]) -> float:
            cx, cy = slot["x"] + slot["w"] / 2, slot["y"] + slot["h"] / 2
            if preferred == "top":
                return cy
            if preferred == "bottom":
                return -cy
            if preferred == "left":
                return cx
            if preferred == "right":
                return -cx
            return abs(cx - 0.5) + abs(cy - 0.5)

        slots = sorted(slots, key=rank)

    for slot in slots:
        candidate = {
            "x": round(min(max(slot["x"], constraint["x"]), constraint["x"] + constraint["w"] - w), 4),
            "y": round(min(max(slot["y"], constraint["y"]), constraint["y"] + constraint["h"] - h), 4),
            "w": round(w, 4),
            "h": round(h, 4),
        }
        if candidate["x"] < 0 or candidate["y"] < 0:
            continue
        if candidate["x"] + candidate["w"] > 1.0 + 1e-6 or candidate["y"] + candidate["h"] > 1.0 + 1e-6:
            continue
        if all(not _overlaps(candidate, obstacle) for obstacle in obstacles):
            return candidate
    raise DrawingGenerationError(
        "no free board region for the illustration",
        details={"obstacles": len(obstacles)},
    )


def svg_content_hash(svg: str) -> str:
    return hashlib.sha256(svg.encode("utf-8")).hexdigest()


#: Bright, high-contrast teaching colours for a black board. No black, gray or
#: white ever survives illustration normalization.
BRIGHT_ILLUSTRATION_PALETTE: tuple[str, ...] = (
    "#00D9FF",  # cyan
    "#FFD740",  # yellow
    "#76FF03",  # green
    "#FF6EC7",  # pink
    "#9CC9E3",  # chalk blue
    "#FFB300",  # amber
    "#B388FF",  # violet
    "#FF8A65",  # coral
)
_NEUTRAL_NAMED = frozenset(
    {
        "black", "white", "gray", "grey", "silver", "darkgray", "darkgrey",
        "lightgray", "lightgrey", "dimgray", "dimgrey", "gainsboro",
        "whitesmoke", "snow", "ivory", "currentcolor",
    }
)


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _parse_rgb(value: str) -> tuple[int, int, int] | None:
    raw = str(value or "").strip().lower()
    if raw.startswith("#"):
        digits = raw[1:]
        if len(digits) == 3:
            digits = "".join(char * 2 for char in digits)
        if len(digits) in (6, 8):
            try:
                return tuple(int(digits[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]
            except ValueError:
                return None
    if raw.startswith("rgb"):
        numbers = [part for part in raw.replace("%", "").split(",") if part.strip().isdigit()]
        if len(numbers) >= 3:
            return tuple(int(part) for part in numbers[:3])  # type: ignore[return-value]
    return None


def _is_dark_or_neutral(value: object) -> bool:
    """True for black/white/gray and any low-saturation or dark colour."""
    raw = str(value or "").strip().lower()
    if not raw or raw in {"none", "transparent"} or raw.startswith("url("):
        return False
    if raw.split()[0] in _NEUTRAL_NAMED:
        return True
    rgb = _parse_rgb(raw)
    if rgb is None:
        return False
    high, low = max(rgb), min(rgb)
    return high < 120 or (high - low) < 32


def _as_float(value: object) -> float | None:
    raw = str(value or "").strip().rstrip("%")
    try:
        return float(raw)
    except ValueError:
        return None


def _viewbox_size(root: ET.Element) -> tuple[float, float] | None:
    view_box = str(root.attrib.get("viewBox") or "").replace(",", " ").split()
    if len(view_box) == 4:
        try:
            width, height = float(view_box[2]), float(view_box[3])
            if width > 0 and height > 0:
                return width, height
        except ValueError:
            pass
    width = _as_float(root.attrib.get("width"))
    height = _as_float(root.attrib.get("height"))
    if width and height:
        return width, height
    return None


def _is_background_rect(element: ET.Element, viewbox: tuple[float, float]) -> bool:
    width, height = viewbox
    x = _as_float(element.attrib.get("x", 0)) or 0.0
    y = _as_float(element.attrib.get("y", 0)) or 0.0
    w = _as_float(element.attrib.get("width"))
    h = _as_float(element.attrib.get("height"))
    if w is None or h is None:
        return False
    covers = (
        x <= width * 0.02
        and y <= height * 0.02
        and w >= width * 0.95
        and h >= height * 0.95
    )
    if not covers:
        return False
    fill = element.attrib.get("fill")
    # Missing fill defaults to black; white/black/gray or none backgrounds are
    # never wanted on a transparent board.
    return fill is None or _is_dark_or_neutral(fill) or str(fill).strip().lower() == "none"


def _normalize_style(value: str, counter: list[int]) -> str:
    kept: list[str] = []
    for declaration in str(value or "").split(";"):
        if ":" not in declaration:
            continue
        prop, _, raw = declaration.partition(":")
        prop, raw = prop.strip(), raw.strip()
        if not raw:
            continue
        if prop in {"fill", "stroke", "stop-color", "color"} and _is_dark_or_neutral(raw):
            raw = BRIGHT_ILLUSTRATION_PALETTE[counter[0] % len(BRIGHT_ILLUSTRATION_PALETTE)]
            counter[0] += 1
        kept.append(f"{prop}:{raw}")
    return ";".join(kept)


def normalize_illustration_svg(svg: str) -> str:
    """Transparent background + bright-only palette for educational SVGs.

    Removes full-canvas background rectangles and remaps every black, white,
    gray or low-saturation colour to a bright teaching colour. Already-bright
    colours are preserved.
    """
    try:
        root = ET.fromstring(svg)
    except ET.ParseError:
        return svg
    viewbox = _viewbox_size(root)
    if viewbox is not None:
        for parent in list(root.iter()):
            for child in list(parent):
                if _local_name(child.tag) == "rect" and _is_background_rect(child, viewbox):
                    parent.remove(child)
    counter = [0]
    for element in root.iter():
        for attr in ("fill", "stroke", "stop-color", "color"):
            if attr in element.attrib and _is_dark_or_neutral(element.attrib[attr]):
                element.set(
                    attr,
                    BRIGHT_ILLUSTRATION_PALETTE[counter[0] % len(BRIGHT_ILLUSTRATION_PALETTE)],
                )
                counter[0] += 1
        if "style" in element.attrib:
            cleaned = _normalize_style(element.attrib["style"], counter)
            if cleaned:
                element.set("style", cleaned)
            else:
                del element.attrib["style"]
    ET.register_namespace("", SVG_NS)
    return ET.tostring(root, encoding="unicode", short_empty_elements=True).strip()


def region_size_for_complexity(complexity: str) -> tuple[float, float]:
    """Backend-owned illustration footprint per complexity tier.

    Wider than the original boxes so the SVG fills the board width on a phone
    instead of rendering as a small stamp.
    """
    return {
        "simple": (0.50, 0.32),
        "medium": (0.62, 0.40),
        "detailed": (0.72, 0.46),
    }.get(complexity, (0.62, 0.40))


#: Board element types that participate in the vertical reading flow.
TEXT_LIKE_BOARD_TYPES = frozenset(
    {
        "write_text",
        "write_heading",
        "write_definition",
        "write_bullet_list",
        "write_table",
        "write_equation",
        "update_text",
        "update_equation",
    }
)

#: Content that can serve as the anchor for the next illustration. Includes
#: previously placed illustrations so repeated DRAWs stack in one column
#: instead of scattering across the board.
ANCHOR_BOARD_TYPES = TEXT_LIKE_BOARD_TYPES | {
    "svg_illustration",
    "draw_plan",
    "draw_diagram",
}


def region_beside_text(
    existing_objects: Iterable[dict],
    *,
    width: float,
    height: float,
    margin: float = BOARD_MARGIN,
    gap: float = 0.02,
) -> dict[str, float] | None:
    """Two-column slot: illustration to the right of the latest text block.

    Text keeps the left column; the drawing takes the remaining width on the
    right at the same vertical position. Returns ``None`` when there is not
    enough horizontal room or the area is occupied.
    """
    latest: dict[str, float] | None = None
    latest_bottom = -1.0
    obstacles: list[dict[str, float]] = []
    for item in existing_objects:
        bounds = _bounds_of(item)
        if bounds is None:
            continue
        obstacles.append(bounds)
        kind = str(item.get("type") or "")
        bottom = bounds["y"] + bounds["h"]
        if kind in TEXT_LIKE_BOARD_TYPES and bottom > latest_bottom:
            latest = bounds
            latest_bottom = bottom
    if latest is None:
        return None
    x = latest["x"] + latest["w"] + gap
    available = 1.0 - margin - x
    if available < MIN_REGION_W:
        return None
    w = min(max(float(width), MIN_REGION_W), available)
    h = min(max(float(height), MIN_REGION_H), 1.0 - 2 * margin)
    y = min(max(latest["y"], margin), 1.0 - margin - h)
    candidate = {"x": round(x, 4), "y": round(y, 4), "w": round(w, 4), "h": round(h, 4)}
    if any(_overlaps(candidate, obstacle) for obstacle in obstacles):
        return None
    return candidate


def region_below_text(
    existing_objects: Iterable[dict],
    *,
    width: float,
    height: float,
    margin: float = BOARD_MARGIN,
    gap: float = 0.015,
) -> dict[str, float] | None:
    """Preferred illustration slot: directly under the latest board content.

    Keeps the drawing visually attached to the explanation and lets it span at
    least the width of the text it follows. Returns ``None`` when the content
    reaches the bottom or the area is occupied.
    """
    latest: dict[str, float] | None = None
    latest_bottom = -1.0
    obstacles: list[dict[str, float]] = []
    for item in existing_objects:
        bounds = _bounds_of(item)
        if bounds is None:
            continue
        obstacles.append(bounds)
        kind = str(item.get("type") or "")
        bottom = bounds["y"] + bounds["h"]
        if kind in ANCHOR_BOARD_TYPES and bottom > latest_bottom:
            latest = bounds
            latest_bottom = bottom
    if latest is None:
        return None
    w = min(
        max(float(width), latest["w"], MIN_REGION_W),
        1.0 - 2 * margin,
    )
    h = min(max(float(height), MIN_REGION_H), 1.0 - 2 * margin)
    x = min(max(latest["x"], margin), 1.0 - margin - w)
    y = latest["y"] + latest["h"] + gap
    candidate = {"x": round(x, 4), "y": round(y, 4), "w": round(w, 4), "h": round(h, 4)}
    if candidate["y"] + h > 1.0 - margin:
        return None
    if any(_overlaps(candidate, obstacle) for obstacle in obstacles):
        return None
    return candidate


def _extract_svg_text(response_text: str, content: dict) -> str:
    """Prefer raw model text; tolerate a JSON-wrapped ``{"svg": ...}`` reply."""
    text = (response_text or "").strip()
    lowered = text.lower()
    if "<svg" in lowered and "</svg>" in lowered:
        start = lowered.find("<svg")
        end = lowered.rfind("</svg>") + len("</svg>")
        return text[start:end]
    for key in ("svg", "svg_content", "content", "illustration"):
        value = content.get(key) if isinstance(content, dict) else None
        if isinstance(value, str) and "<svg" in value.lower():
            return value
    return text


@dataclass
class _CacheEntry:
    result: DrawingResult


class SvgDrawingService:
    """Generates validated SVG illustrations with Qwen 3.7 Flash."""

    def __init__(
        self,
        provider: TeachingModelProvider,
        *,
        settings: Settings | None = None,
        max_correction_attempts: int | None = None,
        cache_size: int | None = None,
    ) -> None:
        self.provider = provider
        self.settings = settings or get_settings()
        self.max_correction_attempts = max(
            0,
            int(
                self.settings.drawing_max_correction_attempts
                if max_correction_attempts is None
                else max_correction_attempts
            ),
        )
        self._cache_size = max(
            1,
            int(self.settings.drawing_cache_size if cache_size is None else cache_size),
        )
        self._cache: OrderedDict[str, DrawingResult] = OrderedDict()
        self.generation_count = 0

    # -- cache ------------------------------------------------------------
    @staticmethod
    def _cache_key(request: DrawingRequest) -> str:
        parts = [
            request.concept.strip().lower(),
            request.drawing_instruction.strip().lower(),
            request.visual_style,
            request.complexity,
            "|".join(label.strip().lower() for label in request.labels),
        ]
        return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()

    def _cache_get(self, key: str) -> DrawingResult | None:
        result = self._cache.get(key)
        if result is not None:
            self._cache.move_to_end(key)
        return result

    def _cache_put(self, key: str, result: DrawingResult) -> None:
        self._cache[key] = result
        self._cache.move_to_end(key)
        while len(self._cache) > self._cache_size:
            self._cache.popitem(last=False)

    # -- generation -------------------------------------------------------
    async def _request_svg(self, request: DrawingRequest, *, feedback: str | None = None) -> str:
        user_prompt = draw_user_prompt(
            concept=request.concept,
            instruction=request.drawing_instruction,
            labels=request.labels,
            complexity=request.complexity,
        )
        if feedback:
            user_prompt += "\n\n" + feedback
        response = await self.provider.complete(
            ModelRequest(
                purpose="drawing",
                system_prompt=DRAW_SYSTEM_PROMPT,
                user_prompt=user_prompt,
                schema_name="svg_illustration",
                temperature=0.35,
                max_tokens=4096,
                timeout_seconds=self.settings.drawing_timeout_seconds,
                response_mode="text",
            )
        )
        return _extract_svg_text(response.raw_text, response.content)

    async def generate(self, request: DrawingRequest) -> DrawingResult:
        """Generate (or reuse) one validated illustration.

        Never raises for a recoverable drawing failure without first trying
        exactly one controlled correction; callers report the failure and keep
        teaching.
        """
        if request.output_format != "svg":
            raise DrawingGenerationError(f"unsupported output format {request.output_format!r}")
        key = self._cache_key(request)
        cached = self._cache_get(key)
        if cached is not None:
            return cached.model_copy(update={"drawing_id": request.drawing_id, "cached": True})

        attempts = 0
        last_error = "unknown validation error"
        last_svg = ""
        while attempts <= self.max_correction_attempts:
            attempts += 1
            try:
                raw = await self._request_svg(
                    request,
                    feedback=correction_prompt(last_svg, last_error) if attempts > 1 else None,
                )
            except ProviderError as exc:
                raise DrawingGenerationError(
                    f"drawing model unavailable: {exc.message}", details=exc.details
                ) from exc
            last_svg = raw
            try:
                info: SvgInfo = validate_svg(raw)
                # Illustrations go on a black board: no background fill and no
                # black/gray ink. Bright colours are preserved.
                normalized = normalize_illustration_svg(info.svg)
                if normalized != info.svg:
                    info = validate_svg(normalized)
            except ValueError as exc:
                last_error = str(exc)
                logger.info(
                    "drawing.svg.invalid drawing=%s attempt=%s error=%s",
                    request.drawing_id,
                    attempts,
                    last_error,
                )
                continue
            self.generation_count += 1
            result = DrawingResult(
                drawing_id=request.drawing_id,
                svg_content=info.svg,
                view_box=info.view_box,
                element_count=info.element_count,
                content_hash=svg_content_hash(info.svg),
                attempts=attempts,
            )
            self._cache_put(key, result)
            logger.info(
                "drawing.svg.ready drawing=%s lesson=%s elements=%s attempts=%s bytes=%s",
                request.drawing_id,
                request.lesson_id,
                info.element_count,
                attempts,
                len(info.svg.encode("utf-8")),
            )
            return result
        raise DrawingGenerationError(
            "the drawing model did not produce a valid SVG after correction",
            details={"attempts": attempts, "last_error": last_error},
        )


__all__ = [
    "BOARD_MARGIN",
    "DEFAULT_REGION_H",
    "DEFAULT_REGION_W",
    "MIN_REGION_H",
    "MIN_REGION_W",
    "BRIGHT_ILLUSTRATION_PALETTE",
    "SvgDrawingService",
    "allocate_region",
    "normalize_illustration_svg",
    "region_below_text",
    "region_beside_text",
    "region_size_for_complexity",
    "svg_content_hash",
]
