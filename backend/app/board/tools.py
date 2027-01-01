"""The only two board tools exposed to Grok Live Voice.

``write_to_board``
    Structured teaching content (headings, paragraphs, definitions, lists,
    tables, equations/LaTeX, style, colour, alignment).  The backend validates
    the closed schema, measures each block, places it in the continuous world
    and persists one board event per block.

``draw_on_board``
    A natural-language illustration brief.  The backend sends an independent
    request to Qwen 3.7 Flash, validates/sanitizes the returned SVG, allocates
    a non-overlapping world region and persists one ``svg_illustration`` event.

Neither tool accepts coordinates from the model.  Grok never generates SVG and
Qwen never chooses board coordinates.
"""
from __future__ import annotations

import copy
import logging
import uuid
from typing import Annotated, Any, Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.board import layout
from app.board.service import (
    BoardError,
    BoardService,
    BoardValidationError,
    EVENT_DRAWING_REQUESTED,
    EVENT_SVG_ILLUSTRATION,
    EVENT_WRITE_BULLET_LIST,
    EVENT_WRITE_DEFINITION,
    EVENT_WRITE_EQUATION,
    EVENT_WRITE_HEADING,
    EVENT_WRITE_TABLE,
    EVENT_WRITE_TEXT,
)
from app.board.world import (
    MAX_WORLD_WIDTH,
    clamp_world_height,
    clamp_world_width,
)
from app.config import get_settings
from app.db.constants import BoardEventSource
from app.drawing.contracts import DrawingRequest
from app.drawing.errors import DrawingError
from app.drawing.service import SvgDrawingService
from app.providers.qwen_flash import QwenFlashProvider, build_model_provider

logger = logging.getLogger(__name__)

MAX_TEXT = 5000
MAX_LABEL = 200
MAX_LATEX = 2000
MAX_ITEMS = 24
MAX_BLOCKS = 1
#: The board is a summary, not a transcript: one short key term/line per block.
MAX_BOARD_TEXT_CHARS = 140
MAX_BOARD_HEADING_CHARS = 60
MAX_BOARD_BULLET_ITEM_CHARS = 60
MAX_BOARD_BULLETS = 4
#: Hard board cap: a lesson gets at most this many headings; later heading
#: blocks are written as emphasized body text instead.
MAX_HEADINGS_PER_SESSION = 2
MAX_TABLE_ROWS = 24
MAX_TABLE_COLUMNS = 8

ChalkColor = Literal[
    "primary", "secondary", "blue", "yellow", "red", "green",
]
Alignment = Literal["left", "center", "right"]


def _hex_or_role(value: str) -> str:
    value = value.strip()
    if value in {"primary", "secondary", "blue", "yellow", "red", "green"}:
        return value
    if value.startswith("#") and len(value) == 7:
        try:
            int(value[1:], 16)
            return value.upper()
        except ValueError:
            pass
    raise ValueError("color must be a chalk role or #RRGGBB")


class ToolModel(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        frozen=True,
        str_strip_whitespace=True,
        allow_inf_nan=False,
    )


class TableCell(ToolModel):
    text: str = Field(default="", max_length=600)
    latex: str | None = Field(default=None, max_length=MAX_LATEX)
    header: bool = False
    colspan: int = Field(default=1, ge=1, le=MAX_TABLE_COLUMNS)
    alignment: Alignment | None = None


class TableColumn(ToolModel):
    label: str = Field(default="", max_length=MAX_LABEL)
    flex: float = Field(default=1.0, ge=0.2, le=6.0)
    alignment: Alignment = "left"


class WriteBlock(ToolModel):
    """One structured content block inside ``write_to_board``."""

    kind: Literal[
        "heading",
        "subheading",
        "paragraph",
        "definition",
        "bullet_list",
        "numbered_list",
        "equation",
        "table",
    ] = "paragraph"
    text: str | None = Field(default=None, max_length=MAX_TEXT)
    term: str | None = Field(default=None, max_length=MAX_LABEL)
    items: list[str] | None = Field(default=None, max_length=MAX_BOARD_BULLETS)
    latex: str | None = Field(default=None, max_length=MAX_LATEX)
    columns: list[TableColumn] | None = Field(default=None, max_length=MAX_TABLE_COLUMNS)
    rows: list[list[TableCell]] | None = Field(default=None, max_length=MAX_TABLE_ROWS)
    caption: str | None = Field(default=None, max_length=MAX_LABEL)
    level: int = Field(default=1, ge=1, le=3)
    color: str | None = Field(default=None, max_length=8)
    font_scale: float = Field(default=1.0, ge=0.5, le=2.5)
    bold: bool = False
    highlight: bool = False
    underline: bool | None = None
    align: Alignment = "left"
    max_width: float | None = Field(default=None, gt=0.0, le=MAX_WORLD_WIDTH)
    group_id: str | None = Field(default=None, max_length=64)

    @field_validator("color")
    @classmethod
    def _color(cls, value: str | None) -> str | None:
        return _hex_or_role(value) if value else None

    @field_validator("items")
    @classmethod
    def _items(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        cleaned = [str(item).strip() for item in value if str(item).strip()]
        if not cleaned:
            raise ValueError("items must contain at least one non-empty entry")
        for item in cleaned:
            if len(item) > MAX_BOARD_BULLET_ITEM_CHARS:
                raise ValueError(
                    f"each board list item is limited to {MAX_BOARD_BULLET_ITEM_CHARS} "
                    "characters (key terms only; explain aloud)"
                )
        return cleaned

    @model_validator(mode="after")
    def _required_content(self) -> "WriteBlock":
        if self.kind in {"heading", "subheading", "paragraph"} and not (
            self.text or ""
        ).strip():
            raise ValueError(f"{self.kind} requires text")
        if self.kind == "definition" and not (
            (self.term or "").strip() and (self.text or "").strip()
        ):
            raise ValueError("definition requires term and text")
        if self.kind in {"bullet_list", "numbered_list"} and not self.items:
            raise ValueError(f"{self.kind} requires items")
        if self.kind == "equation" and not (self.latex or self.text or "").strip():
            raise ValueError("equation requires latex")
        if self.kind == "table":
            if not self.columns or not self.rows:
                raise ValueError("table requires columns and rows")
            if len(self.columns) > MAX_TABLE_COLUMNS:
                raise ValueError(f"table supports at most {MAX_TABLE_COLUMNS} columns")
            for row in self.rows:
                if len(row) > MAX_TABLE_COLUMNS * 2:
                    raise ValueError("table row is too wide")
                for cell in row:
                    if not (cell.text.strip() or (cell.latex or "").strip()):
                        raise ValueError("table cells cannot be empty")
        return self


class WriteToBoardArgs(ToolModel):
    """Strict arguments for ``write_to_board``."""

    blocks: list[WriteBlock] = Field(min_length=1, max_length=MAX_BLOCKS)
    group_id: str | None = Field(default=None, max_length=64)
    section_break: bool = False


class DrawOnBoardArgs(ToolModel):
    """Strict arguments for ``draw_on_board`` (no coordinates, no SVG)."""

    description: str = Field(
        min_length=4,
        max_length=1400,
        description=(
            "What to illustrate, in concrete visual terms: the concept, the objects, "
            "their relationships, arrows, and every label that must appear."
        ),
    )
    style: Literal["educational_freehand", "semi_realistic", "diagram"] = (
        "educational_freehand"
    )
    detail: Literal["simple", "medium", "detailed"] = "medium"
    labels: list[str] = Field(default_factory=list, max_length=12)
    title: str | None = Field(default=None, max_length=160)
    placement: Literal["auto", "beside_text", "new_region"] = "auto"

    @field_validator("labels")
    @classmethod
    def _labels(cls, value: list[str]) -> list[str]:
        cleaned = [str(label).strip() for label in value if str(label).strip()]
        for label in cleaned:
            if len(label) > 80:
                raise ValueError("labels are limited to 80 characters")
        return cleaned


# ---------------------------------------------------------------------------
# JSON schemas sent to Grok (OpenAI function-tool shape)
# ---------------------------------------------------------------------------


def _schema(model: type[BaseModel], *, name: str, description: str) -> dict[str, Any]:
    raw = model.model_json_schema()
    raw.pop("title", None)
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": raw,
    }


WRITE_TOOL_NAME = "write_to_board"
DRAW_TOOL_NAME = "draw_on_board"


def tool_schemas() -> list[dict[str, Any]]:
    """The complete Grok tool list: WRITE and DRAW, and nothing else."""
    return [
        _schema(
            WriteToBoardArgs,
            name=WRITE_TOOL_NAME,
            description=(
                "Write ONE line on the classroom board per call: a key term (1-5 words) "
                "or ONE formula. No sentences, no paragraphs (the explanation is "
                "spoken). Call the tool again for each additional line. The server "
                "measures and places the line; never send coordinates."
            ),
        ),
        _schema(
            DrawOnBoardArgs,
            name=DRAW_TOOL_NAME,
            description=(
                "Draw a large, clear educational illustration on the classroom board. "
                "Describe the picture in natural language (objects, relationships, "
                "arrows, labels). Use this when a picture genuinely helps; if needed, "
                "call it first so the diagram appears before you explain. The server "
                "generates a big, labeled SVG and places it; you never write SVG or coordinates."
            ),
        ),
    ]


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------


def _r(value: float) -> float:
    return round(float(value), 4)


class BoardTools:
    """Validated WRITE/DRAW execution against the board service."""

    def __init__(
        self,
        board: BoardService,
        *,
        drawing: SvgDrawingService | None = None,
    ) -> None:
        self.board = board
        self._drawing = drawing

    @property
    def drawing(self) -> SvgDrawingService:
        if self._drawing is None:
            settings = get_settings()
            provider = build_model_provider(settings, purpose="drawing")
            self._drawing = SvgDrawingService(provider)
        return self._drawing

    def set_drawing(self, drawing: SvgDrawingService | None) -> None:
        self._drawing = drawing

    async def execute(
        self,
        db: AsyncSession,
        lesson_id: str,
        name: str,
        arguments: str | Mapping[str, Any] | None,
        *,
        call_id: str | None = None,
        source: str = BoardEventSource.GROK_TOOL,
        animate: bool = True,
        student_id: str | None = None,
        billing_session_id: str | None = None,
    ) -> dict[str, Any]:
        """Validate and execute one tool call; always returns a compact dict."""
        try:
            parsed = self._parse(arguments)
        except ValueError as exc:
            return {
                "ok": False,
                "error": "invalid_arguments",
                "message": str(exc),
                "retryable": True,
            }
        try:
            if name == WRITE_TOOL_NAME:
                return await self._write(db, lesson_id, parsed, source=source, animate=animate)
            if name == DRAW_TOOL_NAME:
                return await self._draw(
                    db,
                    lesson_id,
                    parsed,
                    source=source,
                    animate=animate,
                    call_id=call_id,
                    student_id=student_id,
                    billing_session_id=billing_session_id,
                )
            return {
                "ok": False,
                "error": "unknown_tool",
                "message": f"unknown tool {name!r}; only write_to_board and draw_on_board exist",
                "retryable": False,
            }
        except BoardError as exc:
            logger.warning(
                "board tool rejected lesson=%s tool=%s code=%s message=%s",
                lesson_id, name, exc.code, exc.message,
            )
            return exc.to_tool_result()
        except DrawingError as exc:
            logger.warning("draw failed lesson=%s code=%s message=%s", lesson_id, exc.code, exc.message)
            return exc.to_payload()
        except Exception:  # pragma: no cover - defensive: never kill the voice loop
            logger.exception("board tool crashed lesson=%s tool=%s", lesson_id, name)
            return {
                "ok": False,
                "error": "internal_error",
                "message": "the board operation could not be completed",
                "retryable": False,
            }

    @staticmethod
    def _parse(arguments: str | Mapping[str, Any] | None) -> dict[str, Any]:
        import json

        if arguments is None:
            return {}
        if isinstance(arguments, str):
            try:
                value = json.loads(arguments or "{}")
            except json.JSONDecodeError as exc:
                raise ValueError(f"arguments are not valid JSON: {exc.msg}") from None
        elif isinstance(arguments, Mapping):
            value = dict(arguments)
        else:
            raise ValueError("arguments must be a JSON object")
        if not isinstance(value, dict):
            raise ValueError("arguments must be a JSON object")
        return value

    # -- WRITE -------------------------------------------------------------
    async def _write(
        self,
        db: AsyncSession,
        lesson_id: str,
        raw: dict[str, Any],
        *,
        source: str,
        animate: bool,
    ) -> dict[str, Any]:
        try:
            args = WriteToBoardArgs.model_validate(raw)
        except ValidationError as exc:
            return _invalid(exc)

        from app.teaching_profiles import registry as teaching_registry

        active_profile = teaching_registry.current_teaching_profile.get()
        policy = active_profile.board_policy if active_profile is not None else {}
        if any(block.kind == "equation" for block in args.blocks) and not policy.get(
            "allow_equations", True
        ):
            return {
                "ok": False,
                "error": "methodology_restriction",
                "message": (
                    "This teaching methodology uses text, timelines or tables "
                    "rather than equation blocks. Explain the idea in words."
                ),
                "retryable": True,
            }
        equations = sum(1 for block in args.blocks if block.kind == "equation")
        if equations > 1:
            return {
                "ok": False,
                "error": "invalid_arguments",
                "message": (
                    "Send ONE formula per write_to_board call (one line per call). "
                    "Split multiple formulas into separate calls."
                ),
                "retryable": True,
            }
        for block in args.blocks:
            if block.kind in {"heading", "subheading"} and len(block.text or "") > MAX_BOARD_HEADING_CHARS:
                return _too_long("heading", MAX_BOARD_HEADING_CHARS)
            if block.kind in {"paragraph", "definition"} and len(block.text or "") > MAX_BOARD_TEXT_CHARS:
                return _too_long("text", MAX_BOARD_TEXT_CHARS)
            if block.kind == "definition" and len(block.term or "") > MAX_BOARD_HEADING_CHARS:
                return _too_long("term", MAX_BOARD_HEADING_CHARS)

        async with layout.board_layout_lock(lesson_id):
            document = await self.board.reconstruct_document(db, lesson_id)
            manager = layout.BlackboardLayoutManager(
                document,
                extra_occupied=layout.active_reservations(lesson_id),
            )
            existing_headings = {
                str((element.get("payload") or {}).get("text") or "")
                .strip()
                .lower()
                .rstrip(".!:")
                for element in document.get("elements", [])
                if element.get("removed_at_sequence") is None
                and element.get("type") == EVENT_WRITE_HEADING
            }
            heading_count = len(existing_headings)
            planned: list[tuple[dict[str, Any], layout.Rect]] = []
            # Plan every block before committing anything: a bad table cannot
            # leave half a write behind.
            for block in args.blocks:
                event_type, payload = self._block_payload(block, args.group_id)
                if event_type == EVENT_WRITE_HEADING:
                    key = (
                        str(payload.get("text") or "")
                        .strip()
                        .lower()
                        .rstrip(".!:")
                    )
                    if key and key in existing_headings:
                        # The same title twice is the most visible board defect;
                        # keep the words once as emphasized body text.
                        event_type = EVENT_WRITE_TEXT
                        payload = {**payload, "style": "body", "bold": True}
                    elif heading_count >= MAX_HEADINGS_PER_SESSION:
                        # Keep the content, lose the heading: the board stays
                        # readable instead of becoming a stack of titles.
                        event_type = EVENT_WRITE_TEXT
                        payload = {**payload, "style": "body", "bold": True}
                    else:
                        heading_count += 1
                        if key:
                            existing_headings.add(key)
                try:
                    placed = manager.place_payload(payload, kind=event_type)
                except layout.LayoutNoSpaceError:
                    return {
                        "ok": False,
                        "error": "no_board_space",
                        "message": "content does not fit the board; continue without it",
                        "retryable": True,
                    }
                planned.append(({"type": event_type, **placed}, layout.Rect(
                    float(placed["position"]["x"]),
                    float(placed["position"]["y"]),
                    float(placed["size"]["w"]),
                    float(placed["size"]["h"]),
                )))

            written: list[dict[str, Any]] = []
            for item, _rect in planned:
                event_type = item.pop("type")
                payload = {key: value for key, value in item.items() if key != "type"}
                payload["coordinate_space"] = "world"
                record = await self.board.append_event(
                    db,
                    lesson_id,
                    event_type,
                    payload,
                    source=source,
                    animate=animate,
                )
                written.append(
                    {
                        "event_id": record.event_id,
                        "sequence": record.sequence,
                        "element_id": record.element_id,
                        "kind": event_type,
                    }
                )
        return {
            "ok": True,
            "events": written,
            "board_revision": written[-1]["sequence"] if written else 0,
            # Steering hint read by the tutor model: the board is a teaching
            # aid, not a transcript, and silent batches leave the student in
            # silence while the model keeps calling tools.
            "next": (
                "Say this line aloud and explain it before the next "
                "write_to_board call."
            ),
        }

    def _block_payload(
        self, block: WriteBlock, group_id: str | None = None
    ) -> tuple[str, dict[str, Any]]:
        base: dict[str, Any] = {
            "color": block.color or ("blue" if block.kind in {"heading", "subheading"} else "primary"),
            "font_scale": block.font_scale,
            "align": block.align,
            "group_id": block.group_id or group_id,
        }
        if block.max_width:
            base["max_width"] = block.max_width
        if block.kind in {"heading", "subheading"}:
            text = (block.text or "").strip()
            return EVENT_WRITE_HEADING, {
                **base,
                "text": text,
                "level": max(2, block.level + 1) if block.kind == "heading" else max(3, block.level + 2),
                "underline": block.underline if block.underline is not None else True,
                "bold": block.bold,
                "highlight": block.highlight,
                "style": "heading" if block.kind == "heading" else "subheading",
            }
        if block.kind == "definition":
            return EVENT_WRITE_DEFINITION, {
                **base,
                "term": (block.term or "").strip(),
                "text": (block.text or "").strip(),
                "term_style": "chalk_blue",
                "bold": True,
            }
        if block.kind in {"bullet_list", "numbered_list"}:
            return EVENT_WRITE_BULLET_LIST, {
                **base,
                "items": list(block.items or []),
                "style": "numbered" if block.kind == "numbered_list" else "bullet",
                "marker_color": block.color or "yellow",
            }
        if block.kind == "equation":
            latex = (block.latex or block.text or "").strip()
            return EVENT_WRITE_EQUATION, {
                **base,
                "latex": latex,
                "caption": block.caption,
            }
        if block.kind == "table":
            columns = [
                {
                    "key": f"c{index}",
                    "label": column.label,
                    "width_flex": column.flex,
                    "alignment": column.alignment,
                }
                for index, column in enumerate(block.columns or [])
            ]
            rows = [
                {
                    "cells": [
                        {
                            "text": cell.text,
                            "latex": cell.latex,
                            "header": cell.header,
                            "colspan": cell.colspan,
                            "alignment": cell.alignment,
                        }
                        for cell in row
                    ]
                }
                for row in (block.rows or [])
            ]
            return EVENT_WRITE_TABLE, {
                **base,
                "columns": columns,
                "rows": rows,
                "header": True,
                "caption": block.caption,
                "row_count": len(rows),
                "column_count": len(columns),
                "style": {"font_size": 1.0, "alignment": block.align},
            }
        # paragraph (default)
        return EVENT_WRITE_TEXT, {
            **base,
            "text": (block.text or "").strip(),
            "style": "body",
            "bold": block.bold,
            "highlight": block.highlight,
            "underline": block.underline,
        }

    # -- DRAW --------------------------------------------------------------
    async def _draw(
        self,
        db: AsyncSession,
        lesson_id: str,
        raw: dict[str, Any],
        *,
        source: str,
        animate: bool,
        call_id: str | None,
        student_id: str | None = None,
        billing_session_id: str | None = None,
    ) -> dict[str, Any]:
        try:
            args = DrawOnBoardArgs.model_validate(raw)
        except ValidationError as exc:
            return _invalid(exc)
        from app.teaching_profiles import registry as teaching_registry

        active_profile = teaching_registry.current_teaching_profile.get()
        if (
            active_profile is not None
            and active_profile.board_policy.get("require_diagram_labels")
            and not args.labels
        ):
            return {
                "ok": False,
                "error": "methodology_restriction",
                "message": (
                    "This subject's diagrams must be labelled. Add the labels "
                    "the illustration needs and call draw_on_board again."
                ),
                "retryable": True,
            }

        drawing_id = "draw_" + uuid.uuid4().hex[:20]
        request = DrawingRequest(
            drawing_id=drawing_id,
            lesson_id=lesson_id,
            concept=args.title or args.description[:200],
            drawing_instruction=args.description,
            visual_style=args.style,
            complexity=args.detail,
            labels=args.labels,
            title=args.title,
        )

        # Reserve a provisional region so a concurrent WRITE cannot claim the
        # space while Qwen is generating the SVG. The lock is not held during
        # generation (a slow drawing must never block teaching).
        provisional: layout.Rect | None = None
        async with layout.board_layout_lock(lesson_id):
            document = await self.board.reconstruct_document(db, lesson_id)
            manager = layout.BlackboardLayoutManager(
                document,
                extra_occupied=layout.active_reservations(lesson_id),
            )
            try:
                provisional, _region = manager.place_visual(
                    width=max(layout.TEXT_COLUMN_WIDTH, layout.VISUAL_COLUMN_WIDTH * 2),
                    height=0.72,
                    group_id=f"draw:{drawing_id}",
                )
            except layout.LayoutNoSpaceError:
                provisional = None
            if provisional is not None:
                layout.reserve_world_region(lesson_id, provisional)
                await self.board.publish_transient(
                    lesson_id,
                    EVENT_DRAWING_REQUESTED,
                    {
                        "drawing_id": drawing_id,
                        "region": provisional.as_payload(),
                        "call_id": call_id,
                    },
                )

        provider = getattr(self.drawing, "provider", None)
        usage_before = getattr(provider, "usage", None)
        tokens_before = (
            (int(getattr(usage_before, "input_tokens", 0)), int(getattr(usage_before, "output_tokens", 0)))
            if usage_before is not None
            else None
        )
        async def _on_partial_svg(partial_svg: str) -> None:
            await self.board.publish_transient(
                lesson_id,
                "drawing_stream",
                {
                    "drawing_id": drawing_id,
                    "svg_partial": partial_svg,
                    "region": provisional.as_payload() if provisional is not None else None,
                    "call_id": call_id,
                },
            )

        try:
            result = await self.drawing.generate(request, on_partial_svg=_on_partial_svg)
        except Exception:
            if provisional is not None:
                layout.release_world_region(lesson_id, provisional)
            raise

        if provisional is None:
            # No region was free; place the finished illustration now.
            aspect = _viewbox_aspect(result.view_box)
            base_h = 0.74 if args.detail == "detailed" else 0.66
            height = clamp_world_height(base_h)
            width = height * aspect
            min_w = layout.TEXT_COLUMN_WIDTH
            max_w = layout.TEXT_COLUMN_WIDTH * 2.1
            width = clamp_world_width(max(min_w, min(width, max_w)))
            if width >= min_w and aspect > 0:
                height = clamp_world_height(min(0.82, max(height, width / aspect)))
            async with layout.board_layout_lock(lesson_id):
                document = await self.board.reconstruct_document(db, lesson_id)
                manager = layout.BlackboardLayoutManager(document)
                try:
                    provisional, _ = manager.place_visual(
                        width=width,
                        height=height,
                        group_id=f"draw:{drawing_id}",
                    )
                except layout.LayoutNoSpaceError:
                    return {
                        "ok": False,
                        "error": "no_board_space",
                        "message": "no room for the illustration; continue teaching",
                        "retryable": True,
                    }
                # No prior reservation existed; treat as a normal placement.
                layout.reserve_world_region(lesson_id, provisional)

        # Keep the final diagram in the SAME reserved region as the preview so
        # it doesn't jump to a new column after streaming.
        aspect = _viewbox_aspect(result.view_box)
        rect = provisional
        width = rect.w
        height = rect.h
        if aspect > 0 and width > 0 and height > 0:
            # Fit the SVG aspect inside the reserved box (same top-left).
            fit_h = width / aspect
            if fit_h <= height:
                height = fit_h
            else:
                width = height * aspect
            rect = layout.Rect(rect.x, rect.y, width, height)

        try:
            async with layout.board_layout_lock(lesson_id):
                # Release the reservation right before committing the real event
                # (the event itself will occupy the space in the document).
                layout.release_world_region(lesson_id, provisional)
                payload = {
                    "coordinate_space": "world",
                    "position": {"x": rect.x, "y": rect.y},
                    "size": {"w": rect.w, "h": rect.h},
                    "region": rect.as_payload(),
                    "svg": result.svg_content,
                    "view_box": result.view_box,
                    "content_hash": result.content_hash,
                    "element_count": result.element_count,
                    "drawing_id": result.drawing_id,
                    "title": args.title or args.description[:120],
                    "alt": args.title or args.description[:300],
                    "turn_keywords": [],
                    "cached": result.cached,
                    "group_id": f"draw:{drawing_id}",
                }
                record = await self.board.append_event(
                    db,
                    lesson_id,
                    EVENT_SVG_ILLUSTRATION,
                    payload,
                    source=source,
                    animate=animate,
                )
        except Exception:
            # Best-effort cleanup if commit failed after release.
            layout.release_world_region(lesson_id, provisional)
            raise
        finally:
            # Idempotent safety net (no-op if already released).
            layout.release_world_region(lesson_id, provisional)
            if student_id and tokens_before is not None:
                from app.billing import usage as billing_usage
                from app.config import get_settings

                now_usage = getattr(provider, "usage", None)
                input_delta = max(0, int(getattr(now_usage, "input_tokens", 0)) - tokens_before[0])
                output_delta = max(0, int(getattr(now_usage, "output_tokens", 0)) - tokens_before[1])
                await billing_usage.record_qwen_usage(
                    db,
                    student_id=student_id,
                    lesson_id=lesson_id,
                    session_id=billing_session_id,
                    model=str(getattr(provider, "model", "qwen3.7-flash")),
                    input_tokens=input_delta,
                    output_tokens=output_delta,
                    requests=max(1, int(getattr(now_usage, "requests", 1))),
                    request_id=result.drawing_id,
                    settings=get_settings(),
                )
        return {
            "ok": True,
            "event_id": record.event_id,
            "sequence": record.sequence,
            "element_id": record.element_id,
            "kind": EVENT_SVG_ILLUSTRATION,
            "region": region,
            "attempts": result.attempts,
        }


def _viewbox_aspect(view_box: str) -> float:
    try:
        parts = str(view_box or "").replace(",", " ").split()
        width, height = float(parts[2]), float(parts[3])
        if width > 0 and height > 0:
            return width / height
    except (IndexError, ValueError):
        pass
    return 1.6


def _too_long(kind: str, limit: int) -> dict[str, Any]:
    return {
        "ok": False,
        "error": "invalid_arguments",
        "message": (
            f"Board {kind} is too long (max {limit} chars). Keep the board to key "
            "terms or one formula line and say the explanation aloud."
        ),
        "retryable": True,
    }


def _invalid(exc: ValidationError) -> dict[str, Any]:
    first = exc.errors()[0] if exc.errors() else {}
    location = ".".join(str(part) for part in first.get("loc", ()))
    message = first.get("msg", "invalid arguments")
    return {
        "ok": False,
        "error": "invalid_arguments",
        "message": f"{location}: {message}" if location else message,
        "retryable": True,
    }


# Backward-compatible names for tests/imports that referenced the old registry.
ToolRegistry = BoardTools
TOOL_SPECS = tool_schemas()

__all__ = [
    "BoardTools",
    "DRAW_TOOL_NAME",
    "DrawOnBoardArgs",
    "TOOL_SPECS",
    "ToolRegistry",
    "WriteBlock",
    "WriteToBoardArgs",
    "WRITE_TOOL_NAME",
    "tool_schemas",
]
