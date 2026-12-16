"""Board executor: the bridge between the orchestrator and BoardService.

The orchestrator owns *teaching state*, never SQL sessions or layout geometry.
:class:`DatabaseBoardExecutor` opens short-lived DB sessions, delegates
placement/persistence to :class:`BlackboardWriteService` and returns a small
:class:`BoardRef` the orchestrator can put in its event payloads.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, AsyncContextManager, Callable, Iterator, Protocol, runtime_checkable

from sqlalchemy.ext.asyncio import AsyncSession

from app.board.layout import current_exclusion_rect
from app.board.service import BoardEventRecord, BoardService
from app.teaching.contracts import (
    BoardContext,
    DrawOperation,
    DrawingResult,
    LessonSegment,
    WriteOperation,
)
from app.teaching.drawing import allocate_region, region_size_for_complexity
from app.teaching.errors import DrawingGenerationError
from app.teaching.writing import BlackboardWriteService


@dataclass(frozen=True)
class BoardRef:
    event_id: str
    element_id: str | None
    sequence: int

    @classmethod
    def from_record(cls, record: BoardEventRecord) -> "BoardRef":
        return cls(
            event_id=record.event_id,
            element_id=record.element_id,
            sequence=int(record.sequence),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "element_id": self.element_id,
            "sequence": self.sequence,
        }


@runtime_checkable
class BoardExecutor(Protocol):
    async def board_context(self) -> BoardContext:
        ...

    async def board_summary(self) -> list[dict[str, Any]]:
        ...

    async def write(
        self,
        operation: WriteOperation,
        segment: LessonSegment,
        sync: dict[str, Any] | None = None,
    ) -> BoardRef:
        ...

    async def draw(
        self,
        result: DrawingResult,
        operation: DrawOperation,
        segment: LessonSegment,
        region: dict[str, float] | None = None,
    ) -> BoardRef:
        ...


SessionFactory = Callable[[], AsyncContextManager[AsyncSession]]


def _bounds_of(element: dict[str, Any]) -> dict[str, float] | None:
    position = element.get("position")
    size = element.get("size")
    if not isinstance(position, dict) or not isinstance(size, dict):
        return None
    try:
        return {
            "x": float(position.get("x", 0.0)),
            "y": float(position.get("y", 0.0)),
            "w": float(size.get("w", 0.0)),
            "h": float(size.get("h", 0.0)),
        }
    except (TypeError, ValueError):
        return None


def _summary_of(element: dict[str, Any]) -> str:
    payload = element.get("payload") if isinstance(element.get("payload"), dict) else {}
    for key in ("text", "latex", "title", "term"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()[:120]
    items = payload.get("items")
    if isinstance(items, list) and items:
        return str(items[0])[:120]
    return str(payload.get("request_id") or "")[:120]


def _region_size(complexity: str) -> tuple[float, float]:
    return region_size_for_complexity(complexity)


class DatabaseBoardExecutor:
    """Production :class:`BoardExecutor` backed by the existing board engine."""

    def __init__(
        self,
        *,
        board: BoardService,
        writer: BlackboardWriteService,
        session_factory: SessionFactory,
    ) -> None:
        self.board = board
        self.writer = writer
        self.session_factory = session_factory
        #: Avatar exclusion (normalized x/y/w/h) reported by the client.
        #: Applied around every layout pass so text never lands behind it.
        self.exclusion_rect: tuple[float, float, float, float] | None = None
        # DRAW requests can run concurrently within one segment; placement and
        # commit must be serialized so two illustrations can never be assigned
        # the same free region (the hub is a per-process singleton, like the
        # existing board layout lock).
        self._placement_lock = asyncio.Lock()

    def set_exclusion_rect(self, rect: dict[str, Any] | None) -> None:
        if not isinstance(rect, dict):
            return
        try:
            values = tuple(
                max(0.0, min(1.0, float(rect.get(key, 0.0)))) for key in ("x", "y", "w", "h")
            )
        except (TypeError, ValueError):
            return
        if values[2] > 0 and values[3] > 0:
            self.exclusion_rect = values  # type: ignore[assignment]

    @contextmanager
    def _exclusion(self) -> Iterator[None]:
        if self.exclusion_rect is None:
            yield
            return
        token = current_exclusion_rect.set(self.exclusion_rect)
        try:
            yield
        finally:
            current_exclusion_rect.reset(token)

    async def board_context(self) -> BoardContext:
        async with self.session_factory() as db:
            document = await self.board.reconstruct_document(db, self._lesson_id)
        elements = [
            {
                "id": element.get("element_id"),
                "type": element.get("type"),
                "bounds": _bounds_of(element),
            }
            for element in document.get("elements", [])
            if element.get("removed_at_sequence") is None
        ]
        return BoardContext(
            existing_objects=[item for item in elements if item.get("bounds")],
            available_region={},
            page_id=f"page_{int(document.get('active_page') or 0)}",
        )

    async def board_summary(self) -> list[dict[str, Any]]:
        async with self.session_factory() as db:
            document = await self.board.reconstruct_document(db, self._lesson_id)
        summary: list[dict[str, Any]] = []
        for element in document.get("elements", [])[-24:]:
            if element.get("removed_at_sequence") is not None:
                continue
            summary.append(
                {
                    "type": str(element.get("type") or "unknown"),
                    "summary": _summary_of(element),
                }
            )
        return summary

    #: Set by the orchestrator when it binds a lesson (keeps the executor
    #: constructor free of per-lesson state).
    _lesson_id: str = ""

    def bind_lesson(self, lesson_id: str) -> None:
        self._lesson_id = lesson_id

    async def _document(self, db: AsyncSession) -> dict[str, Any]:
        return await self.board.reconstruct_document(db, self._lesson_id)

    async def write(
        self,
        operation: WriteOperation,
        segment: LessonSegment,
        sync: dict[str, Any] | None = None,
    ) -> BoardRef:
        async with self._placement_lock:
            with self._exclusion():
                async with self.session_factory() as db:
                    record = await self.writer.execute(
                        db, self._lesson_id, operation, segment_id=segment.id, sync=sync
                    )
        return BoardRef.from_record(record)

    async def draw(
        self,
        result: DrawingResult,
        operation: DrawOperation,
        segment: LessonSegment,
        region: dict[str, float] | None = None,
    ) -> BoardRef:
        width, height = _region_size(operation.complexity)
        async with self._placement_lock:
            with self._exclusion():
                async with self.session_factory() as db:
                    document = await self._document(db)
                    elements = [
                        element
                        for element in document.get("elements", [])
                        if element.get("removed_at_sequence") is None
                    ]
                    if region is None:
                        try:
                            region = allocate_region(
                                existing_objects=elements,
                                preferred=operation.preferred_region,
                                width=width,
                                height=height,
                            )
                        except DrawingGenerationError:
                            # No room on the active page: a fresh page is allocated
                            # and the illustration goes there (previous pages stay
                            # intact).
                            await self.writer.create_page(db, self._lesson_id)
                            region = allocate_region(
                                existing_objects=[],
                                preferred=operation.preferred_region,
                                width=width,
                                height=height,
                            )
                    record = await self.writer.append_svg_illustration(
                        db,
                        self._lesson_id,
                        result,
                        operation,
                        segment_id=segment.id,
                        region=region,
                    )
        return BoardRef.from_record(record)


__all__ = [
    "BoardExecutor",
    "BoardRef",
    "DatabaseBoardExecutor",
    "SessionFactory",
]
