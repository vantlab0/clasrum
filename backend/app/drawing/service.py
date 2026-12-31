"""Independent SVG Drawing Service (DRAW execution).

Pipeline::

    DrawingRequest -> Qwen 3.7 Flash (own request) -> validate/sanitize ->
    one controlled correction attempt -> DrawingResult

The service never touches speech, playback or the conversation: a slow
illustration can never block Grok's voice, and a finished illustration is
returned immediately (callers commit it to the board when ready).

Placement is not this service's job. The backend world layout engine decides
the final region; Qwen only produces the picture.
"""
from __future__ import annotations

import hashlib
import logging
from collections import OrderedDict
from dataclasses import dataclass
from xml.etree import ElementTree as ET

from app.drawing.svg_sanitizer import SVG_NS, SvgInfo, validate_svg
import re as _re
from app.config import Settings, get_settings
from app.drawing.contracts import DrawingRequest, DrawingResult
from app.drawing.errors import DrawingGenerationError
from app.drawing.prompts import DRAW_SYSTEM_PROMPT, correction_prompt, draw_user_prompt
from app.providers.errors import ProviderError
from app.providers.qwen_flash import ModelRequest, ModelProvider

logger = logging.getLogger(__name__)


def svg_content_hash(svg: str) -> str:
    return hashlib.sha256(svg.encode("utf-8")).hexdigest()


#: High-contrast teaching colours for a white board.
BRIGHT_ILLUSTRATION_PALETTE: tuple[str, ...] = (
    "#1A56DB",  # blue
    "#DC2626",  # red
    "#15803D",  # green
    "#B45309",  # amber
    "#7C3AED",  # violet
    "#0891B2",  # cyan
    "#C2410C",  # orange
    "#0F766E",  # teal
)
_DARK_NAMED = frozenset(
    {"black", "gray", "grey", "dimgray", "dimgrey", "darkgray", "darkgrey", "currentcolor"}
)
_LIGHT_NAMED = frozenset(
    {"white", "silver", "lightgray", "lightgrey", "gainsboro", "whitesmoke", "snow", "ivory"}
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
    """True for colours that would be invisible/muddy on a white board.

    Very light/white colours are rejected. Dark/saturated colours are fine.
    (Name kept for minimal churn; semantics are whiteboard-oriented now.)
    """
    raw = str(value or "").strip().lower()
    if not raw or raw in {"none", "transparent"} or raw.startswith("url("):
        return False
    name = raw.split()[0]
    if name in _LIGHT_NAMED or name == "white":
        return True
    # 'black' is fine on whiteboard; keep it.
    if name == "black":
        return False
    rgb = _parse_rgb(raw)
    if rgb is None:
        # Unknown named colors (e.g. currentcolor handled above) - leave alone.
        return False
    r, g, b = rgb
    high, low = max(rgb), min(rgb)
    luma = 0.2126 * r + 0.7152 * g + 0.0722 * b
    # Too light to read on a white board.
    if luma > 235:
        return True
    # Very light low-saturation gray.
    if (high - low) < 20 and luma > 210:
        return True
    return False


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
    # On a whiteboard, remove full-canvas backgrounds (white/light/none/missing-default-black).
    if fill is None:
        return True
    raw = str(fill).strip().lower()
    if raw in {"none", "transparent"}:
        return True
    if _is_dark_or_neutral(fill):
        return True
    # Also remove very dark full-canvas fills (blackboard-style SVGs).
    rgb = _parse_rgb(raw)
    if rgb is not None:
        luma = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
        if luma < 35:
            return True
    return False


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




class SvgStreamAccumulator:
    """Assembles a stream-friendly SVG progressively (balanced <g> flushes).

    Mounts the root <svg ...> + <defs>...</defs> shell once, then appends each
    completed top-level <g>...</g> group when its depth returns to zero.
    """

    def __init__(self) -> None:
        self.raw = ""
        self._shell: str | None = None
        self._groups: list[str] = []
        self._pending: str = ""
        self._group_depth = 0
        self._in_group = False

    def feed_text(self, chunk: str) -> str | None:
        if not chunk:
            return None
        self.raw += chunk
        if self._shell is None:
            lower = self.raw.lower()
            svg_start = lower.find("<svg")
            if svg_start < 0:
                return None
            tag_end = lower.find(">", svg_start)
            if tag_end < 0:
                return None
            defs_start = lower.find("<defs", tag_end)
            defs_end = lower.find("</defs>", tag_end)
            if defs_start != -1 and defs_end != -1:
                defs_end += len("</defs>")
                self._shell = self.raw[svg_start:defs_end]
                self._pending = self.raw[defs_end:]
            else:
                after = lower[tag_end + 1 :]
                if "<g" in after and "<defs" not in after:
                    self._shell = self.raw[svg_start:tag_end + 1]
                    self._pending = self.raw[tag_end + 1 :]
                elif "</svg>" in after and "<defs" not in after:
                    self._shell = self.raw[svg_start:tag_end + 1]
                    self._pending = self.raw[tag_end + 1 :]
                else:
                    return None
            return self._consume_pending(force=True)
        # only append the new chunk to pending
        self._pending += chunk
        return self._consume_pending(force=False)

    def _consume_pending(self, force: bool = False) -> str | None:
        if self._shell is None:
            return None
        emitted = force
        i = 0
        s = self._pending
        lower = s.lower()
        while i < len(s):
            next_open = lower.find("<g", i)
            next_close = lower.find("</g>", i)
            candidates = []
            if next_open != -1:
                nxt = next_open + 2
                if nxt <= len(s) and (nxt == len(s) or s[nxt] in " >\t\r\n/"):
                    candidates.append(("open", next_open))
            if next_close != -1:
                candidates.append(("close", next_close))
            if not candidates:
                break
            kind, pos = min(candidates, key=lambda x: x[1])
            if kind == "open":
                tag_end = lower.find(">", pos)
                if tag_end == -1:
                    break
                token = s[pos:tag_end + 1]
                self_closing = token.rstrip().endswith("/>")
                if not self_closing:
                    if self._group_depth == 0:
                        if not self._in_group:
                            prefix = s[:pos]
                            if prefix.strip() and "<svg" not in prefix.lower() and "</defs>" not in prefix.lower():
                                # keep stray comments/text before first group by dropping; defs already in shell
                                pass
                            s = s[pos:]
                            lower = s.lower()
                            self._in_group = True
                            self._group_depth = 1
                            i = (tag_end - pos) + 1
                            continue
                    else:
                        # If resuming a buffered in-progress top-level group, the
                        # pending buffer starts at its already-counted opening tag.
                        if pos == 0 and self._in_group:
                            i = tag_end + 1
                            continue
                        self._group_depth += 1
                i = tag_end + 1
            else:
                close_end = pos + len("</g>")
                if self._group_depth > 0:
                    self._group_depth -= 1
                    i = close_end
                    if self._group_depth == 0 and self._in_group:
                        group = s[:close_end]
                        self._groups.append(group)
                        s = s[close_end:]
                        lower = s.lower()
                        i = 0
                        self._in_group = False
                        emitted = True
                        continue
                else:
                    i = close_end
        self._pending = s
        if emitted:
            return self.renderable()
        return None

    def renderable(self) -> str | None:
        if self._shell is None:
            return None
        body = self._shell + "".join(self._groups)
        low = body.lower()
        if "</svg>" in low:
            end = low.rfind("</svg>") + len("</svg>")
            return body[:end]
        return body + "</svg>"

    def final_svg(self) -> str:
        raw = self.raw.strip()
        return raw if raw else (self.renderable() or "")

class SvgDrawingService:
    """Generates validated SVG illustrations with Qwen 3.7 Flash."""

    def __init__(
        self,
        provider: ModelProvider,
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
            request.title or "",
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
    async def _request_svg_streaming(self, request: DrawingRequest, *, on_partial_svg) -> str:
        user_prompt = draw_user_prompt(
            concept=request.concept,
            instruction=request.drawing_instruction,
            labels=request.labels,
            complexity=request.complexity,
            visual_style=request.visual_style,
            title=request.title,
        )
        req = ModelRequest(
            purpose="drawing",
            system_prompt=DRAW_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            schema_name="svg_illustration",
            temperature=0.35,
            max_tokens=4096,
            timeout_seconds=self.settings.drawing_timeout_seconds,
            response_mode="text",
        )
        acc = SvgStreamAccumulator()
        chunks: list[str] = []
        async for chunk in self.provider.stream_text(req):
            if not chunk:
                continue
            chunks.append(chunk)
            partial = acc.feed_text(chunk)
            if partial:
                try:
                    await on_partial_svg(partial)
                except Exception:
                    logger.debug("drawing.stream.partial_callback_failed", exc_info=True)
        raw = "".join(chunks).strip()
        if not raw:
            # fallback to non-streaming if stream yielded nothing
            raw = await self._request_svg(request)
        return _extract_svg_text(raw, {})

    async def _request_svg(self, request: DrawingRequest, *, feedback: str | None = None) -> str:
        user_prompt = draw_user_prompt(
            concept=request.concept,
            instruction=request.drawing_instruction,
            labels=request.labels,
            complexity=request.complexity,
            visual_style=request.visual_style,
            title=request.title,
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

    async def generate(
        self,
        request: DrawingRequest,
        *,
        on_partial_svg=None,
    ) -> DrawingResult:
        """Generate (or reuse) one validated illustration.

        Never raises for a recoverable drawing failure without first trying
        exactly one controlled correction; callers report the failure and keep
        the lesson going.

        When ``on_partial_svg`` is provided and the provider supports streaming,
        it is called with a renderable partial SVG string as balanced top-level
        <g> groups complete.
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
                feedback = correction_prompt(last_svg, last_error) if attempts > 1 else None
                if on_partial_svg is not None and attempts == 1 and hasattr(self.provider, "stream_text"):
                    raw = await self._request_svg_streaming(request, on_partial_svg=on_partial_svg)
                else:
                    raw = await self._request_svg(request, feedback=feedback)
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
    "BRIGHT_ILLUSTRATION_PALETTE",
    "SvgDrawingService",
    "normalize_illustration_svg",
    "svg_content_hash",
]
