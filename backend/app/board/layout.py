"""Deterministic blackboard layout engine.

The text/visual model describes *what* to place; this module decides *where*.
It is the single backend authority for physical placement on the board.

Coordinate system
-----------------
There is exactly one convention, shared with Flutter: normalized coordinates,
origin at the top-left, ``x/y/w/h`` in ``[0, 1]``.  No pixel conversions happen
here - the client applies its own viewport transform.

Design rules
------------
* Existing elements are immutable obstacles; only new elements get positions.
* A new unrelated element is never placed over existing content.  If nothing
  fits (even after a bounded shrink inside readability limits) the placement
  fails explicitly with :class:`LayoutNoSpaceError` instead of silently
  overlapping or going off-board.
* Elements of the same layout group may overlap by design (table cells inside
  table bounds, labels on shapes, connected diagram parts).  A group is
  positioned and moved as one unit.
* Placement is deterministic for a given document + request sequence, and all
  state mutation is guarded by a re-entrant lock so concurrent tool calls
  cannot claim the same free region.
"""
from __future__ import annotations

import asyncio
import contextvars
import math
import threading
from dataclasses import dataclass, field, replace
from typing import Any, Iterable, Mapping

EPS = 1e-6

# One lock per lesson serializes "reconstruct document -> allocate region ->
# append event", so concurrent tool calls cannot claim the same free space.
_layout_locks: dict[str, asyncio.Lock] = {}
_MAX_LAYOUT_LOCKS = 256


def _prune_layout_locks() -> None:
    """Drop unlocked locks oldest-first so long-running processes do not
    retain one lock per lesson forever. A held lock is never removed."""
    while len(_layout_locks) > _MAX_LAYOUT_LOCKS:
        for oldest_id, oldest in list(_layout_locks.items()):
            if not oldest.locked():
                _layout_locks.pop(oldest_id, None)
                break
        else:
            break


def board_layout_lock(lesson_id: str) -> asyncio.Lock:
    """Return the async layout/commit lock for a lesson.

    Locks are bound to the running event loop; a lock created under a
    previous loop (tests, worker restart) is rebuilt instead of raising
    "bound to a different event loop".
    """
    lock = _layout_locks.get(lesson_id)
    if lock is not None:
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        # asyncio.Lock binds lazily to its first loop (stored as _loop);
        # calling _get_loop() itself would raise on a foreign loop, so
        # read the attribute directly and rebuild when bound elsewhere.
        bound_loop = getattr(lock, "_loop", None)
        if (
            running is not None
            and bound_loop is not None
            and bound_loop is not running
            and not lock.locked()
        ):
            lock = None
    if lock is None:
        lock = asyncio.Lock()
        _layout_locks[lesson_id] = lock
        _prune_layout_locks()
    return lock


#: Avatar exclusion rect (normalized x/y/w/h) published by the realtime hub
#: for the connected client while it executes a board tool call. The
#: layout manager folds it into its config so placement never enters the
#: avatar area. None (default) = no exclusion (tests/legacy clients).
current_exclusion_rect: contextvars.ContextVar[tuple[float, float, float, float] | None] = (
    contextvars.ContextVar("clasrum_board_exclusion_rect", default=None)
)

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LayoutConfig:
    """Tunable geometry for the normalized board canvas."""

    width: float = 1.0
    height: float = 1.0
    margin_x: float = 0.04
    margin_y: float = 0.045
    section_gap: float = 0.02
    #: Chalk gap between unrelated elements. Mirrored by
    #: BoardCollisionDetector.minimumGap / BoardPageFit.defaultGap in Flutter.
    element_gap: float = 0.014
    max_content_width: float = 0.88
    min_width: float = 0.06
    min_height: float = 0.028
    step_x: float = 0.01
    step_y: float = 0.01
    #: Normalized rect occupied by the tutor avatar overlay (client
    #: reported). Placement treats it as a permanent obstacle and may
    #: switch the writing region to its right before giving up space.
    exclusion_rect: "Rect | None" = None

    @property
    def safe(self) -> "Rect":
        return Rect(
            self.margin_x,
            self.margin_y,
            max(0.1, self.width - 2 * self.margin_x),
            max(0.1, self.height - 2 * self.margin_y),
        )

    @property
    def column_width(self) -> float:
        """Width of the natural lecture-writing column."""
        return min(self.max_content_width, self.safe.w)


DEFAULT_CONFIG = LayoutConfig()

#: Two-lane teaching geometry, normalized inside one board workspace.
#: Written explanations grow down the left lane; diagrams, graphs and other
#: supporting visuals grow down the right lane, independently.
TEXT_LANE = (0.04, 0.045, 0.48, 0.91)
VISUAL_LANE = (0.54, 0.045, 0.42, 0.91)
LANE_TEXT = "text_lane"
LANE_VISUAL = "visual_lane"
TEXT_EVENT_TYPES = frozenset(
    {
        "write_text", "write_heading", "write_definition", "write_bullet_list",
        "write_table", "write_equation", "update_text", "update_equation",
        "table", "equation",
    }
)


def lane_for(kind: str, payload: Mapping[str, Any] | None = None) -> str:
    """Lane that owns an element type: written content left, visuals right."""
    data = payload or {}
    normalized = str(kind or "").lower()
    if normalized in TEXT_EVENT_TYPES:
        return LANE_TEXT
    if _is_text_placement(normalized, data):
        return LANE_TEXT
    return LANE_VISUAL


def lane_rect(name: str, config: LayoutConfig = DEFAULT_CONFIG) -> Rect:
    raw = TEXT_LANE if name == LANE_TEXT else VISUAL_LANE
    x, y, w, h = raw
    safe = config.safe
    width = max(0.0, min(w, safe.x2 - x))
    height = max(0.0, min(h, safe.y2 - y))
    return Rect(x, y, width, height)


def element_lane(element: Mapping[str, Any]) -> str:
    payload = element.get("payload") if isinstance(element.get("payload"), Mapping) else {}
    return lane_for(str(element.get("type") or ""), payload)

# Named regions are expressed once, in the same normalized space as elements.
REGION_RECTS: dict[str, tuple[float, float, float, float]] = {
    "left": (0.04, 0.10, 0.44, 0.82),
    "right": (0.52, 0.10, 0.44, 0.82),
    "top": (0.06, 0.06, 0.88, 0.30),
    "bottom": (0.06, 0.64, 0.88, 0.30),
    "center": (0.24, 0.22, 0.52, 0.56),
    "bottom_left": (0.04, 0.60, 0.44, 0.34),
    "bottom_right": (0.52, 0.60, 0.44, 0.34),
    "top_left": (0.04, 0.06, 0.44, 0.34),
    "top_right": (0.52, 0.06, 0.44, 0.34),
    "full": (0.04, 0.045, 0.92, 0.91),
}

DEFAULT_REGION = "full"
FALLBACK_ORDER = (
    "full",
    "left",
    "right",
    "bottom",
    "top",
    "center",
    "bottom_left",
    "bottom_right",
    "top_left",
    "top_right",
)

# Conservative footprints by logical action kind (used when no text is given).
DEFAULT_SIZES: dict[str, tuple[float, float]] = {
    "heading": (0.42, 0.075),
    "text": (0.40, 0.065),
    "definition": (0.42, 0.10),
    "bullet_list": (0.38, 0.18),
    "equation": (0.32, 0.055),
    "diagram": (0.36, 0.28),
    "coordinate_system": (0.34, 0.28),
    "graph": (0.36, 0.30),
    "plot": (0.36, 0.30),
    "table": (0.46, 0.26),
    "illustration": (0.40, 0.32),
    "label": (0.18, 0.05),
    "shape": (0.20, 0.14),
    "arrow": (0.20, 0.10),
    "node": (0.18, 0.08),
    "annotation": (0.18, 0.06),
}


@dataclass(frozen=True)
class TextStyleMetrics:
    """Backend mirror of Flutter's ``ChalkTextStyleSpec``.

    Keep these numbers synchronized with
    ``app/lib/blackboard/render/chalk_text.dart``.  A parity test parses that
    file so a drift fails the backend suite instead of silently under-reserving
    board space.
    """

    fraction: float
    letter_spacing_em: float = 0.01
    line_height: float = 1.28
    glyph_width_factor: float = 0.54


TEXT_STYLE_SPECS: dict[str, TextStyleMetrics] = {
    "h1": TextStyleMetrics(0.0843, 0.022),
    "h2": TextStyleMetrics(0.0693, 0.020),
    "h3": TextStyleMetrics(0.06, 0.018),
    "h4": TextStyleMetrics(0.0525, 0.015),
    "h5": TextStyleMetrics(0.0468, 0.012),
    "h6": TextStyleMetrics(0.0413, 0.010),
    "heading": TextStyleMetrics(0.0843, 0.022),
    "subheading": TextStyleMetrics(0.0693, 0.020),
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

# Backwards-compatible aliases for older callers/tests.  The authoritative
# values now live in TEXT_STYLE_SPECS.
BODY_FONT_NORM_H = TEXT_STYLE_SPECS["body"].fraction
HEADING_SCALE = {
    level: TEXT_STYLE_SPECS[f"h{level}"].fraction / BODY_FONT_NORM_H
    for level in range(1, 7)
}

TEXT_LIKE_EVENT_TYPES = frozenset(
    {
        "write_text", "write_heading", "write_definition", "write_bullet_list",
        "update_text", "add_text", "text",
    }
)


class LayoutNoSpaceError(RuntimeError):
    """Raised when an element cannot be placed without overlapping/off-board."""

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


@dataclass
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
        w = min(max(self.w, config.min_width), config.safe.w)
        h = min(max(self.h, config.min_height), config.safe.h)
        x = max(config.safe.x, min(self.x, config.safe.x2 - w))
        y = max(config.safe.y, min(self.y, config.safe.y2 - h))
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

    def scaled(self, factor: float, config: LayoutConfig = DEFAULT_CONFIG) -> "Rect":
        w = max(config.min_width, self.w * factor)
        h = max(config.min_height, self.h * factor)
        return Rect(self.x, self.y, min(w, config.safe.w), min(h, config.safe.h)).clamp_to_board(config)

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
        """True when a candidate belongs to the same intentional layout group."""
        if group_id and self.group_id == group_id:
            return True
        if parent_id and (self.element_id == parent_id or self.group_id == parent_id):
            return True
        return bool(group_id and self.parent_id == group_id)


@dataclass
class LayoutState:
    """Occupied regions for one planning pass."""

    entries: list[Occupied] = field(default_factory=list)
    config: LayoutConfig = DEFAULT_CONFIG
    region_cursors: dict[str, tuple[float, float]] = field(default_factory=dict)

    @property
    def occupied(self) -> list[Rect]:
        return [entry.rect for entry in self.entries]

    def add(self, rect: Rect, *, element_id: str | None = None, group_id: str | None = None,
            parent_id: str | None = None, kind: str = "element") -> None:
        self.entries.append(Occupied(rect, element_id, group_id, parent_id, kind))

    def collides(self, rect: Rect, *, group_id: str | None = None, parent_id: str | None = None) -> bool:
        # Keep a tiny chalk gap even for fallback scans: each side contributes
        # half of element_gap, so any accepted pair is separated by >= element_gap.
        half_gap = self.config.element_gap / 2.0
        padded = Rect(
            rect.x - half_gap,
            rect.y - half_gap,
            rect.w + self.config.element_gap,
            rect.h + self.config.element_gap,
        )
        return any(
            padded.intersects(entry.rect)
            for entry in self.entries
            if not entry.related_to(group_id, parent_id)
        )


def _padded_rect(rect: Rect, gap: float) -> Rect:
    """[rect] grown by half [gap] on each side (the collision test shape)."""
    half = gap / 2.0
    return Rect(rect.x - half, rect.y - half, rect.w + gap, rect.h + gap)


def _blockers_of(
    state: LayoutState,
    rect: Rect,
    *,
    group_id: str | None,
    parent_id: str | None,
) -> list[Rect]:
    """Unrelated occupied rects that make [rect] collide."""
    padded = _padded_rect(rect, state.config.element_gap)
    return [
        entry.rect
        for entry in state.entries
        if not entry.related_to(group_id, parent_id) and padded.intersects(entry.rect)
    ]


def find_free_slot(
    state: LayoutState,
    target: Rect,
    *,
    group_id: str | None = None,
    parent_id: str | None = None,
    area: Rect | None = None,
) -> Rect | None:
    """Nearest collision-free slot for an explicitly positioned element.

    The requested position is a preference, not a command.  The search keeps
    the requested column and nudges the box down past every unrelated
    obstacle (the natural "next free line" on a blackboard), then falls back
    to a top-to-bottom scan of [area] (the element's lane) or the safe area.
    Returns ``None`` only when the whole workspace is genuinely full, so
    callers can allocate the next workspace instead of persisting an overlap.
    """
    config = state.config
    safe = config.safe
    w = min(max(target.w, config.min_width), safe.w)
    h = min(max(target.h, config.min_height), safe.h)
    x = min(max(target.x, safe.x), safe.x2 - w)
    y = min(max(target.y, safe.y), safe.y2 - h)
    scan_area = area if area is not None else safe
    # A target wider/taller than the lane (long equation, big illustration)
    # legitimately spans both lanes: scan the whole workspace for it.
    if scan_area.w < w - EPS or scan_area.h < h - EPS:
        scan_area = safe

    def fits(rect: Rect) -> bool:
        return not state.collides(rect, group_id=group_id, parent_id=parent_id)

    # 1. Requested column, nudged down past blockers.
    rect = Rect(x, y, w, h)
    for _ in range(len(state.entries) + 1):
        if fits(rect):
            return rect
        blockers = _blockers_of(
            state, rect, group_id=group_id, parent_id=parent_id
        )
        if not blockers:  # pragma: no cover - fits() and blockers agree
            return rect
        next_y = max(block.y2 for block in blockers) + config.element_gap
        if next_y + h > scan_area.y2 + EPS:
            break
        rect = Rect(x, next_y, w, h)

    # 2. Last resort: first free slot in the lane, top to bottom.
    scan_y = scan_area.y
    while scan_y + h <= scan_area.y2 + EPS:
        scan_x = scan_area.x
        while scan_x + w <= scan_area.x2 + EPS:
            candidate = Rect(scan_x, scan_y, w, h)
            if fits(candidate):
                return candidate
            scan_x += config.step_x
        scan_y += config.step_y
    return None


def collision_free_rect(
    document: Mapping[str, Any] | None,
    target: Rect,
    *,
    group_id: str | None = None,
    parent_id: str | None = None,
    area: Rect | None = None,
    config: LayoutConfig = DEFAULT_CONFIG,
) -> Rect | None:
    """Free-space allocator over a document snapshot (see [find_free_slot])."""
    return find_free_slot(
        build_layout_state(document, config),
        target,
        group_id=group_id,
        parent_id=parent_id,
        area=area,
    )


@dataclass
class PlacementResult:
    ok: bool
    kind: str
    rect: Rect | None = None
    region: str | None = None
    reason: str | None = None

    @property
    def payload(self) -> dict[str, float]:
        if self.rect is None:
            return {}
        return self.rect.as_payload()


# ---------------------------------------------------------------------------
# Existing-document geometry
# ---------------------------------------------------------------------------


def _as_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def rect_from_element(element: Mapping[str, Any], config: LayoutConfig = DEFAULT_CONFIG) -> Rect | None:
    """Best-effort bounds for an existing board element (never raises)."""
    if element.get("removed_at_sequence") is not None:
        return None
    payload = element.get("payload") if isinstance(element.get("payload"), Mapping) else {}
    position = element.get("position") or payload.get("position") or {}
    size = element.get("size") or payload.get("size")
    rect: Rect | None = None
    if isinstance(position, Mapping):
        x, y = _as_float(position.get("x")), _as_float(position.get("y"))
        if x is not None and y is not None:
            w, h = 0.18, 0.08
            if isinstance(size, Mapping):
                w = _as_float(size.get("w")) or w
                h = _as_float(size.get("h")) or h
            elif _is_text_element(element):
                # Direct realtime writes persist every semantic level as
                # `write_text`; infer the real footprint from the payload so a
                # size-less heading cannot be treated as a tiny body line.
                w, h = estimate_text_size(
                    _text_from_element(element),
                    style=str(payload.get("style") or element.get("style") or "body"),
                    heading_level=payload.get("heading_level") or element.get("heading_level"),
                    font_scale=_as_float(payload.get("font_scale")) or 1.0,
                    max_width=payload.get("max_width"),
                    config=config,
                )
            else:
                etype = str(element.get("type") or "")
                if "equation" in etype:
                    w, h = 0.32, 0.09
                elif "heading" in etype:
                    w, h = 0.42, 0.08
                elif "bullet" in etype:
                    w, h = 0.38, 0.18
                elif any(t in etype for t in ("coordinate", "graph", "plot")):
                    w, h = 0.36, 0.30
                elif "diagram" in etype or "plan" in etype:
                    w, h = 0.36, 0.28
                elif "definition" in etype:
                    w, h = 0.42, 0.10
            rect = Rect(x, y, max(w, 0.02), max(h, 0.02))
    if rect is None:
        points = payload.get("points") or []
        if not points and isinstance(payload.get("start"), Mapping) and isinstance(payload.get("end"), Mapping):
            points = [payload["start"], payload["end"]]
        xs, ys = [], []
        for point in points:
            if not isinstance(point, Mapping):
                continue
            px, py = _as_float(point.get("x")), _as_float(point.get("y"))
            if px is not None and py is not None:
                xs.append(px)
                ys.append(py)
        if xs and ys:
            pad = 0.01
            rect = Rect(
                min(xs) - pad, min(ys) - pad,
                max(xs) - min(xs) + 2 * pad, max(ys) - min(ys) + 2 * pad,
            )
    return rect.clamp_to_board(config) if rect is not None else None


def _element_page_index(element: Mapping[str, Any], default: int = 0) -> int:
    raw = element.get("page_index")
    if raw is None:
        payload = element.get("payload") if isinstance(element.get("payload"), Mapping) else {}
        raw = payload.get("page_index")
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return default


def _active_page_of(document: Mapping[str, Any] | None) -> int:
    try:
        return max(0, int((document or {}).get("active_page") or 0))
    except (TypeError, ValueError):
        return 0


def _derived_flow_cursors(
    document: Mapping[str, Any] | None,
    config: LayoutConfig = DEFAULT_CONFIG,
    measured: Mapping[str, Rect] | None = None,
) -> dict[str, tuple[float, float]]:
    """Derive durable per-lane "write the next line here" cursors.

    A manager is rebuilt for every tool call, so an in-memory cursor alone
    resets to the top of the board. Deriving it from the most recently created
    live element of each lane keeps consecutive writes in the natural reading
    flow: text continues down the left lane, diagrams down the right lane,
    independently, instead of first-fitting into earlier holes.
    """
    cursors: dict[str, tuple[int, float, float]] = {}
    active_page = _active_page_of(document)
    for element in (document or {}).get("elements", []) or []:
        if not isinstance(element, Mapping):
            continue
        if element.get("removed_at_sequence") is not None:
            continue
        if _element_page_index(element) != active_page:
            continue
        lane = element_lane(element)
        rect = (measured or {}).get(str(element.get("element_id") or "")) or rect_from_element(element, config)
        if rect is None:
            continue
        area = lane_rect(lane, config)
        sequence = int(element.get("created_sequence") or element.get("updated_sequence") or 0)
        y = min(area.y2, rect.y2 + config.element_gap)
        if y + config.min_height > area.y2:
            y = area.y2
        previous = cursors.get(lane)
        if previous is None or sequence >= previous[0]:
            cursors[lane] = (sequence, area.x, y)
    return {
        key: (x, y)
        for key, (_sequence, x, y) in cursors.items()
    }


def build_layout_state(document: Mapping[str, Any] | None, config: LayoutConfig = DEFAULT_CONFIG) -> LayoutState:
    state = LayoutState(config=config)
    if config.exclusion_rect is not None:
        # The avatar overlay area is never writable space.
        state.add(config.exclusion_rect, kind="avatar_exclusion")
    if not document:
        return state
    # Only the active page's elements are obstacles on the page being
    # written; previous pages are history and must not block placement.
    active_page = _active_page_of(document)
    measured: dict[str, Rect] = {}
    for element in document.get("elements", []) or []:
        if not isinstance(element, Mapping):
            continue
        if _element_page_index(element) != active_page:
            continue
        rect = rect_from_element(element, config)
        if rect is None:
            continue
        measured[str(element.get("element_id") or "")] = rect
        group_id = str(element.get("group_id") or (element.get("payload") or {}).get("group_id") or "") or None
        parent_id = element.get("element_id")
        state.add(
            rect,
            element_id=str(element.get("element_id") or "") or None,
            group_id=group_id,
            parent_id=str(parent_id) if parent_id else None,
            kind=str(element.get("type") or "element"),
        )
    state.region_cursors.update(_derived_flow_cursors(document, config, measured))
    return state


def region_rect(name: str | None, config: LayoutConfig = DEFAULT_CONFIG) -> Rect:
    raw = REGION_RECTS.get(str(name or DEFAULT_REGION))
    if raw is None:
        raw = REGION_RECTS[DEFAULT_REGION]
    return Rect(*raw).clamp_to_board(config)


def region_occupancy(state: LayoutState, name: str) -> float:
    target = region_rect(name, state.config)
    if target.area <= 0:
        return 0.0
    overlap = 0.0
    for entry in state.entries:
        dx = max(0.0, min(target.x2, entry.rect.x2) - max(target.x, entry.rect.x))
        dy = max(0.0, min(target.y2, entry.rect.y2) - max(target.y, entry.rect.y))
        overlap += dx * dy
    return min(1.0, overlap / target.area)


def choose_region(
    hint: str | None,
    state: LayoutState,
    *,
    relative_to: str | None = None,
    document: Mapping[str, Any] | None = None,
) -> str:
    normalized = _normalize_region_hint(hint)
    if normalized:
        return normalized
    if relative_to and document:
        for element in document.get("elements", []) or []:
            if element.get("element_id") != relative_to or element.get("removed_at_sequence") is not None:
                continue
            rect = rect_from_element(element, state.config)
            if rect is None:
                continue
            if rect.cx < 0.5 and rect.cy + rect.h < 0.72:
                return "right"
            if rect.y2 < 0.65:
                return "bottom"
            return "top"
    best, best_score = DEFAULT_REGION, math.inf
    for name in FALLBACK_ORDER:
        score = region_occupancy(state, name) + 0.001 * FALLBACK_ORDER.index(name)
        if score < best_score:
            best, best_score = name, score
    return best


# ---------------------------------------------------------------------------
# Size estimation
# ---------------------------------------------------------------------------


def _text_metrics(style: str | None, heading_level: int | None = None) -> TextStyleMetrics:
    """Resolve a style name to the exact Flutter chalk typography metrics."""
    normalized = str(style or "body").strip().lower()
    level = int(heading_level or 0)
    if normalized in {"h1", "h2", "h3", "h4", "h5", "h6"}:
        level = int(normalized[1:])
    if normalized in {"heading", "subheading"} or level > 0:
        level = min(6, max(1, level or 1))
        return TEXT_STYLE_SPECS[f"h{level}"]
    return TEXT_STYLE_SPECS.get(normalized, TEXT_STYLE_SPECS["body"])


def _is_text_placement(kind: str, payload: Mapping[str, Any]) -> bool:
    style = str(payload.get("style") or "").lower()
    return (
        str(kind).lower() in TEXT_LIKE_EVENT_TYPES
        or str(kind).lower() in {"text", "equation"}
        or style in TEXT_STYLE_SPECS
        or style in {"h1", "h2", "h3", "h4", "h5", "h6"}
    )


def _is_text_element(element: Mapping[str, Any]) -> bool:
    payload = element.get("payload") if isinstance(element.get("payload"), Mapping) else {}
    return _is_text_placement(str(element.get("type") or ""), payload)


def _text_from_element(element: Mapping[str, Any]) -> str:
    payload = element.get("payload") if isinstance(element.get("payload"), Mapping) else {}
    value = payload.get("text")
    if value is None:
        value = payload.get("items")
    if isinstance(value, (list, tuple)):
        return " ".join(str(item) for item in value)
    return str(value or "")


def _wrapped_line_count(text: str, advance: float, usable_w: float) -> int:
    """Conservative line count for Flutter's ``TextPainter`` word wrapping.

    ``ceil(total_advance / usable_w)`` is only a lower bound: trailing space at
    every word boundary can add another line. Simulate greedy wrapping and keep
    the larger result so a reservation is never shorter than the painted run.
    """
    char_lines = max(1, math.ceil(len(text) * advance / max(usable_w, EPS)))
    lines = 1
    used = 0.0
    for word in text.split():
        word_w = len(word) * advance
        separator = advance if used > 0 else 0.0
        if used + separator + word_w <= usable_w + EPS:
            used += separator + word_w
            continue
        lines += 1
        used = word_w
        if word_w > usable_w:
            # Flutter soft-wraps a single word that cannot fit on one line.
            extra = math.ceil((word_w - usable_w) / max(usable_w, EPS))
            lines += extra
            used -= extra * usable_w
    return max(char_lines, lines)


def estimate_text_size(
    text: str,
    *,
    style: str = "body",
    heading_level: int | None = None,
    font_scale: float = 1.0,
    max_width: float | None = None,
    config: LayoutConfig | None = None,
) -> tuple[float, float]:
    """Estimate normalized ``(w, h)`` reserved for a chalk text element.

    The implementation mirrors Flutter's ``ChalkTextStyleSpec`` and
    ``TextPainter`` wrapping closely enough that the reservation is never
    smaller than the visible chalk.  It intentionally rounds generously:
    positive letter spacing and word-wrap boundaries are over-estimated rather
    than under-estimated.
    """
    safe_text = " ".join(str(text or "").split())
    if not safe_text:
        return (0.12, 0.04)
    metrics = _text_metrics(style, heading_level)
    scale = max(0.5, min(2.5, float(font_scale or 1.0)))
    font_h = metrics.fraction * scale
    # Flutter applies letterSpacing after every glyph, including the last one.
    advance = font_h * (metrics.glyph_width_factor + metrics.letter_spacing_em)
    usable_w = max(
        0.12,
        min(
            config.max_content_width if config else DEFAULT_CONFIG.max_content_width,
            float(max_width or 0)
            or (config.max_content_width if config else DEFAULT_CONFIG.max_content_width),
        ),
    )
    natural_w = max(advance * 2, len(safe_text) * advance)
    # No 12-line cap: generated/lesson text must never under-reserve height.
    lines = _wrapped_line_count(safe_text, advance, usable_w)
    height = lines * font_h * metrics.line_height + font_h * 0.35
    # Flutter's TextPainter wraps at maxWidth, so the painted box can never be
    # wider than the usable width (allow one glyph of letter-spacing slack).
    reserved_w = min(natural_w, usable_w + advance)
    return (_r(max(0.08, min(0.92, reserved_w))), _r(max(0.035, min(0.60, height))))


def estimate_equation_size(latex: str, *, font_scale: float = 1.0) -> tuple[float, float]:
    text = str(latex or "").strip()
    scale = max(0.5, min(2.5, float(font_scale or 1.0)))
    width = max(0.16, min(0.82, len(text) * 0.015 * scale + 0.04))
    # Height derives from the rendered equation fraction (0.022 of board
    # height, mirrored in TEXT_STYLE_SPECS), not an arbitrary constant: a
    # simple expression occupies ~2.1em, stacked constructs (fractions,
    # sums, integrals, roots) ~3.1em. The previous flat 0.065*scale
    # (x1.5 for stacked forms) reserved roughly double the painted height,
    # so pages switched while visually half-empty (live 2026-12-13).
    font_h = TEXT_STYLE_SPECS["equation"].fraction * scale
    height = font_h * 2.1
    if any(token in text for token in ("\\frac", "\\sum", "\\int", "\\sqrt")):
        height = font_h * 3.1
    height = max(0.04, min(0.26, height))
    return (_r(width), _r(height))


def estimate_table_size(rows: int, columns: int, *, cell_chars: int = 12) -> tuple[float, float]:
    """Conservative footprint for a table generated as part of a visual."""
    cols = max(1, min(12, int(columns or 1)))
    count = max(1, min(30, int(rows or 1)))
    width = min(DEFAULT_CONFIG.max_content_width, max(0.20, cols * 0.09 + max(0, cell_chars - 8) * 0.004 * cols))
    height = min(0.55, max(0.10, count * 0.045 + 0.04))
    return (_r(width), _r(height))


def _default_size(action: Mapping[str, Any], config: LayoutConfig = DEFAULT_CONFIG) -> tuple[float, float]:
    payload = action.get("payload") if isinstance(action.get("payload"), Mapping) else action
    kind = str(action.get("kind") or action.get("type") or (payload or {}).get("style") or "text").lower()
    style = str((payload or {}).get("style") or "").lower()
    text = str((payload or {}).get("text") or (payload or {}).get("latex") or "")
    font_scale = _as_float((payload or {}).get("font_scale")) or 1.0

    if kind in {"write_equation", "equation"} or style == "equation":
        return estimate_equation_size(text or str((payload or {}).get("latex") or ""), font_scale=font_scale)
    if kind in {"write_text", "write_heading", "add_text", "text"} or style in {
        "heading", "subheading", "body", "small", "label", "definition", "caption", "note", "code",
        "h1", "h2", "h3", "h4", "h5", "h6",
    }:
        return estimate_text_size(
            text,
            style=style,
            heading_level=(payload or {}).get("heading_level"),
            font_scale=font_scale,
            max_width=(payload or {}).get("max_width"),
            config=config,
        )
    if kind in {"table", "comparison_table", "data_table"}:
        def _count(value: Any, default: int) -> int:
            try:
                return max(1, int(value))
            except (TypeError, ValueError):
                return default

        return estimate_table_size(
            _count((payload or {}).get("row_count") or (payload or {}).get("rows"), 4),
            _count((payload or {}).get("column_count") or (payload or {}).get("columns"), 3),
        )
    mapping = {
        "add_node": "node",
        "write_bullet_list": "bullet_list",
        "write_definition": "definition",
        "draw_diagram": "diagram",
        "create_coordinate_system": "coordinate_system",
        "plot_function": "plot",
        "plot_points": "plot",
        "add_graph_label": "label",
        "annotate": "annotation",
        "draw_arrow": "arrow",
        "draw_shape": "shape",
    }
    key = mapping.get(kind, kind)
    return DEFAULT_SIZES.get(key, (0.30, 0.10))


def _normalize_region_hint(hint: str | None) -> str | None:
    if not hint:
        return None
    value = str(hint).strip().lower()
    aliases = {"next_line": None, "auto": None, "left": "left", "right": "right", "center": "center"}
    return value if value in REGION_RECTS else aliases.get(value)


def _side_to_region(side: str | None) -> str | None:
    value = str(side or "auto").strip().lower()
    if value == "left":
        return "left"
    if value == "right":
        return "right"
    return None


# ---------------------------------------------------------------------------
# Layout manager
# ---------------------------------------------------------------------------


class BlackboardLayoutManager:
    """The single backend authority for blackboard element placement.

    One instance represents one planning pass over a document snapshot.  It is
    safe to share an instance across concurrent callers: reservations are
    serialized with a re-entrant lock.
    """

    def __init__(self, document: Mapping[str, Any] | None = None, config: LayoutConfig | None = None):
        if config is None:
            config = DEFAULT_CONFIG
        # The avatar exclusion always applies, even when a caller supplies a
        # custom layout config (e.g. the segment engine's two-column width).
        exclusion = current_exclusion_rect.get()
        if exclusion is not None:
            config = replace(config, exclusion_rect=Rect(*exclusion))
        self.config = config
        self._lock = threading.RLock()
        self.refresh(document)

    def refresh(self, document: Mapping[str, Any] | None) -> None:
        with self._lock:
            self.document = document or {"elements": []}
            # build_layout_state derives durable flow cursors from persisted
            # elements; do not clear them here.
            self.state = build_layout_state(self.document, self.config)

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
        """Place one element and reserve its region.

        Returns a controlled failure result (never an overlapping rect) when
        the board cannot accommodate the element.
        """
        data = dict(payload or {})
        default_w, default_h = _default_size({"kind": kind, "payload": data}, self.config)
        w = _as_float(width) if width is not None else None
        h = _as_float(height) if height is not None else None
        w = max(self.config.min_width, min(self.config.safe.w, w if w and w > 0 else default_w))
        h = max(self.config.min_height, min(self.config.safe.h, h if h and h > 0 else default_h))
        size = Rect(0, 0, _r(w), _r(h))

        with self._lock:
            hint = _normalize_region_hint(position_hint) or _normalize_region_hint(region)
            side = _side_to_region(side_preference)
            lane = lane_for(kind, data)
            is_text = lane == LANE_TEXT
            anchor = self._element_rect(related_to) or self._element_rect(data.get("related_to"))
            if anchor is None and lane == LANE_VISUAL:
                # No explicit relationship: a diagram introduced now usually
                # explains the line just written, so align it beside that line.
                anchor = self._latest_text_rect()
            # Keep the element inside its lane: text re-wraps at the lane width
            # (max_width is stamped after placement), visuals scale down to it.
            # The unclamped size stays available for the wide fallback used by
            # long equations and large illustrations.
            lane_area = lane_rect(lane, self.config)
            if is_text and size.w > lane_area.w + EPS:
                # Re-wrap the text at the lane width: reserving a narrower box
                # while keeping the height of the wider estimate would let the
                # taller wrapped block overlap the next line.
                rw, rh = _default_size(
                    {"kind": kind, "payload": {**data, "max_width": lane_area.w}},
                    self.config,
                )
                lane_size = Rect(0, 0, _r(min(rw, lane_area.w)), _r(rh))
            else:
                lane_size = Rect(0, 0, min(size.w, lane_area.w), size.h)
            # Content that cannot wrap (equations, tables) or a visual that is
            # materially wider than its lane prefers the wide band when the
            # other lane is free at that y. Prose always stays in its lane and
            # wraps instead: a half-width teaching column is the product.
            style_name = str(data.get("style") or "").lower()
            prefer_wide = (
                kind == "equation"
                or style_name == "equation"
                or kind in {"table", "write_table"}
                or (not is_text and size.w > lane_area.w + 0.04)
            )
            candidates: list[tuple[str, Rect, Rect]] = []
            # The element's own lane is the primary teaching region:
            # explanations down the left lane, visuals down the right lane.
            if is_text:
                lane_candidate = self._flow_position(
                    lane_size,
                    section_break=section_break,
                    prefer_left=True,
                    single_column=True,
                    lane=LANE_TEXT,
                )
                wide_candidate = self._flow_position(
                    size,
                    section_break=section_break,
                    prefer_left=True,
                    single_column=True,
                    lane=LANE_TEXT,
                    wide=True,
                )
                if prefer_wide:
                    candidates.append((wide_candidate[0], wide_candidate[1], size))
                    candidates.append((lane_candidate[0], lane_candidate[1], lane_size))
                else:
                    candidates.append((lane_candidate[0], lane_candidate[1], lane_size))
                    candidates.append((wide_candidate[0], wide_candidate[1], size))
            else:
                # 1. Beside the explanation it belongs to (right lane, aligned
                # with the anchor's y).
                if anchor is not None:
                    beside = self._beside_anchor(anchor, size, side)
                    if beside is not None:
                        candidates.append((self._region_of(beside), beside, size))
                    # Fallback: directly below the anchor (vertical layout).
                    below = Rect(anchor.x, anchor.y2 + self.config.element_gap, size.w, size.h)
                    candidates.append((self._region_of(below), below.clamp_to_board(self.config), size))
                # 2. Explicit side preference without an anchor.
                if side and anchor is None:
                    candidates.append((side, region_rect(side, self.config), size))
                # 3. Explicit region hint.
                if hint:
                    candidates.append((hint, region_rect(hint, self.config), size))
                # 4. Natural flow down the visual lane, with a wide fallback.
                lane_candidate = self._flow_position(
                    lane_size,
                    section_break=section_break,
                    prefer_left=False,
                    lane=LANE_VISUAL,
                )
                wide_candidate = self._flow_position(
                    size,
                    section_break=section_break,
                    prefer_left=False,
                    lane=LANE_VISUAL,
                    wide=True,
                )
                if prefer_wide:
                    candidates.append((wide_candidate[0], wide_candidate[1], size))
                    candidates.append((lane_candidate[0], lane_candidate[1], lane_size))
                else:
                    candidates.append((lane_candidate[0], lane_candidate[1], lane_size))
                    candidates.append((wide_candidate[0], wide_candidate[1], size))
            # 4b. Avatar side switch: when the normal flow reaches the
            # avatar band, the writing region can move to the free space
            # immediately right of the exclusion zone instead of failing
            # to a fresh page. Tried only after the flow candidate.
            if self.config.exclusion_rect is not None:
                ex = self.config.exclusion_rect
                right_x = ex.x2 + self.config.element_gap
                safe = self.config.safe
                if right_x + self.config.min_width <= safe.x2:
                    candidates.append(
                        (
                            "right_of_avatar",
                            Rect(
                                right_x,
                                ex.y,
                                max(0.0, safe.x2 - right_x),
                                max(0.0, ex.h),
                            ),
                            size,
                        )
                    )
            # 5. Any remaining region, in priority order. Text never uses these:
            # they start at the top of the board and would put a new line above
            # an older one. A full text lane fails cleanly so the caller can
            # allocate fresh workspace before continuing.
            if not is_text:
                for name in FALLBACK_ORDER:
                    candidates.append((name, region_rect(name, self.config), size))

            # Text reserves must stay font-accurate: shrinking only the box
            # while leaving font_scale/text untouched makes the renderer overflow
            # the reservation.  Text either fits at full size or fails cleanly.
            scales = (1.0,) if is_text else (1.0, 0.9, 0.8, 0.7)
            for scale in scales:
                for name, area, base in candidates:
                    target = base.scaled(scale, self.config)
                    if target.w < self.config.min_width - EPS or target.h < self.config.min_height - EPS:
                        continue
                    rect = self._scan_area(area, target, group_id=group_id, parent_id=parent_id)
                    if rect is None and is_text and target.w > area.w + EPS:
                        # Beside the avatar the usable width is narrower:
                        # re-wrap the text at that width (more lines, taller
                        # block) instead of failing to a fresh page while
                        # space beside the avatar is still free.
                        retry_payload = {**data, "max_width": area.w}
                        rw, rh = _default_size({"kind": kind, "payload": retry_payload}, self.config)
                        retry_target = Rect(0, 0, _r(min(rw, area.w)), _r(rh))
                        if retry_target.w >= self.config.min_width - EPS:
                            rect = self._scan_area(area, retry_target, group_id=group_id, parent_id=parent_id)
                    if rect is None:
                        continue
                    self.state.add(
                        rect, element_id=element_id, group_id=group_id,
                        parent_id=parent_id, kind=kind,
                    )
                    self._advance_flow(name, rect, section_break=section_break)
                    return PlacementResult(True, kind, rect, name)
            return PlacementResult(False, kind, None, None, "no_space")

    def place_text(self, payload: Mapping[str, Any], *, default_region: str | None = None) -> dict[str, Any]:
        """Position a ``write_text`` payload.  Raises on layout failure."""
        data = dict(payload)
        style = str(data.get("style") or "body").lower()
        kind = "equation" if style == "equation" else "text"
        result = self.place_element(
            kind,
            payload=data,
            position_hint=data.get("position_hint") or default_region,
            side_preference=data.get("side_preference"),
            region=default_region,
            related_to=data.get("related_concept"),
            element_id=data.get("element_id"),
        )
        if not result.ok or result.rect is None:
            raise LayoutNoSpaceError(kind=kind)
        data["position"] = {"x": result.rect.x, "y": result.rect.y}
        data["size"] = {"w": result.rect.w, "h": result.rect.h}
        data["region"] = result.region
        if not _as_float(data.get("max_width")):
            data["max_width"] = result.rect.w
        return data

    def place_payload(
        self,
        payload: Mapping[str, Any],
        *,
        kind: str = "text",
        default_region: str | None = None,
    ) -> dict[str, Any]:
        """Compatibility wrapper around :meth:`place_element` for arbitrary payloads."""
        data = dict(payload)
        result = self.place_element(
            kind, payload=data, region=default_region,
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
        """Place a complete visual (table/diagram/graph) as one rigid group.

        Each item needs ``dx``/``dy`` (relative to the group origin) and
        ``width``/``height``.  Internal relationships are preserved exactly:
        either every item is placed or the whole group fails.
        """
        entries = [dict(item) for item in items]
        if not entries:
            return PlacementResult(False, kind, None, None, "empty_group")
        bounds = self._group_bounds(entries)
        # Only internal members share a group id.  The group's top-level
        # footprint is an ordinary obstacle, so two unrelated visuals can never
        # be exempted from collision checks by a shared literal id.
        internal_group_id = group_id or f"group:{kind}:{entries[0].get('id') or 'anonymous'}"
        result = self.place_element(
            kind,
            width=bounds.w, height=bounds.h,
            region=preferred_region,
            position_hint=preferred_region,
            side_preference=side_preference,
            related_to=related_to,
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
                rect, element_id=str(item.get("id") or "") or None,
                group_id=internal_group_id, parent_id=internal_group_id, kind=str(item.get("kind") or kind),
            )
            item["position"] = {"x": rect.x, "y": rect.y}
            item["size"] = {"w": rect.w, "h": rect.h}
        result.payload_items = entries  # type: ignore[attr-defined]
        return result

    def find_region_for_visual(
        self,
        *,
        width: float,
        height: float,
        preferred: str | None = None,
    ) -> tuple[str, Rect]:
        """Return a free region big enough for a visual (legacy adapter)."""
        with self._lock:
            result = self.place_element(
                "visual", width=width, height=height,
                region=preferred, position_hint=preferred,
                element_id=None,
            )
        if result.ok and result.rect is not None:
            return result.region or DEFAULT_REGION, result.rect
        raise LayoutNoSpaceError(kind="visual")

    def reserve(self, rect: Rect, *, element_id: str | None = None, group_id: str | None = None,
                parent_id: str | None = None, kind: str = "element") -> None:
        """Explicitly reserve a region (used by callers committing a plan)."""
        with self._lock:
            self.state.add(rect.clamp_to_board(self.config), element_id=element_id,
                           group_id=group_id, parent_id=parent_id, kind=kind)

    def available_area(self, region: str | None = None) -> Rect:
        """Largest free axis-aligned band inside a region (approximate)."""
        area = region_rect(region or DEFAULT_REGION, self.config)
        with self._lock:
            overlapping = [e.rect for e in self.state.entries if e.rect.intersects(area)]
        if not overlapping:
            return area
        bottom = max((r.y2 for r in overlapping), default=area.y)
        if bottom + self.config.min_height <= area.y2:
            return Rect(area.x, bottom + self.config.element_gap, area.w,
                        area.y2 - bottom - self.config.element_gap)
        return Rect(area.x, area.y, 0.0, 0.0)

    # -- internals -----------------------------------------------------------

    def _element_rect(self, element_id: Any) -> Rect | None:
        if not element_id:
            return None
        for element in self.document.get("elements", []) or []:
            if element.get("element_id") == element_id and element.get("removed_at_sequence") is None:
                return rect_from_element(element, self.config)
        return None

    def _latest_text_rect(self) -> Rect | None:
        """Bounds of the newest live text element on the active workspace."""
        active_page = _active_page_of(self.document)
        best: Rect | None = None
        best_sequence = -1
        for element in self.document.get("elements", []) or []:
            if not isinstance(element, Mapping):
                continue
            if element.get("removed_at_sequence") is not None:
                continue
            if _element_page_index(element) != active_page:
                continue
            if not _is_text_element(element):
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

    def _region_of(self, rect: Rect) -> str:
        for name, raw in REGION_RECTS.items():
            if Rect(*raw).contains(rect):
                return name
        return DEFAULT_REGION

    def _beside_anchor(self, anchor: Rect, size: Rect, side: str | None) -> Rect | None:
        gap = self.config.element_gap
        safe = self.config.safe
        if side == "left":
            x = max(safe.x, anchor.x - size.w - gap)
        else:
            x = anchor.x2 + gap
        rect = Rect(x, anchor.y, size.w, size.h)
        if rect.x2 > safe.x2 + EPS or rect.y2 > safe.y2 + EPS:
            return None
        return rect.clamp_to_board(self.config)

    def _scan_area(
        self,
        area: Rect,
        target: Rect,
        *,
        group_id: str | None,
        parent_id: str | None,
    ) -> Rect | None:
        """First non-colliding slot inside *area*, scanned top-to-bottom."""
        safe = self.config.safe
        x_start = max(safe.x, area.x)
        y_start = max(safe.y, area.y)
        x_end = min(safe.x2, area.x2)
        y_end = min(safe.y2, area.y2)
        if x_end - x_start < target.w - EPS or y_end - y_start < target.h - EPS:
            return None
        y = y_start
        while y + target.h <= y_end + EPS:
            x = x_start
            while x + target.w <= x_end + EPS:
                rect = Rect(x, y, target.w, target.h).clamp_to_board(self.config)
                if not self.state.collides(rect, group_id=group_id, parent_id=parent_id):
                    return rect
                x += self.config.step_x
            y += self.config.step_y
        return None

    def _flow_position(
        self,
        size: Rect,
        *,
        section_break: bool,
        prefer_left: bool,
        single_column: bool = False,
        lane: str = LANE_VISUAL,
        wide: bool = False,
    ) -> tuple[str, Rect]:
        """Sequential lecture-writing cursor, per lane.

        Written teaching content flows down the left lane and visuals down the
        right lane. The two lanes grow independently: a tall diagram never
        pushes text down and a long explanation never pushes a diagram to the
        next screen. ``wide`` temporarily allows a very large element (a long
        equation or a large illustration) to span both lanes when the other
        lane is free at that y.
        """
        safe = self.config.safe
        gap = self.config.element_gap
        if wide:
            area = safe
            key = LANE_TEXT if lane == LANE_TEXT else LANE_VISUAL
        else:
            area = lane_rect(lane, self.config)
            key = LANE_TEXT if lane == LANE_TEXT else LANE_VISUAL

        def _cursor_y() -> float:
            ys = [
                float(self.state.region_cursors[k][1])
                for k in (key,)
                if k in self.state.region_cursors
            ]
            return max(ys) if ys else float(area.y)

        y = _cursor_y()
        if section_break:
            y += self.config.section_gap
        if y + size.h > area.y2 + EPS:
            # The lane is full: a zero-height region forces a clean no_space
            # result so the caller can allocate fresh workspace instead of
            # wrapping back to the top (which would overlap older lines).
            return key, Rect(area.x, area.y2, area.w, 0.0)
        x = area.x
        if self.config.exclusion_rect is not None:
            # The avatar box is never writable: continue immediately right of
            # it when the flow band reaches it, re-wrapping into the narrower
            # remaining width instead of sliding back over the avatar.
            ex = self.config.exclusion_rect
            if y < ex.y2 and y + size.h > ex.y and x < ex.x2 + gap:
                x = ex.x2 + gap
        x = max(area.x, x)
        width = max(0.0, min(area.w, area.x2 - x))
        return key, Rect(x, y, width, max(0.0, area.y2 - y))

    def _advance_flow(self, region: str, rect: Rect, *, section_break: bool) -> None:
        if region == "right_of_avatar":
            region = LANE_TEXT
        if region in {"main_column", "left_column"}:
            region = LANE_TEXT
        if region not in {LANE_TEXT, LANE_VISUAL}:
            return
        gap = self.config.section_gap if section_break else self.config.element_gap
        y = rect.y2 + gap
        area = lane_rect(region, self.config)
        if y + self.config.min_height > area.y2:
            y = area.y2
        self.state.region_cursors[region] = (rect.x, y)

    def _group_bounds(self, items: list[dict[str, Any]]) -> Rect:
        xs = [float(item.get("dx", 0.0)) for item in items]
        ys = [float(item.get("dy", 0.0)) for item in items]
        x2 = [float(item.get("dx", 0.0)) + float(item.get("width", 0.1)) for item in items]
        y2 = [float(item.get("dy", 0.0)) + float(item.get("height", 0.05)) for item in items]
        return Rect(min(xs), min(ys), max(x2) - min(xs), max(y2) - min(ys))


# ---------------------------------------------------------------------------
# Legacy functional API (kept for existing callers and tests)
# ---------------------------------------------------------------------------


def _next_position(region: str, state: LayoutState, w: float, h: float) -> Rect:
    area = region_rect(region, state.config)
    manager = BlackboardLayoutManager.__new__(BlackboardLayoutManager)
    manager.config = state.config
    manager.state = state
    manager.document = {"elements": []}
    result = manager.place_element("element", width=w, height=h, region=region)
    if result.ok and result.rect is not None:
        return result.rect
    # Full-board scan as a last resort; never return an overlapping rectangle.
    safe = state.config.safe
    y = safe.y
    while y + h <= safe.y2 + EPS:
        x = safe.x
        while x + w <= safe.x2 + EPS:
            rect = Rect(x, y, w, h).clamp_to_board(state.config)
            if not state.collides(rect):
                state.add(rect)
                return rect
            x += state.config.step_x
        y += state.config.step_y
    raise LayoutNoSpaceError()


def place_action(
    action: Mapping[str, Any],
    state: LayoutState,
    *,
    document: Mapping[str, Any] | None = None,
    default_region: str | None = None,
) -> dict[str, Any]:
    """Return a copy of *action* with validated ``position`` and ``size``."""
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

    manager = BlackboardLayoutManager.__new__(BlackboardLayoutManager)
    manager.config = state.config
    manager.state = state
    manager.document = document or {"elements": []}
    # A numeric explicit position is a preference, not an unbreakable command:
    # collisions still relocate it, while semantic hints drive region choice.
    explicit = result.get("position") if isinstance(result.get("position"), Mapping) else data.get("position")
    placement = manager.place_element(
        action.get("kind") or action_type, width=w, height=h, payload=data,
        position_hint=data.get("position_hint") or result.get("region") or default_region,
        side_preference=data.get("side_preference"),
        region=default_region,
        group_id=data.get("group_id"), parent_id=data.get("parent_id"),
    )
    if not placement.ok or placement.rect is None:
        raise LayoutNoSpaceError()
    rect = placement.rect
    result["region"] = placement.region
    result["position"] = {"x": rect.x, "y": rect.y}
    result["size"] = {"w": rect.w, "h": rect.h}
    if explicit is not None and isinstance(result.get("payload"), Mapping):
        result["payload"] = {**data, "position": result["position"], "size": result["size"]}
    return result


def layout_plan(
    plan: Mapping[str, Any],
    document: Mapping[str, Any] | None = None,
    *,
    default_region: str | None = None,
) -> dict[str, Any]:
    """Assign collision-free positions to all placeable actions in a plan."""
    manager = BlackboardLayoutManager(document)
    actions = [place_action(a, manager.state, document=document, default_region=default_region)
               if isinstance(a, Mapping) else a
               for a in (plan.get("actions") or [])]
    out = dict(plan)
    out["actions"] = actions
    return out


# ---------------------------------------------------------------------------
# Continuous world coordinates
# ---------------------------------------------------------------------------

#: Mirrors ``BoardWorldLayout`` in Flutter
#: (``app/lib/blackboard/model/board_world.dart``): legacy workspaces are packed
#: by real content width, persisted origins always win, origins only grow.
WORLD_GAP = 0.02
WORLD_MIN_ADVANCE = 0.30
WORLD_MAX_ADVANCE = 1.0
WORLD_RIGHT_MARGIN = 0.04


def _persisted_world_origins(document: Mapping[str, Any] | None) -> dict[int, float]:
    origins: dict[int, float] = {0: 0.0}
    if not document:
        return origins
    for page in document.get("pages") or []:
        if not isinstance(page, Mapping):
            continue
        try:
            index = int(page.get("page_index"))
            origin = float(page.get("world_origin_x"))
        except (TypeError, ValueError):
            continue
        if index >= 0 and math.isfinite(origin):
            origins[index] = origin
    world = document.get("world")
    if isinstance(world, Mapping):
        raw = world.get("origins")
        if isinstance(raw, Mapping):
            for key, value in raw.items():
                try:
                    index = int(key)
                    origin = float(value)
                except (TypeError, ValueError):
                    continue
                if index >= 0 and math.isfinite(origin):
                    origins[index] = origin
    return origins


def world_origins(document: Mapping[str, Any] | None) -> dict[int, float]:
    """World origin of every workspace, persisted or migrated.

    Legacy lessons only stored ``page_index``. Their workspaces are packed by
    the width of the content they actually hold, so a text-only column advances
    by its text width instead of a fixed page grid. The result is deterministic
    and monotonic: two workspaces can never overlap.
    """
    persisted = _persisted_world_origins(document)
    by_page: dict[int, list[Mapping[str, Any]]] = {}
    max_page = 0
    for element in (document or {}).get("elements", []) or []:
        if not isinstance(element, Mapping) or element.get("removed_at_sequence") is not None:
            continue
        page = _element_page_index(element)
        by_page.setdefault(page, []).append(element)
        max_page = max(max_page, page)
    if persisted:
        max_page = max(max_page, max(persisted))
    origins: dict[int, float] = {}
    cursor = 0.0
    for page in range(max_page + 1):
        persisted_origin = persisted.get(page)
        origin = cursor if persisted_origin is None else max(cursor, persisted_origin)
        origins[page] = _r(origin)
        # Already-known next origin: no need to re-measure this workspace.
        next_persisted = persisted.get(page + 1)
        if next_persisted is not None:
            cursor = max(cursor, next_persisted)
            continue
        right = 0.0
        has_content = False
        for element in by_page.get(page, []):
            rect = rect_from_element(element)
            if rect is None:
                continue
            right = max(right, rect.x2)
            has_content = True
        advance = (
            WORLD_MIN_ADVANCE
            if not has_content
            else min(WORLD_MAX_ADVANCE, max(WORLD_MIN_ADVANCE, right + WORLD_RIGHT_MARGIN))
        )
        cursor = origin + advance + WORLD_GAP
    return origins


def world_right_edge(document: Mapping[str, Any] | None) -> float:
    """Right edge of every visible element in world coordinates."""
    origins = world_origins(document)
    right = 0.0
    for element in (document or {}).get("elements", []) or []:
        if not isinstance(element, Mapping) or element.get("removed_at_sequence") is not None:
            continue
        rect = rect_from_element(element)
        if rect is None:
            continue
        origin = origins.get(_element_page_index(element), 0.0)
        right = max(right, origin + rect.x2)
    return _r(right)


def world_origin_for_new_workspace(document: Mapping[str, Any] | None) -> float:
    """Origin of the next workspace: immediately right of existing content.

    This is continuous allocation, not a page counter: the origin depends on
    what was actually written, and nothing is ever cleared to make room. The
    margin matches the legacy migration formula so a persisted origin can
    never sit left of the packed cursor.
    """
    return _r(world_right_edge(document) + WORLD_RIGHT_MARGIN + WORLD_GAP)


__all__ = [
    "BODY_FONT_NORM_H",
    "BOARD_REGIONS",
    "BlackboardLayoutManager",
    "DEFAULT_CONFIG",
    "DEFAULT_REGION",
    "DEFAULT_SIZES",
    "HEADING_SCALE",
    "LayoutConfig",
    "LayoutNoSpaceError",
    "LayoutState",
    "Occupied",
    "PlacementResult",
    "Rect",
    "REGION_RECTS",
    "TEXT_STYLE_SPECS",
    "TextStyleMetrics",
    "board_layout_lock",
    "build_layout_state",
    "choose_region",
    "collision_free_rect",
    "estimate_equation_size",
    "estimate_table_size",
    "estimate_text_size",
    "find_free_slot",
    "layout_plan",
    "lane_for",
    "lane_rect",
    "place_action",
    "region_occupancy",
    "region_rect",
    "world_origin_for_new_workspace",
    "world_origins",
    "world_right_edge",
]

# Alias kept explicit so consumers can discover the single coordinate space.
BOARD_REGIONS = REGION_RECTS
