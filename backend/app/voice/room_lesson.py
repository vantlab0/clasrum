"""Live classroom WebSocket bridged to Grok Live Voice.

One socket per active lesson at ``GET /api/v1/ws/lessons/{lesson_id}?token=...``.

Responsibilities
----------------
* authenticate the student and verify lesson ownership,
* hold a per-lesson lease (a newer socket supersedes an older one),
* run the prepaid subscription billing ticker,
* open one backend Grok realtime session (the API key never reaches Flutter),
* forward microphone PCM16 audio and Grok's speech-to-speech audio back,
* execute the two board tools (WRITE/DRAW) and feed their results to Grok,
* persist board events, transcripts and provider usage,
* replay snapshots/events on reconnect,
* finalize the lesson on end.

The Flutter client speaks only this application-level protocol; it never sees
Grok-specific event names (those are normalised here).
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import math
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Mapping

from fastapi import WebSocket, WebSocketDisconnect
from sqlalchemy import select, update as sa_update
from starlette.websockets import WebSocketState

from app.board import layout
from app.board.service import (
    BoardEventPublisher,
    BoardService,
    EVENT_CLEAR,
    EVENT_WRITE_HEADING,
    EVENT_WRITE_TEXT,
)
from app.board.tools import BoardTools, DRAW_TOOL_NAME, WRITE_TOOL_NAME, tool_schemas
from app.config import Settings, get_settings
from app.core import errors
from app.core.deps import resolve_student
from app.db.models import Lesson, Room, User
from app.db.session import session_scope
from app.graph import service as graph_service
from app.lessons import service as lessons_service
from app.lessons.board_reads import get_board_snapshot, get_transcript_cursor
from app.lessons.transcripts import append_transcript_entry
from app.billing import engine, usage as billing_usage, wallet
from app.voice.audio import AdaptiveNoiseGate
from app.voice.grok import (
    AUDIO_TRANSCRIPT_DONE as GROK_AUDIO_TRANSCRIPT_DONE,
    FUNCTION_CALL_DONE as GROK_FUNCTION_CALL_DONE,
    GrokConnectionError,
    GrokError,
    GrokHandshakeError,
    GrokSession,
    GrokSessionConfig,
    STUDENT_TRANSCRIPT_EVENTS as GROK_STUDENT_TRANSCRIPT_EVENTS,
    pcm16_samples_from_b64,
)
from app.voice.qwen_realtime import (
    AUDIO_TRANSCRIPT_DONE,
    FUNCTION_CALL_DONE,
    QwenRealtimeConnectionError,
    QwenRealtimeError,
    QwenRealtimeHandshakeError,
    QwenRealtimeSession,
    QwenRealtimeSessionConfig,
    STUDENT_TRANSCRIPT_EVENTS,
)
from app.voice.prompts import build_tutor_instructions

logger = logging.getLogger(__name__)

MSG_TYPE = "type"
MSG_SESSION_READY = "session.ready"
MSG_BOARD_EVENT = "board.event"
MSG_BOARD_EVENTS = "board.events"
MSG_BOARD_SNAPSHOT = "board.snapshot"
MSG_AUDIO_DELTA = "audio.delta"
MSG_AUDIO_DONE = "audio.done"
MSG_AUDIO_TRUNCATED = "audio.truncated"
MSG_TEACHER_STATE = "teacher.state"
MSG_TRANSCRIPT_ENTRY = "transcript.entry"
MSG_LESSON_STATE = "lesson.state"
MSG_SESSION_INTERRUPTED = "session.interrupted"
MSG_USER_SPEECH_STARTED = "user.speech_started"
MSG_MIC_UNLOCK = "mic.unlock"
MSG_MIC_LOCK = "mic.lock"
MSG_SESSION_ENDED = "session.ended"
MSG_BILLING_TICK = "billing.tick"
MSG_BILLING_EXHAUSTED = "billing.exhausted"
MSG_ERROR = "error"
MSG_PONG = "pong"

CLIENT_AUDIO_START = "audio.start"
CLIENT_AUDIO_STOP = "audio.stop"
CLIENT_SESSION_INTERRUPT = "session.interrupt"
CLIENT_SESSION_END = "session.end"
CLIENT_BOARD_REQUEST_SNAPSHOT = "board.request_snapshot"
CLIENT_BOARD_BACKFILL = "board.backfill"
CLIENT_BOARD_CLEAR = "board.clear"
CLIENT_BOARD_LAYOUT_CONTEXT = "board.layout_context"
CLIENT_BOARD_BOUNDS_REPORT = "board.bounds_report"
CLIENT_BOARD_STUDENT_OP = "board.student_op"
CLIENT_BOARD_STUDENT_SNAPSHOT = "board.student_snapshot"
CLIENT_PING = "ping"

CLOSE_SUPERSEDED = 4001
CLOSE_FORBIDDEN = 4003
CLOSE_LESSON_ENDED = 4004
CLOSE_PROVIDER_UNAVAILABLE = 4010
CLOSE_BILLING_EXHAUSTED = 4021

#: Application-level WebSocket vocabulary (provider-neutral). Flutter never
#: sees Grok event names; these are the only frames it receives.
SERVER_MESSAGE_TYPES = frozenset(
    {
        "connected",
        MSG_SESSION_READY,
        MSG_BOARD_EVENT,
        MSG_BOARD_EVENTS,
        MSG_BOARD_SNAPSHOT,
        "drawing.lifecycle",
        MSG_AUDIO_DELTA,
        MSG_AUDIO_DONE,
        MSG_AUDIO_TRUNCATED,
        MSG_USER_SPEECH_STARTED,
        MSG_MIC_UNLOCK,
        MSG_MIC_LOCK,
        MSG_TEACHER_STATE,
        MSG_TRANSCRIPT_ENTRY,
        MSG_LESSON_STATE,
        MSG_SESSION_INTERRUPTED,
        MSG_SESSION_ENDED,
        MSG_BILLING_TICK,
        MSG_BILLING_EXHAUSTED,
        "session.recovering",
        "session.restored",
        "viewport.focus",
        MSG_ERROR,
        MSG_PONG,
    }
)
CLIENT_MESSAGE_TYPES = frozenset(
    {
        "binary_pcm16",
        CLIENT_AUDIO_START,
        CLIENT_AUDIO_STOP,
        CLIENT_SESSION_INTERRUPT,
        CLIENT_SESSION_END,
        "session.pause",
        "session.resume",
        CLIENT_BOARD_REQUEST_SNAPSHOT,
        CLIENT_BOARD_BACKFILL,
        CLIENT_BOARD_CLEAR,
        CLIENT_BOARD_LAYOUT_CONTEXT,
        CLIENT_BOARD_BOUNDS_REPORT,
        CLIENT_BOARD_STUDENT_OP,
        CLIENT_BOARD_STUDENT_SNAPSHOT,
        CLIENT_PING,
        "mic.diag",
    }
)

MAX_TOOL_RESULT_CHARS = 4000
#: How long a tool continuation may stay silent before one nudge.
CONTINUATION_WATCHDOG_SECONDS = 8.0
#: How long after a normal spoken response (no question) before nudging tutor to continue.
TEACHING_CONTINUE_SECONDS = 3.0


def _jsonable(value: Any) -> Any:
    from fastapi.encoders import jsonable_encoder

    return jsonable_encoder(value)


def _detail_dict(detail: Any) -> dict[str, Any]:
    if detail is None:
        return {}
    if isinstance(detail, Mapping):
        return dict(detail)
    dump = getattr(detail, "model_dump", None)
    return dump(mode="json") if callable(dump) else {}


async def _send_json(websocket: WebSocket | None, payload: dict[str, Any]) -> None:
    if websocket is None:
        return
    state = getattr(websocket, "client_state", WebSocketState.CONNECTED)
    if state != WebSocketState.CONNECTED:
        return
    try:
        await websocket.send_json(payload)
    except Exception:  # pragma: no cover - a dead socket is not an error here
        logger.debug("client send failed type=%s", payload.get(MSG_TYPE), exc_info=True)


async def _send_error(
    websocket: WebSocket, code: str, message: str, *, retryable: bool = False
) -> None:
    await _send_json(
        websocket,
        {MSG_TYPE: MSG_ERROR, "code": code, "message": message, "retryable": retryable},
    )


def _board_cursor_lines(events: Any, *, limit: int = 2) -> list[str]:
    """Last written board lines as short plain text (bounded context)."""
    lines: list[str] = []
    for event in reversed(list(events or [])):
        payload = getattr(event, "payload", None)
        if isinstance(event, Mapping):
            payload = event.get("payload") or {}
        if not isinstance(payload, Mapping):
            continue
        raw = ""
        for key in ("text", "latex", "term"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                raw = value
                break
        if not raw:
            continue
        for token in ("$$", r"\(", r"\)", "$", "**", "=="):
            raw = raw.replace(token, " ")
        text = " ".join(raw.split())[:45].strip()
        if text and text not in lines:
            lines.append(text)
        if len(lines) >= 12:
            break
    lines.reverse()
    return lines[-limit:]

def _coerce_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return int(value)
    if isinstance(value, str):
        stripped = value.strip()
        if stripped.lstrip("-").isdigit():
            return int(stripped)
    return None


def _concept_minutes(concept: Mapping[str, Any], index: int, per_concept_minutes: list[Any]) -> int | None:
    for key in ("estimated_minutes", "minutes", "duration_minutes"):
        minutes = _coerce_int(concept.get(key))
        if minutes is not None and minutes > 0:
            return minutes
    if index < len(per_concept_minutes):
        minutes = _coerce_int(per_concept_minutes[index])
        if minutes is not None and minutes > 0:
            return minutes
    return None


def _stage_names_for_concept(
    teaching_stages: list[Any], concept_id: str, *, fallback: str = "teach"
) -> list[str]:
    names: list[str] = []
    for stage in teaching_stages:
        if not isinstance(stage, Mapping):
            continue
        ids = stage.get("concept_ids")
        if not isinstance(ids, list) or concept_id not in {str(x) for x in ids}:
            continue
        name = str(stage.get("name") or "").strip()
        if name and name not in names:
            names.append(name)
    return names or [fallback]


def build_lesson_timeline(detail: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Deterministic pacing timeline from plan + teaching state.

    Prefers planner timing (estimated_minutes/timing_budget) and degrades
    compatibly for legacy plans that only carry concept titles/status.
    """
    plan = detail.get("plan") if isinstance(detail.get("plan"), Mapping) else {}
    concepts = [c for c in (plan.get("concepts") or []) if isinstance(c, Mapping)]
    teaching = detail.get("teaching_state") if isinstance(detail.get("teaching_state"), Mapping) else {}
    current_id = str(teaching.get("current_concept_id") or "").strip() or None
    if not current_id:
        for c in concepts:
            if str(c.get("status") or "") != "completed":
                current_id = str(c.get("id") or "").strip() or None
                if current_id:
                    break

    total_minutes = max(1, _coerce_int(detail.get("duration_minutes")) or 1)
    timing = plan.get("timing_budget") if isinstance(plan.get("timing_budget"), Mapping) else {}
    warmup_minutes = max(0, _coerce_int(timing.get("warmup_minutes")) or 0)
    wrapup_minutes = max(0, _coerce_int(timing.get("wrapup_minutes")) or 0)
    per_concept_budget = (
        timing.get("per_concept_minutes")
        if isinstance(timing.get("per_concept_minutes"), list)
        else []
    )
    teaching_stages = plan.get("teaching_stages") if isinstance(plan.get("teaching_stages"), list) else []

    if not concepts:
        label = str(detail.get("topic") or "Lesson").strip() or "Lesson"
        return [
            {
                "label": label,
                "start": "00:00",
                "end": f"{total_minutes:02d}:00",
                "minutes": total_minutes,
                "status": "current",
                "stage": "teach",
            }
        ]

    minutes: list[int] = []
    for index, concept in enumerate(concepts):
        minutes.append(_concept_minutes(concept, index, per_concept_budget) or 0)

    has_any = any(m > 0 for m in minutes)
    has_budget = bool(timing) or any(
        _coerce_int(concept.get("estimated_minutes")) is not None for concept in concepts
    )
    reserve_wrapup = wrapup_minutes if (has_budget and wrapup_minutes > 0) else 0
    reserve_warmup = 0
    first_id = str(concepts[0].get("id") or "")
    if has_budget and warmup_minutes > 0 and not first_id.endswith("_warmup"):
        reserve_warmup = warmup_minutes

    available = max(len(concepts), total_minutes - reserve_warmup - reserve_wrapup)
    if not has_any:
        base = max(1, available // len(concepts))
        extra = max(0, available - base * len(concepts))
        minutes = [base + (1 if i < extra else 0) for i in range(len(concepts))]
    else:
        for i, m in enumerate(minutes):
            if m <= 0:
                minutes[i] = 1
        ssum = sum(minutes) or len(concepts)
        if ssum != available:
            scaled = [max(1, int(round(m * available / ssum))) for m in minutes]
            diff = available - sum(scaled)
            j = 0
            while diff != 0 and scaled:
                idx = j % len(scaled)
                if diff > 0:
                    scaled[idx] += 1
                    diff -= 1
                elif scaled[idx] > 1:
                    scaled[idx] -= 1
                    diff += 1
                j += 1
                if j > len(scaled) * 8:
                    break
            minutes = scaled

    concept_ids = [str(c.get("id") or "") for c in concepts]
    timeline: list[dict[str, Any]] = []
    cursor = 0

    def _append(
        label: str,
        mins: int,
        *,
        status: str,
        stage: str,
        concept_id: str = "",
        objective: str = "",
    ) -> None:
        nonlocal cursor
        mins = max(1, int(mins))
        start = f"{cursor:02d}:00"
        end = f"{cursor + mins:02d}:00"
        item: dict[str, Any] = {
            "label": label,
            "start": start,
            "end": end,
            "minutes": mins,
            "status": status,
            "stage": stage,
        }
        if concept_id:
            item["concept_id"] = concept_id
        if objective:
            item["objective"] = objective
        timeline.append(item)
        cursor += mins

    if reserve_warmup:
        first_status = str(concepts[0].get("status") or "")
        first_started = (current_id == first_id) or first_status in {"in_progress", "completed"}
        any_progress = any(str(c.get("status") or "") in {"in_progress", "completed"} for c in concepts)
        warmup_status = "completed" if (first_started or any_progress or (current_id and current_id != first_id)) else "current"
        _append("Warm-up and goal", reserve_warmup, status=warmup_status, stage="hook")

    for index, (concept, mins) in enumerate(zip(concepts, minutes)):
        cid = str(concept.get("id") or "")
        title = str(concept.get("title") or "Concept").strip() or "Concept"
        cstatus = str(concept.get("status") or "pending")
        if cid and current_id:
            if cid == current_id:
                status = "current"
            elif cstatus == "completed":
                status = "completed"
            elif current_id in concept_ids:
                status = "completed" if concept_ids.index(cid) < concept_ids.index(current_id) else "upcoming"
            else:
                status = "completed" if cstatus == "completed" else "upcoming"
        else:
            if cstatus == "completed":
                status = "completed"
            elif not any(item.get("status") == "current" for item in timeline):
                status = "current"
            else:
                status = "upcoming"

        stages = _stage_names_for_concept(teaching_stages, cid, fallback="build")
        objective = ""
        objectives = concept.get("objectives")
        if isinstance(objectives, list) and objectives:
            objective = str(objectives[0] or "")[:140]
        _append(title, mins, status=status, stage="/".join(stages[:2]), concept_id=cid, objective=objective)

    if reserve_wrapup:
        all_done = bool(concepts) and all(str(c.get("status") or "") == "completed" for c in concepts)
        _append("Wrap-up and recap", reserve_wrapup, status="current" if all_done else "upcoming", stage="wrap_up")

    # Normalize end to total duration exactly (defensive).
    if timeline:
        total_sum = sum(int(item.get("minutes") or 0) for item in timeline)
        diff = total_minutes - total_sum
        if diff != 0:
            timeline[-1]["minutes"] = max(1, int(timeline[-1]["minutes"]) + diff)
            cursor2 = 0
            for item in timeline:
                item["start"] = f"{cursor2:02d}:00"
                cursor2 += int(item["minutes"])
                item["end"] = f"{cursor2:02d}:00"
            timeline[-1]["end"] = f"{total_minutes:02d}:00"
    return timeline



@dataclass
class _ToolCall:
    call_id: str
    name: str
    item_id: str = ""
    arguments: str = ""
    response_id: str = ""
    task: asyncio.Task[None] | None = None


def _scoped_student_event_id(lesson_id: str, author_id: str, op_id: str, suffix: str = "") -> str:
    import hashlib
    raw = f"{lesson_id}:{author_id}:{op_id}:{suffix}".encode("utf-8", errors="ignore")
    return "evt_s_" + hashlib.sha1(raw).hexdigest()[:40]


async def apply_student_board_operation(
    *,
    board: BoardService,
    lesson_id: str,
    operation: Any,
    author_id: str,
    author_display_name: str,
    author_role: str = "participant",
    room_id: str | None = None,
    grok_session: Any = None,
) -> tuple[bool, str | None]:
    """Validate, stamp ownership, persist and broadcast one student board op.

    The server is the source of truth for author identity. Client-provided
    identity fields inside the operation are ignored/overwritten.
    """
    from pydantic import ValidationError

    from app.board import student_ops as sop
    from app.db.constants import BoardEventSource

    try:
        envelope = sop.StudentOpEnvelope.model_validate(operation)
    except ValidationError as exc:
        return False, f"invalid student operation: {exc.errors()[0].get('msg', 'invalid')}"
    op = envelope.root
    author_name = (author_display_name or "Participant").strip()[:80] or "Participant"
    author_id = str(author_id or "").strip()
    if not author_id:
        return False, "missing author identity"

    def stamp(payload: dict[str, Any]) -> dict[str, Any]:
        out = dict(payload)
        out["author_id"] = author_id
        out["author_display_name"] = author_name
        out["author_role"] = author_role
        if room_id:
            out["room_id"] = room_id
        out["owner"] = "student"
        return out

    try:
        async with layout.board_layout_lock(lesson_id):
            async with session_scope() as db:
                document = await board.reconstruct_document(db, lesson_id)
                index = {
                    str(e.get("element_id")): e
                    for e in document.get("elements", [])
                    if isinstance(e, Mapping)
                }
                event_id = _scoped_student_event_id(lesson_id, author_id, op.op_id)

                async def append(event_type: str, payload: dict[str, Any], *, element_id: str | None = None, key: str = event_id) -> None:
                    await board.append_event(
                        db, lesson_id, event_type, stamp(payload),
                        element_id=element_id,
                        source=BoardEventSource.STUDENT,
                        animate=False,
                        event_id=key,
                    )

                student_note: str | None = None
                if isinstance(op, sop.InkOp):
                    payload = sop.ink_payload(op)
                    await append("draw_path", payload)
                    pts = payload.get("points") if isinstance(payload.get("points"), list) else []
                    student_note = f"[Student {author_name} drew on the board]: freehand ink stroke ({len(pts)} points)."
                elif isinstance(op, sop.ShapeOp):
                    event_type, payload = sop.shape_event(op)
                    await append(event_type, payload)
                    shape = payload.get("shape") or event_type.replace("draw_", "")
                    student_note = f"[Student {author_name} drew on the board]: {shape}."
                elif isinstance(op, sop.TextOp):
                    payload = sop.text_payload(op)
                    await append("write_text", payload)
                    student_text = str(payload.get("text") or "").strip()
                    if student_text:
                        student_note = f"[Student {author_name} wrote on the board]: {student_text}"
                elif isinstance(op, sop.EraseOp):
                    erased_any = False
                    for target in op.element_ids:
                        element = index.get(target)
                        if element is None or element.get("removed_at_sequence") is not None:
                            continue
                        if not sop.is_student_owned(element):
                            return False, "Teacher content cannot be erased."
                        if not sop.is_owned_by(element, author_id):
                            return False, "You can only erase your own annotations."
                        await append(
                            "erase_element", {"author_id": author_id, "author_display_name": author_name, "owner": "student"}, element_id=target,
                            key=_scoped_student_event_id(lesson_id, author_id, op.op_id, target),
                        )
                        erased_any = True
                    if not erased_any:
                        pass
                elif isinstance(op, sop.MoveOp):
                    element = index.get(op.element_id)
                    if element is None:
                        return False, "Annotation not found."
                    if not sop.is_student_owned(element):
                        return False, "Teacher content cannot be moved."
                    if not sop.is_owned_by(element, author_id):
                        return False, "You can only move your own annotations."
                    await append(
                        "move_element",
                        {"position": {"x": round(op.position.x, 4), "y": round(op.position.y, 4)}},
                        element_id=op.element_id,
                    )
                elif isinstance(op, sop.ClearOp):
                    cleared = 0
                    for element in document.get("elements", []):
                        if not isinstance(element, Mapping):
                            continue
                        if element.get("removed_at_sequence") is not None:
                            continue
                        if not sop.is_owned_by(element, author_id):
                            continue
                        target = str(element.get("element_id") or "")
                        if not target:
                            continue
                        await append(
                            "erase_element",
                            {"author_id": author_id, "author_display_name": author_name, "owner": "student", "reason": "self_clear"},
                            element_id=target,
                            key=_scoped_student_event_id(lesson_id, author_id, op.op_id, target),
                        )
                        cleared += 1
                    if cleared > 0:
                        student_note = f"[Student {author_name} action]: cleared their own board annotations ({cleared})."

                if student_note and grok_session is not None and getattr(grok_session, "is_connected", False):
                    try:
                        await grok_session.send_text(
                            student_note + "\n(If this is not important, briefly acknowledge and continue teaching.)",
                            role="user",
                        )
                    except Exception:
                        logger.warning("student board notify failed lesson=%s", lesson_id, exc_info=True)
        return True, None
    except Exception:
        logger.exception("student board op failed lesson=%s author=%s", lesson_id, author_id)
        return False, "The annotation could not be saved."


@dataclass(eq=False)
class RoomLessonVoiceSession:
    """Room-owned live tutor session (shared classroom).

    Transitional clone of LessonVoiceSession. Broadcasts to room hub so all
    room connections (host + participants) receive the same stream.
    """

    room_id: str = ""
    lesson_id: str = ""
    hub: Any = None
    settings: Any = None
    websocket: WebSocket | None = None
    lease_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    _inbox: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)
    _headless: bool = False
    _stopped: bool = False
    student_id: str = ""
    student_display_name: str = ""
    lesson_title: str = ""
    applied_sequence: int = 0
    realtime: Any = None
    grok: Any = None  # legacy alias; kept for compatibility
    realtime_task: asyncio.Task[None] | None = None
    grok_task: asyncio.Task[None] | None = None
    provider_name: str = "qwen"
    provider_model: str = ""
    closed: asyncio.Event = field(default_factory=asyncio.Event)
    connected_at: float = field(default_factory=time.monotonic)

    # responses / tools
    active_response_id: str | None = None
    response_create_pending: bool = False
    response_create_pending_at: float = 0.0
    interrupted_responses: set[str] = field(default_factory=set)
    calls: dict[str, _ToolCall] = field(default_factory=dict)
    calls_by_item: dict[str, str] = field(default_factory=dict)
    response_calls: dict[str, set[str]] = field(default_factory=dict)
    continuation_sent: set[str] = field(default_factory=set)
    continuation_watchdogs: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    _last_tutor_text_was_question: bool = False
    _last_tutor_text: str = ""
    tool_results: dict[str, str] = field(default_factory=dict)
    completed_calls: set[str] = field(default_factory=set)
    tool_tasks: set[asyncio.Task[None]] = field(default_factory=set)
    detached_draws: set[str] = field(default_factory=set)
    audio_sequence: int = 0
    tutor_transcript_buffer: dict[str, str] = field(default_factory=dict)
    exclusion_rect: tuple[float, float, float, float] | None = None
    layout_viewport: tuple[float, float] | None = None
    #: Real painted bounds reported by the client (element id -> world rect).
    measured_bounds: dict[str, tuple[float, float, float, float]] = field(default_factory=dict)
    #: Adaptive mic noise gate; speech confirmation for barge-in.
    _noise_gate: AdaptiveNoiseGate = field(default_factory=AdaptiveNoiseGate)
    _recent_level: float = 0.0
    _student_turn_open: bool = False
    _student_wait_task: asyncio.Task[None] | None = None
    board_envelope: dict[str, Any] = field(default_factory=dict)
    board_events: list[Any] = field(default_factory=list)
    transcript_cursor: int = 0
    learning_description: str | None = None
    teaching_mode: str = "detailed"
    teaching_profile: Any = None
    lesson_objective: str = "learn_topic"
    objective_mode: str | None = None
    student_question: str = ""
    lesson_detail: dict[str, Any] = field(default_factory=dict)

    # tutoring-time billing + provider usage
    billing_session_id: str | None = None
    billing_task: asyncio.Task[None] | None = None
    billing_billable: bool = False
    billing_exhausted_sent: bool = False
    billing_remaining_seconds: int = 0
    billing_paused: bool = False
    stats_last_flush_at: float = field(default_factory=time.monotonic)
    usage_input_tokens: int = 0
    usage_output_tokens: int = 0
    usage_total_tokens: int = 0
    usage_input_text_tokens: int = 0
    usage_input_audio_tokens: int = 0
    usage_output_text_tokens: int = 0
    usage_output_audio_tokens: int = 0
    usage_content_tokens: int = 0
    prev_usage_input_tokens: int = 0
    usage_response_ids: set[str] = field(default_factory=set)

    lesson_finished: bool = False
    tools: BoardTools | None = None
    settings: Settings = field(default_factory=get_settings)

    # -- entry point -------------------------------------------------------
    async def enqueue(self, message: dict[str, Any]) -> None:
        """Queue a client message (from room WS) for headless processing."""
        await self._inbox.put(message)

    async def stop(self, reason: str = "room_ended") -> None:
        self._stopped = True
        self.closed.set()
        try:
            await self._inbox.put({"type": CLIENT_SESSION_END, "reason": reason})
        except Exception:
            pass

    async def run_headless(self) -> None:
        """Room-owned tutor loop (no host websocket)."""
        self._headless = True
        try:
            if not await self._authenticate_room():
                return
            await self._supersede_existing()
            async with self.hub.lock:
                self.hub.sockets[self.lesson_id] = self
            await self._emit({MSG_TYPE: "connected", "lease_id": self.lease_id, "lesson_id": self.lesson_id, "room_id": self.room_id})
            if not await self._preflight_billing():
                return
            context = await self._load_context()
            if not await self._connect_grok(context):
                return
            await self._send_session_ready(context)
            await self._notify_room_lesson_active(context)
            if not await self._start_billing():
                return
            self.realtime_task = asyncio.create_task(self._realtime_loop(), name=f"realtime-room-{self.room_id}")
            self.grok_task = self.realtime_task
            if self.billing_billable:
                self.billing_task = asyncio.create_task(
                    self._billing_loop(), name=f"billing-room-{self.room_id}"
                )
            await self._room_inbox_loop()
        except Exception:
            logger.exception("room tutor session crashed room=%s lesson=%s", self.room_id, self.lesson_id)
            await self._emit({MSG_TYPE: MSG_ERROR, "code": "internal_error", "message": "the live session failed", "retryable": True})
        finally:
            await self._teardown()

    async def _authenticate_room(self) -> bool:
        """Resolve room + lesson + host owner for room-owned tutor."""
        async with session_scope() as db:
            room = await db.get(Room, self.room_id)
            if room is None:
                logger.warning("room tutor: room not found room=%s", self.room_id)
                return False
            if not room.lesson_id:
                logger.warning("room tutor: room has no lesson room=%s", self.room_id)
                return False
            self.lesson_id = room.lesson_id
            lesson = await db.get(Lesson, self.lesson_id)
            if lesson is None:
                logger.warning("room tutor: lesson not found room=%s lesson=%s", self.room_id, room.lesson_id)
                return False
            # Host is the billing/ownership anchor.
            host = await db.get(User, room.host_student_id)
            self.student_id = room.host_student_id
            self.student_display_name = str(getattr(host, "display_name", "") or "")
            if lesson.status in {"completed", "abandoned"}:
                previous_status = lesson.status
                lesson.status = "live"
                lesson.ended_at = None
                lesson.last_activity_at = datetime.now(timezone.utc)
                lesson.session_metadata = {
                    **(lesson.session_metadata or {}),
                    "reopened_at": datetime.now(timezone.utc).isoformat(),
                    "reopened_from_status": previous_status,
                    "reopened_by_room": self.room_id,
                }
                await db.flush()
        return True

    async def _room_inbox_loop(self) -> None:
        """Consume control/audio messages routed from room WS."""
        while not self.closed.is_set() and not self._stopped:
            msg = await self._inbox.get()
            try:
                mtype = str(msg.get("type") or "")
                if mtype == CLIENT_SESSION_END:
                    await self._finalize("ended", close_code=CLOSE_LESSON_ENDED)
                    return
                if mtype == "audio":
                    pcm = msg.get("pcm")
                    if isinstance(pcm, (bytes, bytearray)):
                        await self._client_audio(bytes(pcm))
                    continue
                if mtype == "text":
                    # Reuse existing client message handling path.
                    await self._handle_client_text(json.dumps(msg.get("payload") or {}))
                    continue
                if mtype == "control":
                    payload = msg.get("payload")
                    if isinstance(payload, dict):
                        await self._handle_client_text(json.dumps(payload))
                    continue
            except Exception:
                logger.exception("room tutor inbox error room=%s type=%s", self.room_id, msg.get("type"))

    async def run(self) -> None:
        await self.websocket.accept()
        try:
            if not await self._authenticate():
                return
            await self._supersede_existing()
            async with self.hub.lock:
                self.hub.sockets[self.lesson_id] = self
            await _send_json(
                self.websocket,
                {MSG_TYPE: "connected", "lease_id": self.lease_id, "lesson_id": self.lesson_id},
            )
            if not await self._preflight_billing():
                return
            context = await self._load_context()
            if not await self._connect_grok(context):
                return
            await self._send_session_ready(context)
            await self._notify_room_lesson_active(context)
            if not await self._start_billing():
                return
            self.realtime_task = asyncio.create_task(self._realtime_loop(), name=f"realtime-{self.lesson_id}")
            self.grok_task = self.realtime_task
            if self.billing_billable:
                self.billing_task = asyncio.create_task(
                    self._billing_loop(), name=f"billing-{self.lesson_id}"
                )
            await self._client_loop()
        except WebSocketDisconnect:
            pass
        except Exception:  # pragma: no cover - never leak a stack to the student
            logger.exception("lesson voice session crashed lesson=%s", self.lesson_id)
            await self._emit_error("internal_error", "the live session failed")
        finally:
            await self._teardown()

    # -- setup -------------------------------------------------------------
    async def _emit(self, payload: dict[str, Any]) -> None:
        """Send to host websocket (if any) AND broadcast to room connections."""
        if self.websocket is not None:
            await _send_json(self.websocket, payload)
        if self.room_id and self.hub is not None:
            try:
                await self.hub.broadcast_room_event(self.room_id, payload)
            except Exception:
                logger.debug("room broadcast failed room=%s type=%s", self.room_id, payload.get(MSG_TYPE), exc_info=True)

    async def _close_websocket(self, code: int = 1000, reason: str | None = None) -> None:
        ws = self.websocket
        if ws is None:
            return
        try:
            if reason is not None:
                await ws.close(code=code, reason=reason)
            else:
                await ws.close(code=code)
        except Exception:
            pass
    async def _emit_error(self, code: str, message: str, *, retryable: bool = False) -> None:
        payload = {MSG_TYPE: MSG_ERROR, "code": code, "message": message, "retryable": retryable}
        await self._emit(payload)


    async def _authenticate(self) -> bool:
        token = self.websocket.query_params.get("token")
        async with session_scope() as db:
            try:
                student = await resolve_student(db, token)
            except errors.ApiError as exc:
                await _send_error(self.websocket, exc.code, exc.message)
                await self._close_websocket(code=CLOSE_FORBIDDEN)
                return False
            lesson = await db.get(Lesson, self.lesson_id)
            if lesson is None:
                await _send_error(self.websocket, "not_found", "Lesson not found")
                await self._close_websocket(code=CLOSE_FORBIDDEN)
                return False
            if lesson.student_id != student.id:
                await _send_error(self.websocket, "forbidden", "Lesson belongs to another student")
                await self._close_websocket(code=CLOSE_FORBIDDEN)
                return False
            if lesson.status in {"completed", "abandoned"}:
                # The student explicitly chose to continue an ended session.
                # Reopen it in place so board state/transcript/checkpoint are
                # preserved and the live tutor can resume with full context.
                previous_status = lesson.status
                lesson.status = "live"
                lesson.ended_at = None
                lesson.last_activity_at = datetime.now(timezone.utc)
                lesson.session_metadata = {
                    **(lesson.session_metadata or {}),
                    "reopened_at": datetime.now(timezone.utc).isoformat(),
                    "reopened_from_status": previous_status,
                }
                await db.flush()
            self.student_id = student.id
            self.student_display_name = str(getattr(student, "display_name", "") or "")
        return True

    async def _supersede_existing(self) -> None:
        async with self.hub.lock:
            old = self.hub.sockets.get(self.lesson_id)
        if old is None or old is self:
            return
        try:
            await _send_json(
                old.websocket,
                {
                    MSG_TYPE: MSG_SESSION_INTERRUPTED,
                    "reason": "superseded",
                    "at_sequence": old.applied_sequence,
                },
            )
            await old.websocket.close(code=CLOSE_SUPERSEDED)
        except Exception:  # pragma: no cover - best effort
            logger.debug("superseded socket close failed lesson=%s", self.lesson_id, exc_info=True)
        await old._flush_session_stats()
        if old.billing_task is not None:
            old.billing_task.cancel()
        await old._end_billing_session(reason="superseded")
        old.closed.set()

    async def _load_context(self) -> dict[str, Any]:
        async with session_scope() as db:
            lesson = await db.get(Lesson, self.lesson_id)
            assert lesson is not None
            detail = _detail_dict(await lessons_service.build_lesson_detail(db, lesson))
            self.lesson_title = str(lesson.topic or "").strip()
            self.board_envelope = _jsonable(
                await get_board_snapshot(db, lesson, include_events=True)
            )
            self.board_events = await BoardService().get_events(db, self.lesson_id)
            self.transcript_cursor = await get_transcript_cursor(db, self.lesson_id)
            self.learning_description = lesson.learning_description
            metadata = lesson.session_metadata if isinstance(lesson.session_metadata, dict) else {}
            self.teaching_mode = (
                "solution_only"
                if str(metadata.get("teaching_mode") or "") == "solution_only"
                else "detailed"
            )
            from app.teaching_profiles import registry as teaching_profiles

            self.teaching_profile = teaching_profiles.profile_for_lesson(metadata)
            self.lesson_objective, self.objective_mode = (
                teaching_profiles.objective_for_lesson(metadata)
            )
            stored_profile = metadata.get("teaching_profile")
            if isinstance(stored_profile, Mapping):
                self.student_question = str(stored_profile.get("student_question") or "")
            metadata = lesson.session_metadata if isinstance(lesson.session_metadata, dict) else {}
            raw_bounds = metadata.get("board_bounds")
            if isinstance(raw_bounds, dict):
                for key, value in list(raw_bounds.items())[-200:]:
                    if not isinstance(value, Mapping):
                        continue
                    try:
                        self.measured_bounds[str(key)] = (
                            float(value.get("x", 0)),
                            float(value.get("y", 0)),
                            float(value.get("w", 0)),
                            float(value.get("h", 0)),
                        )
                    except (TypeError, ValueError):
                        continue
            self.lesson_detail = detail
        return {
            "detail": self.lesson_detail,
            "board": self.board_envelope,
            "cursor": self.transcript_cursor,
        }

    async def _connect_realtime(self, context: dict[str, Any]) -> bool:
        detail = context["detail"]
        plan = detail.get("plan") if isinstance(detail.get("plan"), Mapping) else {}
        concepts = [
            c for c in (plan.get("concepts") or []) if isinstance(c, Mapping)
        ]
        current = next(
            (c for c in concepts if str(c.get("status")) not in {"completed"}), None
        )
        completed = [
            str(c.get("title") or "") for c in concepts if str(c.get("status")) == "completed"
        ]
        remaining = [
            str(c.get("title") or "")
            for c in concepts
            if str(c.get("status")) != "completed" and c is not current
        ]
        teaching = detail.get("teaching_state") if isinstance(detail.get("teaching_state"), Mapping) else {}
        current_title = str(
            (current or {}).get("title")
            or teaching.get("current_concept_title")
            or ""
        )
        board_cursor = _board_cursor_lines(self.board_events, limit=2)
        fresh = not self.board_events or len(self.board_events) <= 1
        if not fresh:
            kickoff = (
                "Continue the lesson from where it left off. Do not repeat content that is "
                "already on the board; write the next idea and keep teaching."
            )
        elif self.teaching_mode == "solution_only":
            kickoff = (
                "Begin now in SOLUTION-ONLY mode: give the direct solution in the fewest "
                "words, put only the essential steps on the board, then stop."
            )
        else:
            kickoff = "Begin the lesson now: greet the student briefly and teach the first idea."

        # Build a deterministic timeline so the tutor paces the lesson and does not run long.
        timeline = build_lesson_timeline(detail)

        instructions = build_tutor_instructions(
            topic=str(detail.get("topic") or self.lesson_title or "this topic"),
            subject=str(detail.get("subject") or ""),
            learning_level=str(detail.get("learning_level") or ""),
            duration_minutes=int(detail.get("duration_minutes") or 0),
            student_display_name=self.student_display_name,
            learning_context=self.learning_description,
            current_concept=current_title,
            completed_concepts=completed,
            remaining_concepts=remaining,
            pending_question=detail.get("pending_question"),
            board_cursor=board_cursor,
            teaching_mode=self.teaching_mode,
            teaching_profile=self.teaching_profile,
            lesson_objective=self.lesson_objective,
            objective_mode=self.objective_mode,
            student_question=self.student_question,
            timeline=timeline,
            elapsed_seconds=int(detail.get("elapsed_seconds") or 0),
            remaining_seconds=int(detail.get("remaining_seconds") or 0),
        )
        if self.room_id:
            instructions = instructions + (
                "\n\nROOM CLASS MODE:\n"
                "- You are teaching a live shared classroom (not a private 1:1 lesson).\n"
                "- Address the whole class by default; keep explanations clear and inclusive.\n"
                "- Students may take turns speaking. When a student speaks, answer their point, then continue teaching the class.\n"
                "- The board is shared for everyone; keep it organized and class-facing.\n"
                "- Do not assume only one student is present."
            )
        if self.settings.qwen_realtime_configured:
            qwen_config = QwenRealtimeSessionConfig(
                instructions=instructions,
                tools=tool_schemas(),
                voice=self.settings.effective_qwen_realtime_voice,
                model=self.settings.effective_qwen_realtime_model,
                input_sample_rate=self.settings.effective_qwen_realtime_input_sample_rate,
                output_sample_rate=self.settings.effective_qwen_realtime_output_sample_rate,
                turn_detection=self.settings.effective_qwen_realtime_turn_detection,
                vad_silence_ms=self.settings.effective_qwen_realtime_vad_silence_ms,
                vad_threshold=self.settings.qwen_realtime_vad_threshold,
                kickoff_text=kickoff,
            )
            session = QwenRealtimeSession(self.settings, config=qwen_config)
            self.provider_name = "qwen"
            self.provider_model = self.settings.effective_qwen_realtime_model
            connect_timeout = max(
                1.0,
                float(self.settings.qwen_realtime_connect_timeout_seconds)
                + float(self.settings.qwen_realtime_handshake_timeout_seconds),
            )
            provider_label = "Qwen realtime"
        else:
            config = GrokSessionConfig(
                instructions=instructions,
                tools=tool_schemas(),
                voice=self.settings.grok_live_voice,
                model=self.settings.grok_live_model,
                reasoning_effort=self.settings.grok_live_reasoning_effort,
                input_sample_rate=self.settings.grok_live_input_sample_rate,
                output_sample_rate=self.settings.grok_live_output_sample_rate,
                vad_silence_ms=self.settings.grok_live_vad_silence_ms,
                vad_threshold=self.settings.grok_live_vad_threshold,
                # Provider server_vad with threshold configured in settings to
                # avoid noise triggering turns. This is Grok's only automatic
                # turn-detection mode (official schema); the negotiated echo is
                # verified in GrokSession.connect before we advertise it.
                server_vad=True,
                resumption=self.settings.grok_live_resumption,
                kickoff_text=kickoff,
            )
            session = GrokSession(self.settings, config=config)
            self.provider_name = "grok"
            self.provider_model = self.settings.grok_live_model
            connect_timeout = max(
                1.0,
                float(self.settings.grok_live_connect_timeout_seconds)
                + float(self.settings.grok_live_handshake_timeout_seconds),
            )
            provider_label = "Grok"

        self.realtime = session
        self.grok = session  # legacy alias
        try:
            await asyncio.wait_for(session.connect(), timeout=connect_timeout)
        except Exception as exc:  # noqa: BLE001 - bounded, reported to the client
            logger.exception("%s connect failed lesson=%s", provider_label, self.lesson_id)
            message = "Could not connect to the live tutor."
            if isinstance(exc, (GrokError, QwenRealtimeError)):
                message += f" {exc.message}"
            await self._emit_error("tutor_unavailable", message[:400], retryable=True)
            await self._close_websocket(code=CLOSE_PROVIDER_UNAVAILABLE)
            return False
        logger.info(
            "realtime session established lesson=%s lease=%s provider=%s model=%s "
            "negotiated_turn_detection=%s",
            self.lesson_id,
            self.lease_id,
            self.provider_name,
            self.provider_model,
            getattr(session, "provider_turn_detection", None),
        )
        return True

    async def _connect_grok(self, context: dict[str, Any]) -> bool:
        return await self._connect_realtime(context)

    async def _send_session_ready(self, context: dict[str, Any]) -> None:
        if self.provider_name == "qwen":
            turn_detection = self.settings.effective_qwen_realtime_turn_detection or "smart_turn_v2"
            input_rate = self.settings.qwen_realtime_input_sample_rate
            output_rate = self.settings.qwen_realtime_output_sample_rate
        else:
            turn_detection = "server_vad"
            input_rate = self.settings.grok_live_input_sample_rate
            output_rate = self.settings.grok_live_output_sample_rate
        await self._emit(
            {
                MSG_TYPE: MSG_SESSION_READY,
                "lesson_id": self.lesson_id,
                "student_id": self.student_id,
                "lease_id": self.lease_id,
                "board": context["board"],
                "transcript_cursor": context["cursor"],
                "lesson": context["detail"],
                "audio": {
                    "input_sample_rate": input_rate,
                    "output_sample_rate": output_rate,
                    "format": "pcm16",
                    "channels": 1,
                    "turn_detection": turn_detection,
                    "mic_locked": False,
                },
            },
        )
        await self._emit(
            {
                MSG_TYPE: MSG_MIC_UNLOCK,
                "lesson_id": self.lesson_id,
                "request_id": "grok-live",
                "reason": "lesson_started",
                "requires_answer": False,
                "turn_detection": "server_vad",
            },
        )

    # -- client -> backend -------------------------------------------------
    async def _client_loop(self) -> None:
        while not self.closed.is_set():
            message = await self.websocket.receive()
            if message.get("type") == "websocket.disconnect":
                return
            data = message.get("bytes")
            if data:
                await self._client_audio(data)
                continue
            text = message.get("text")
            if text:
                await self._handle_client_text(text)

    async def _ensure_room_id(self) -> str | None:
        room_id = getattr(self, "room_id", None)
        if room_id is not None:
            return room_id or None
        try:
            from app.db.models import Room as _Room
            async with session_scope() as db:
                res = await db.execute(select(_Room.id).where(_Room.lesson_id == self.lesson_id))
                room_id = res.scalar_one_or_none()
        except Exception:
            room_id = None
        self.room_id = room_id or ""
        return room_id

    async def _client_audio(self, data: bytes) -> None:
        realtime = self.realtime or self.realtime
        if realtime is None or not realtime.is_connected:
            return
        room_id = await self._ensure_room_id()
        if room_id:
            lease = await self.hub.current_speaking_lease_async(room_id)
            if lease is None or lease.participant_id != self.student_id or lease.connection_id != f"lesson:{self.lease_id}":
                return
            await self.note_room_speaker(participant_id=self.student_id, display_name=self.student_display_name or "Host", turn_id=lease.turn_id)
        try:
            # Zero low-energy frames (noise) but keep the cadence so the
            # provider VAD can still detect silence/turn ends. Once a student
            # turn is open, forward everything untouched.
            gated, level, _is_speech = self._noise_gate.process(
                data, force_forward=self._student_turn_open
            )
            self._recent_level = level
            await realtime.append_audio(gated)
        except Exception:
            logger.debug("audio forward failed lesson=%s", self.lesson_id, exc_info=True)

    async def _handle_client_text(self, raw: str) -> None:
        try:
            message = json.loads(raw)
        except ValueError:
            return
        if not isinstance(message, dict):
            return
        mtype = str(message.get(MSG_TYPE) or "")
        if mtype == CLIENT_PING:
            await _send_json(
                self.websocket,
                {MSG_TYPE: MSG_PONG, "t": message.get("t", int(time.time() * 1000))},
            )
        elif mtype == CLIENT_SESSION_INTERRUPT:
            await self._interrupt(reason="manual_barge_in")
        elif mtype == CLIENT_SESSION_END:
            await self._end_lesson(str(message.get("reason") or "student_ended"))
        elif mtype == "session.pause":
            await self._set_billing_paused(True)
        elif mtype == "session.resume":
            await self._set_billing_paused(False)
        elif mtype == CLIENT_BOARD_REQUEST_SNAPSHOT:
            async with session_scope() as db:
                lesson = await db.get(Lesson, self.lesson_id)
                if lesson is not None:
                    envelope = _jsonable(
                        await get_board_snapshot(db, lesson, include_events=True)
                    )
                    await self._emit( {MSG_TYPE: MSG_BOARD_SNAPSHOT, "board": envelope})
        elif mtype == CLIENT_BOARD_BOUNDS_REPORT:
            await self._store_measured_bounds(message.get("elements"))
        elif mtype == CLIENT_BOARD_STUDENT_OP:
            await self._handle_student_op(message)
        elif mtype == CLIENT_BOARD_STUDENT_SNAPSHOT:
            await self._handle_student_snapshot(message)
        elif mtype == CLIENT_BOARD_BACKFILL:
            after = int(message.get("after_sequence") or 0)
            logger.info("board backfill requested lesson=%s after=%s", self.lesson_id, after)
            async with session_scope() as db:
                events = await self.hub.board.get_events(db, self.lesson_id, after_sequence=after)
            await _send_json(
                self.websocket,
                {
                    MSG_TYPE: MSG_BOARD_EVENTS,
                    "events": [event.to_envelope() for event in events],
                    "from_sequence": after + 1,
                    "to_sequence": events[-1].sequence if events else after,
                },
            )
        elif mtype == CLIENT_BOARD_CLEAR:
            await self._clear_board()
        elif mtype == CLIENT_BOARD_LAYOUT_CONTEXT:
            rect = message.get("avatar_rect")
            if isinstance(rect, Mapping):
                try:
                    self.exclusion_rect = (
                        float(rect.get("x", 0)),
                        float(rect.get("y", 0)),
                        float(rect.get("w", 0)),
                        float(rect.get("h", 0)),
                    )
                except (TypeError, ValueError):
                    self.exclusion_rect = None
            viewport = message.get("viewport")
            if isinstance(viewport, Mapping):
                try:
                    width = float(viewport.get("width", 0))
                    height = float(viewport.get("height", 0))
                    if width > 0 and height > 0:
                        self.layout_viewport = (width, height)
                        logger.info(
                            "board layout context lesson=%s viewport=%sx%s avatar=%s",
                            self.lesson_id, width, height, self.exclusion_rect,
                        )
                except (TypeError, ValueError):
                    self.layout_viewport = None
        elif mtype in {CLIENT_AUDIO_START, CLIENT_AUDIO_STOP}:
            # audio.start/stop only mark the client-perceived turn window.
            # Turn boundaries belong to whoever owns VAD: with provider
            # server_vad/smart_turn Grok/Qwen commits the buffer and creates
            # the response itself on speech_stopped, so a client "submitted"
            # stop must NOT also commit/request a response (double response).
            # Only in manual mode (turn_detection null) does a submitted stop
            # commit.
            if mtype == CLIENT_AUDIO_START:
                self._cancel_student_wait_timeout()
            self._student_turn_open = True
            if mtype == CLIENT_AUDIO_STOP:
                self._student_turn_open = False
                provider_vad = False
                if self.realtime is not None:
                    cfg = getattr(self.realtime, "config", None)
                    if cfg is not None and hasattr(cfg, "server_vad"):
                        provider_vad = bool(getattr(cfg, "server_vad"))
                    elif cfg is not None and hasattr(cfg, "turn_detection"):
                        td = str(getattr(cfg, "turn_detection") or "").lower()
                        provider_vad = td not in {"", "none", "null", "off", "manual"}
                    else:
                        provider_vad = True
                if message.get("submitted") and self.realtime and not provider_vad:
                    try:
                        await self.realtime.commit_audio()
                    except Exception:  # pragma: no cover - best effort
                        logger.debug("audio commit failed lesson=%s", self.lesson_id, exc_info=True)
                    try:
                        await self._request_realtime_response(reason="manual_audio_stop")
                    except Exception:  # pragma: no cover - best effort
                        logger.warning("manual response request failed lesson=%s", self.lesson_id, exc_info=True)
        elif mtype == "board.student_snapshot":
            # Student finished drawing/writing: understand snapshot with vision
            # model (only for draw/write snapshots) then notify Grok.
            image = message.get("image_base64")
            if isinstance(image, str) and image and self.realtime and self.realtime.is_connected:
                from app.board.vision import describe_board_snapshot

                try:
                    desc = await describe_board_snapshot(
                        self.settings,
                        image_base64=image,
                        lesson_topic=getattr(self, "lesson_title", None),
                    )
                except Exception:
                    desc = None
                    logger.debug("board vision failed lesson=%s", self.lesson_id, exc_info=True)

                if desc == "__IRRELEVANT__":
                    logger.info("student board snapshot skipped (not relevant) lesson=%s", self.lesson_id)
                else:
                    if desc:
                        text = (
                            "[Student board snapshot after drawing/writing]\n"
                            f"Vision description: {desc}\n"
                            "Important: focus on the student's newest drawing/writing/arrow/annotation. "
                            "Do not mistake existing AI/tutor board content for the student's work. "
                            "Respond to what the student added. If it needs correction, guide them kindly."
                        )
                    else:
                        text = (
                            "[Student updated the board drawing/writing. A snapshot was captured but vision description was unavailable.] "
                            "Ask the student to explain what they just added/drew (not existing AI board content)."
                        )
                    try:
                        await self.realtime.send_text(text, role="user")
                        await self._request_realtime_response(reason="board_snapshot")
                        logger.info(
                            "student board snapshot processed lesson=%s bytes=%s described=%s",
                            self.lesson_id, len(image), bool(desc),
                        )
                    except Exception:
                        logger.debug("student board snapshot notify failed lesson=%s", self.lesson_id, exc_info=True)
        elif mtype == "speaking.request":
            room_id = await self._ensure_room_id()
            if not room_id:
                await self._emit( {"type":"room.speaking_granted","room_id":"","active":True,"message":"No room arbitration"})
            else:
                ok, state = await self.hub.acquire_speaking(
                    room_id=room_id,
                    participant_id=self.student_id,
                    display_name=self.student_display_name or "Host",
                    connection_id=f"lesson:{self.lease_id}",
                )
                await self._emit( {"type": "room.speaking_granted" if ok else "room.speaking_denied", **({k:v for k,v in state.items() if k!='type'})})
                if not ok:
                    await self._emit( state)
        elif mtype == "speaking.release":
            room_id = await self._ensure_room_id()
            if room_id:
                lease_id = str(message.get("lease_id") or "")
                await self.hub.release_speaking(room_id=room_id, participant_id=self.student_id, lease_id=lease_id or None)
        elif mtype == "speaking.renew":
            room_id = await self._ensure_room_id()
            if room_id:
                lease_id = str(message.get("lease_id") or "")
                ok = await self.hub.renew_speaking(room_id=room_id, participant_id=self.student_id, lease_id=lease_id)
                if not ok:
                    await self._emit( {"type": "room.speaking_denied", "room_id": room_id, "reason": "expired", "message": "Microphone lease expired."})
        elif mtype == "mic.diag":
            logger.debug("mic.diag lesson=%s %s", self.lesson_id, raw[:400])
        else:
            logger.debug("ignoring client message type=%s lesson=%s", mtype, self.lesson_id)

    async def _store_measured_bounds(self, elements: Any) -> None:
        """Persist the client's real painted bounds (bounded, best effort)."""
        if not isinstance(elements, list):
            return
        changed = False
        for item in elements[:40]:
            if not isinstance(item, Mapping):
                continue
            element_id = str(item.get("element_id") or "")
            box = item.get("bounds")
            if not element_id or not isinstance(box, Mapping):
                continue
            try:
                rect = (
                    float(box.get("x", 0)),
                    float(box.get("y", 0)),
                    float(box.get("w", 0)),
                    float(box.get("h", 0)),
                )
            except (TypeError, ValueError):
                continue
            if not all(math.isfinite(value) for value in rect):
                continue
            if rect[2] <= 0 or rect[3] <= 0:
                continue
            self.measured_bounds[element_id] = (
                max(0.0, rect[0]),
                min(max(0.0, rect[1]), 1.0),
                rect[2],
                min(rect[3], 1.0),
            )
            changed = True
        if not changed:
            return
        while len(self.measured_bounds) > 200:
            self.measured_bounds.pop(next(iter(self.measured_bounds)))
        try:
            async with session_scope() as db:
                lesson = await db.get(Lesson, self.lesson_id)
                if lesson is not None:
                    metadata = dict(lesson.session_metadata or {})
                    metadata["board_bounds"] = {
                        key: {"x": value[0], "y": value[1], "w": value[2], "h": value[3]}
                        for key, value in self.measured_bounds.items()
                    }
                    lesson.session_metadata = metadata
        except Exception:  # pragma: no cover - bounds are an optimization
            logger.warning("measured bounds persist failed lesson=%s", self.lesson_id, exc_info=True)

    async def _handle_student_op(self, message: Mapping[str, Any]) -> None:
        """Persist one validated student/host annotation operation.

        Identity is stamped server-side (never trusted from client). The shared
        helper enforces author ownership so participants cannot erase/move each
        other's work.
        """
        room_id = await self.hub.room_id_for_lesson(self.lesson_id)
        ok, err = await apply_student_board_operation(
            board=self.hub.board,
            lesson_id=self.lesson_id,
            operation=message.get("operation"),
            author_id=self.student_id,
            author_display_name=self.student_display_name or "Host",
            author_role="host" if room_id else "student",
            room_id=room_id,
            grok_session=self.realtime,
        )
        if not ok:
            msg = err or "The annotation could not be saved."
            code = "forbidden" if "cannot" in msg.lower() or "only" in msg.lower() else "invalid_arguments"
            await self._emit_error(code, msg, retryable=code != "forbidden")



    async def handle_room_board_snapshot(self, *, participant_id: str, display_name: str, image_base64: str) -> None:
        role = "host" if participant_id == self.student_id else "participant"
        self.active_room_speaker = {
            "participant_id": participant_id,
            "display_name": display_name,
            "turn_id": uuid.uuid4().hex,
            "speaker_type": role,
        }
        await self._handle_student_snapshot({"image_base64": image_base64})

    async def _handle_student_snapshot(self, message: Mapping[str, Any]) -> None:
        """Describe a student board snapshot and inject it into the live tutor."""
        if self.realtime is None or not self.realtime.is_connected:
            return
        image_b64 = message.get("image_base64")
        if not isinstance(image_b64, str) or not image_b64.strip():
            return
        # Data URL prefix tolerated.
        if "," in image_b64[:100]:
            image_b64 = image_b64.split(",", 1)[1]
        image_b64 = "".join(image_b64.split())
        # Basic size guard (~1.5MB base64).
        if len(image_b64) > 2_000_000:
            return
        # Simple rate limit.
        now = time.monotonic()
        last = float(getattr(self, "_last_student_snapshot_at", 0.0) or 0.0)
        if now - last < 4.0:
            return
        self._last_student_snapshot_at = now

        try:
            from app.board.vision import describe_board_snapshot

            description = await describe_board_snapshot(
                self.settings,
                image_base64=image_b64,
                lesson_topic=getattr(self, "lesson_title", None),
            )
            if description == "__IRRELEVANT__":
                logger.info("board snapshot skipped (not relevant) lesson=%s", self.lesson_id)
                return
            description = str(description or "").strip()
            if not description:
                # Vision unavailable: skip silently rather than spamming the tutor.
                logger.info("board snapshot skipped (no description) lesson=%s", self.lesson_id)
                return
            room_id = await self._ensure_room_id()
            speaker = getattr(self, 'active_room_speaker', None) or {}
            who = str(speaker.get('display_name') or self.student_display_name or 'Student')
            role = str(speaker.get('speaker_type') or ('host' if room_id else 'student'))
            prompt = (
                f"[Classroom board submission by {who} (role={role})]\n"
                f"What they wrote/drew (focus on NEWEST student marks, not existing AI/tutor board content): {description}\n"
                "Interpret this in the context of the current lesson. "
                "Focus on the student's latest addition (arrow/handwriting/annotation) and do not mistake existing AI/tutor drawings for the student's work. "
                f"If it is meaningful, respond naturally and address {who} by name when appropriate. "
                "Do not invent details that are not visible."
            )
            await self.realtime.send_text(prompt, role="user")
            await self._request_realtime_response(reason="student_board_snapshot")
        except Exception:
            logger.warning("student board snapshot notify failed lesson=%s", self.lesson_id, exc_info=True)
    async def _clear_board(self) -> None:
        try:
            async with layout.board_layout_lock(self.lesson_id):
                async with session_scope() as db:
                    await self.hub.board.append_event(
                        db,
                        self.lesson_id,
                        EVENT_CLEAR,
                        {"coordinate_space": "world"},
                        source="student",
                        animate=False,
                    )
        except Exception:  # pragma: no cover - clear is best effort
            logger.warning("board clear failed lesson=%s", self.lesson_id, exc_info=True)

    # -- Grok -> backend ---------------------------------------------------
    async def _grok_loop(self) -> None:
        await self._realtime_loop()

    async def _realtime_loop(self) -> None:
        attempts = 0
        while not self.closed.is_set():
            realtime = self.realtime
            if realtime is None:
                return
            try:
                async for event in realtime.iterate():
                    await self._handle_grok_event(event)
                if self.closed.is_set():
                    return
            except asyncio.CancelledError:
                raise
            except (GrokConnectionError, GrokHandshakeError, GrokError, QwenRealtimeConnectionError, QwenRealtimeHandshakeError, QwenRealtimeError) as exc:
                logger.warning("Realtime stream ended lesson=%s provider=%s error=%s", self.lesson_id, self.provider_name, exc)
            except Exception:
                logger.exception("Realtime loop failed lesson=%s provider=%s", self.lesson_id, self.provider_name)
            if self.closed.is_set() or self.lesson_finished:
                return
            attempts += 1
            max_reconnects = (
                int(self.settings.qwen_realtime_max_reconnect_attempts)
                if self.provider_name == "qwen"
                else int(self.settings.grok_live_max_reconnect_attempts)
            )
            if attempts > max(0, max_reconnects):
                await self._emit_error(
                    "tutor_unavailable",
                    "The live tutor connection was lost.",
                    retryable=True,
                )
                return
            await self._emit({MSG_TYPE: "session.recovering", "attempt": attempts})
            try:
                self.active_response_id = None
                self.response_create_pending = False
                self.response_create_pending_at = 0.0
                await asyncio.wait_for(realtime.reconnect(), timeout=30.0)
                await self._emit({MSG_TYPE: "session.restored", "attempt": attempts})
            except Exception:
                logger.warning("Realtime reconnect failed lesson=%s provider=%s attempt=%s", self.lesson_id, self.provider_name, attempts, exc_info=True)
                continue

    async def _handle_grok_event(self, event: dict[str, Any]) -> None:
        await self._handle_realtime_event(event)

    async def _handle_realtime_event(self, event: dict[str, Any]) -> None:
        etype = str(event.get("type") or "")
        if etype in {"response.audio.delta", "response.output_audio.delta"}:
            await self._forward_audio(event)
        elif etype in {"response.audio_transcript.delta", "response.output_audio_transcript.delta"}:
            await self._forward_tutor_transcript(event, final=False)
        elif etype in AUDIO_TRANSCRIPT_DONE:
            await self._forward_tutor_transcript(event, final=True)
        elif etype in STUDENT_TRANSCRIPT_EVENTS:
            await self._forward_student_transcript(event)
        elif etype == "input_audio_buffer.speech_started":
            await self._on_speech_started(event)
        elif etype == "input_audio_buffer.speech_stopped":
            self._student_turn_open = False
            payload = {MSG_TYPE: MSG_TEACHER_STATE, "speaking": False, "listening": True, "thinking": False}
            await self._emit( payload)
            await self._broadcast_to_room(payload)
        elif etype == "response.created":
            for task in list(self.continuation_watchdogs.values()):
                task.cancel()
            self.continuation_watchdogs.clear()
            response = event.get("response")
            response_id = str((response or {}).get("id") or event.get("response_id") or "")
            if response_id:
                self.active_response_id = response_id
            self.response_create_pending = False
            self.response_create_pending_at = 0.0
            payload = {MSG_TYPE: MSG_TEACHER_STATE, "speaking": True, "listening": False, "thinking": False}
            await self._emit( payload)
            await self._broadcast_to_room(payload)
        elif etype == "response.output_item.added":
            self._register_call_item(event)
        elif etype == "response.function_call_arguments.delta":
            self._accumulate_call_arguments(event)
        elif etype in FUNCTION_CALL_DONE:
            await self._submit_call(event)
        elif etype == "response.done":
            await self._on_response_done(event)
        elif etype == "response.cancelled":
            await self._on_response_cancelled(event)
        elif etype == "error":
            error = event.get("error")
            message = str((error or {}).get("message") if isinstance(error, dict) else error or "Realtime provider error")
            logger.warning("Realtime error lesson=%s provider=%s message=%s", self.lesson_id, self.provider_name, message[:300])
            lower = message.lower()
            benign = (
                "cancellation failed: no active response found" in lower
                or ("no active response" in lower and "cancel" in lower)
                or "response is in progress" in lower
                or "another response" in lower and "in progress" in lower
            )
            if "response is in progress" in lower:
                # Provider already has an active response; don't storm-create more.
                self.response_create_pending = False
                self.response_create_pending_at = 0.0
            if not benign:
                await self._emit_error("tutor_error", message[:300], retryable=True)
        else:
            logger.debug("Realtime event lesson=%s provider=%s type=%s", self.lesson_id, self.provider_name, etype)

    async def _forward_audio(self, event: dict[str, Any]) -> None:
        delta = event.get("delta")
        if not isinstance(delta, str) or not delta:
            return
        self.audio_sequence += 1
        payload = {
            MSG_TYPE: MSG_AUDIO_DELTA,
            "data": delta,
            "sample_rate": self.settings.grok_live_output_sample_rate,
            "sequence": self.audio_sequence,
            "response_id": event.get("response_id") or self.active_response_id,
        }
        await self._emit( payload)
        await self._broadcast_to_room(payload)

    async def _forward_tutor_transcript(self, event: dict[str, Any], *, final: bool) -> None:
        response_id = str(event.get("response_id") or self.active_response_id or "")
        if final:
            text = str(event.get("transcript") or event.get("text") or "").strip()
            if not text:
                text = self.tutor_transcript_buffer.pop(response_id, "").strip()
            else:
                self.tutor_transcript_buffer.pop(response_id, None)
        else:
            delta = str(event.get("delta") or "")
            text = delta
            if text:
                self.tutor_transcript_buffer[response_id] = (
                    self.tutor_transcript_buffer.get(response_id, "") + text
                )
        if not text:
            return
        if final:
            self._last_tutor_text = text
            self._last_tutor_text_was_question = text.rstrip().endswith("?")
            if self._last_tutor_text_was_question and not self.lesson_finished:
                await _send_json(
                    self.websocket,
                    {
                        MSG_TYPE: MSG_MIC_UNLOCK,
                        "lesson_id": self.lesson_id,
                        "request_id": f"q_{uuid.uuid4().hex[:10]}",
                        "reason": "tutor_question",
                        "requires_answer": True,
                        # Same continuous Grok session: provider server_vad
                        # owns turn boundaries for the answer too.
                        "turn_detection": "server_vad",
                    },
                )
                self._schedule_student_wait_timeout()
        room_id = await self._ensure_room_id()
        entry = {
            "id": uuid.uuid4().hex,
            "session_id": self.lesson_id,
            "sequence": 0,
            "speaker": "tutor",
            "speaker_type": "tutor",
            "speaker_id": None,
            "speaker_name": "MingBai",
            "turn_id": None,
            "room_id": room_id,
            "text": text,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "ended_at": datetime.now(timezone.utc).isoformat(),
            "response_id": response_id or None,
            "is_final": final,
        }
        payload = {MSG_TYPE: MSG_TRANSCRIPT_ENTRY, "entry": entry}
        await self._emit( payload)
        await self._broadcast_to_room(payload)
        if final:
            await self._persist_transcript("tutor", text, speaker_meta=entry)

    async def _forward_student_transcript(self, event: dict[str, Any]) -> None:
        etype = str(event.get("type") or "")
        final = etype == "conversation.item.input_audio_transcription.completed"
        text = str(event.get("transcript") or event.get("text") or event.get("delta") or "").strip()
        if not text:
            return
        speaker_meta = dict(getattr(self, "active_room_speaker", None) or {})
        speaker_type = str(speaker_meta.get("speaker_type") or "host")
        speaker_name = str(speaker_meta.get("display_name") or self.student_display_name or "Student")
        speaker_id = str(speaker_meta.get("participant_id") or self.student_id or "")
        turn_id = str(speaker_meta.get("turn_id") or "")
        room_id = await self._ensure_room_id()
        provider_event_id = str(event.get("item_id") or event.get("event_id") or "")
        entry = {
            "id": uuid.uuid4().hex,
            "session_id": self.lesson_id,
            "sequence": 0,
            "speaker": "student",
            "speaker_type": speaker_type,
            "speaker_id": speaker_id,
            "speaker_name": speaker_name,
            "turn_id": turn_id or None,
            "provider_event_id": provider_event_id or None,
            "room_id": room_id,
            "text": text,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "ended_at": datetime.now(timezone.utc).isoformat(),
            "response_id": None,
            "is_final": final,
        }
        payload = {MSG_TYPE: MSG_TRANSCRIPT_ENTRY, "entry": entry}
        await self._emit( payload)
        await self._broadcast_to_room(payload)
        if final:
            self._last_tutor_text_was_question = False
            await self._persist_transcript("student", text, speaker_meta=entry)

    async def _persist_transcript(self, speaker: str, text: str, *, speaker_meta: dict[str, Any] | None = None) -> None:
        try:
            now = datetime.now(timezone.utc)
            async with session_scope() as db:
                metadata = None
                if speaker_meta:
                    metadata = {
                        "speaker_type": speaker_meta.get("speaker_type"),
                        "speaker_id": speaker_meta.get("speaker_id"),
                        "speaker_name": speaker_meta.get("speaker_name"),
                        "turn_id": speaker_meta.get("turn_id"),
                        "room_id": speaker_meta.get("room_id"),
                    }
                await append_transcript_entry(
                    db, self.lesson_id, speaker, text, started_at=now, ended_at=now, metadata=metadata
                )
        except Exception:  # pragma: no cover - transcripts never block audio
            logger.warning("transcript persist failed lesson=%s", self.lesson_id, exc_info=True)

    async def _on_speech_started(self, event: dict[str, Any]) -> None:
        # Provider VAD can false-trigger on noise. Confirm its
        # detection against the gated signal level before treating it as a
        # real interruption: a cough, fan or keyboard click must not cancel
        # the tutor mid-explanation.
        threshold = self._noise_gate.threshold
        response_id = self.active_response_id
        interrupt = bool(response_id)
        # Barge-in while tutor is speaking requires clearly audible speech so
        # speaker echo / background noise does not cut the tutor off.
        required = threshold * 1.35 if interrupt else threshold
        if not self._student_turn_open and self._recent_level < required:
            logger.info(
                "ignored low-energy speech_started lesson=%s level=%.1f required=%.1f "
                "threshold=%.1f floor=%.1f interrupt_candidate=%s",
                self.lesson_id,
                self._recent_level,
                required,
                threshold,
                self._noise_gate.floor,
                interrupt,
            )
            return
        self._student_turn_open = True
        logger.info(
            "accepted speech_started lesson=%s level=%.1f required=%.1f threshold=%.1f "
            "floor=%.1f interrupt=%s response_id=%s",
            self.lesson_id,
            self._recent_level,
            required,
            threshold,
            self._noise_gate.floor,
            interrupt,
            response_id,
        )
        await self._emit(
            {
                MSG_TYPE: MSG_USER_SPEECH_STARTED,
                "source": self.provider_name,
                "response_id": response_id,
                "interrupt": interrupt,
                "item_id": event.get("item_id"),
            },
        )
        if interrupt:
            await self._interrupt(reason="student_speech", response_id=response_id)

    async def _interrupt(
        self, *, reason: str, response_id: str | None = None
    ) -> None:
        rid = response_id or self.active_response_id
        if rid:
            self.interrupted_responses.add(rid)
        logger.info(
            "interrupting tutor lesson=%s reason=%s response_id=%s level=%.1f threshold=%.1f turn_open=%s",
            self.lesson_id,
            reason,
            rid,
            self._recent_level,
            self._noise_gate.threshold,
            self._student_turn_open,
        )
        await self._emit(
            {
                MSG_TYPE: MSG_AUDIO_TRUNCATED,
                "response_id": rid,
                "reason": reason,
            },
        )
        # Only ask the provider to cancel when there is/was an active response.
        # Cancelling with no active response produces a benign provider error that
        # should not surface to the client as a scary failure.
        if self.realtime is not None and (rid or self.active_response_id):
            await self.realtime.cancel_response()
        elif reason == "manual_barge_in":
            # No active tutor response: nothing to cancel; keep session smooth.
            pass

    def _register_call_item(self, event: dict[str, Any]) -> None:
        item = event.get("item")
        if not isinstance(item, Mapping) or item.get("type") != "function_call":
            return
        call_id = str(item.get("call_id") or item.get("id") or "")
        item_id = str(item.get("id") or call_id)
        name = str(item.get("name") or "")
        if not call_id:
            return
        call = self.calls.get(call_id) or _ToolCall(call_id=call_id, name=name, item_id=item_id)
        call.name = name or call.name
        call.item_id = item_id
        call.response_id = str(event.get("response_id") or self.active_response_id or "")
        self.calls[call_id] = call
        self.calls_by_item[item_id] = call_id
        self.response_calls.setdefault(call.response_id, set()).add(call_id)

    def _accumulate_call_arguments(self, event: dict[str, Any]) -> None:
        call_id = str(event.get("call_id") or "")
        if not call_id:
            item_id = str(event.get("item_id") or "")
            call_id = self.calls_by_item.get(item_id, "")
        call = self.calls.get(call_id)
        if call is None:
            return
        call.arguments += str(event.get("delta") or "")

    async def _submit_call(self, event: dict[str, Any]) -> None:
        call_id = str(event.get("call_id") or "")
        if not call_id:
            item_id = str(event.get("item_id") or "")
            call_id = self.calls_by_item.get(item_id, "")
        call = self.calls.get(call_id)
        if call is None:
            call = _ToolCall(
                call_id=call_id,
                name=str(event.get("name") or ""),
                response_id=str(event.get("response_id") or self.active_response_id or ""),
            )
            self.calls[call_id] = call
        if event.get("name"):
            call.name = str(event["name"])
        if event.get("arguments"):
            call.arguments = str(event["arguments"])
        if not call.response_id:
            call.response_id = str(event.get("response_id") or self.active_response_id or "")
        self.response_calls.setdefault(call.response_id, set()).add(call_id)
        if call.task is not None:
            # A replayed event must never execute the tool twice, but the
            # cached result can be re-sent if the first delivery may have been
            # lost. No second continuation is requested.
            if (
                call.task.done()
                and call.call_id in self.tool_results
                and self.realtime is not None
                and self.realtime.is_connected
            ):
                try:
                    await self.realtime.send_tool_output(
                        call.call_id,
                        self.tool_results[call.call_id],
                        request_continuation=False,
                    )
                except Exception:  # pragma: no cover
                    logger.debug("cached tool output resend failed", exc_info=True)
            return
        call.task = asyncio.create_task(self._run_tool(call), name=f"tool-{call_id}")
        self.tool_tasks.add(call.task)
        call.task.add_done_callback(self.tool_tasks.discard)

    async def _run_tool(self, call: _ToolCall) -> None:
        if self.exclusion_rect is not None:
            layout.current_exclusion_rect.set(self.exclusion_rect)
        from app.teaching_profiles import registry as teaching_registry

        if self.teaching_profile is not None:
            teaching_registry.current_teaching_profile.set(self.teaching_profile)
        if self.layout_viewport is not None:
            layout.current_layout_profile.set(
                layout.LayoutProfile.from_viewport(*self.layout_viewport)
            )
        if self.measured_bounds:
            layout.current_measured_bounds.set(
                {
                    key: layout.Rect(value[0], value[1], value[2], value[3])
                    for key, value in self.measured_bounds.items()
                }
            )
        output = self.tool_results.get(call.call_id)
        if output is None:
            try:
                async with session_scope() as db:
                    result = await self._tools().execute(
                        db,
                        self.lesson_id,
                        call.name,
                        call.arguments,
                        call_id=call.call_id,
                        source=("qwen_realtime" if self.provider_name == "qwen" else "grok_tool"),
                        student_id=self.student_id,
                        billing_session_id=self.billing_session_id,
                    )
            except Exception:
                logger.exception("tool execution failed lesson=%s call=%s", self.lesson_id, call.call_id)
                result = {
                    "ok": False,
                    "error": "internal_error",
                    "message": "the board operation could not be completed",
                    "retryable": False,
                }
            output = json.dumps(result)[:MAX_TOOL_RESULT_CHARS]
            self.tool_results[call.call_id] = output
            # Bounded idempotency cache: a long lesson keeps recent calls only.
            while len(self.tool_results) > 256:
                oldest = next(iter(self.tool_results))
                self.tool_results.pop(oldest, None)
        realtime = self.realtime
        if realtime is not None and realtime.is_connected:
            try:
                await realtime.send_tool_output(call.call_id, output, request_continuation=False)
            except Exception:  # pragma: no cover - reconnect handles it
                logger.warning("tool output delivery failed lesson=%s", self.lesson_id, exc_info=True)
        self.completed_calls.add(call.call_id)
        await self._maybe_continue(call.response_id)

    async def _run_detached_draw(self, call: _ToolCall) -> None:
        """Generate an illustration after the tutor has already moved on."""
        try:
            async with session_scope() as db:
                await self._tools().execute(
                    db,
                    self.lesson_id,
                    call.name,
                    call.arguments,
                    call_id=call.call_id,
                    source=("qwen_realtime" if self.provider_name == "qwen" else "grok_tool"),
                    student_id=self.student_id,
                    billing_session_id=self.billing_session_id,
                )
        except Exception:  # pragma: no cover - board failure is reported transiently
            logger.exception(
                "detached draw failed lesson=%s call=%s", self.lesson_id, call.call_id
            )

    async def _request_realtime_response(self, *, reason: str = "") -> bool:
        realtime = self.realtime or self.grok
        if realtime is None or not realtime.is_connected:
            return False
        now = time.monotonic()
        if self.active_response_id:
            logger.info(
                "skip response.create lesson=%s reason=%s active_response=%s",
                self.lesson_id, reason, self.active_response_id,
            )
            return False
        if self.response_create_pending and (now - self.response_create_pending_at) < 8.0:
            logger.info(
                "skip response.create lesson=%s reason=%s pending_for=%.1fs",
                self.lesson_id, reason, now - self.response_create_pending_at,
            )
            return False
        self.response_create_pending = True
        self.response_create_pending_at = now
        await realtime.request_response()
        return True

    async def _maybe_continue(self, response_id: str) -> None:
        if not response_id or response_id in self.continuation_sent:
            return
        if response_id in self.interrupted_responses:
            return
        call_ids = self.response_calls.get(response_id, set())
        if not call_ids:
            return
        if any(call_id not in self.completed_calls for call_id in call_ids):
            return
        realtime = self.realtime or self.grok
        if realtime is None or not realtime.is_connected:
            return
        # If a response is still active, wait for response.done/cancelled to retry.
        if self.active_response_id:
            logger.info(
                "defer continuation lesson=%s response_id=%s active_response=%s",
                self.lesson_id, response_id, self.active_response_id,
            )
            return
        for attempt in range(3):
            try:
                created = await self._request_realtime_response(reason=f"continue:{response_id}")
                if created:
                    self.continuation_sent.add(response_id)
                    self._schedule_continuation_watchdog(response_id)
                return
            except Exception:  # pragma: no cover - reconnect/retry path
                if attempt == 2:
                    logger.warning(
                        "continuation request failed lesson=%s", self.lesson_id,
                        exc_info=True,
                    )
                    return
                await asyncio.sleep(0.3 * (attempt + 1))

    async def _maybe_keep_teaching(self, response_id: str) -> None:
        if not response_id or self.closed.is_set() or self.lesson_finished:
            return
        if response_id in self.interrupted_responses:
            return
        if self._last_tutor_text_was_question:
            return
        if self._student_turn_open or self.active_response_id:
            return
        # Only continue after an actual tutor utterance (avoid empty-response loops).
        if not (self._last_tutor_text or "").strip():
            return
        key = f"teach:{response_id}"
        if key in self.continuation_watchdogs:
            return
        task = asyncio.create_task(self._keep_teaching_watchdog(response_id), name=f"teach-watchdog-{response_id}")
        self.continuation_watchdogs[key] = task
        task.add_done_callback(lambda _t, k=key: self.continuation_watchdogs.pop(k, None))

    def _cancel_student_wait_timeout(self) -> None:
        task = self._student_wait_task
        self._student_wait_task = None
        if task is not None and not task.done():
            task.cancel()

    def _schedule_student_wait_timeout(self, seconds: float = 10.0) -> None:
        self._cancel_student_wait_timeout()
        async def _wait() -> None:
            try:
                await asyncio.sleep(seconds)
                if self.closed.is_set() or self.lesson_finished:
                    return
                if self._student_turn_open or self.active_response_id is not None:
                    return
                if not self._last_tutor_text_was_question:
                    return
                self._last_tutor_text_was_question = False
                logger.info("student wait timeout lesson=%s - continuing", self.lesson_id)
                await _send_json(
                    self.websocket,
                    {
                        MSG_TYPE: MSG_MIC_LOCK,
                        "lesson_id": self.lesson_id,
                        "reason": "student_timeout",
                    },
                )
                await self._request_realtime_response(reason="student_wait_timeout")
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.debug("student wait timeout failed", exc_info=True)
        self._student_wait_task = asyncio.create_task(_wait(), name=f"student-wait-{self.lesson_id}")

    async def _keep_teaching_watchdog(self, response_id: str) -> None:
        try:
            await asyncio.sleep(TEACHING_CONTINUE_SECONDS)
            if self.closed.is_set() or self.lesson_finished:
                return
            if self.active_response_id is not None or self._student_turn_open:
                return
            if self._last_tutor_text_was_question:
                return
            realtime = self.realtime
            if realtime is None or not realtime.is_connected:
                return
            logger.info("teaching watchdog nudging lesson=%s after response=%s", self.lesson_id, response_id)
            # Do NOT inject a fake user text here: Qwen realtime treats it as
            # student speech and may read/answer it aloud. Just request a
            # continuation response.
            await self._request_realtime_response(reason=f"teach:{response_id}")
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("teaching watchdog failed", exc_info=True)

    def _schedule_continuation_watchdog(self, response_id: str) -> None:
        if response_id in self.continuation_watchdogs:
            return
        task = asyncio.create_task(
            self._continuation_watchdog(response_id),
            name=f"continue-watchdog-{response_id}",
        )
        self.continuation_watchdogs[response_id] = task
        task.add_done_callback(
            lambda _task, rid=response_id: self.continuation_watchdogs.pop(rid, None)
        )

    async def _continuation_watchdog(self, response_id: str) -> None:
        """If a tool continuation produced neither speech nor a new response,
        nudge the tutor once instead of leaving the student in silence."""
        try:
            await asyncio.sleep(CONTINUATION_WATCHDOG_SECONDS)
            if self.closed.is_set() or self.lesson_finished:
                return
            if self.active_response_id is not None:
                return
            if self._student_turn_open:
                return
            if self._last_tutor_text_was_question:
                return
            realtime = self.realtime
            if realtime is None or not realtime.is_connected:
                return
            logger.info("continuation watchdog nudging lesson=%s", self.lesson_id)
            # Do NOT inject a fake user text here: realtime models may treat it
            # as student speech and repeat/answer it aloud. Just request a
            # continuation response.
            await self._request_realtime_response(reason=f"watchdog:{response_id}")
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - watchdog must never crash
            logger.debug("continuation watchdog failed", exc_info=True)

    async def _on_response_done(self, event: dict[str, Any]) -> None:
        response = event.get("response")
        response_id = str(
            (response or {}).get("id") if isinstance(response, Mapping) else ""
        ) or str(event.get("response_id") or self.active_response_id or "")
        # Authoritative output manifest fallback: if the provider only reports
        # function calls at response.done, execute them now (idempotent).
        if isinstance(response, Mapping):
            for item in response.get("output") or []:
                if not isinstance(item, Mapping) or item.get("type") != "function_call":
                    continue
                call_id = str(item.get("call_id") or item.get("id") or "")
                if not call_id:
                    continue
                await self._submit_call(
                    {
                        "call_id": call_id,
                        "item_id": item.get("id"),
                        "name": item.get("name"),
                        "arguments": item.get("arguments"),
                        "response_id": response_id,
                    }
                )
        await self._count_usage(event, response_id)
        done_payload = {MSG_TYPE: MSG_AUDIO_DONE, "response_id": response_id}
        state_payload = {MSG_TYPE: MSG_TEACHER_STATE, "speaking": False, "listening": True, "thinking": False}
        await self._emit( done_payload)
        await self._broadcast_to_room(done_payload)
        await self._emit( state_payload)
        await self._broadcast_to_room(state_payload)
        if response_id == self.active_response_id or not self.active_response_id:
            self.active_response_id = None if response_id == self.active_response_id or not response_id else self.active_response_id
        if not self.active_response_id:
            self.response_create_pending = False
            self.response_create_pending_at = 0.0
        # A response whose tools were all settled may still need one
        # continuation (tool results were sent after response.done).
        if response_id and response_id in self.response_calls:
            await self._maybe_continue(response_id)
        else:
            # Keep teaching: if the tutor finished speaking normally (no tool
            # continuation pending) but did not ask a question, prompt it to
            # continue so the lesson doesn't stall in silence.
            await self._maybe_keep_teaching(response_id)

    async def _on_response_cancelled(self, event: dict[str, Any]) -> None:
        response_id = str(event.get("response_id") or self.active_response_id or "")
        if response_id:
            self.interrupted_responses.add(response_id)
        if response_id == self.active_response_id:
            self.active_response_id = None
        self.response_create_pending = False
        self.response_create_pending_at = 0.0
        payload = {MSG_TYPE: MSG_AUDIO_TRUNCATED, "response_id": response_id, "reason": "cancelled"}
        await self._emit( payload)
        await self._broadcast_to_room(payload)

    # -- board tools -------------------------------------------------------
    def _tools(self) -> BoardTools:
        if self.tools is None:
            self.tools = BoardTools(self.hub.board)
        return self.tools

    # -- usage + billing ---------------------------------------------------
    async def _count_usage(self, event: dict[str, Any], response_id: str) -> None:
        if response_id:
            if response_id in self.usage_response_ids:
                return
            self.usage_response_ids.add(response_id)
            if len(self.usage_response_ids) > 512:
                self.usage_response_ids = set(list(self.usage_response_ids)[-256:])
        response = event.get("response")
        usage = response.get("usage") if isinstance(response, Mapping) else None
        if not isinstance(usage, Mapping):
            usage = event.get("usage")
        if not isinstance(usage, Mapping):
            await self._flush_session_stats()
            return
        def _opt_int(value: Any) -> int | None:
            if value is None or isinstance(value, bool):
                return None
            try:
                return max(0, int(value))
            except Exception:
                return None

        input_tokens = _opt_int(usage.get("input_tokens"))
        output_tokens = _opt_int(usage.get("output_tokens"))
        total_tokens = _opt_int(usage.get("total_tokens"))
        if total_tokens is None and input_tokens is not None and output_tokens is not None:
            total_tokens = input_tokens + output_tokens
        input_details = usage.get("input_tokens_details") if isinstance(usage.get("input_tokens_details"), Mapping) else {}
        output_details = usage.get("output_tokens_details") if isinstance(usage.get("output_tokens_details"), Mapping) else {}
        input_text_tokens = _opt_int((input_details or {}).get("text_tokens"))
        input_audio_tokens = _opt_int((input_details or {}).get("audio_tokens"))
        output_text_tokens = _opt_int((output_details or {}).get("text_tokens"))
        output_audio_tokens = _opt_int((output_details or {}).get("audio_tokens"))
        if input_tokens is not None:
            self.usage_input_tokens += input_tokens
            self.usage_content_tokens += max(0, input_tokens - self.prev_usage_input_tokens)
            self.prev_usage_input_tokens = input_tokens
        if output_tokens is not None:
            self.usage_output_tokens += output_tokens
            self.usage_content_tokens += output_tokens
        if total_tokens is not None:
            self.usage_total_tokens += total_tokens
        if input_text_tokens is not None:
            self.usage_input_text_tokens += input_text_tokens
        if input_audio_tokens is not None:
            self.usage_input_audio_tokens += input_audio_tokens
        if output_text_tokens is not None:
            self.usage_output_text_tokens += output_text_tokens
        if output_audio_tokens is not None:
            self.usage_output_audio_tokens += output_audio_tokens
        logger.info(
            "realtime usage lesson=%s provider=%s model=%s response_id=%s input_tokens=%s output_tokens=%s total_tokens=%s input_text=%s input_audio=%s output_text=%s output_audio=%s",
            self.lesson_id,
            self.provider_name,
            self.provider_model,
            response_id,
            input_tokens,
            output_tokens,
            total_tokens,
            input_text_tokens,
            input_audio_tokens,
            output_text_tokens,
            output_audio_tokens,
        )
        try:
            async with session_scope() as db:
                if self.provider_name == "qwen":
                    await billing_usage.record_qwen_realtime_usage(
                        db,
                        student_id=self.student_id,
                        lesson_id=self.lesson_id,
                        session_id=self.billing_session_id,
                        model=self.provider_model or self.settings.effective_qwen_realtime_model,
                        usage=dict(usage),
                        elapsed_seconds=0,
                        settings=self.settings,
                        request_id=response_id or None,
                    )
                else:
                    await billing_usage.record_grok_usage(
                        db,
                        student_id=self.student_id,
                        lesson_id=self.lesson_id,
                        session_id=self.billing_session_id,
                        model=self.provider_model or self.settings.grok_live_model,
                        usage=dict(usage),
                        elapsed_seconds=0,
                        settings=self.settings,
                        request_id=response_id or None,
                    )
        except Exception:  # pragma: no cover - cost tracking must not break voice
            logger.warning("realtime usage record failed lesson=%s provider=%s", self.lesson_id, self.provider_name, exc_info=True)
        await self._flush_session_stats()

    async def _flush_session_stats(self) -> None:
        now = time.monotonic()
        delta_seconds = max(0, int(now - self.stats_last_flush_at))
        delta_input = self.usage_input_tokens
        delta_output = self.usage_output_tokens
        delta_total = self.usage_total_tokens
        delta_input_text = self.usage_input_text_tokens
        delta_input_audio = self.usage_input_audio_tokens
        delta_output_text = self.usage_output_text_tokens
        delta_output_audio = self.usage_output_audio_tokens
        delta_content = self.usage_content_tokens
        if not (delta_seconds or delta_input or delta_output or delta_content or delta_total):
            return
        try:
            async with session_scope() as db:
                values: dict[str, Any] = {
                    "input_tokens": Lesson.input_tokens + delta_input,
                    "output_tokens": Lesson.output_tokens + delta_output,
                    "live_seconds": Lesson.live_seconds + delta_seconds,
                    "content_tokens": Lesson.content_tokens + delta_content,
                }
                if hasattr(Lesson, "total_tokens"):
                    values["total_tokens"] = Lesson.total_tokens + delta_total
                if hasattr(Lesson, "input_text_tokens"):
                    values["input_text_tokens"] = Lesson.input_text_tokens + delta_input_text
                if hasattr(Lesson, "input_audio_tokens"):
                    values["input_audio_tokens"] = Lesson.input_audio_tokens + delta_input_audio
                if hasattr(Lesson, "output_text_tokens"):
                    values["output_text_tokens"] = Lesson.output_text_tokens + delta_output_text
                if hasattr(Lesson, "output_audio_tokens"):
                    values["output_audio_tokens"] = Lesson.output_audio_tokens + delta_output_audio
                result = await db.execute(
                    sa_update(Lesson)
                    .where(Lesson.id == self.lesson_id)
                    .values(**values)
                )
            if result.rowcount == 1:
                self.usage_input_tokens -= delta_input
                self.usage_output_tokens -= delta_output
                self.usage_total_tokens -= delta_total
                self.usage_input_text_tokens -= delta_input_text
                self.usage_input_audio_tokens -= delta_input_audio
                self.usage_output_text_tokens -= delta_output_text
                self.usage_output_audio_tokens -= delta_output_audio
                self.usage_content_tokens -= delta_content
                self.stats_last_flush_at += delta_seconds
        except Exception:  # pragma: no cover - stats are best effort
            logger.warning("session stats flush failed lesson=%s", self.lesson_id, exc_info=True)

    def _billing_payload(
        self,
        msg_type: str,
        *,
        remaining_seconds: int,
        warn_seconds: int | None = None,
        exhausted: bool = False,
        reason: str = engine.REASON_OK,
        subscription_seconds: int = 0,
        prepaid_seconds: int = 0,
    ) -> dict[str, Any]:
        return {
            MSG_TYPE: msg_type,
            "lesson_id": self.lesson_id,
            "remaining_seconds": max(0, int(remaining_seconds)),
            "remaining_minutes": max(0, int(remaining_seconds)) // 60,
            "warn_seconds": warn_seconds,
            "exhausted": bool(exhausted),
            "reason": reason,
            "subscription_seconds": max(0, int(subscription_seconds)),
            "prepaid_seconds": max(0, int(prepaid_seconds)),
        }

    async def _preflight_billing(self) -> bool:
        """Refuse a paid session before opening Grok when no time is left."""
        async with session_scope() as db:
            check = await engine.preflight(db, self.student_id, self.settings)
            summary = await wallet.wallet_summary(db, self.student_id)
        self.billing_remaining_seconds = check.remaining_seconds
        if check.allowed:
            return True
        await self._emit(
            self._billing_payload(
                MSG_BILLING_EXHAUSTED,
                remaining_seconds=summary.total_seconds,
                exhausted=True,
                reason=check.reason,
                subscription_seconds=summary.subscription_seconds,
                prepaid_seconds=summary.prepaid_seconds,
            ),
        )
        await self._close_websocket(code=CLOSE_BILLING_EXHAUSTED, reason=check.reason)
        return False

    async def _start_billing(self) -> bool:
        """Begin the billable session now that Grok is established."""
        async with session_scope() as db:
            start = await engine.begin_session(
                db,
                student_id=self.student_id,
                lesson_id=self.lesson_id,
                lease_id=self.lease_id,
                settings=self.settings,
                model=self.settings.grok_live_model,
            )
            summary = await wallet.wallet_summary(db, self.student_id)
        self.billing_session_id = start.session_id
        self.billing_billable = start.billable
        self.billing_remaining_seconds = start.remaining_seconds
        if not start.allowed:
            await self._emit(
                self._billing_payload(
                    MSG_BILLING_EXHAUSTED,
                    remaining_seconds=start.remaining_seconds,
                    exhausted=True,
                    reason=start.reason,
                    subscription_seconds=summary.subscription_seconds,
                    prepaid_seconds=summary.prepaid_seconds,
                ),
            )
            await self._close_websocket(code=CLOSE_BILLING_EXHAUSTED, reason=start.reason)
            return False
        await self._emit(
            self._billing_payload(
                MSG_BILLING_TICK,
                remaining_seconds=start.remaining_seconds,
                subscription_seconds=summary.subscription_seconds,
                prepaid_seconds=summary.prepaid_seconds,
            ),
        )
        return True

    async def _billing_loop(self) -> None:
        """Debit actual active seconds on the server clock."""
        interval = max(1, int(self.settings.billing_tick_seconds))
        try:
            while not self.closed.is_set():
                await asyncio.sleep(interval)
                if self.closed.is_set():
                    return
                session_id = self.billing_session_id
                if session_id is None:
                    return
                async with session_scope() as db:
                    tick = await engine.tick_session(db, session_id, self.settings)
                    summary = await wallet.wallet_summary(db, self.student_id)
                self.billing_remaining_seconds = tick.remaining_seconds
                await _send_json(
                    self.websocket,
                    self._billing_payload(
                        MSG_BILLING_TICK,
                        remaining_seconds=tick.remaining_seconds,
                        warn_seconds=tick.warn_seconds,
                        exhausted=tick.exhausted,
                        subscription_seconds=summary.subscription_seconds,
                        prepaid_seconds=summary.prepaid_seconds,
                    ),
                )
                if tick.warn_seconds is not None and tick.warn_seconds <= 60:
                    await self._ask_tutor_to_wrap_up(tick.warn_seconds)
                if tick.exhausted:
                    await self._wind_down_for_balance()
                    return
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - billing fault must not crash the socket
            logger.warning("billing loop failed lesson=%s", self.lesson_id, exc_info=True)

    async def _ask_tutor_to_wrap_up(self, warn_seconds: int) -> None:
        realtime = self.realtime or self.grok
        if realtime is None or not realtime.is_connected:
            return
        minutes = max(1, int(warn_seconds) // 60)
        try:
            await realtime.send_text(
                f"System note: the student has about {minutes} minute(s) of tutoring "
                "time left. Finish the current idea and wrap up gracefully; do not "
                "start a long new topic."
            )
            await self._request_realtime_response(reason="billing_wrap_up")
        except Exception:  # pragma: no cover - best effort
            logger.debug("wrap-up prompt failed", exc_info=True)

    async def _wind_down_for_balance(self) -> None:
        """Stop the billable session, keep the lesson resumable after purchase."""
        if self.billing_exhausted_sent:
            return
        self.billing_exhausted_sent = True
        await self._end_billing_session(reason=engine.REASON_EXHAUSTED)
        try:
            async with session_scope() as db:
                lesson = await db.get(Lesson, self.lesson_id)
                if lesson is not None and lesson.status not in {"completed", "abandoned"}:
                    # Paused (not completed): the student can buy more time and
                    # reconnect to the same board/history.
                    lesson.status = "paused"
                    lesson.last_activity_at = datetime.now(timezone.utc)
        except Exception:  # pragma: no cover
            logger.warning("could not pause lesson on balance exhaustion", exc_info=True)
        await self._emit(
            self._billing_payload(
                MSG_BILLING_EXHAUSTED,
                remaining_seconds=0,
                exhausted=True,
                reason=engine.REASON_EXHAUSTED,
            ),
        )
        try:
            await self._close_websocket(
                code=CLOSE_BILLING_EXHAUSTED, reason=engine.REASON_EXHAUSTED
            )
        except Exception:  # pragma: no cover
            pass

    async def _set_billing_paused(self, paused: bool) -> None:
        """Explicit pause policy: paused time is never billed."""
        session_id = self.billing_session_id
        if session_id is None:
            return
        async with session_scope() as db:
            if paused:
                await engine.pause_session(db, session_id)
            else:
                await engine.resume_session(db, session_id)
        self.billing_paused = bool(paused)
        await self._emit(
            self._billing_payload(
                MSG_BILLING_TICK,
                remaining_seconds=self.billing_remaining_seconds,
                reason="paused" if paused else "resumed",
            ),
        )

    async def _end_billing_session(self, *, reason: str) -> None:
        session_id = self.billing_session_id
        self.billing_session_id = None
        if session_id is None:
            return
        try:
            async with session_scope() as db:
                await engine.end_session(db, session_id, self.settings, reason=reason)
        except Exception:  # pragma: no cover - settlement is retried by reconciliation
            logger.warning(
                "billing session end failed lesson=%s session=%s",
                self.lesson_id, session_id, exc_info=True,
            )

    # -- lifecycle ---------------------------------------------------------
    async def _end_lesson(self, reason: str) -> None:
        if self.lesson_finished:
            return
        self.lesson_finished = True
        if self.billing_task is not None:
            self.billing_task.cancel()
            self.billing_task = None
        # Settle the final seconds now: a client that keeps the socket open
        # after session.ended must not keep accruing billable time.
        await self._end_billing_session(reason="lesson_ended")
        await self._flush_session_stats()
        try:
            async with session_scope() as db:
                lesson = await db.get(Lesson, self.lesson_id)
                if lesson is None:
                    return
                await graph_service.finish_lesson(db, self.lesson_id, reason)
                detail = _detail_dict(await lessons_service.build_lesson_detail(db, lesson))
                board_envelope = _jsonable(
                    await get_board_snapshot(db, lesson, include_events=True)
                )
            payload = {
                MSG_TYPE: MSG_SESSION_ENDED,
                "reason": reason,
                "needs_notes_prompt": True,
                "lesson": detail,
                "board": board_envelope,
            }
            await self._emit( payload)
            await self._broadcast_to_room(payload)
        except Exception:  # pragma: no cover
            logger.exception("end lesson failed lesson=%s", self.lesson_id)
            await self._emit_error("internal_error", "could not end lesson")

    async def _teardown(self) -> None:
        self.closed.set()
        try:
            room_id = await self._ensure_room_id()
            if room_id:
                lease = await self.hub.current_speaking_lease_async(room_id)
                if lease is not None and lease.participant_id == self.student_id and lease.connection_id == f"lesson:{self.lease_id}":
                    await self.hub.release_speaking(room_id=room_id, participant_id=self.student_id, lease_id=lease.lease_id)
        except Exception:
            pass
        await self._flush_session_stats()
        if self.billing_task is not None:
            self.billing_task.cancel()
            self.billing_task = None
        await self._end_billing_session(reason="disconnected")
        task = self.realtime_task or self.realtime_task
        if task is not None:
            task.cancel()
        self.realtime_task = None
        self.grok_task = None
        for task in list(self.continuation_watchdogs.values()):
            task.cancel()
        self.continuation_watchdogs.clear()
        for task in list(self.tool_tasks):
            # Committed board content is never rolled back; the tasks simply
            # finish on their own. We do not cancel them here.
            task.add_done_callback(lambda _t: None)
        if self.realtime is not None:
            try:
                await self.realtime.close()
            except Exception:  # pragma: no cover
                logger.debug("Grok close failed", exc_info=True)
        await self._emit(
            {MSG_TYPE: MSG_MIC_LOCK, "lesson_id": self.lesson_id, "request_id": "grok-live", "reason": "disconnected"},
        )
        async with self.hub.lock:
            if self.hub.sockets.get(self.lesson_id) is self:
                self.hub.sockets.pop(self.lesson_id, None)
        try:
            if self.websocket is not None and self.websocket.client_state == WebSocketState.CONNECTED:
                await self._close_websocket()
        except Exception:  # pragma: no cover
            pass

    async def _broadcast_to_room(self, payload: dict[str, Any]) -> None:
        # Room-owned session: primary broadcast already handled by _emit().
        # Keep as compat no-op to avoid duplicate sends.
        return

    async def _notify_room_lesson_active(self, context) -> None:
        """Tell connected room participants the host lesson is live so waiting UIs can open."""
        try:
            room_id = await self.hub.room_id_for_lesson(self.lesson_id)
            if not room_id:
                return
            lesson = getattr(context, "lesson", None)
            status = str(getattr(lesson, "status", None) or "active")
            payload = {
                MSG_TYPE: MSG_LESSON_STATE,
                "lesson": {
                    "id": self.lesson_id,
                    "status": "active" if status in {"live", "active"} else status,
                    "topic": getattr(lesson, "topic", None),
                    "title": getattr(lesson, "topic", None),
                },
            }
            await self.hub.broadcast_room_event(room_id, payload)
            # Also send a room.state-style refresh so participants update status/banner.
            room_status = "live"
            pcount = 0
            try:
                from sqlalchemy import func as _func, select as _select
                from app.db.models import Room as _Room, RoomMember as _RoomMember
                from app.db.constants import RoomMemberStatus as _RMS
                async with session_scope() as db:
                    room = await db.get(_Room, room_id)
                    room_status = str(getattr(room, "status", None) or "live")
                    pcount = int((await db.execute(_select(_func.count(_RoomMember.id)).where(_RoomMember.room_id == room_id, _RoomMember.status.in_([_RMS.JOINED, _RMS.ONLINE, _RMS.OFFLINE])))).scalar_one() or 0)
            except Exception:
                pass
            await self.hub.broadcast_room_event(room_id, {
                "type": "room.state",
                "room_id": room_id,
                "room_status": room_status,
                "lesson_id": self.lesson_id,
                "participant_count": pcount,
                "lesson_state": {
                    "id": self.lesson_id,
                    "status": "active",
                    "topic": getattr(lesson, "topic", None),
                    "title": getattr(lesson, "topic", None),
                },
            })
            logger.info("room lesson-active notified lesson=%s room=%s", self.lesson_id, room_id)
        except Exception:
            logger.warning("room lesson-active notify failed lesson=%s", self.lesson_id, exc_info=True)

    async def notify_participant_event(self, *, name: str, event: str) -> None:
        """Inject a room participant event into the live tutor context."""
        if self.closed.is_set() or not self.realtime or not self.realtime.is_connected:
            return
        safe_name = str(name or "A participant").strip()[:80] or "A participant"
        safe_event = "joined" if event == "joined" else "left"
        text = (
            f"[Room update] {safe_name} {safe_event} the class. "
            "Acknowledge briefly when natural and continue teaching from the current board state."
        )
        try:
            await self.realtime.send_text(text, role="user")
        except Exception:
            logger.debug("failed to notify participant event lesson=%s", self.lesson_id, exc_info=True)

    async def ingest_room_audio(self, pcm_bytes: bytes) -> bool:
        if self.closed.is_set() or self.realtime is None or not self.realtime.is_connected:
            return False
        try:
            await self.realtime.append_audio(pcm_bytes)
            return True
        except Exception:
            logger.debug("room audio ingest failed lesson=%s", self.lesson_id, exc_info=True)
            return False

    async def note_room_speaker(self, *, participant_id: str, display_name: str, turn_id: str) -> None:
        speaker_type = "host" if participant_id == self.student_id else "participant"
        self.active_room_speaker = {
            "participant_id": participant_id,
            "display_name": display_name,
            "turn_id": turn_id,
            "speaker_type": speaker_type,
        }
        if turn_id and getattr(self, '_announced_speaker_turn_id', None) != turn_id:
            self._announced_speaker_turn_id = turn_id
            if self.realtime is not None and self.realtime.is_connected:
                try:
                    await self.realtime.send_text(
                        f"[Classroom speaker turn] The current speaker is {display_name} ({speaker_type}, participant_id={participant_id}). "
                        f"Address {display_name} by name when replying to this turn. Do not confuse them with other participants.",
                        role="user",
                    )
                except Exception:
                    logger.debug("speaker context inject failed lesson=%s", self.lesson_id, exc_info=True)

    # -- publisher interface ----------------------------------------------
    async def send_board_event(self, event: dict[str, Any]) -> None:
        await self._emit( {MSG_TYPE: MSG_BOARD_EVENT, "event": event})

    async def send_board_snapshot(self, envelope: dict[str, Any]) -> None:
        await self._emit( {MSG_TYPE: MSG_BOARD_SNAPSHOT, "board": envelope}
        )

    async def send_lesson_state(self, state: dict[str, Any]) -> None:
        await self._emit( {MSG_TYPE: MSG_LESSON_STATE, "lesson": state})


@dataclass
class SpeakingLease:
    room_id: str
    participant_id: str
    display_name: str
    connection_id: str
    turn_id: str
    lease_id: str
    acquired_at: datetime
    expires_at: datetime


class LessonVoiceHub:
    """Process-wide registry of live lesson sockets + board publish sink.

    Speaking leases are in-memory only (single-process). Multi-worker deployments
    would need shared coordination (DB/Redis) to enforce a single active speaker
    across workers.
    """

    def __init__(self) -> None:
        self.sockets: dict[str, LessonVoiceSession] = {}
        self.voice_sockets: dict[str, Any] = {}
        # room_id -> connection_id -> RoomParticipantSession
        self.room_participants: dict[str, dict[str, Any]] = {}
        self.lesson_room_cache: dict[str, str | None] = {}
        self.speaking_leases: dict[str, SpeakingLease] = {}
        self.lock = asyncio.Lock()
        self.board = BoardService(publisher=self)
        self._lease_sweeper_task: asyncio.Task[None] | None = None
        self.room_tutor = None  # lazy RoomTutorController

    def _ensure_lease_sweeper(self) -> None:
        if self._lease_sweeper_task is None or self._lease_sweeper_task.done():
            self._lease_sweeper_task = asyncio.create_task(self._sweep_expired_leases_loop(), name="speaking-lease-sweeper")

    async def _sweep_expired_leases_loop(self) -> None:
        while True:
            await asyncio.sleep(2)
            try:
                await self.expire_all_stale_leases()
            except Exception:
                logger.debug("lease sweeper tick failed", exc_info=True)

    async def expire_all_stale_leases(self) -> None:
        now = datetime.now(timezone.utc)
        expired: list[str] = []
        async with self.lock:
            # in-memory
            for room_id, lease in list(self.speaking_leases.items()):
                if lease.expires_at <= now:
                    self.speaking_leases.pop(room_id, None)
                    expired.append(room_id)
            # DB (cross-worker source of truth)
            try:
                from app.db.models import RoomSpeakingLease as RoomSpeakingLeaseRow
                from sqlalchemy import delete
                async with session_scope() as db:
                    rows = (await db.execute(select(RoomSpeakingLeaseRow.room_id).where(RoomSpeakingLeaseRow.expires_at <= now))).scalars().all()
                    for rid in rows:
                        if rid not in expired:
                            expired.append(rid)
                    if rows:
                        await db.execute(delete(RoomSpeakingLeaseRow).where(RoomSpeakingLeaseRow.expires_at <= now))
                        await db.flush()
            except Exception:
                logger.debug('lease sweeper DB cleanup failed', exc_info=True)
        for room_id in expired:
            await self.broadcast_speaking_state(room_id)

    def bind_board(self, board: BoardService) -> None:
        self.board = board
        board.set_publisher(self)

    def get_room_tutor(self):
        if self.room_tutor is None:
            from app.voice.room_tutor import RoomTutorController
            self.room_tutor = RoomTutorController(self)
        return self.room_tutor

    async def room_id_for_lesson(self, lesson_id: str) -> str | None:
        cached = self.lesson_room_cache.get(lesson_id)
        if cached is not None:
            return cached
        # Don't permanently cache misses: a room may be linked to the lesson later.
        if lesson_id in self.lesson_room_cache and cached is None:
            # retry once in case room was linked after first miss
            self.lesson_room_cache.pop(lesson_id, None)
        try:
            from sqlalchemy import select as _select
            from app.db.models import Room as _Room

            async with session_scope() as db:
                result = await db.execute(_select(_Room.id).where(_Room.lesson_id == lesson_id))
                room_id = result.scalar_one_or_none()
        except Exception:
            room_id = None
        if room_id is not None:
            self.lesson_room_cache[lesson_id] = room_id
        return room_id

    async def register_room_connection(self, room_id: str, session: Any) -> None:
        async with self.lock:
            self.room_participants.setdefault(room_id, {})[session.connection_id] = session
        # Best-effort: let the live tutor know a non-host participant joined.
        role = str(getattr(session, "role", "participant") or "participant")
        if role != "host":
            try:
                await self.notify_room_participant_joined(room_id, session)
            except Exception:
                logger.debug("room participant join notify failed room=%s", room_id, exc_info=True)

    async def register_room_participant(self, room_id: str, session: Any) -> None:
        # Backward-compatible alias.
        await self.register_room_connection(room_id, session)

    async def notify_room_participant_joined(self, room_id: str, participant_session: Any) -> None:
        """Tell the active host lesson that a room participant joined."""
        lesson_id = None
        try:
            from app.db.models import Room as _Room
            async with session_scope() as db:
                result = await db.execute(select(_Room.lesson_id).where(_Room.id == room_id))
                lesson_id = result.scalar_one_or_none()
        except Exception:
            return
        if not lesson_id:
            return
        session = self.sockets.get(str(lesson_id))
        if session is None:
            return
        name = getattr(participant_session, "display_name", None) or "A participant"
        try:
            await session.notify_participant_event(name=name, event="joined")
        except Exception:
            logger.debug("lesson participant join notify failed lesson=%s", lesson_id, exc_info=True)

    async def unregister_room_connection(self, room_id: str, connection_id: str) -> None:
        async with self.lock:
            members = self.room_participants.get(room_id)
            if not members:
                return
            members.pop(connection_id, None)
            if not members:
                self.room_participants.pop(room_id, None)

    async def unregister_room_participant(self, room_id: str, connection_id: str) -> None:
        await self.unregister_room_connection(room_id, connection_id)

    async def broadcast_room_event(self, room_id: str, payload: dict[str, Any]) -> None:
        members = list((self.room_participants.get(room_id) or {}).values())
        if not members:
            return
        stale: list[str] = []
        for participant in members:
            try:
                await participant.send_json(payload)
            except Exception:
                stale.append(getattr(participant, "connection_id", ""))
        for connection_id in stale:
            if connection_id:
                await self.unregister_room_participant(room_id, connection_id)

    async def broadcast_to_room_for_lesson(self, lesson_id: str, payload: dict[str, Any]) -> None:
        room_id = await self.room_id_for_lesson(lesson_id)
        if not room_id:
            return
        await self.broadcast_room_event(room_id, payload)

    async def close_room_connections(self, room_id: str, *, reason: str = "room_ended") -> None:
        members = list((self.room_participants.get(room_id) or {}).values())
        for conn in members:
            try:
                await conn.close(reason=reason)
            except Exception:
                pass
        async with self.lock:
            self.room_participants.pop(room_id, None)
            self.speaking_leases.pop(room_id, None)

    async def close_room_participants(self, room_id: str, *, reason: str = "room_ended") -> None:
        await self.close_room_connections(room_id, reason=reason)

    def _speaking_state(self, room_id: str) -> dict[str, Any]:
        lease = self.speaking_leases.get(room_id)
        if lease is None or lease.expires_at <= datetime.now(timezone.utc):
            return {"type": "room.speaking_state", "room_id": room_id, "active": False}
        return {
            "type": "room.speaking_state",
            "room_id": room_id,
            "active": True,
            "participant_id": lease.participant_id,
            "display_name": lease.display_name,
            "turn_id": lease.turn_id,
            "lease_id": lease.lease_id,
            "expires_at": lease.expires_at.isoformat(),
        }

    async def broadcast_speaking_state(self, room_id: str) -> None:
        await self.broadcast_room_event(room_id, self._speaking_state(room_id))
        # also notify host session if any
        lesson_room = None
        for lesson_id, rid in self.lesson_room_cache.items():
            if rid == room_id:
                lesson_room = lesson_id
                break
        if lesson_room:
            session = self.sockets.get(lesson_room)
            if session is not None:
                try:
                    await _send_json(session.websocket, self._speaking_state(room_id))
                except Exception:
                    pass

    async def _load_db_lease(self, room_id: str) -> SpeakingLease | None:
        try:
            from app.db.models import RoomSpeakingLease as RoomSpeakingLeaseRow
            async with session_scope() as db:
                row = await db.get(RoomSpeakingLeaseRow, room_id)
                if row is None:
                    return self.speaking_leases.get(room_id)
                return SpeakingLease(
                    room_id=row.room_id,
                    participant_id=row.participant_id,
                    display_name=row.display_name or "",
                    connection_id=row.connection_id,
                    turn_id=row.turn_id,
                    lease_id=row.lease_id,
                    acquired_at=row.acquired_at,
                    expires_at=row.expires_at,
                )
        except Exception:
            return self.speaking_leases.get(room_id)

    async def _persist_db_lease(self, lease: SpeakingLease) -> None:
        try:
            from app.db.models import RoomSpeakingLease as RoomSpeakingLeaseRow
            async with session_scope() as db:
                row = await db.get(RoomSpeakingLeaseRow, lease.room_id)
                if row is None:
                    row = RoomSpeakingLeaseRow(room_id=lease.room_id)
                row.participant_id = lease.participant_id
                row.display_name = lease.display_name
                row.connection_id = lease.connection_id
                row.turn_id = lease.turn_id
                row.lease_id = lease.lease_id
                row.acquired_at = lease.acquired_at
                row.expires_at = lease.expires_at
                row.updated_at = datetime.now(timezone.utc)
                db.add(row)
                await db.flush()
        except Exception:
            # Single-process in-memory fallback still works.
            logger.debug("persist speaking lease failed room=%s", lease.room_id, exc_info=True)

    async def _delete_db_lease(self, room_id: str, *, lease_id: str | None = None, participant_id: str | None = None) -> bool:
        try:
            from app.db.models import RoomSpeakingLease as RoomSpeakingLeaseRow
            async with session_scope() as db:
                row = await db.get(RoomSpeakingLeaseRow, room_id)
                if row is None:
                    return False
                if participant_id and row.participant_id != participant_id:
                    return False
                if lease_id and row.lease_id != lease_id:
                    return False
                await db.delete(row)
                await db.flush()
                return True
        except Exception:
            return False

    async def acquire_speaking(self, *, room_id: str, participant_id: str, display_name: str, connection_id: str, ttl_seconds: int = 20) -> tuple[bool, dict[str, Any]]:
        self._ensure_lease_sweeper()
        now = datetime.now(timezone.utc)
        async with self.lock:
            current = await self._load_db_lease(room_id)
            if current is not None and current.expires_at > now:
                self.speaking_leases[room_id] = current
                if current.participant_id == participant_id and current.connection_id == connection_id:
                    current.expires_at = now + timedelta(seconds=ttl_seconds)
                    await self._persist_db_lease(current)
                    self.speaking_leases[room_id] = current
                    state = self._speaking_state(room_id)
                    return True, state
                return False, {
                    "type": "room.speaking_denied",
                    "room_id": room_id,
                    "reason": "busy",
                    "owner_participant_id": current.participant_id,
                    "owner_display_name": current.display_name,
                    "message": f"{current.display_name} is currently speaking. Please wait until the microphone becomes available.",
                }
            # expired or missing
            if current is not None:
                await self._delete_db_lease(room_id)
            lease = SpeakingLease(
                room_id=room_id,
                participant_id=participant_id,
                display_name=display_name,
                connection_id=connection_id,
                turn_id=uuid.uuid4().hex,
                lease_id=uuid.uuid4().hex,
                acquired_at=now,
                expires_at=now + timedelta(seconds=ttl_seconds),
            )
            await self._persist_db_lease(lease)
            self.speaking_leases[room_id] = lease
            state = self._speaking_state(room_id)
        await self.broadcast_speaking_state(room_id)
        return True, state

    async def renew_speaking(self, *, room_id: str, participant_id: str, lease_id: str, ttl_seconds: int = 20) -> bool:
        now = datetime.now(timezone.utc)
        async with self.lock:
            current = await self._load_db_lease(room_id)
            if current is None or current.lease_id != lease_id or current.participant_id != participant_id:
                if current is None:
                    self.speaking_leases.pop(room_id, None)
                return False
            if current.expires_at <= now:
                await self._delete_db_lease(room_id, lease_id=lease_id, participant_id=participant_id)
                self.speaking_leases.pop(room_id, None)
                return False
            current.expires_at = now + timedelta(seconds=ttl_seconds)
            await self._persist_db_lease(current)
            self.speaking_leases[room_id] = current
        return True

    async def release_speaking(self, *, room_id: str, participant_id: str, lease_id: str | None = None) -> bool:
        async with self.lock:
            current = await self._load_db_lease(room_id)
            if current is None:
                self.speaking_leases.pop(room_id, None)
                return False
            if current.participant_id != participant_id:
                self.speaking_leases[room_id] = current
                return False
            if lease_id and current.lease_id != lease_id:
                self.speaking_leases[room_id] = current
                return False
            await self._delete_db_lease(room_id, lease_id=lease_id, participant_id=participant_id)
            self.speaking_leases.pop(room_id, None)
        await self.broadcast_speaking_state(room_id)
        return True

    async def force_release_speaking(self, *, room_id: str) -> bool:
        async with self.lock:
            current = await self._load_db_lease(room_id)
            if current is None:
                self.speaking_leases.pop(room_id, None)
                return False
            await self._delete_db_lease(room_id, lease_id=current.lease_id)
            self.speaking_leases.pop(room_id, None)
        await self.broadcast_speaking_state(room_id)
        return True

    async def expire_speaking_if_needed(self, room_id: str) -> None:
        now = datetime.now(timezone.utc)
        expired = False
        async with self.lock:
            current = await self._load_db_lease(room_id)
            if current is not None and current.expires_at <= now:
                await self._delete_db_lease(room_id, lease_id=current.lease_id)
                self.speaking_leases.pop(room_id, None)
                expired = True
            elif current is not None:
                self.speaking_leases[room_id] = current
            else:
                self.speaking_leases.pop(room_id, None)
        if expired:
            await self.broadcast_speaking_state(room_id)

    def current_speaking_lease(self, room_id: str) -> SpeakingLease | None:
        lease = self.speaking_leases.get(room_id)
        if lease is None:
            return None
        if lease.expires_at <= datetime.now(timezone.utc):
            return None
        return lease

    async def current_speaking_lease_async(self, room_id: str) -> SpeakingLease | None:
        async with self.lock:
            lease = await self._load_db_lease(room_id)
            if lease is None or lease.expires_at <= datetime.now(timezone.utc):
                if lease is not None and lease.expires_at <= datetime.now(timezone.utc):
                    await self._delete_db_lease(room_id, lease_id=lease.lease_id)
                self.speaking_leases.pop(room_id, None)
                return None
            self.speaking_leases[room_id] = lease
            return lease

    async def lesson_id_for_room(self, room_id: str) -> str | None:
        try:
            from app.db.models import Room as _Room
            async with session_scope() as db:
                res = await db.execute(select(_Room.lesson_id).where(_Room.id == room_id))
                return res.scalar_one_or_none()
        except Exception:
            return None

    async def forward_room_audio(self, *, room_id: str, participant_id: str, display_name: str, turn_id: str, pcm_bytes: bytes) -> bool:
        lease = await self.current_speaking_lease_async(room_id)
        if lease is None or lease.participant_id != participant_id or lease.turn_id != turn_id:
            return False
        lesson_id = await self.lesson_id_for_room(room_id)
        if not lesson_id:
            return False
        session = self.sockets.get(lesson_id)
        if session is None:
            return False
        await session.note_room_speaker(participant_id=participant_id, display_name=display_name, turn_id=turn_id)
        return await session.ingest_room_audio(pcm_bytes)

    async def submit_room_board_snapshot(self, *, room_id: str, participant_id: str, display_name: str, image_base64: str) -> bool:
        lesson_id = await self.lesson_id_for_room(room_id)
        if not lesson_id:
            return False
        session = self.sockets.get(lesson_id)
        if session is None:
            return False
        await session.handle_room_board_snapshot(participant_id=participant_id, display_name=display_name, image_base64=image_base64)
        return True

    async def submit_room_board_student_op(
        self,
        *,
        room_id: str,
        participant_id: str,
        display_name: str,
        operation: dict[str, Any],
        author_role: str = "participant",
    ) -> tuple[bool, str | None]:
        """Validate and append a participant board op to the room's lesson board.

        Returns (ok, error_message). Authentication/room membership must already
        be verified by the caller.
        """
        lesson_id = await self.lesson_id_for_room(room_id)
        if not lesson_id:
            return False, "Room lesson not found"
        return await apply_student_board_operation(
            board=self.board,
            lesson_id=lesson_id,
            operation=operation,
            author_id=participant_id,
            author_display_name=display_name,
            author_role=author_role,
            room_id=room_id,
            grok_session=None,
        )

    async def publish_board_event(self, lesson_id: str, event: dict[str, Any]) -> None:
        """Publish a committed board event to all room subscribers.

        Room mode: broadcast to all room WS connections (host + participants) as
        the single shared stream. The host lesson socket (if present, legacy/1:1)
        also receives the event so personal lessons still work. Clients must dedupe
        by event_id/sequence.
        """
        if event.get("transient"):
            payload = {"type": "drawing.lifecycle", "event": event}
        else:
            payload = {MSG_TYPE: MSG_BOARD_EVENT, "event": event}

        # Primary: all room connections (host + participants) see the same event.
        room_id = await self.room_id_for_lesson(lesson_id)
        if room_id:
            await self.broadcast_room_event(room_id, payload)

        # Legacy/1:1: direct lesson socket (host personal lesson, no room).
        session = self.sockets.get(lesson_id)
        if session is not None:
            if event.get("transient"):
                await _send_json(session.websocket, payload)
            else:
                # Avoid obvious duplicate when the same host is also on room WS;
                # harmless if it happens (sequence-dedupe on client).
                if not room_id:
                    await session.send_board_event(event)
                else:
                    # Still deliver to lesson socket for backward compat during migration.
                    await session.send_board_event(event)

    async def publish_board_snapshot(self, lesson_id: str, envelope: dict[str, Any]) -> None:
        session = self.sockets.get(lesson_id)
        if session is not None:
            await session.send_board_snapshot(envelope)
        await self.broadcast_to_room_for_lesson(
            lesson_id, {MSG_TYPE: MSG_BOARD_SNAPSHOT, "board": envelope}
        )

    async def publish_lesson_state(self, lesson_id: str, lesson_state: dict[str, Any]) -> None:
        session = self.sockets.get(lesson_id)
        if session is not None:
            await session.send_lesson_state(lesson_state)
        await self.broadcast_to_room_for_lesson(
            lesson_id, {MSG_TYPE: MSG_LESSON_STATE, "lesson": lesson_state}
        )

    async def publish_lesson_event(
        self, lesson_id: str, event_type: str, payload: dict[str, Any]
    ) -> None:
        msg = {MSG_TYPE: "lesson.event", "event_type": event_type, "payload": payload}
        session = self.sockets.get(lesson_id)
        if session is not None:
            await _send_json(session.websocket, msg)
        await self.broadcast_to_room_for_lesson(lesson_id, msg)


__all__ = [
    "CLOSE_BILLING_EXHAUSTED",
    "CLOSE_FORBIDDEN",
    "CLOSE_LESSON_ENDED",
    "CLOSE_PROVIDER_UNAVAILABLE",
    "CLOSE_SUPERSEDED",
    "CLIENT_MESSAGE_TYPES",
    "LessonVoiceHub",
    "LessonVoiceSession",
    "SERVER_MESSAGE_TYPES",
]
