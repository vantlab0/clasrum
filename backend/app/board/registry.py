"""Tool registry: the *only* function surface exposed to the tutor model.

Authority: ``docs/CONTRACTS.md`` §4. Exactly **28 tools** exist — 22 board tools
that each map to exactly one board event type, plus 6 lesson tools that delegate
to :mod:`app.graph.service` lesson actions. Nothing else is reachable: there is
no eval, no SQL, no filesystem, no shell and no arbitrary HTTP tool.

Execution contract (:meth:`ToolRegistry.execute`):

* arguments arrive as a JSON string (Qwen function-call arguments) or a dict and
  are validated twice — JSON parse, then a closed pydantic model per tool;
* invalid arguments / unknown elements / bad targets return
  ``{"ok": false, "error": ..., "message": ..., "retryable": ...}`` with **zero**
  DB mutation (validation happens before the append), and are logged at WARNING;
* a successful board tool returns
  ``{"ok": true, "event_id": ..., "sequence": ..., "element_id": ...}``;
* a successful lesson tool returns ``{"ok": true, "lesson_state": {...}}``;
* results never contain secrets, transcripts or raw DB rows.
"""
from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import uuid
from collections.abc import Mapping
from typing import Any, Protocol, runtime_checkable

from pydantic import ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.board import sampling
from app.board.schemas import (
    ALL_TOOL_NAMES,
    BOARD_TOOL_EVENT_TYPES,
    BOARD_TOOL_NAMES,
    INTENT_TOOL_NAMES,
    INTERNAL_BOARD_TOOL_NAMES,
    LESSON_TOOL_NAMES,
    REALTIME_TOOL_NAMES,
    TOOL_SPECS,
    TOOL_SPECS_BY_NAME,
    ToolSpec,
    openai_tool_schemas,
    public_openai_tool_schemas,
)
from app.board.service import (
    BoardError,
    BoardService,
    BoardValidationError,
    EVENT_CLEAR,
    EVENT_CREATE_COORDINATE_SYSTEM,
    EVENT_PLOT_FUNCTION,
)
from app.db.constants import BoardEventSource
from app.realtime.board_sync import (
    MODE_PHRASE_ANCHOR,
    MODE_SEQUENTIAL_FALLBACK,
    current_response_id as _sync_response_id_var,
    derive_anchor_phrase,
)
from app.realtime.transcript_triggers import TranscriptTriggerSystem

logger = logging.getLogger(__name__)

MAX_TOOL_RESULT_CHARS = 4000

#: Per-lesson record of allocated page transitions (from_page -> to_page).
#: Retries/duplicate callers inside this process must not allocate the
#: same page twice. Bounded per lesson; pruned oldest-first.
_PAGE_TRANSITIONS: dict[str, dict[int, int]] = {}
_MAX_TRACKED_TRANSITIONS_PER_LESSON = 32
_MAX_TRACKED_TRANSITION_LESSONS = 512


@runtime_checkable
class LessonStatePublisher(Protocol):
    """Sink for lesson-state / teaching events (implemented by the WS hub)."""

    async def publish_lesson_state(self, lesson_id: str, lesson_state: dict[str, Any]) -> None:
        ...

    async def publish_lesson_event(
        self, lesson_id: str, event_type: str, payload: dict[str, Any]
    ) -> None:
        ...


def _repair_truncated_json(text: str) -> str:
    """Close an open string/brackets so truncated tool-call JSON can parse.

    Tracks string/escape state and the bracket stack (ignoring brackets
    inside strings), then appends the missing closers in reverse order.
    """
    stack: list[str] = []
    in_str = False
    esc = False
    for ch in text:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append(ch)
        elif ch in "}]":
            if stack:
                stack.pop()
    suffix = ""
    if in_str:
        suffix += '"'
    for opener in reversed(stack):
        suffix += "}" if opener == "{" else "]"
    return text + suffix


def _semantic_key(value: Any) -> str:
    """Stable comparison key that ignores case, spacing and volatile metadata."""
    return " ".join(str(value or "").split()).casefold()


def _intent_key(value: Any) -> str:
    """Visual-intent key: also ignores punctuation and filler whitespace."""
    return _semantic_key(re.sub(r"[^\w\s]", " ", str(value or "")))


def _duplicate_plan_result(document: Mapping[str, Any], intent: Any) -> dict[str, Any] | None:
    """Acknowledge an already-drawn logical visual instead of drawing it again."""
    intent_key = _intent_key(intent)
    if not intent_key:
        return None
    for element in document.get("elements", []) or []:
        if not isinstance(element, Mapping) or element.get("removed_at_sequence") is not None:
            continue
        if element.get("type") != "draw_plan":
            continue
        payload = element.get("payload") if isinstance(element.get("payload"), Mapping) else {}
        context = payload.get("context") if isinstance(payload.get("context"), Mapping) else {}
        if _intent_key(context.get("intent")) != intent_key:
            continue
        return {
            "ok": True,
            "duplicate": True,
            "message": "visual intent already on the board; skipped duplicate draw",
            "sequence": element.get("created_sequence"),
            "element_id": element.get("element_id"),
        }
    return None


def _normalized_line_key(value: Any) -> str:
    """Duplicate key ignoring math delimiters/markup wrappers and spacing.

    The same integral written as `$$...$$`, `\\(...\\)` and plain text is ONE
    board line: wrapper-only variants must dedupe (fresh rollover sessions
    caused exactly those repeats). Style/color differences do not make it new.
    """
    text = str(value or "")
    for token in ("$$", r"\(", r"\)", "$", "**", "=="):
        text = text.replace(token, " ")
    return "".join(text.split()).casefold()  # spacing around operators is not content


def _duplicate_text_result(document: Mapping[str, Any], payload: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return an acknowledgement for an already-present logical text line."""
    text_key = _normalized_line_key(payload.get("text"))
    if not text_key:
        return None
    for element in document.get("elements", []) or []:
        if not isinstance(element, Mapping) or element.get("removed_at_sequence") is not None:
            continue
        if element.get("type") not in {"write_text", "write_heading", "write_definition", "write_bullet_list"}:
            continue
        existing = element.get("payload") if isinstance(element.get("payload"), Mapping) else {}
        if _normalized_line_key(existing.get("text")) != text_key:
            continue
        return {
            "ok": True,
            "duplicate": True,
            "message": "text already on the board; skipped duplicate write",
            "event_id": element.get("event_id"),
            "sequence": element.get("created_sequence"),
            "element_id": element.get("element_id"),
        }
    return None


#: Styles whose content is teaching-critical and must survive smart erasing.
_IMPORTANT_TEXT_STYLES = frozenset({
    "h1", "h2", "h3", "h4", "h5", "h6",
    "heading", "subheading", "definition", "equation",
})


def _smart_erase_candidate(document: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Oldest board element that smart erasing may remove, or None.

    Importance is content-derived, never chronological alone: headings,
    definitions, equations, highlighted and bold text are preserved; only
    plain body/small/label/note text written earlier in the lesson is
    eligible, oldest first.
    """
    for element in document.get("elements", []) or []:
        if not isinstance(element, Mapping) or element.get("removed_at_sequence") is not None:
            continue
        if element.get("type") != "write_text":
            continue
        payload = element.get("payload") if isinstance(element.get("payload"), Mapping) else {}
        style = str(payload.get("style") or element.get("style") or "body").strip().lower()
        if style in _IMPORTANT_TEXT_STYLES or style.startswith("h"):
            continue
        if payload.get("highlight") is True or payload.get("bold") is True or payload.get("latex"):
            continue
        return element
    return None


def _json_dumps(payload: Mapping[str, Any]) -> str:
    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    if len(text) > MAX_TOOL_RESULT_CHARS:  # pragma: no cover - results are tiny by construction
        return json.dumps(
            {
                "ok": False,
                "error": "result_too_large",
                "message": "tool result exceeded the maximum size",
                "retryable": False,
            },
            separators=(",", ":"),
        )
    return text


def _format_validation_error(exc: ValidationError) -> str:
    """Turn a pydantic error into a short, model-actionable message."""
    parts: list[str] = []
    for error in exc.errors()[:3]:
        location = ".".join(str(item) for item in error.get("loc", ()) if str(item) != "__root__")
        message = str(error.get("msg", "invalid value"))
        message = message.replace("Input should be", "must be")
        parts.append(f"{location}: {message}" if location else message)
    text = "; ".join(parts)
    return text[:512] if text else "invalid arguments"


def _invalid_arguments(message: str) -> dict[str, Any]:
    return {
        "ok": False,
        "error": "invalid_arguments",
        "message": message,
        "retryable": True,
    }


class ToolRegistry:
    """Name -> spec + handler mapping for the 28 tutor tools."""

    def __init__(
        self,
        board: BoardService | None = None,
        *,
        lesson_publisher: LessonStatePublisher | None = None,
        trigger_system: TranscriptTriggerSystem | None = None,
    ) -> None:
        self._board = board or BoardService()
        self._lesson_publisher = lesson_publisher
        self._trigger_system = trigger_system

    # -- introspection -----------------------------------------------------
    @property
    def board(self) -> BoardService:
        return self._board

    def set_lesson_publisher(self, publisher: LessonStatePublisher | None) -> None:
        self._lesson_publisher = publisher

    @property
    def tool_names(self) -> tuple[str, ...]:
        return ALL_TOOL_NAMES

    @property
    def board_tool_names(self) -> tuple[str, ...]:
        return BOARD_TOOL_NAMES

    @property
    def lesson_tool_names(self) -> tuple[str, ...]:
        return LESSON_TOOL_NAMES

    def has_tool(self, name: str) -> bool:
        return name in TOOL_SPECS_BY_NAME

    def get_spec(self, name: str) -> ToolSpec | None:
        return TOOL_SPECS_BY_NAME.get(name)

    def event_type_for(self, name: str) -> str | None:
        spec = TOOL_SPECS_BY_NAME.get(name)
        return spec.event_type if spec is not None else None

    def openai_tools(self) -> list[dict[str, Any]]:
        """All registered tool schemas (internal + public)."""
        return openai_tool_schemas()

    def public_openai_tools(self) -> list[dict[str, Any]]:
        """Schemas exposed to the realtime conversational model."""
        return public_openai_tool_schemas()

    def specs(self) -> list[dict[str, Any]]:
        return self.openai_tools()

    # -- execution ---------------------------------------------------------
    async def execute(
        self,
        db: AsyncSession,
        lesson_id: str,
        name: str,
        arguments: str | Mapping[str, Any] | None = None,
        *,
        source: str = BoardEventSource.QWEN_TOOL,
        animate: bool = True,
        response_id: str | None = None,
    ) -> str:
        """Validate + execute one tool call; always returns compact JSON."""
        try:
            result = await self._execute(
                db,
                lesson_id,
                name,
                arguments,
                source=source,
                animate=animate,
                response_id=response_id,
            )
        except BoardError as exc:
            logger.warning(
                "tool rejected lesson=%s tool=%s code=%s message=%s",
                lesson_id,
                name,
                exc.code,
                exc.message,
            )
            result = exc.to_tool_result()
        except Exception:  # pragma: no cover - unexpected bugs must not kill the socket
            logger.exception("tool execution failed lesson=%s tool=%s", lesson_id, name)
            result = {
                "ok": False,
                "error": "internal_error",
                "message": "the board operation could not be completed",
                "retryable": False,
            }
        return _json_dumps(result)

    async def execute_structured(
        self,
        db: AsyncSession,
        lesson_id: str,
        name: str,
        arguments: str | Mapping[str, Any] | None = None,
        *,
        source: str = BoardEventSource.QWEN_TOOL,
        animate: bool = True,
        response_id: str | None = None,
    ) -> dict[str, Any]:
        """Same as :meth:`execute` but returns the result dict (used by tests/hub)."""
        raw = await self.execute(
            db, lesson_id, name, arguments, source=source, animate=animate,
            response_id=response_id,
        )
        return json.loads(raw)

    async def _execute(
        self,
        db: AsyncSession,
        lesson_id: str,
        name: str,
        arguments: str | Mapping[str, Any] | None,
        *,
        source: str,
        animate: bool,
        response_id: str | None = None,
    ) -> dict[str, Any]:
        # The hub's contextvar is the fallback owner response when callers
        # (intent handlers, transcript triggers) do not thread one through.
        if not response_id:
            response_id = _sync_response_id_var.get()
        alias = {
            "board_write_on_board": "write_on_board",
        }
        name = alias.get(name, name)

        spec = TOOL_SPECS_BY_NAME.get(name)
        if spec is None:
            logger.warning("tool rejected lesson=%s tool=%s code=unknown_tool", lesson_id, name)
            return {
                "ok": False,
                "error": "unknown_tool",
                "message": (
                    f"unknown tool {name!r}; only the registered classroom tools "
                    "may be called"
                ),
                "retryable": False,
            }

        parsed_arguments = self._parse_arguments(arguments)
        if parsed_arguments is None:
            logger.warning("tool rejected lesson=%s tool=%s code=invalid_json", lesson_id, name)
            return _invalid_arguments("arguments must be a JSON object")

        # Realtime flow control: the hub handles the pause locally; the registry
        # only needs to acknowledge it so non-realtime callers stay valid too.
        if name == "wait_for_student":
            return {
                "ok": True,
                "waiting_for_student": True,
                "message": "Paused; listening for the student's answer.",
            }

        # Intent tools and dual-use board_highlight (intent vs internal args).
        if spec.kind == "intent" or name == "board_highlight":
            # board_highlight (kind board) may be called with internal args.
            if name == "board_highlight" and "target_ids" in parsed_arguments and "target" not in parsed_arguments:
                return await self._execute_internal_highlight(
                    db, lesson_id, parsed_arguments, source=source, animate=animate
                )
            return await self._execute_intent(
                db, lesson_id, spec, parsed_arguments, source=source, animate=animate
            )

        try:
            args = spec.args_model.model_validate(parsed_arguments)
        except ValidationError as exc:
            message = _format_validation_error(exc)
            logger.warning(
                "tool rejected lesson=%s tool=%s code=invalid_arguments message=%s",
                lesson_id,
                name,
                message,
            )
            return _invalid_arguments(message)

        if spec.kind == "board":
            return await self._execute_board(
                db, lesson_id, spec, args, source=source, animate=animate,
                response_id=response_id,
            )
        return await self._execute_lesson(db, lesson_id, spec, args)

    # -----------------------------------------------------------------------
    # Internal handler for create_board_visual: delegates to the board director
    # (Qwen3.7-Flash) and persists the drawing plan as a draw_plan event.
    # -----------------------------------------------------------------------
    async def prepare_board_visual(
        self,
        db: AsyncSession,
        lesson_id: str,
        args: Any,
        *,
        source: str,
        animate: bool,
        format: str = "svg",
    ) -> Any | dict[str, Any]:
        """Validate + reserve a drawing region without calling the text model."""
        import time as _time
        t0 = _time.perf_counter()
        from app.board import layout
        from app.board.intent_handler import (
            IntentContext,
            VisualReservation,
            fetch_lesson_context,
            fetch_recent_transcript,
            summarize_board,
        )
        from app.board.layout import (
            LayoutNoSpaceError,
            board_layout_lock,
            world_origin_for_new_workspace,
        )
        from app.board.intent_handler import (
            RESERVED_DRAWING_HEIGHT,
            RESERVED_DRAWING_WIDTH,
        )

        intent = str(
            getattr(args, "visual_brief", None)
            or getattr(args, "instruction", None)
            or ""
        ).strip()[:1600]
        if not intent:
            return {
                "ok": False,
                "error": "invalid_arguments",
                "message": "visual_brief is required",
                "retryable": True,
            }
        context_hint = args.context.get("region_hint") if isinstance(getattr(args, "context", None), dict) else None
        region_hint = context_hint if str(context_hint) in layout.REGION_RECTS else None

        try:
            document = await self._board.reconstruct_document(db, lesson_id)
        except Exception:
            document = {"elements": [], "last_sequence": 0}
        board_summary = summarize_board(document)
        duplicate = _duplicate_plan_result(document, intent)
        if duplicate is not None:
            return duplicate
        lesson_state = await fetch_lesson_context(db, lesson_id)
        transcript = await fetch_recent_transcript(db, lesson_id)
        t_ctx = _time.perf_counter()

        async with board_layout_lock(lesson_id):
            try:
                document = await self._board.reconstruct_document(db, lesson_id)
            except Exception:
                document = {"elements": [], "last_sequence": 0}
            duplicate = _duplicate_plan_result(document, intent)
            if duplicate is not None:
                return duplicate
            manager = layout.BlackboardLayoutManager(document)
            try:
                _, region_rect = manager.find_region_for_visual(
                    width=RESERVED_DRAWING_WIDTH,
                    height=RESERVED_DRAWING_HEIGHT,
                    preferred=str(region_hint) if region_hint else None,
                )
            except LayoutNoSpaceError:
                # Fresh page before giving up: probe an empty page first so
                # a transition is never burned on content that cannot fit
                # anywhere, then reserve once on the new page.
                active_page = int(document.get("active_page") or 0)
                try:
                    layout.BlackboardLayoutManager(
                        {"elements": [], "active_page": active_page + 1}
                    ).find_region_for_visual(
                        width=RESERVED_DRAWING_WIDTH,
                        height=RESERVED_DRAWING_HEIGHT,
                        preferred=str(region_hint) if region_hint else None,
                    )
                except LayoutNoSpaceError as exc:
                    logger.warning("illustrate_on_board no_space lesson=%s", lesson_id)
                    return {
                        "ok": False,
                        "error": exc.code,
                        "message": str(exc),
                        "retryable": True,
                    }
                await self._append_page_transition(
                    db, lesson_id, active_page, reason="visual_full",
                    world_origin_x=world_origin_for_new_workspace(document),
                )
                document = await self._board.reconstruct_document(db, lesson_id)
                manager = layout.BlackboardLayoutManager(document)
                try:
                    _, region_rect = manager.find_region_for_visual(
                        width=RESERVED_DRAWING_WIDTH,
                        height=RESERVED_DRAWING_HEIGHT,
                        preferred=str(region_hint) if region_hint else None,
                    )
                except LayoutNoSpaceError as exc:
                    logger.warning("illustrate_on_board no_space after fresh page lesson=%s", lesson_id)
                    return {
                        "ok": False,
                        "error": exc.code,
                        "message": str(exc),
                        "retryable": True,
                    }
            region = (region_rect.x, region_rect.y, region_rect.w, region_rect.h)
        t_lock = _time.perf_counter()
        logger.info(
            "illustration.prepare lesson=%s format=%s ctx_ms=%.1f lock_ms=%.1f total_ms=%.1f intent=%s",
            lesson_id, format, (t_ctx - t0) * 1000, (t_lock - t_ctx) * 1000, (t_lock - t0) * 1000, intent[:120],
        )

        request_key = _intent_key(intent)[:16] or "drawing"
        prefix = "svg" if format == "svg" else "draw"
        context = IntentContext(
            board_summary=board_summary,
            lesson_state=lesson_state,
            transcript=transcript,
            intent=intent,
            focus="new_content",
            region_hint=str(region_hint) if region_hint else None,
        )
        context_payload = {
            "topic": lesson_state.get("topic"),
            "subject": lesson_state.get("subject"),
            "current_concept": lesson_state.get("current_concept")
            or lesson_state.get("current_concept_title"),
            "region": region_hint or "full",
            "intent": intent,
            "visual_type": getattr(args, "visual_type", "diagram") or "diagram",
            "complexity": getattr(args, "complexity", "detailed"),
            "format": format,
        }
        return VisualReservation(
            request_id=f"{prefix}_{request_key}",
            intent=intent,
            context=context,
            region=region,
            context_payload=context_payload,
            source=source,
            animate=animate,
            format=format,
            authored_plan=(
                getattr(args, "authored_plan", None) or getattr(args, "plan", None)
            )
            if format == "plan"
            else None,
        )

    async def generate_board_visual(
        self,
        db: AsyncSession,
        lesson_id: str,
        reservation: Any,
        *,
        is_stale: Any | None = None,
    ) -> dict[str, Any]:
        """Run the illustration generation for an already-reserved illustration."""
        from app.board.intent_handler import BoardIntentHandler, IntentHandlingError

        handler = BoardIntentHandler(
            board=self._board,
            registry=self,
            trigger_system=self._trigger_system,
        )
        t0 = __import__("time").perf_counter()
        fmt = getattr(reservation, "format", "svg")
        logger.info("illustration.generate.start lesson=%s format=%s request_id=%s", lesson_id, fmt, getattr(reservation, "request_id", ""))
        try:
            if fmt == "plan":
                # Model-authored plan: validate + publish immediately, no
                # Board Director (text model) round-trip.
                result = await handler.emit_complete_plan(
                    db,
                    lesson_id,
                    reservation.context,
                    source=reservation.source,
                    animate=reservation.animate,
                    region=reservation.region,
                    context_payload=reservation.context_payload,
                    is_stale=is_stale,
                    authored_plan=getattr(reservation, "authored_plan", None),
                )
            elif fmt == "svg":
                result = await handler.emit_svg_illustration(
                    db,
                    lesson_id,
                    reservation.context,
                    source=reservation.source,
                    animate=reservation.animate,
                    region=reservation.region,
                    context_payload=reservation.context_payload,
                    is_stale=is_stale,
                )
            else:
                # Legacy vector path kept for compatibility with old internal callers.
                result = await handler.emit_complete_plan(
                    db,
                    lesson_id,
                    reservation.context,
                    source=reservation.source,
                    animate=reservation.animate,
                    region=reservation.region,
                    context_payload=reservation.context_payload,
                    is_stale=is_stale,
                )
        except IntentHandlingError as exc:
            result = exc.to_tool_result()
        except BoardValidationError as exc:
            # Placement can fail at commit time (a reserved region was taken by
            # a concurrent write): report the stable board error instead of an
            # opaque internal_error.
            result = exc.to_tool_result()
        except Exception:  # pragma: no cover - defensive: never kill a background task
            logger.exception("illustration.generate.failed lesson=%s", lesson_id)
            result = {
                "ok": False,
                "error": "internal_error",
                "message": "the illustration could not be generated",
                "retryable": False,
            }
        logger.info(
            "illustration.generate.done lesson=%s ok=%s format=%s duration_ms=%.1f",
            lesson_id,
            bool(result.get("ok")),
            fmt,
            (__import__("time").perf_counter() - t0) * 1000,
        )
        return result

    async def _execute_create_board_visual(
        self,
        db: AsyncSession,
        lesson_id: str,
        spec: ToolSpec,
        args: CreateBoardVisualArgs,
        *,
        source: str,
        animate: bool,
    ) -> dict[str, Any]:
        """Synchronous internal path: reserve, generate, return the result."""
        reservation = await self.prepare_board_visual(
            db, lesson_id, args, source=source, animate=animate, format="svg"
        )
        if isinstance(reservation, dict):
            return reservation
        return await self.generate_board_visual(db, lesson_id, reservation)

    async def _execute_svg_illustration(
        self,
        db: AsyncSession,
        lesson_id: str,
        spec: ToolSpec,
        args: Any,
        *,
        source: str,
        animate: bool,
    ) -> dict[str, Any]:
        """Realtime tool: text model generates a detailed SVG illustration."""
        from types import SimpleNamespace

        brief = str(getattr(args, "visual_brief", "") or "").strip()[:1200]
        if not brief:
            return {
                "ok": False,
                "error": "invalid_arguments",
                "message": "visual_brief is required",
                "retryable": True,
            }
        view_args = SimpleNamespace(
            instruction=brief,
            context=getattr(args, "context", None),
            visual_type="svg_illustration",
            complexity="detailed",
        )
        reservation = await self.prepare_board_visual(
            db, lesson_id, view_args, source=source, animate=animate, format="svg"
        )
        if isinstance(reservation, dict):
            return reservation
        return await self.generate_board_visual(db, lesson_id, reservation)

    async def _execute_intent(
        self,
        db: AsyncSession,
        lesson_id: str,
        spec: ToolSpec,
        arguments: dict[str, Any],
        *,
        source: str,
        animate: bool,
    ) -> dict[str, Any]:
        from app.board.intent_handler import BoardIntentHandler, IntentHandlingError

        name = spec.name
        try:
            # board_highlight is dual-use: internal low-level calls carry target_ids.
            if name == "board_highlight":
                if "target_ids" in arguments and "target" not in arguments:
                    return await self._execute_internal_highlight(
                        db, lesson_id, arguments, source=source, animate=animate
                    )
                # Intent form: target (+ style) -> resolve to existing element(s).
                return await self._execute_highlight_intent(
                    db, lesson_id, arguments, source=source, animate=animate
                )

            if name == "illustrate_on_board":
                try:
                    args = spec.args_model.model_validate(arguments)
                except ValidationError as exc:
                    return _invalid_arguments(_format_validation_error(exc))
                return await self._execute_svg_illustration(
                    db, lesson_id, spec, args, source=source, animate=animate
                )

            if name == "board_clear_region":
                try:
                    args = spec.args_model.model_validate(arguments)
                except ValidationError as exc:
                    return _invalid_arguments(_format_validation_error(exc))
                return await self._execute_clear_region_intent(
                    db, lesson_id, args, source=source, animate=animate
                )

            if name == "board_intent":
                try:
                    args = spec.args_model.model_validate(arguments)
                except ValidationError as exc:
                    return _invalid_arguments(_format_validation_error(exc))
                handler = BoardIntentHandler(
                    board=self._board,
                    registry=self,
                    trigger_system=self._trigger_system,
                )
                try:
                    return await handler.handle(
                        db, lesson_id, args.model_dump(), source=source, animate=animate
                    )
                except IntentHandlingError as exc:
                    logger.warning("board_intent failed lesson=%s: %s", lesson_id, exc.message)
                    return exc.to_tool_result()

            return {
                "ok": False,
                "error": "unknown_tool",
                "message": f"intent tool {name!r} is not supported",
                "retryable": False,
            }
        except Exception:  # pragma: no cover - intent failures must not kill the socket
            logger.exception("intent tool execution failed lesson=%s tool=%s", lesson_id, name)
            return {
                "ok": False,
                "error": "internal_error",
                "message": "the board operation could not be completed",
                "retryable": False,
            }

    async def _execute_internal_highlight(
        self,
        db: AsyncSession,
        lesson_id: str,
        arguments: dict[str, Any],
        *,
        source: str,
        animate: bool,
    ) -> dict[str, Any]:
        from app.board.schemas import HighlightArgs

        try:
            args = HighlightArgs.model_validate(arguments)
        except ValidationError as exc:
            return _invalid_arguments(_format_validation_error(exc))
        spec = ToolSpec(
            name="board_highlight",
            kind="board",
            event_type="highlight",
            target_mode="new",
            args_model=HighlightArgs,
            description="internal highlight",
            allowed_element_types=(),
        )
        return await self._execute_board(db, lesson_id, spec, args, source=source, animate=animate)

    async def _resolve_highlight_target(self, db: AsyncSession, lesson_id: str, target: str) -> list[str]:
        document = await self._board.reconstruct_document(db, lesson_id)
        needle = str(target).strip()
        if not needle:
            return []
        # Exact element id match first.
        for element in document.get("elements", []) or []:
            if element.get("element_id") == needle and element.get("removed_at_sequence") is None:
                return [needle]
        # Fallback: case-insensitive label/text contains match.
        lowered = needle.lower()
        for element in document.get("elements", []) or []:
            if element.get("removed_at_sequence") is not None:
                continue
            payload = element.get("payload") or {}
            for key in ("text", "label", "term", "title", "latex"):
                val = payload.get(key)
                if isinstance(val, str) and (lowered == val.lower() or lowered in val.lower()):
                    return [str(element.get("element_id"))]
        return []

    async def _execute_highlight_intent(
        self,
        db: AsyncSession,
        lesson_id: str,
        arguments: dict[str, Any],
        *,
        source: str,
        animate: bool,
    ) -> dict[str, Any]:
        from app.board.schemas import BoardHighlightIntentArgs, HighlightArgs

        try:
            intent = BoardHighlightIntentArgs.model_validate(arguments)
        except ValidationError as exc:
            return _invalid_arguments(_format_validation_error(exc))
        target_ids = await self._resolve_highlight_target(db, lesson_id, intent.target)
        if not target_ids:
            return {
                "ok": False,
                "error": "unknown_element",
                "message": f"could not find a board element matching {intent.target!r}",
                "retryable": True,
            }
        style = intent.style
        if style == "pulse":
            style = "circle"
        internal = HighlightArgs.model_validate({"target_ids": target_ids, "style": style, "color": "yellow"})
        spec = ToolSpec(
            name="board_highlight",
            kind="board",
            event_type="highlight",
            target_mode="new",
            args_model=HighlightArgs,
            description="internal highlight",
            allowed_element_types=(),
        )
        return await self._execute_board(db, lesson_id, spec, internal, source=source, animate=animate)

    async def _execute_clear_region_intent(
        self,
        db: AsyncSession,
        lesson_id: str,
        args: Any,
        *,
        source: str,
        animate: bool,
    ) -> dict[str, Any]:
        from app.board.schemas import ClearArgs, EraseArgs

        if args.scope == "all":
            spec = ToolSpec(
                name="board_clear",
                kind="board",
                event_type="clear",
                target_mode="none",
                args_model=ClearArgs,
                description="clear board",
                allowed_element_types=(),
            )
            return await self._execute_board(db, lesson_id, spec, ClearArgs(), source=source, animate=animate)

        # Region clear: map named region to a normalized rect for erase.
        rects = {
            "left": {"x": 0.0, "y": 0.0, "w": 0.5, "h": 1.0},
            "right": {"x": 0.5, "y": 0.0, "w": 0.5, "h": 1.0},
            "top": {"x": 0.0, "y": 0.0, "w": 1.0, "h": 0.5},
            "bottom": {"x": 0.0, "y": 0.5, "w": 1.0, "h": 0.5},
            "center": {"x": 0.2, "y": 0.2, "w": 0.6, "h": 0.6},
            "bottom_left": {"x": 0.0, "y": 0.5, "w": 0.5, "h": 0.5},
            "bottom_right": {"x": 0.5, "y": 0.5, "w": 0.5, "h": 0.5},
        }
        region = rects.get(str(args.region))
        if region is None:
            return _invalid_arguments("unsupported region for board_clear_region")
        erase = EraseArgs.model_validate({"scope": "region", "region": region})
        spec = ToolSpec(
            name="board_erase",
            kind="board",
            event_type="erase",
            target_mode="new",
            args_model=EraseArgs,
            description="erase region",
            allowed_element_types=(),
        )
        return await self._execute_board(db, lesson_id, spec, erase, source=source, animate=animate)

    @staticmethod
    def _parse_arguments(
        arguments: str | Mapping[str, Any] | None,
    ) -> dict[str, Any] | None:
        if arguments is None:
            return {}
        if isinstance(arguments, Mapping):
            return dict(arguments)
        if isinstance(arguments, (bytes, bytearray)):
            try:
                arguments = arguments.decode("utf-8")
            except UnicodeDecodeError:
                return None
        if not isinstance(arguments, str):
            return None
        text = arguments.strip()
        if not text:
            return {}
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, RecursionError):
            # Qwen manifest arguments for interrupted/cancelled responses can
            # arrive truncated (missing closing quote/braces) while the
            # arguments.done copy is complete. Repair by closing the open
            # string/brackets instead of rejecting the whole tool call
            # (which also discarded the tutor's buffered audio).
            repaired = _repair_truncated_json(text)
            if repaired == text:
                return None
            try:
                parsed = json.loads(repaired)
            except (json.JSONDecodeError, RecursionError):
                return None
        if not isinstance(parsed, dict):
            return None
        return parsed

    async def _append_page_transition(
        self,
        db: AsyncSession,
        lesson_id: str,
        active_page: int,
        *,
        reason: str,
        world_origin_x: float | None = None,
    ) -> int:
        """Persist one fresh-workspace allocation; returns the new page index.

        Idempotent per lesson: a retry for the same ``from_page`` returns
        the already-allocated ``to_page`` without persisting a duplicate
        transition event (callers hold the per-lesson layout lock).
        """
        to_page = active_page + 1
        recorded = _PAGE_TRANSITIONS.get(lesson_id, {})
        if active_page in recorded:
            return recorded[active_page]
        transition_id = "page_" + uuid.uuid4().hex[:24]
        payload = {
            "scope": "all",
            "page_transition": True,
            "from_page": active_page,
            "to_page": to_page,
            "page_id": f"page_{to_page}",
            "transition_id": transition_id,
            "reason": reason,
        }
        if world_origin_x is not None:
            payload["world_origin_x"] = world_origin_x
        await self._board.append_event(
            db,
            lesson_id,
            EVENT_CLEAR,
            payload,
            source=BoardEventSource.SYSTEM,
            animate=False,
        )
        logger.info(
            "board page transition lesson=%s from_page=%s to_page=%s transition_id=%s reason=%s",
            lesson_id, active_page, to_page, transition_id, reason,
        )
        lesson_transitions = _PAGE_TRANSITIONS.setdefault(lesson_id, {})
        lesson_transitions[active_page] = to_page
        while len(lesson_transitions) > _MAX_TRACKED_TRANSITIONS_PER_LESSON:
            oldest = next(iter(lesson_transitions))
            lesson_transitions.pop(oldest, None)
        while len(_PAGE_TRANSITIONS) > _MAX_TRACKED_TRANSITION_LESSONS:
            oldest_lesson = next(iter(_PAGE_TRANSITIONS))
            if oldest_lesson == lesson_id:
                break
            _PAGE_TRANSITIONS.pop(oldest_lesson, None)
        return to_page

    async def _execute_board(
        self,
        db: AsyncSession,
        lesson_id: str,
        spec: ToolSpec,
        args: Any,
        *,
        source: str,
        animate: bool,
        response_id: str | None = None,
    ) -> dict[str, Any]:
        event_type = spec.event_type
        assert event_type is not None  # board specs always map to an event type
        payload = args.build_payload()
        if not response_id:
            response_id = _sync_response_id_var.get()
        element_id = getattr(args, "element_id", None)

        from app.board.layout import (
            LayoutNoSpaceError,
            board_layout_lock,
            world_origin_for_new_workspace,
        )

        # Allocation and commit are one transaction per lesson: two concurrent
        # tool calls can never be given the same free region.
        async with board_layout_lock(lesson_id):
            # Direct board writing: deterministic layout, no AI coordinates.
            if spec.name == "write_on_board" or payload.get("position_hint"):
                try:
                    document = await self._board.reconstruct_document(db, lesson_id)
                except Exception:
                    document = {"elements": []}
                from app.board.layout import BlackboardLayoutManager

                if spec.name == "write_on_board":
                    duplicate = _duplicate_text_result(document, payload)
                    if duplicate is not None:
                        return duplicate

                manager = BlackboardLayoutManager(document)
                active_page = int(document.get("active_page") or 0)
                try:
                    payload = manager.place_text(payload)
                except LayoutNoSpaceError as exc:
                    # Fresh page, never erasure: the next block does not fit
                    # the active page's remaining writing area, so allocate
                    # the next page (a persisted page_transition clear event)
                    # and place the block there. Previous pages are kept
                    # intact and remain revisitable. The element must fit an
                    # empty page first -- otherwise no transition is burned.
                    original_payload = copy.deepcopy(payload)
                    to_page = active_page + 1
                    try:
                        BlackboardLayoutManager(
                            {"elements": [], "active_page": to_page}
                        ).place_text(copy.deepcopy(original_payload))
                    except LayoutNoSpaceError:
                        raise BoardValidationError(
                            exc.code,
                            "board content does not fit even on a fresh page; "
                            "continue teaching without writing it",
                            retryable=True,
                        ) from None
                    await self._append_page_transition(
                        db, lesson_id, active_page, reason="layout_full",
                        world_origin_x=world_origin_for_new_workspace(document),
                    )
                    document = await self._board.reconstruct_document(db, lesson_id)
                    payload = BlackboardLayoutManager(document).place_text(original_payload)
                    active_page = int(document.get("active_page") or to_page)
                payload["page_index"] = active_page
                payload["page_id"] = f"page_{active_page}"

            if event_type == EVENT_PLOT_FUNCTION:
                payload = await self._prepare_plot_function(db, lesson_id, args, payload)

            # Speech-sync tag: which spoken phrase this board content belongs
            # to. Live-envelope only (never persisted); the hub resolves the
            # anchor against the completed response transcript at flush time
            # and the client reveals at actual playback position.
            sync_meta: dict[str, Any] | None = None
            anchor_phrase = derive_anchor_phrase(
                event_type, payload, explicit=getattr(args, "anchor_phrase", None)
            )
            if response_id or anchor_phrase:
                sync_meta = {
                    "response_id": response_id,
                    "anchor_phrase": anchor_phrase,
                    "synchronization_mode": (
                        MODE_PHRASE_ANCHOR if anchor_phrase else MODE_SEQUENTIAL_FALLBACK
                    ),
                }

            record = await self._board.append_event(
                db,
                lesson_id,
                event_type,
                payload,
                element_id=element_id,
                source=source,
                animate=animate,
                allowed_element_types=spec.allowed_element_types or None,
                sync=sync_meta,
            )
        return record.to_tool_result()

    async def _prepare_plot_function(
        self, db: AsyncSession, lesson_id: str, args: Any, payload: dict[str, Any]
    ) -> dict[str, Any]:
        """Resolve the sampling domain and compute ``samples`` safely."""
        document = await self._board.reconstruct_document(db, lesson_id)
        coordinate_system = next(
            (
                element
                for element in document.get("elements", [])
                if element["element_id"] == payload["coordinate_system_id"]
                and element.get("removed_at_sequence") is None
            ),
            None,
        )
        if coordinate_system is None:
            # The append step raises the canonical unknown_element error.
            return payload
        if coordinate_system.get("type") != EVENT_CREATE_COORDINATE_SYSTEM:
            return payload
        axis_range = (coordinate_system.get("payload") or {}).get("x_range") or [-10.0, 10.0]
        domain = payload.get("x_domain") or [float(axis_range[0]), float(axis_range[1])]
        x_min, x_max = float(domain[0]), float(domain[1])
        if x_min > x_max:
            x_min, x_max = x_max, x_min
        try:
            samples = sampling.sample_function(payload["expression"], x_min, x_max)
        except sampling.ExpressionError as exc:
            raise BoardValidationError(exc.code, str(exc), retryable=True) from None
        payload["x_domain"] = [round(x_min, 6), round(x_max, 6)]
        payload["samples"] = samples
        return payload

    async def _execute_lesson(
        self, db: AsyncSession, lesson_id: str, spec: ToolSpec, args: Any
    ) -> dict[str, Any]:
        # Imported lazily: graph.service imports board.service, and keeping the
        # registry import-light avoids a cycle at module import time.
        from app.graph import service as graph_service

        lesson_state = await graph_service.run_lesson_tool(
            db, lesson_id, spec.name, args.model_dump(exclude_none=True)
        )
        publisher = self._lesson_publisher
        if publisher is not None:
            try:
                await publisher.publish_lesson_state(lesson_id, lesson_state)
            except Exception:  # pragma: no cover - publishing must not fail a tool call
                logger.warning(
                    "lesson state publish failed lesson=%s tool=%s", lesson_id, spec.name, exc_info=True
                )
        return {"ok": True, "lesson_state": lesson_state}


__all__ = [
    "LessonStatePublisher",
    "ToolRegistry",
    "TOOL_SPECS",
]
