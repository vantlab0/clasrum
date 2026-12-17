"""Structured WRITE service: LessonSegment board intentions -> board events.

WRITE is the second (and only other) teaching tool.  It never generates SVG or
Flutter widgets: the model supplies structured content and this service maps it
to the existing native board event types (``write_text``, ``write_heading``,
``write_definition``, ``write_bullet_list``, ``write_equation``), validates it
and commits it through :class:`BoardService`.

Placement is backend-owned: :class:`BlackboardLayoutManager` assigns the final
coordinates, and a full page triggers a persisted fresh-page transition
exactly like the legacy board path -- never erasure.
"""
from __future__ import annotations

import hashlib
import logging
import re
from typing import Any

from dataclasses import replace

from sqlalchemy.ext.asyncio import AsyncSession

from app.board.layout import (
    DEFAULT_CONFIG,
    BlackboardLayoutManager,
    LayoutConfig,
    LayoutNoSpaceError,
    board_layout_lock,
    world_origin_for_new_workspace,
)
from app.board.svg_sanitizer import validate_svg
from app.board.service import (
    EVENT_CLEAR,
    EVENT_ERASE_ELEMENT,
    EVENT_HIGHLIGHT,
    EVENT_MOVE_ELEMENT,
    EVENT_SVG_ILLUSTRATION,
    EVENT_UPDATE_EQUATION,
    EVENT_UPDATE_TEXT,
    EVENT_WRITE_BULLET_LIST,
    EVENT_WRITE_DEFINITION,
    EVENT_WRITE_EQUATION,
    EVENT_WRITE_HEADING,
    EVENT_WRITE_TABLE,
    EVENT_WRITE_TEXT,
    BoardEventRecord,
    BoardService,
    BoardValidationError,
)
from app.db.constants import BoardEventSource
from app.teaching.contracts import DrawOperation, DrawingResult, WriteOperation
from app.teaching.errors import WriteValidationError

logger = logging.getLogger(__name__)

_EQUATION_TYPES = frozenset({"equation", "chemical_equation", "formula", "derivation"})
_COLOR_BY_TYPE: dict[str, str] = {
    "heading": "blue",
    "definition": "primary",
    "equation": "primary",
    "chemical_equation": "green",
    "formula": "primary",
    "note": "yellow",
    "label": "secondary",
    "example": "primary",
}
_TEXT_STYLE_BY_TYPE: dict[str, str] = {
    "subheading": "subheading",
    "definition": "definition",
    "explanation": "body",
    "variables": "body",
    "derivation": "body",
    "example": "body",
    "note": "note",
    "label": "label",
    "table": "code",
}
_BULLET_PREFIX_RE = re.compile(r"^\s*(?:[-*•·]|\d+[.)])\s+")

#: Segment lessons reserve the left lane for writing so illustrations can sit
#: beside the text on the right (the board is read left-to-right in landscape).
#: Matches ``TEXT_LANE`` in app/board/layout.py.
SEGMENT_TEXT_MAX_WIDTH = 0.48


def _segment_layout_config() -> LayoutConfig:
    return replace(DEFAULT_CONFIG, max_content_width=SEGMENT_TEXT_MAX_WIDTH)


def _font_scale(font_size: int) -> float:
    return round(min(2.5, max(0.5, float(font_size) / 28.0)), 3)


def _split_items(content: str) -> list[str]:
    lines = [line for line in content.splitlines() if line.strip()]
    if len(lines) <= 1:
        # A single line may still be a "a; b; c" list.
        parts = [part.strip() for part in re.split(r"\s*;\s*", content) if part.strip()]
        return parts if len(parts) > 1 else lines
    return [_BULLET_PREFIX_RE.sub("", line).strip() for line in lines][:20]


def _payload_for(operation: WriteOperation) -> tuple[str, dict[str, Any]]:
    """Map one structured WRITE operation to (event_type, payload)."""
    content = operation.content
    style = operation.style
    color = _COLOR_BY_TYPE.get(operation.content_type, "primary")
    payload: dict[str, Any] = {"color": color, "align": style.alignment}

    if operation.content_type == "heading":
        return EVENT_WRITE_HEADING, {
            "text": content,
            "level": 2,
            "color": "blue",
            "underline": True,
            "align": style.alignment,
        }
    if operation.content_type in _EQUATION_TYPES:
        latex = content.strip()
        if latex.startswith("$") and latex.endswith("$"):
            latex = latex.strip("$").strip()
        return EVENT_WRITE_EQUATION, {
            "latex": latex,
            "color": color,
            "font_scale": _font_scale(style.font_size),
        }
    if operation.content_type == "table" and operation.table is not None:
        table = operation.table
        return EVENT_WRITE_TABLE, {
            "columns": [column.model_dump() for column in table.columns],
            "rows": [row.model_dump() for row in table.rows],
            "header": table.header,
            "caption": table.caption,
            # Size hints for the layout engine (not the structured rows).
            "row_count": len(table.rows),
            "column_count": len(table.columns),
            "style": {
                "font_size": style.font_size,
                "alignment": style.alignment,
            },
            "color": color,
        }
    if operation.content_type in {"bullet_list", "numbered_steps"}:
        items = _split_items(content)
        if not items:
            raise WriteValidationError("bullet content contains no items")
        return EVENT_WRITE_BULLET_LIST, {
            "items": items,
            "style": "numbered" if operation.content_type == "numbered_steps" else "bullet",
            "color": color,
        }
    if operation.content_type == "definition":
        term, sep, body = content.partition(":")
        if sep and term.strip() and len(term.strip()) <= 80:
            return EVENT_WRITE_DEFINITION, {
                "term": term.strip(),
                "text": body.strip() or content,
                "color": color,
                "term_style": "chalk_blue",
            }
        return EVENT_WRITE_TEXT, {
            "text": content,
            "style": "definition",
            "color": color,
            "align": style.alignment,
            "font_scale": _font_scale(style.font_size),
        }
    text_style = _TEXT_STYLE_BY_TYPE.get(operation.content_type, "body")
    return EVENT_WRITE_TEXT, {
        "text": content,
        "style": text_style,
        "color": color,
        "align": style.alignment,
        "font_scale": _font_scale(style.font_size),
    }


class BlackboardWriteService:
    """Executes structured WRITE operations against the authoritative board."""

    def __init__(self, board: BoardService) -> None:
        self.board = board

    # -- page handling ----------------------------------------------------
    async def _ensure_page(self, db: AsyncSession, lesson_id: str, document: dict[str, Any]) -> int:
        return int(document.get("active_page") or 0)

    async def _append_page_transition(
        self,
        db: AsyncSession,
        lesson_id: str,
        active_page: int,
        *,
        reason: str,
        world_origin_x: float | None = None,
    ) -> int:
        """Persist one append-only workspace allocation (idempotent id)."""
        to_page = active_page + 1
        payload: dict[str, Any] = {
            "scope": "all",
            "page_transition": True,
            "from_page": active_page,
            "to_page": to_page,
            "page_id": f"page_{to_page}",
            "transition_id": f"segment_page_{lesson_id}_{active_page}",
            "reason": reason,
        }
        if world_origin_x is not None:
            payload["world_origin_x"] = world_origin_x
        await self.board.append_event(
            db,
            lesson_id,
            EVENT_CLEAR,
            payload,
            source=BoardEventSource.SYSTEM,
            animate=False,
            event_id=f"segment_page_{lesson_id}_{active_page}",
        )
        logger.info(
            "segment page transition lesson=%s from=%s to=%s reason=%s",
            lesson_id,
            active_page,
            to_page,
            reason,
        )
        return to_page

    # -- execution --------------------------------------------------------
    async def execute(
        self,
        db: AsyncSession,
        lesson_id: str,
        operation: WriteOperation,
        *,
        segment_id: str | None = None,
        sync: dict[str, Any] | None = None,
    ) -> BoardEventRecord:
        """Validate, place and persist one WRITE operation.

        Raises :class:`WriteValidationError` before any mutation when the
        content cannot be placed or is invalid.
        """
        event_type, payload = _payload_for(operation)
        payload["operation_id"] = operation.operation_id
        if segment_id:
            payload["segment_id"] = segment_id
        if operation.placement.page_id:
            payload["page_id_hint"] = operation.placement.page_id

        async with board_layout_lock(lesson_id):
            document = await self.board.reconstruct_document(db, lesson_id)
            active_page = await self._ensure_page(db, lesson_id, document)
            manager = BlackboardLayoutManager(document, config=_segment_layout_config())
            try:
                payload = (
                    manager.place_payload(payload, kind="table")
                    if event_type == EVENT_WRITE_TABLE
                    else manager.place_text(payload)
                )
            except LayoutNoSpaceError:
                original = dict(payload)
                to_page = active_page + 1
                try:
                    fresh = BlackboardLayoutManager(
                        {"elements": [], "active_page": to_page},
                        config=_segment_layout_config(),
                    )
                    if event_type == EVENT_WRITE_TABLE:
                        fresh.place_payload(dict(original), kind="table")
                    else:
                        fresh.place_text(dict(original))
                except LayoutNoSpaceError:
                    raise WriteValidationError(
                        "board content does not fit even on a fresh page; "
                        "continue teaching without writing it"
                    ) from None
                await self._append_page_transition(
                    db, lesson_id, active_page, reason="segment_layout_full",
                    world_origin_x=world_origin_for_new_workspace(document),
                )
                document = await self.board.reconstruct_document(db, lesson_id)
                active_page = int(document.get("active_page") or to_page)
                manager = BlackboardLayoutManager(document, config=_segment_layout_config())
                payload = (
                    manager.place_payload(original, kind="table")
                    if event_type == EVENT_WRITE_TABLE
                    else manager.place_text(original)
                )
            payload["page_index"] = active_page
            payload["page_id"] = f"page_{active_page}"

            try:
                record = await self.board.append_event(
                    db,
                    lesson_id,
                    event_type,
                    payload,
                    source=BoardEventSource.SEGMENT_AI,
                    animate=True,
                    event_id=f"seg_{segment_id or 'x'}_{operation.operation_id}",
                    sync=sync,
                )
            except BoardValidationError as exc:
                raise WriteValidationError(exc.message, details={"code": exc.code}) from exc
        logger.info(
            "segment write committed lesson=%s segment=%s op=%s event=%s seq=%s",
            lesson_id,
            segment_id,
            operation.operation_id,
            record.event_id,
            record.sequence,
        )
        return record

    # -- deterministic board management (never a teaching tool) -----------
    async def append_svg_illustration(
        self,
        db: AsyncSession,
        lesson_id: str,
        result: DrawingResult,
        operation: DrawOperation,
        *,
        segment_id: str,
        region: dict[str, float],
    ) -> BoardEventRecord:
        """Commit one validated SVG as an independent board object.

        Placement is already decided by the drawing service; this method only
        stamps page identity, operation association and the stable event id.
        It publishes through the normal board event path, so Flutter renders
        the illustration immediately on receipt.
        """
        try:
            info = validate_svg(result.svg_content)
        except ValueError as exc:
            raise WriteValidationError(f"refusing to persist unsafe SVG: {exc}") from None
        content_hash = hashlib.sha256(info.svg.encode("utf-8")).hexdigest()
        document = await self.board.reconstruct_document(db, lesson_id)
        active_page = int(document.get("active_page") or 0)
        payload = {
            "svg": info.svg,
            "title": operation.concept[:200],
            "format": "svg",
            "complete": True,
            "request_id": operation.operation_id,
            "operation_id": operation.operation_id,
            "segment_id": segment_id,
            "content_hash": content_hash,
            "view_box": info.view_box,
            "region": dict(region),
            "position": {"x": float(region.get("x", 0.0)), "y": float(region.get("y", 0.0))},
            "size": {"w": float(region.get("w", 0.0)), "h": float(region.get("h", 0.0))},
            "page_index": active_page,
            "page_id": f"page_{active_page}",
        }
        try:
            return await self.board.append_event(
                db,
                lesson_id,
                EVENT_SVG_ILLUSTRATION,
                payload,
                source=BoardEventSource.SEGMENT_AI,
                animate=True,
                event_id=f"seg_{segment_id}_{operation.operation_id}",
            )
        except BoardValidationError as exc:
            raise WriteValidationError(exc.message, details={"code": exc.code}) from exc

    async def _element_owner(self, db: AsyncSession, lesson_id: str, element_id: str) -> str:
        """Owner of the creating board event (``student`` ink is protected)."""
        from sqlalchemy import select

        from app.board.service import NEW_ELEMENT_EVENTS
        from app.db.models import LessonBoardEvent

        rows = (
            await db.execute(
                select(LessonBoardEvent)
                .where(
                    LessonBoardEvent.lesson_id == lesson_id,
                    LessonBoardEvent.element_id == element_id,
                    LessonBoardEvent.type.in_(tuple(NEW_ELEMENT_EVENTS)),
                )
                .order_by(LessonBoardEvent.sequence)
            )
        ).scalars().all()
        return str(rows[0].source) if rows else ""

    async def erase_ai_object(
        self, db: AsyncSession, lesson_id: str, element_id: str
    ) -> BoardEventRecord:
        """Erase one AI-owned object; student annotations are refused."""
        document = await self.board.reconstruct_document(db, lesson_id)
        element = next(
            (
                item
                for item in document.get("elements", [])
                if str(item.get("element_id")) == element_id
                and item.get("removed_at_sequence") is None
            ),
            None,
        )
        if element is None:
            raise WriteValidationError(f"object {element_id!r} does not exist")
        if await self._element_owner(db, lesson_id, element_id) == BoardEventSource.STUDENT:
            raise WriteValidationError("AI board management may never erase student annotations")
        return await self.board.append_event(
            db,
            lesson_id,
            EVENT_ERASE_ELEMENT,
            {},
            element_id=element_id,
            source=BoardEventSource.SEGMENT_AI,
            animate=False,
        )

    async def set_visibility(
        self, db: AsyncSession, lesson_id: str, element_id: str, *, visible: bool
    ) -> BoardEventRecord:
        """Show/hide one AI-owned object (never student ink)."""
        if await self._element_owner(db, lesson_id, element_id) == BoardEventSource.STUDENT:
            raise WriteValidationError("AI board management may never hide student annotations")
        return await self.board.append_event(
            db,
            lesson_id,
            "set_visibility",
            {"visible": bool(visible)},
            element_id=element_id,
            source=BoardEventSource.SEGMENT_AI,
            animate=False,
        )

    async def reorder_object(
        self, db: AsyncSession, lesson_id: str, element_id: str, *, z_index: int
    ) -> BoardEventRecord:
        """Persistently change paint order of one AI-owned object."""
        if await self._element_owner(db, lesson_id, element_id) == BoardEventSource.STUDENT:
            raise WriteValidationError("AI board management may never reorder student annotations")
        return await self.board.append_event(
            db,
            lesson_id,
            "reorder_element",
            {"z_index": max(-100, min(10000, int(z_index)))},
            element_id=element_id,
            source=BoardEventSource.SEGMENT_AI,
            animate=False,
        )

    async def highlight_object(
        self, db: AsyncSession, lesson_id: str, element_id: str, *, style: str = "box"
    ) -> BoardEventRecord:
        return await self.board.append_event(
            db,
            lesson_id,
            EVENT_HIGHLIGHT,
            {"target_ids": [element_id], "style": style, "color": "yellow"},
            source=BoardEventSource.SEGMENT_AI,
            animate=True,
        )

    async def move_object(
        self,
        db: AsyncSession,
        lesson_id: str,
        element_id: str,
        *,
        position: dict[str, float] | None = None,
        delta: dict[str, float] | None = None,
    ) -> BoardEventRecord:
        payload: dict[str, Any] = {}
        if position is not None:
            payload["position"] = position
        elif delta is not None:
            payload["delta"] = delta
        else:
            raise WriteValidationError("move requires position or delta")
        return await self.board.append_event(
            db,
            lesson_id,
            EVENT_MOVE_ELEMENT,
            payload,
            element_id=element_id,
            source=BoardEventSource.SEGMENT_AI,
            animate=True,
        )

    async def update_text(
        self,
        db: AsyncSession,
        lesson_id: str,
        element_id: str,
        *,
        text: str | None = None,
        position: dict[str, float] | None = None,
        size: dict[str, float] | None = None,
        color: str | None = None,
    ) -> BoardEventRecord:
        payload = {
            key: value
            for key, value in {
                "text": text,
                "position": position,
                "size": size,
                "color": color,
            }.items()
            if value is not None
        }
        if not payload:
            raise WriteValidationError("update requires at least one changed field")
        return await self.board.append_event(
            db,
            lesson_id,
            EVENT_UPDATE_TEXT,
            payload,
            element_id=element_id,
            source=BoardEventSource.SEGMENT_AI,
            animate=True,
        )

    async def update_equation(
        self, db: AsyncSession, lesson_id: str, element_id: str, latex: str
    ) -> BoardEventRecord:
        return await self.board.append_event(
            db,
            lesson_id,
            EVENT_UPDATE_EQUATION,
            {"latex": latex},
            element_id=element_id,
            source=BoardEventSource.SEGMENT_AI,
            animate=True,
        )

    async def create_page(self, db: AsyncSession, lesson_id: str) -> int:
        async with board_layout_lock(lesson_id):
            document = await self.board.reconstruct_document(db, lesson_id)
            active_page = int(document.get("active_page") or 0)
            return await self._append_page_transition(
                db, lesson_id, active_page, reason="segment_management",
                world_origin_x=world_origin_for_new_workspace(document),
            )


__all__ = [
    "BlackboardWriteService",
    "_payload_for",
    "_split_items",
]
