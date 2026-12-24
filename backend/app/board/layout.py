"""Continuous horizontal world layout engine.

The board is one surface: fixed vertical height (``y`` in ``[0, 1]``) and
unbounded horizontal width (``x >= 0``).  This module is the backend placement
authority: every piece of content is measured, given a non-overlapping world
rectangle and only then persisted as a board event.

Coordinate system
-----------------
World units are board-height units: one unit equals the viewport height, so
``y`` is naturally bounded by 1 and ``x`` grows to the right.  This is the same
unit the Flutter renderer uses (``BoardTransform`` in
``app/lib/blackboard/model/board_transform.dart``).

Flow model
----------
There are no pages and no fixed text/visual lanes.  Content flows in a
reading column: new content is placed below the preceding content of the same
kind.  When the column is full, a new horizontal region opens to the right of
everything written so far.  Visuals may sit beside the text they illustrate
when the remaining horizontal space allows it.  Regions are reserved against
the persisted document *and* against in-flight reservations, so a concurrent
DRAW and WRITE can never claim the same space.
"""
from __future__ import annotations

import asyncio
import contextvars
import math
import threading
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from app.board.world import (
    LEGACY_ASPECT,
    MAX_WORLD_HEIGHT,
    MIN_WORLD_HEIGHT,
    MIN_WORLD_WIDTH,
    clamp_world_height,
    clamp_world_width,
    element_world_rect,
    project_document,
)

EPS = 1e-6

# ---------------------------------------------------------------------------
# World geometry constants
# ---------------------------------------------------------------------------

#: Horizontal margin at the left edge of a region.
WORLD_MARGIN_X = 0.035
#: Vertical margin kept at the top/bottom of the fixed board height.
WORLD_MARGIN_Y = 0.045

#: Natural lecture column (in board-height units).  Text wraps here; it is not
#: a page and not a device width.
TEXT_COLUMN_WIDTH = 0.62
#: Preferred width for a standalone illustration.
VISUAL_COLUMN_WIDTH = 0.42
#: Gap between unrelated elements.
ELEMENT_GAP = 0.016
#: Extra gap inserted between two teaching sections.
SECTION_GAP = 0.032
#: Gap between two horizontal writing regions.
REGION_GAP = 0.06
#: Right margin kept after the newest region.
REGION_RIGHT_MARGIN = 0.04

#: Smallest content box the engine will reserve.
MIN_WIDTH = MIN_WORLD_WIDTH
MIN_HEIGHT = MIN_WORLD_HEIGHT
#: A heading must leave at least this much room below it in its column for the
#: content it introduces; otherwise it moves to the next region instead of
#: being stranded at the bottom with its body text on the right.
MIN_HEADING_FOLLOW_HEIGHT = 0.16
#: A single teaching block never needs more than this width; wider content is
#: scaled into the board instead of shrinking the text.
MAX_WIDTH = 3.2
MAX_HEIGHT = 0.90

#: Fine scan step used only when the coarse flow cursor collides.
STEP_Y = 0.01


# ---------------------------------------------------------------------------
# Locks and in-flight reservations
# ---------------------------------------------------------------------------

_LAYOUT_LOCKS: dict[str, asyncio.Lock] = {}
_LAYOUT_LOCK_LOOPS: dict[str, asyncio.AbstractEventLoop] = {}


def board_layout_lock(lesson_id: str) -> asyncio.Lock:
    """Serialise placement+commit for one lesson in this process."""
    loop = asyncio.get_running_loop()
    if _LAYOUT_LOCK_LOOPS.get(lesson_id) is not loop:
        _LAYOUT_LOCKS[lesson_id] = asyncio.Lock()
        _LAYOUT_LOCK_LOOPS[lesson_id] = loop
    return _LAYOUT_LOCKS[lesson_id]


# In-flight reservations: a slow DRAW reserves its region before generating the
# SVG while the layout lock is released, so a concurrent WRITE cannot claim the
# same space.  Reservations are process-local; the commit-time guard in
# BoardService re-validates against the persisted document across processes.
_RESERVATIONS: dict[str, list[Rect]] = {}
_RESERVATIONS_LOCK = threading.RLock()


def reserve_world_region(lesson_id: str, rect: "Rect") -> None:
    with _RESERVATIONS_LOCK:
        _RESERVATIONS.setdefault(lesson_id, []).append(rect)


def release_world_region(lesson_id: str, rect: "Rect") -> None:
    with _RESERVATIONS_LOCK:
        entries = _RESERVATIONS.get(lesson_id)
        if not entries:
            return
        for index, entry in enumerate(entries):
            if entry == rect:
                entries.pop(index)
                break
        if not entries:
            _RESERVATIONS.pop(lesson_id, None)


def active_reservations(lesson_id: str) -> list["Rect"]:
    with _RESERVATIONS_LOCK:
        return list(_RESERVATIONS.get(lesson_id, ()))


# Client-reported avatar exclusion rect (world coordinates).  Optional: when a
# client reports it, placement treats it as an obstacle and prefers the space
# to its right instead of failing.
current_exclusion_rect: contextvars.ContextVar[tuple[float, float, float, float] | None] = (
    contextvars.ContextVar("clasrum_board_exclusion_rect", default=None)
)


@dataclass(frozen=True)
class LayoutProfile:
    """Responsive board profile (mirrors Flutter ``BoardProfile``).

    Selected from the real viewport dimensions reported by the client. The
    constants are validated against ``docs/contracts/event_types.json`` by both
    test suites so backend reservations and Flutter rendering never drift.
    """

    name: str
    viewport_width: float
    viewport_height: float
    text_scale: float
    column_width: float
    margin_x: float
    margin_y: float
    element_gap: float
    section_gap: float
    min_text_px: float
    min_heading_px: float
    max_heading_px: float
    bottom_reserved: float
    safety: float

    @classmethod
    def from_viewport(cls, width: float, height: float) -> "LayoutProfile":
        w = width if math.isfinite(width) and width > 0 else 800.0
        h = height if math.isfinite(height) and height > 0 else 600.0
        if h <= 520:
            return cls("mobile_landscape", w, h, 1.15, 0.74, 0.025, 0.055,
                       0.012, 0.024, 10.5, 15.0, 40.0, 0.12, 1.18)
        if w >= 1200 and h >= 700:
            return cls("desktop", w, h, 1.0, 0.62, 0.035, 0.045,
                       0.016, 0.032, 10.0, 14.0, 120.0, 0.0, 1.12)
        return cls("tablet", w, h, 1.05, 0.66, 0.035, 0.045,
                   0.015, 0.030, 10.5, 15.0, 52.0, 0.06, 1.14)

    def apply_to(self, config: "LayoutConfig") -> "LayoutConfig":
        return replace(
            config,
            margin_x=self.margin_x,
            margin_y=self.margin_y,
            element_gap=self.element_gap,
            section_gap=self.section_gap,
            text_column_width=self.column_width,
            text_scale=self.text_scale,
            min_text_px=self.min_text_px,
            min_heading_px=self.min_heading_px,
            max_heading_px=self.max_heading_px,
            bottom_reserved=self.bottom_reserved,
            safety=self.safety,
            viewport_height=self.viewport_height,
        )


current_layout_profile: contextvars.ContextVar[LayoutProfile | None] = (
    contextvars.ContextVar("clasrum_board_layout_profile", default=None)
)

#: Real painted bounds reported by the Flutter client (element id -> Rect).
#: Estimates reserve space; measurements keep the next block from leaving a
#: huge empty band under a wrapped line that rendered shorter than reserved.
current_measured_bounds: contextvars.ContextVar[dict[str, "Rect"] | None] = (
    contextvars.ContextVar("clasrum_board_measured_bounds", default=None)
)


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LayoutConfig:
    """Tunable geometry for the continuous world (board-height units)."""

    height: float = 1.0
    margin_x: float = WORLD_MARGIN_X
    margin_y: float = WORLD_MARGIN_Y
    element_gap: float = ELEMENT_GAP
    section_gap: float = SECTION_GAP
    region_gap: float = REGION_GAP
    text_column_width: float = TEXT_COLUMN_WIDTH
    visual_column_width: float = VISUAL_COLUMN_WIDTH
    min_width: float = MIN_WIDTH
    min_height: float = MIN_HEIGHT
    max_width: float = MAX_WIDTH
    max_height: float = MAX_HEIGHT
    #: Responsive typography multiplier (Flutter BoardProfile.textScale).
    text_scale: float = 1.0
    min_text_px: float = 0.0
    min_heading_px: float = 0.0
    max_heading_px: float = 0.0
    #: Bottom band kept clear for the live controls (world units).
    bottom_reserved: float = 0.0
    #: Extra height safety for text reservations.
    safety: float = 1.12
    #: Reference viewport height for the pixel floors/caps.
    viewport_height: float = 0.0
    #: Client-reported avatar rect (world coordinates).
    exclusion_rect: "Rect | None" = None

    @property
    def top(self) -> float:
        return self.margin_y

    @property
    def bottom(self) -> float:
        return max(
            self.top + self.min_height,
            self.height - self.margin_y - self.bottom_reserved,
        )

    @property
    def safe_height(self) -> float:
        return self.bottom - self.top

    @property
    def column_width(self) -> float:
        return min(self.text_column_width, self.max_width)


DEFAULT_CONFIG = LayoutConfig()


# ---------------------------------------------------------------------------
# Text metrics (mirror of Flutter's ChalkTextStyleSpec)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TextStyleMetrics:
    """Backend mirror of Flutter's ``ChalkTextStyleSpec``.

    Keep these numbers synchronised with
    ``app/lib/blackboard/render/chalk_text.dart``.  A parity test parses that
    file so drift fails the backend suite instead of silently under-reserving
    board space.
    """

    fraction: float
    letter_spacing_em: float = 0.01
    line_height: float = 1.28
    glyph_width_factor: float = 0.54


TEXT_STYLE_SPECS: dict[str, TextStyleMetrics] = {
    "h1": TextStyleMetrics(0.05058, 0.022),
    "h2": TextStyleMetrics(0.04158, 0.020),
    "h3": TextStyleMetrics(0.036, 0.018),
    "h4": TextStyleMetrics(0.0315, 0.015),
    "h5": TextStyleMetrics(0.02808, 0.012),
    "h6": TextStyleMetrics(0.02478, 0.010),
    "heading": TextStyleMetrics(0.05058, 0.022),
    "subheading": TextStyleMetrics(0.04158, 0.020),
    "body": TextStyleMetrics(0.0357, 0.010),
    "small": TextStyleMetrics(0.0281, 0.010),
    "equation": TextStyleMetrics(0.0413, 0.005),
    "definition": TextStyleMetrics(0.0357, 0.010),
    "definitionTerm": TextStyleMetrics(0.0413, 0.015),
    "bullet": TextStyleMetrics(0.0338, 0.010),
    "numbered": TextStyleMetrics(0.0338, 0.010),
    "label": TextStyleMetrics(0.0263, 0.010),
    "caption": TextStyleMetrics(0.0244, 0.010),
    "note": TextStyleMetrics(0.03, 0.010),
    "code": TextStyleMetrics(0.0281, 0.0, line_height=1.35, glyph_width_factor=0.62),
}

# Backwards-compatible aliases for older callers/tests.
BODY_FONT_NORM_H = TEXT_STYLE_SPECS["body"].fraction
HEADING_SCALE = {
    level: TEXT_STYLE_SPECS[f"h{level}"].fraction / BODY_FONT_NORM_H
    for level in range(1, 7)
}

TEXT_LIKE_EVENT_TYPES = frozenset(
    {
        "write_text", "write_heading", "write_definition", "write_bullet_list",
        "update_text", "add_text", "text", "write_table", "write_equation",
    }
)

#: Payload geometry hint written by the world engine.  Flutter ignores it; the
#: backend uses it as the durable flow cursor so placement is deterministic
#: across reconnects without a mutable document cursor.
LAYOUT_CURSOR_KEY = "layout_cursor"


class LayoutNoSpaceError(RuntimeError):
    """Raised when an element cannot be placed without overlapping the board."""

    code = "no_board_space"

    def __init__(self, message: str = "no free board region for element", *, kind: str = "element"):
        super().__init__(message)
        self.kind = kind
        self.retryable = True


# ---------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------


def _r(value: float) -> float:
    rounded = round(float(value), 4)
    return 0.0 if rounded == 0 else rounded


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    w: float
    h: float

    @property
    def x2(self) -> float:
        return self.x + self.w

    @property
    def y2(self) -> float:
        return self.y + self.h

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2

    @property
    def area(self) -> float:
        return max(0.0, self.w) * max(0.0, self.h)

    def clamp_to_board(self, config: LayoutConfig = DEFAULT_CONFIG) -> "Rect":
        """Clamp vertically into the fixed board area; x only grows right."""
        w = clamp_world_width(min(max(self.w, config.min_width), config.max_width))
        h = clamp_world_height(min(max(self.h, config.min_height), config.max_height, config.safe_height))
        x = max(0.0, self.x)
        y = min(max(config.top, self.y), max(config.top, config.bottom - h))
        return Rect(_r(x), _r(y), _r(w), _r(h))

    def intersects(self, other: "Rect") -> bool:
        return not (
            self.x2 <= other.x + EPS
            or other.x2 <= self.x + EPS
            or self.y2 <= other.y + EPS
            or other.y2 <= self.y + EPS
        )

    def contains(self, other: "Rect") -> bool:
        return (
            other.x >= self.x - EPS
            and other.y >= self.y - EPS
            and other.x2 <= self.x2 + EPS
            and other.y2 <= self.y2 + EPS
        )

    def padded(self, gap: float) -> "Rect":
        return Rect(self.x - gap, self.y - gap, self.w + 2 * gap, self.h + 2 * gap)

    def union(self, other: "Rect") -> "Rect":
        x = min(self.x, other.x)
        y = min(self.y, other.y)
        return Rect(x, y, max(self.x2, other.x2) - x, max(self.y2, other.y2) - y)

    def as_payload(self) -> dict[str, float]:
        return {"x": _r(self.x), "y": _r(self.y), "w": _r(self.w), "h": _r(self.h)}


@dataclass
class Occupied:
    rect: Rect
    element_id: str | None = None
    group_id: str | None = None
    parent_id: str | None = None
    kind: str = "element"

    def related_to(self, group_id: str | None, parent_id: str | None) -> bool:
        if group_id and self.group_id and group_id == self.group_id:
            return True
        if parent_id and self.parent_id and parent_id == self.parent_id:
            return True
        return False


@dataclass
class LayoutState:
    """Occupied world rectangles plus the durable flow cursor."""

    config: LayoutConfig = field(default_factory=lambda: DEFAULT_CONFIG)
    entries: list[Occupied] = field(default_factory=list)
    cursor_x: float = WORLD_MARGIN_X
    cursor_y: float = WORLD_MARGIN_Y

    @property
    def occupied(self) -> list[Rect]:
        return [entry.rect for entry in self.entries]

    @property
    def world_right(self) -> float:
        return max((entry.rect.x2 for entry in self.entries), default=0.0)

    def add(
        self,
        rect: Rect,
        *,
        element_id: str | None = None,
        group_id: str | None = None,
        parent_id: str | None = None,
        kind: str = "element",
    ) -> None:
        self.entries.append(
            Occupied(rect, element_id=element_id, group_id=group_id, parent_id=parent_id, kind=kind)
        )

    def collides(
        self,
        rect: Rect,
        *,
        group_id: str | None = None,
        parent_id: str | None = None,
    ) -> bool:
        probe = rect.padded(self.config.element_gap)
        for entry in self.entries:
            if entry.related_to(group_id, parent_id):
                continue
            if probe.intersects(entry.rect):
                return True
        if self.config.exclusion_rect is not None:
            if probe.intersects(self.config.exclusion_rect):
                return True
        return False

    def set_cursor(self, x: float, y: float) -> None:
        self.cursor_x = _r(max(0.0, x))
        self.cursor_y = _r(min(max(self.config.top, y), self.config.bottom))


# ---------------------------------------------------------------------------
# Estimating sizes (world units)
# ---------------------------------------------------------------------------


def _wrapped_line_count(text: str, max_width: float, char_width: float) -> int:
    usable = max(char_width, max_width)
    lines = 0
    for raw in str(text).splitlines() or [""]:
        if not raw.strip():
            lines += 1
            continue
        current = 0.0
        for word in raw.split():
            word_width = len(word) * char_width
            if current <= 0:
                current = word_width
                lines += 1
                continue
            if current + char_width + word_width <= usable:
                current += char_width + word_width
            else:
                lines += 1
                current = word_width
    return max(1, lines)


def estimate_text_size(
    text: str,
    style: str | None = "body",
    *,
    font_scale: float = 1.0,
    max_width: float | None = None,
    heading_level: int | None = None,
    bold: bool = False,
    text_scale: float = 1.0,
    min_text_px: float = 0.0,
    min_heading_px: float = 0.0,
    max_heading_px: float = 0.0,
    viewport_height: float = 0.0,
    safety: float = 1.12,
) -> tuple[float, float]:
    """Estimate a text block's world size ``(w, h)`` in board-height units.

    Width and height share the same unit, so a single font size drives both
    dimensions; no viewport width is involved.
    """
    key = (style or "body").lower()
    if key.startswith("h") and key[1:].isdigit():
        key = f"h{max(1, min(6, int(key[1:])))}"
    if key in {"heading"} and heading_level:
        key = f"h{max(1, min(6, int(heading_level)))}"
    if key == "subheading" and heading_level:
        key = f"h{max(2, min(6, int(heading_level)))}"
    metrics = TEXT_STYLE_SPECS.get(key, TEXT_STYLE_SPECS["body"])
    scale = max(0.5, min(2.5, float(font_scale or 1.0))) * max(0.5, float(text_scale or 1.0))
    font = metrics.fraction * scale
    if viewport_height > 0:
        is_heading = key.startswith("h") or key in {"heading", "subheading"}
        px = font * viewport_height
        floor = float(min_heading_px if is_heading else min_text_px)
        if floor > 0 and px < floor:
            font = floor / viewport_height
            px = floor
        if is_heading and max_heading_px > 0 and px > max_heading_px:
            font = max_heading_px / viewport_height
    char_width = font * metrics.glyph_width_factor * (1.08 if bold else 1.0)
    char_width += font * metrics.letter_spacing_em
    usable = max_width if max_width and max_width > 0 else TEXT_COLUMN_WIDTH
    usable = max(metrics.fraction * 4, min(usable, MAX_WIDTH))
    longest = max(
        (len(line) for line in str(text).splitlines()),
        default=0,
    )
    natural = max(0.08, longest * char_width + 0.02)
    width = min(usable, max(natural, metrics.fraction * 3))
    lines = _wrapped_line_count(text, width - 0.02, char_width)
    # Conservative safety factor: the backend estimate must never be shorter
    # than the chalk renderer's real wrapped height, or the next block could
    # be placed on top of this one.
    height = lines * font * metrics.line_height * max(1.0, safety) + 0.012
    return _r(clamp_world_width(width)), _r(clamp_world_height(height))


def estimate_equation_size(latex: str, *, font_scale: float = 1.0) -> tuple[float, float]:
    metrics = TEXT_STYLE_SPECS["equation"]
    scale = max(0.5, min(2.5, float(font_scale or 1.0)))
    font = metrics.fraction * scale
    width = max(0.12, min(MAX_WIDTH, len(latex) * font * 0.52 + 0.03))
    height = font * metrics.line_height + 0.014
    return _r(width), _r(clamp_world_height(height))


def estimate_table_size(rows: int, columns: int, *, cell_chars: int = 14) -> tuple[float, float]:
    columns = max(1, min(8, int(columns)))
    rows = max(1, min(40, int(rows)))
    col_w = max(0.12, min(0.30, cell_chars * 0.012))
    width = min(MAX_WIDTH, columns * col_w + 0.04)
    height = min(MAX_HEIGHT, rows * 0.055 + 0.03)
    return _r(width), _r(clamp_world_height(height))


def _default_size(action: Mapping[str, Any], config: LayoutConfig = DEFAULT_CONFIG) -> tuple[float, float]:
    kind = str(action.get("kind") or action.get("type") or "text").lower()
    payload = action.get("payload") if isinstance(action.get("payload"), Mapping) else action
    data = payload or {}
    style = str(data.get("style") or kind).lower()
    font_scale = float(data.get("font_scale") or 1.0)
    text = str(data.get("text") or data.get("latex") or "")
    metrics = dict(
        text_scale=config.text_scale,
        min_text_px=config.min_text_px,
        min_heading_px=config.min_heading_px,
        max_heading_px=config.max_heading_px,
        viewport_height=config.viewport_height,
        safety=config.safety,
    )
    if kind in {"equation"} or style == "equation":
        return estimate_equation_size(str(data.get("latex") or text), font_scale=font_scale)
    if kind in {"table", "write_table"}:
        rows = data.get("rows")
        columns = data.get("columns")
        return estimate_table_size(
            len(rows) if isinstance(rows, list) else int(data.get("row_count") or 3),
            len(columns) if isinstance(columns, list) else int(data.get("column_count") or 3),
        )
    if kind in {
        "illustration", "svg", "diagram", "graph", "visual", "drawing", "visual_lane",
    }:
        return _r(config.visual_column_width), _r(0.38)
    explicit_width = _as_float(data.get("max_width"))
    usable_width = explicit_width if explicit_width and explicit_width > 0 else config.column_width
    if kind in {"label", "caption"}:
        return estimate_text_size(
            text or "label", "label", font_scale=font_scale, **metrics
        )
    if kind in {"write_bullet_list", "bullet_list"}:
        items = [str(item) for item in (data.get("items") or [])]
        longest = max(items, key=len, default="")
        width, _ = estimate_text_size(
            longest or " ", "bullet", font_scale=font_scale,
            max_width=usable_width, **metrics
        )
        spec = TEXT_STYLE_SPECS["bullet"]
        line = spec.fraction * max(0.5, font_scale) * spec.line_height
        height = max(0.05, len(items) * line * max(1.0, config.safety) + 0.02)
        return _r(clamp_world_width(width)), _r(clamp_world_height(height))
    return estimate_text_size(
        text or " ",
        style,
        font_scale=font_scale,
        max_width=usable_width,
        heading_level=data.get("heading_level") if isinstance(data.get("heading_level"), int) else None,
        bold=bool(data.get("bold")),
        **metrics,
    )


# ---------------------------------------------------------------------------
# Reading a document into the world
# ---------------------------------------------------------------------------


def rect_from_element(
    element: Mapping[str, Any],
    config: LayoutConfig = DEFAULT_CONFIG,
) -> Rect | None:
    """World rectangle of a persisted element (already projected)."""
    raw = element_world_rect(element)
    if raw is None:
        return None
    x, y, w, h = raw
    if w <= 0 and h <= 0:
        return None
    rect = Rect(x, y, max(w, config.min_width), max(h, config.min_height))
    # Only the vertical axis is bounded by the board.
    h2 = min(rect.h, config.safe_height)
    y2 = min(max(config.top, rect.y), max(config.top, config.bottom - h2))
    return Rect(_r(max(0.0, rect.x)), _r(y2), _r(rect.w), _r(h2))


def _latest_layout_cursor(document: Mapping[str, Any]) -> tuple[float, float] | None:
    best: tuple[float, float] | None = None
    best_sequence = -1
    for element in document.get("elements", []) or []:
        if not isinstance(element, Mapping):
            continue
        if element.get("removed_at_sequence") is not None:
            continue
        payload = element.get("payload")
        if not isinstance(payload, Mapping):
            continue
        cursor = payload.get(LAYOUT_CURSOR_KEY)
        if not isinstance(cursor, Mapping):
            continue
        try:
            sequence = int(element.get("created_sequence") or 0)
        except (TypeError, ValueError):
            sequence = 0
        if sequence < best_sequence:
            continue
        try:
            best = (float(cursor.get("x")), float(cursor.get("y")))
            best_sequence = sequence
        except (TypeError, ValueError):
            continue
    return best


def build_layout_state(
    document: Mapping[str, Any] | None,
    config: LayoutConfig = DEFAULT_CONFIG,
    *,
    extra_occupied: Iterable[Rect] | None = None,
) -> LayoutState:
    """World layout state from a persisted document (legacy-projected)."""
    projected = project_document(document)
    state = LayoutState(config=config)
    measured = current_measured_bounds.get() or {}
    newest_measured: tuple[int, Rect] | None = None
    for element in projected.get("elements", []) or []:
        if not isinstance(element, Mapping):
            continue
        if element.get("removed_at_sequence") is not None:
            continue
        rect = rect_from_element(element, config)
        if rect is None:
            continue
        element_id = str(element.get("element_id") or "") or None
        if element_id and element_id in measured:
            # The client's painted bounds are authoritative: reserving the
            # estimated box for every element made columns look full long
            # before the ink reached the bottom, so a nearly empty region was
            # left behind when the next block opened a new one.
            raw = measured[element_id]
            fitted_h = min(max(raw.h, config.min_height), config.safe_height)
            fitted_y = min(max(config.top, raw.y), max(config.top, config.bottom - fitted_h))
            rect = Rect(max(0.0, raw.x), _r(fitted_y), _r(max(raw.w, config.min_width)), _r(fitted_h))
            try:
                sequence = int(element.get("created_sequence") or 0)
            except (TypeError, ValueError):
                sequence = 0
            if newest_measured is None or sequence >= newest_measured[0]:
                newest_measured = (sequence, rect)
        state.add(
            rect,
            element_id=element_id,
            group_id=str(element.get("group_id")) if element.get("group_id") else None,
            parent_id=str(element.get("parent_id")) if element.get("parent_id") else None,
            kind=str(element.get("type") or "element"),
        )
    for rect in extra_occupied or ():
        state.add(rect, kind="reservation")
    cursor = _latest_layout_cursor(projected)
    if newest_measured is not None:
        # A measured block is shorter than its reservation: continue right
        # under the ink instead of under the empty reserved band.
        measured_rect = newest_measured[1]
        state.set_cursor(
            measured_rect.x,
            measured_rect.y2 + config.element_gap,
        )
    elif cursor is not None:
        state.set_cursor(cursor[0], cursor[1])
    elif state.entries:
        # Deterministic fallback: continue below the newest content.
        newest = max(state.entries, key=lambda entry: (entry.rect.y2, entry.rect.x))
        state.set_cursor(newest.rect.x, newest.rect.y2 + config.element_gap)
    return state


# ---------------------------------------------------------------------------
# Placement result
# ---------------------------------------------------------------------------


@dataclass
class PlacementResult:
    ok: bool
    kind: str
    rect: Rect | None = None
    region: str | None = None
    reason: str | None = None
    payload_items: list[dict[str, Any]] | None = None

    def payload(self) -> dict[str, float]:
        if self.rect is None:
            return {}
        return self.rect.as_payload()


# ---------------------------------------------------------------------------
# The layout manager
# ---------------------------------------------------------------------------


class BlackboardLayoutManager:
    """The single backend authority for world placement.

    One instance represents one planning pass over a document snapshot.  It is
    safe to share across concurrent callers: reservations are serialised with a
    re-entrant lock.
    """

    def __init__(
        self,
        document: Mapping[str, Any] | None = None,
        config: LayoutConfig | None = None,
        *,
        extra_occupied: Iterable[Rect] | None = None,
    ):
        if config is None:
            config = DEFAULT_CONFIG
        exclusion = current_exclusion_rect.get()
        if exclusion is not None:
            config = replace(config, exclusion_rect=Rect(*exclusion))
        profile = current_layout_profile.get()
        if profile is not None:
            config = profile.apply_to(config)
        self.config = config
        self._lock = threading.RLock()
        self._extra_occupied = list(extra_occupied or ())
        self.refresh(document)

    def refresh(self, document: Mapping[str, Any] | None) -> None:
        with self._lock:
            self.document = document or {"elements": []}
            self.state = build_layout_state(
                self.document,
                self.config,
                extra_occupied=self._extra_occupied,
            )

    # -- public placement API ------------------------------------------------

    def place_element(
        self,
        kind: str,
        *,
        width: float | None = None,
        height: float | None = None,
        payload: Mapping[str, Any] | None = None,
        position_hint: str | None = None,
        side_preference: str | None = None,
        region: str | None = None,
        related_to: str | None = None,
        group_id: str | None = None,
        parent_id: str | None = None,
        element_id: str | None = None,
        section_break: bool = False,
        prefer_horizontal: bool = False,
    ) -> PlacementResult:
        """Place one element in the continuous world and reserve its region."""
        data = dict(payload or {})
        default_w, default_h = _default_size({"kind": kind, "payload": data}, self.config)
        w = _as_float(width) if width is not None else default_w
        h = _as_float(height) if height is not None else default_h
        w = clamp_world_width(w if w and w > 0 else default_w)
        h = clamp_world_height(h if h and h > 0 else default_h)
        if h > self.config.safe_height + EPS:
            return PlacementResult(False, kind, None, None, "element_taller_than_board")

        with self._lock:
            # Text wraps in the reading column; illustrations use their own
            # narrower preferred width unless explicitly sized.
            is_text = _is_text_placement(kind, data) or kind in TEXT_LIKE_EVENT_TYPES
            if is_text:
                prose = str(kind).lower() in {
                    "write_text", "text", "write_definition", "definition",
                    "write_bullet_list", "bullet_list",
                }
                if prose and not _as_float(data.get("max_width")):
                    # Prose gets the full reading column: a short sentence must
                    # not wrap inside a 10%-wide sliver and stack into a tower.
                    target_w = self.config.column_width
                else:
                    target_w = min(w, self.config.column_width)
                size = Rect(0, 0, target_w, h)
            else:
                size = Rect(0, 0, min(w, self.config.max_width), h)

            anchor = self._element_rect(related_to) or self._element_rect(data.get("related_to"))

            # 1. A visual sits beside the explanation it belongs to when the
            #    remaining horizontal space allows it.
            if not is_text and anchor is not None:
                beside = self._beside(anchor, size, side_preference)
                if beside is not None:
                    self.state.add(beside, element_id=element_id, group_id=group_id, parent_id=parent_id, kind=kind)
                    return PlacementResult(True, kind, beside, "beside_anchor")

            # 2. Natural reading flow from the durable cursor.
            rect = self._flow(size, section_break=section_break, group_id=group_id, parent_id=parent_id)
            if rect is not None and _is_heading_placement(kind, data):
                # Keep a heading with the content it introduces: a heading at
                # the very bottom of a column would be stranded there while
                # its paragraph opens the next region. A heading must not,
                # however, open a fresh region when its current column is
                # otherwise empty.
                column_has_prior_content = any(
                    entry.rect.x < rect.x + self.config.column_width
                    and entry.rect.x2 > rect.x
                    and entry.rect.y2 <= rect.y + EPS
                    for entry in self.state.entries
                )
                if (
                    column_has_prior_content
                    and rect.y2 + self.config.element_gap + MIN_HEADING_FOLLOW_HEIGHT
                    > self.config.bottom + EPS
                ):
                    rect = None
            if rect is None:
                # 3. Open a fresh region to the right of everything written.
                rect = self._new_region(size, group_id=group_id, parent_id=parent_id)
            if rect is None:
                return PlacementResult(False, kind, None, None, "no_space")

            self.state.add(rect, element_id=element_id, group_id=group_id, parent_id=parent_id, kind=kind)
            self._advance(rect, is_text=is_text)
            return PlacementResult(True, kind, rect, "world_flow")

    def place_text(self, payload: Mapping[str, Any], *, default_region: str | None = None) -> dict[str, Any]:
        """Position a text payload in the world. Raises on layout failure."""
        data = dict(payload)
        style = str(data.get("style") or "body").lower()
        kind = "equation" if style == "equation" else "text"
        max_width = _as_float(data.get("max_width"))
        result = self.place_element(
            kind,
            payload=data,
            width=max_width,
            position_hint=data.get("position_hint") or default_region,
            side_preference=data.get("side_preference"),
            related_to=data.get("related_concept"),
            element_id=data.get("element_id"),
            group_id=data.get("group_id"),
            parent_id=data.get("parent_id"),
        )
        if not result.ok or result.rect is None:
            raise LayoutNoSpaceError(kind=kind)
        data["position"] = {"x": result.rect.x, "y": result.rect.y}
        data["size"] = {"w": result.rect.w, "h": result.rect.h}
        data["region"] = result.region
        if not _as_float(data.get("max_width")):
            data["max_width"] = result.rect.w
        data[LAYOUT_CURSOR_KEY] = {"x": self.state.cursor_x, "y": self.state.cursor_y}
        return data

    def place_visual(
        self,
        *,
        width: float,
        height: float,
        related_to: str | None = None,
        side_preference: str | None = None,
        group_id: str | None = None,
    ) -> tuple[Rect, str]:
        """Reserve a region for an illustration generated outside the lock."""
        result = self.place_element(
            "illustration",
            width=width,
            height=height,
            related_to=related_to,
            side_preference=side_preference,
            group_id=group_id,
        )
        if not result.ok or result.rect is None:
            raise LayoutNoSpaceError(kind="illustration")
        return result.rect, result.region or "world_flow"

    def place_payload(
        self,
        payload: Mapping[str, Any],
        *,
        kind: str = "text",
        default_region: str | None = None,
    ) -> dict[str, Any]:
        data = dict(payload)
        result = self.place_element(
            kind,
            payload=data,
            region=default_region,
            position_hint=data.get("position_hint"),
            side_preference=data.get("side_preference"),
            group_id=data.get("group_id"),
            parent_id=data.get("parent_id"),
            element_id=data.get("element_id"),
        )
        if not result.ok or result.rect is None:
            raise LayoutNoSpaceError(kind=kind)
        data["position"] = {"x": result.rect.x, "y": result.rect.y}
        data["size"] = {"w": result.rect.w, "h": result.rect.h}
        data["region"] = result.region
        if _is_text_placement(kind, data) and not _as_float(data.get("max_width")):
            data["max_width"] = result.rect.w
        data[LAYOUT_CURSOR_KEY] = {"x": self.state.cursor_x, "y": self.state.cursor_y}
        return data

    def place_group(
        self,
        items: Iterable[Mapping[str, Any]],
        *,
        preferred_region: str | None = None,
        side_preference: str | None = None,
        group_id: str | None = None,
        related_to: str | None = None,
        kind: str = "diagram",
    ) -> PlacementResult:
        """Place a complete visual as one rigid group (all or nothing)."""
        entries = [dict(item) for item in items]
        if not entries:
            return PlacementResult(False, kind, None, None, "empty_group")
        bounds = self._group_bounds(entries)
        internal_group_id = group_id or f"group:{kind}:{entries[0].get('id') or 'anonymous'}"
        result = self.place_element(
            kind,
            width=bounds.w,
            height=bounds.h,
            related_to=related_to,
            side_preference=side_preference,
            group_id=group_id,
            element_id=group_id or str(entries[0].get("id") or "") or None,
        )
        if not result.ok or result.rect is None:
            return result
        origin_x, origin_y = result.rect.x - bounds.x, result.rect.y - bounds.y
        for item in entries:
            rect = Rect(
                origin_x + float(item.get("dx", 0.0)),
                origin_y + float(item.get("dy", 0.0)),
                max(self.config.min_width, float(item.get("width", 0.1))),
                max(self.config.min_height, float(item.get("height", 0.05))),
            ).clamp_to_board(self.config)
            self.state.add(
                rect,
                element_id=str(item.get("id") or "") or None,
                group_id=internal_group_id,
                parent_id=internal_group_id,
                kind=str(item.get("kind") or kind),
            )
            item["position"] = {"x": rect.x, "y": rect.y}
            item["size"] = {"w": rect.w, "h": rect.h}
        result.payload_items = entries
        return result

    def reserve(
        self,
        rect: Rect,
        *,
        element_id: str | None = None,
        group_id: str | None = None,
        parent_id: str | None = None,
        kind: str = "element",
    ) -> None:
        with self._lock:
            self.state.add(
                rect.clamp_to_board(self.config),
                element_id=element_id,
                group_id=group_id,
                parent_id=parent_id,
                kind=kind,
            )

    def available_area(self, region: str | None = None) -> Rect:
        """Free vertical band of the current reading column."""
        with self._lock:
            x = self.state.cursor_x
            y = self.state.cursor_y
            overlapping = [
                entry.rect
                for entry in self.state.entries
                if entry.rect.x < x + self.config.column_width + EPS
                and entry.rect.x2 > x - EPS
                and entry.rect.y2 > y - EPS
            ]
            bottom = max((r.y2 for r in overlapping), default=y)
            start = min(self.config.bottom, bottom + self.config.element_gap)
            return Rect(x, start, self.config.column_width, max(0.0, self.config.bottom - start))

    # -- internals -----------------------------------------------------------

    def _element_rect(self, element_id: Any) -> Rect | None:
        if not element_id:
            return None
        measured = current_measured_bounds.get() or {}
        for element in self.document.get("elements", []) or []:
            if not isinstance(element, Mapping):
                continue
            if element.get("element_id") == element_id and element.get("removed_at_sequence") is None:
                if str(element_id) in measured:
                    raw = measured[str(element_id)]
                    return Rect(raw.x, raw.y, raw.w, min(raw.h, self.config.safe_height))
                return rect_from_element(element, self.config)
        return None

    def _latest_text_rect(self) -> Rect | None:
        best: Rect | None = None
        best_sequence = -1
        for element in self.document.get("elements", []) or []:
            if not isinstance(element, Mapping):
                continue
            if element.get("removed_at_sequence") is not None:
                continue
            if str(element.get("type") or "") not in TEXT_LIKE_EVENT_TYPES:
                continue
            try:
                sequence = int(element.get("created_sequence") or 0)
            except (TypeError, ValueError):
                sequence = 0
            if sequence < best_sequence:
                continue
            rect = rect_from_element(element, self.config)
            if rect is None:
                continue
            best = rect
            best_sequence = sequence
        return best

    def _beside(self, anchor: Rect, size: Rect, side: str | None) -> Rect | None:
        gap = self.config.element_gap
        if side == "left":
            x = max(0.0, anchor.x - size.w - gap)
            if x >= anchor.x:
                return None
        else:
            x = anchor.x2 + gap
        y = min(max(self.config.top, anchor.y), max(self.config.top, self.config.bottom - size.h))
        rect = Rect(x, y, size.w, size.h)
        if self.state.collides(rect):
            return None
        return rect

    def _flow(
        self,
        size: Rect,
        *,
        section_break: bool,
        group_id: str | None,
        parent_id: str | None,
    ) -> Rect | None:
        """Find a free slot in the current column, preferring natural flow.

        Tries from the durable cursor downward first (preserves reading order).
        If the remaining tail of the column cannot fit the block, scans the
        column from the top to fill any leftover vertical gap before opening a
        new segment to the right.
        """
        config = self.config
        x = max(0.0, self.state.cursor_x)
        y = self.state.cursor_y + (config.section_gap if section_break else 0.0)
        y = min(max(config.top, y), config.bottom)

        def _scan(start_y: float) -> Rect | None:
            yy = start_y
            probes = 0
            while yy + size.h <= config.bottom + EPS and probes < 400:
                rect = Rect(x, yy, size.w, size.h)
                if not self.state.collides(rect, group_id=group_id, parent_id=parent_id):
                    return rect
                yy = _r(yy + STEP_Y)
                probes += 1
            return None

        # 1) Natural reading order: continue below the cursor.
        rect = _scan(y)
        if rect is not None:
            return rect
        # 2) Fill leftover vertical space earlier in this column before
        #    jumping to the next horizontal segment.
        if y > config.top + EPS:
            rect = _scan(config.top)
            if rect is not None:
                return rect
        return None

    def _new_region(
        self,
        size: Rect,
        *,
        group_id: str | None,
        parent_id: str | None,
    ) -> Rect | None:
        """Open a region right of everything written so far."""
        config = self.config
        anchor_x = max(self.state.world_right, self.state.cursor_x)
        exclusion = config.exclusion_rect
        if exclusion is not None:
            # The avatar is an obstacle: a fresh region starts right of it
            # instead of failing a tall block behind it.
            anchor_x = max(anchor_x, exclusion.x2)
        x = _r(anchor_x + config.region_gap)
        y = config.top
        probes = 0
        while y + size.h <= config.bottom + EPS and probes < 400:
            rect = Rect(x, y, size.w, size.h)
            if not self.state.collides(rect, group_id=group_id, parent_id=parent_id):
                self.state.cursor_x = x
                self.state.cursor_y = y
                return rect
            y = _r(y + STEP_Y)
            probes += 1
        return None

    def _advance(self, rect: Rect, *, is_text: bool) -> None:
        config = self.config
        if is_text:
            next_y = rect.y2 + config.element_gap
            if next_y + config.min_height > config.bottom:
                # Region is full: next content opens to the right.
                self.state.cursor_x = _r(
                    max(self.state.world_right, rect.x2) + config.region_gap
                )
                self.state.cursor_y = config.top
            else:
                # Keep cursor monotonic within the column when we filled a gap.
                if rect.x == self.state.cursor_x:
                    self.state.cursor_y = _r(max(self.state.cursor_y, next_y))
                else:
                    self.state.cursor_x = rect.x
                    self.state.cursor_y = _r(next_y)
        else:
            # A visual placed beside text must not move the reading cursor:
            # the explanation continues below the text it belongs to.
            if rect.x < self.state.cursor_x + config.column_width + EPS:
                self.state.cursor_y = _r(max(self.state.cursor_y, min(self.config.bottom - config.min_height, rect.y2 + config.element_gap)))
            else:
                self.state.cursor_x = rect.x
                self.state.cursor_y = _r(rect.y2 + config.element_gap)
        if self.state.cursor_y >= self.config.bottom - self.config.min_height:
            self.state.cursor_x = _r(max(self.state.world_right, rect.x2) + self.config.region_gap)
            self.state.cursor_y = self.config.top

    def _group_bounds(self, items: list[dict[str, Any]]) -> Rect:
        xs = [float(item.get("dx", 0.0)) for item in items]
        ys = [float(item.get("dy", 0.0)) for item in items]
        x2 = [float(item.get("dx", 0.0)) + float(item.get("width", 0.1)) for item in items]
        y2 = [float(item.get("dy", 0.0)) + float(item.get("height", 0.05)) for item in items]
        return Rect(min(xs), min(ys), max(x2) - min(xs), max(y2) - min(ys))


# ---------------------------------------------------------------------------
# Helpers kept for callers that still speak in actions/plans
# ---------------------------------------------------------------------------


def _as_float(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _is_heading_placement(kind: str, payload: Mapping[str, Any] | None) -> bool:
    data = payload or {}
    if str(kind or "").lower() in {"write_heading", "write_subheading", "heading", "subheading"}:
        return True
    style = str(data.get("style") or "").lower()
    return style in {"heading", "subheading"} or (
        style.startswith("h") and style[1:].isdigit()
    )


def _is_text_placement(kind: str, payload: Mapping[str, Any] | None) -> bool:
    data = payload or {}
    if str(kind or "").lower() in TEXT_LIKE_EVENT_TYPES:
        return True
    style = str(data.get("style") or "").lower()
    if style in {"equation", "table", "diagram", "illustration", "graph"}:
        return False
    return bool(data.get("text") or data.get("items") or data.get("term")) and not data.get("points")


def place_action(
    action: Mapping[str, Any],
    state: LayoutState,
    *,
    document: Mapping[str, Any] | None = None,
    default_region: str | None = None,
) -> dict[str, Any]:
    """Return a copy of *action* with world ``position`` and ``size``."""
    result = dict(action)
    action_type = str(action.get("type") or "")
    if action_type in {"annotate", "highlight", "focus", "erase", "clear"}:
        return result
    payload = result.get("payload") if isinstance(result.get("payload"), Mapping) else result
    data = dict(payload or {})
    w, h = _default_size({"kind": action.get("kind") or action_type, "payload": data}, state.config)
    size = result.get("size") if isinstance(result.get("size"), Mapping) else data.get("size")
    if isinstance(size, Mapping):
        w = _as_float(size.get("w")) or w
        h = _as_float(size.get("h")) or h

    manager = BlackboardLayoutManager(document or {"elements": []}, state.config)
    manager.state = state
    placement = manager.place_element(
        action.get("kind") or action_type,
        width=w,
        height=h,
        payload=data,
        position_hint=data.get("position_hint") or result.get("region") or default_region,
        side_preference=data.get("side_preference"),
        group_id=data.get("group_id"),
        parent_id=data.get("parent_id"),
    )
    if not placement.ok or placement.rect is None:
        raise LayoutNoSpaceError()
    rect = placement.rect
    result["region"] = placement.region
    result["position"] = {"x": rect.x, "y": rect.y}
    result["size"] = {"w": rect.w, "h": rect.h}
    if explicit := (result.get("position") if isinstance(result.get("position"), Mapping) else data.get("position")):
        if isinstance(result.get("payload"), Mapping):
            result["payload"] = {
                **data,
                "position": result["position"],
                "size": result["size"],
                "position_hint": explicit,
            }
    return result


def layout_plan(
    plan: Mapping[str, Any],
    document: Mapping[str, Any] | None = None,
    *,
    default_region: str | None = None,
) -> dict[str, Any]:
    """Assign collision-free world positions to all placeable actions."""
    manager = BlackboardLayoutManager(document)
    actions = [
        place_action(a, manager.state, document=document, default_region=default_region)
        if isinstance(a, Mapping)
        else a
        for a in (plan.get("actions") or [])
    ]
    out = dict(plan)
    out["actions"] = actions
    return out


__all__ = [
    "BODY_FONT_NORM_H",
    "BlackboardLayoutManager",
    "DEFAULT_CONFIG",
    "HEADING_SCALE",
    "LAYOUT_CURSOR_KEY",
    "LayoutConfig",
    "LayoutNoSpaceError",
    "LayoutProfile",
    "LayoutState",
    "Occupied",
    "PlacementResult",
    "Rect",
    "TEXT_COLUMN_WIDTH",
    "TEXT_STYLE_SPECS",
    "TEXT_LIKE_EVENT_TYPES",
    "TextStyleMetrics",
    "VISUAL_COLUMN_WIDTH",
    "active_reservations",
    "board_layout_lock",
    "build_layout_state",
    "current_exclusion_rect",
    "current_layout_profile",
    "current_measured_bounds",
    "estimate_equation_size",
    "estimate_table_size",
    "estimate_text_size",
    "layout_plan",
    "place_action",
    "rect_from_element",
    "release_world_region",
    "reserve_world_region",
]
