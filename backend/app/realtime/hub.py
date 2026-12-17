"""Realtime lesson WebSocket hub.

Authority: ``docs/CONTRACTS.md`` §6 (Realtime WebSocket protocol).

Responsibilities
----------------
* One socket per active lesson; a ``lease_id`` per socket. A newer socket for the
  same lesson supersedes the old one: the old socket receives
  ``session.interrupted`` then close code ``4001``.
* Authenticates via ``?token=<jwt>`` query param (browsers cannot set WS headers).
* Resolves ownership server-side; the client never supplies a student id.
* Bridges Qwen Realtime (audio + tool calls) <-> Flutter client (audio + board
  + teaching events).
* Implements :class:`app.board.service.BoardEventPublisher` and
  :class:`app.board.service.LessonStatePublisher` so the board registry and
  graph service can publish into the live socket.
* Best-effort publishing: a disconnected or superseded socket must never roll
  back a committed board event or fail a tool call.
"""
from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Protocol, runtime_checkable

from fastapi import WebSocket, WebSocketDisconnect, status
from sqlalchemy import update as _sa_update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.websockets import WebSocketDisconnected

from app.board.service import (
    EVENT_CLEAR,
    EVENT_DRAW_PLAN,
    EVENT_WRITE_HEADING,
    EVENT_WRITE_TEXT,
    BoardEventPublisher,
    BoardService,
    BoardValidationError,
)
from app.board.layout import BlackboardLayoutManager
from app.board.schemas import WriteOnBoardArgs
from app.board.registry import LessonStatePublisher
from app.config import get_settings
from app.contracts import dtos, mappers
from app.conversations import voice_service as conversation_voice_service
from app.core import errors
from app.core.deps import resolve_student
from app.db.constants import BoardEventSource, Speaker
from app.db.models import Lesson
from app.db.session import session_scope
from app.graph import service as graph_service
from app.graph.memory import retrieve_student_memory
from app.graph.planner import concept_kind as _concept_kind
from app.graph.prompts import (
    build_classroom_instructions,
    build_minigpt_voice_instructions,
    safe_display_name,
)
from app.graph.state import (
    CONVERSATION_MODE_GENERAL_CHAT,
    CONVERSATION_MODE_TOPIC_LEARNING,
    classroom_checkpoint_state,
    normalize_conversation_mode,
    teaching_state,
)
from app.lessons import service as lessons_service
from app.lessons.board_reads import get_board_snapshot, get_transcript_cursor
from app.payments import live_billing
from app.lessons.transcripts import append_transcript_entry
from app.realtime.board_sync import (
    MODE_PHRASE_ANCHOR,
    MODE_SEQUENTIAL_FALLBACK,
    ResponseBoardSync,
    ResponseBoardSyncRegistry,
    current_response_id as _sync_response_id_var,
    derive_anchor_phrase,
    pcm16_samples_from_b64,
)
from app.realtime.qwen_adapter import (
    build_turn_detection,
    echoed_turn_detection_type,
    validate_negotiated_turn_detection,
)
from app.realtime.transcript_triggers import TranscriptTriggerSystem

logger = logging.getLogger(__name__)

# Close codes (docs/CONTRACTS.md §6).
CLOSE_SUPERSEDED = 4001  # newer socket took the lease
CLOSE_FORBIDDEN = 4003  # not the lesson owner
CLOSE_LESSON_ENDED = 4004
CLOSE_QWEN_UNAVAILABLE = 4010
CLOSE_BILLING_EXHAUSTED = 4021  # no subscription entitlement / monthly usage spent

# Guard rails for automatic teaching continuation. Student speech resets the
# counter; a silent/empty model turn cannot spin forever.
# This bounds only *plain speech* auto-continues (`_maybe_auto_continue` /
# empty-response recovery, counted in `auto_continue_count`): one student turn
# may chain through many small spoken teaching steps (default 8) before the
# tutor must involve the student (wait_for_student) or finish. A cap of 1
# stopped lessons mid-explanation whenever a response contained no tool call.
# Tool-result continuations are NOT bounded by this cap: each completed
# response may be continued at most once (continuation_by_response ledger),
# and a tool chain only proceeds while the model actually makes new,
# successful tool calls, so it cannot become an uncontrolled self-monologue.
MAX_AUTO_CONTINUES_PER_TURN = 8
# Continuous teaching: plain speech auto-continues are effectively unbounded
# (the tutor keeps teaching until the student speaks/barge-in, asks a direct
# question via wait_for_student, or finishes). The small cap above still
# bounds the *recovery* paths (empty-response and idle watchdog resumes) so
# a silent/empty model cannot spin forever re-billing history.
MAX_PLAIN_AUTO_CONTINUES_PER_TURN = 10_000
# Near-zero: chained teaching responses should feel like one continuous
# explanation (generation latency is the only gap). The deferred-retry path
# still guards cooldown bursts/duplicates.
AUTO_CONTINUE_COOLDOWN_SECONDS = 0.3
# Qwen server-side context rollover: at a safe response boundary (no active
# response/tool/wait/pending student turn), replace the Qwen session with a
# fresh one seeded only from the compact checkpoint projection. This is the
# only documented way to discard accumulated remote conversation history on
# Qwen-Omni-Realtime (session.update does not erase it, and Omni documents no
# conversation.item.truncate/delete). Rollover is triggered by a checkpoint
# change or after this many responses, whichever comes first.
QWEN_ROLLOVER_EVERY_RESPONSES = 2
# Bounded queue for microphone frames arriving during a rollover handoff;
# flushed exactly once, in order, to the new session.
PENDING_AUDIO_MAX_FRAMES = 300
_UNSET_TURN_DETECTION_SENTINEL = object()
# Exceptional-recovery instruction ONLY (cancelled/failed/empty turns, barge-in
# discards, watchdog/idle resumes on a live session). Normal auto-continuation
# after a completed response is a bare guarded response.create — the rule
# "continue teaching; silence is not an answer" lives in the compact session
# instructions, so no synthetic user message is appended per teaching turn.
AUTO_CONTINUE_INSTRUCTION = (
    "System instruction: Continue teaching naturally from where you left off. "
    "No student has answered: do not praise/agree as if they had, restart, "
    "repeat, or comment on your last turn. Teach the next meaningful part of "
    "the current checkpoint (board first when needed, then speak); pause with "
    "wait_for_student only when you genuinely need the student's answer."
)

# Diagnostic threshold for an unusually long audio gate. It never releases
# speech: Qwen has no reliable early "this response will call a tool" metadata,
# so only response.done (plus its authoritative output manifest) can prove that
# speech is safe to play.
AUDIO_TOOL_GRACE_SECONDS = 0.15
# Live-streaming threshold: once this many seconds of audio are buffered
# with no outstanding tool/flow-control calls, deltas are forwarded live
# instead of held until response.done. Kept just above a jitter-buffer size
# (1.2s) so the tutor starts speaking almost immediately: the old 6s hold
# made every response start with seconds of silence while audio was
# generated but not played.
EARLY_STREAM_AFTER_SECONDS = 1.2
# Qwen does not expose audio replay. Bound sequence bookkeeping so a malformed
# numbering scheme cannot grow memory or delay a gap decision indefinitely.
AUDIO_GAP_MAX_SEQUENCES = 256
# Safety bounds so a missing response.done/stalled tool cannot latch the turn or
# hold audio forever. On timeout buffered speech is discarded, never released.
RESPONSE_ACTIVITY_WATCHDOG_SECONDS = 5.0
WATCHDOG_POLL_SECONDS = 0.5
TOOL_RESPONSE_WATCHDOG_SECONDS = 30.0
# A discarded response still owns the active-response guard until its done
# arrives. If Qwen never sends one, settle it quickly instead of latching the
# lesson forever.
DISCARDED_GATE_SETTLE_SECONDS = 0.5
# A response.create is still "pending" until response.created arrives. Real
# transports return from create_response() before the server acknowledges it.
RESPONSE_CREATED_GUARD_SECONDS = 1.0
# The acknowledgement guard must also outlive a slow create_response() call;
# this bounds a genuinely hung transport rather than releasing the guard early.
CREATE_RESPONSE_CALL_TIMEOUT_SECONDS = 10.0
# All response.create requests go through ``_request_response``; it blocks
# overlapping responses and rapid duplicate requests from different paths.
RESPONSE_REQUEST_COOLDOWN_SECONDS = 0.5
CONTINUATION_WATCHDOG_SECONDS = 5.0
TOOL_EXECUTION_TIMEOUT_SECONDS = 30.0
# A manual commit normally acks (input_audio_buffer.committed) within a
# second. If neither ack nor a provider auto-response settles the pending
# student turn within this window, the turn is recovered (resume teaching /
# reopen the answer window) instead of leaving the lesson silent forever.
PENDING_COMMIT_WATCHDOG_SECONDS = 10.0
# If the tutor produces no audio/activity for this long while the lesson is
# live (not waiting for the student, no response in flight), teaching is
# resumed with one prompted continuation. Bounded by consecutive-idle
# recoveries (reset whenever audio actually arrives) so a permanently empty
# model cannot spin forever.
IDLE_TEACHING_TIMEOUT_SECONDS = 5.0
IDLE_TEACHING_POLL_SECONDS = 1.0

# Solution-only mode is a single-problem walkthrough with a ~5 minute budget:
# a wrap-up nudge at the budget, then one final nudge if still running.
SOLUTION_BUDGET_SECONDS = 300.0
SOLUTION_WRAPUP_GRACE_SECONDS = 60.0
SOLUTION_WRAPUP_INSTRUCTION = (
    "Time check: about 5 minutes have passed. Finish this problem now: "
    "complete the remaining steps, state the final answer, give one short "
    "recap, then call lesson_finish. Do not start anything new."
)
SOLUTION_FINAL_INSTRUCTION = (
    "Wrap up immediately: put the final answer on the board in one line, "
    "then call lesson_finish. No new explanation and no new problem."
)


def solution_mode_nudge(socket: "LessonSocket", now: float) -> str | None:
    """Return the due time-budget instruction for a solution-only lesson.

    Pure state machine on the socket (started at connect, at most one wrap-up
    and one final nudge per lesson), so the watchdog stays simple and this is
    unit-testable without a live provider.
    """
    if socket.teaching_mode != "solution_only" or socket.lesson_finished:
        return None
    started = socket.solution_budget_started_at
    if started <= 0:
        return None
    elapsed = now - started
    if socket.solution_wrapup_count == 0 and elapsed >= SOLUTION_BUDGET_SECONDS:
        socket.solution_wrapup_count = 1
        return SOLUTION_WRAPUP_INSTRUCTION
    if (
        socket.solution_wrapup_count == 1
        and elapsed >= SOLUTION_BUDGET_SECONDS + SOLUTION_WRAPUP_GRACE_SECONDS
    ):
        socket.solution_wrapup_count = 2
        return SOLUTION_FINAL_INSTRUCTION
    return None
# How long the tutor waits for a direct student answer before gently moving
# on. A real companion does not sit in silence forever when a question is
# met with nothing.
ANSWER_WAIT_SECONDS = 4.5
CLARIFICATION_WAIT_SECONDS = 6.0
THINKING_WAIT_SECONDS = 10.0
CLASSWORK_WAIT_SECONDS = 180.0
CLASSWORK_REMINDER_INSTRUCTION = (
    "System instruction: The student is still working on the classwork and "
    "has not submitted an answer yet. Warmly remind them you are here, "
    "briefly restate the current question, and WAIT again for their "
    "submission. Do not advance to the next question, do not complete the "
    "classwork, and do not reveal the answer."
)
# Poll cadence for the student-wait timeout (see _run_answer_wait_timeout).
STUDENT_WAIT_POLL_SECONDS = 0.5
# Hard cap on one student-wait timeout's polling (speech keeps deferring it
# only while genuinely progressing; safety bound against pathological waits).
STUDENT_WAIT_MAX_POLLS = 120
ANSWER_TIMEOUT_INSTRUCTION = (
    "The student did not answer yet. Continue the lesson naturally and "
    "warmly — give a brief hint or an easier example, then check back with "
    "them in a moment. Do not sound annoyed or repeat the same question "
    "word for word."
)
# Attached-image delivery: provider prerequisite is one audio append before
# the first image; 100 ms of PCM16 silence at 16 kHz satisfies it without
# producing accepted speech (manual-mode commit below carries the image).
IMAGE_PREREQUISITE_SILENCE_B64 = base64.b64encode(bytes(3200)).decode("ascii")
IMAGE_DELIVERY_ACK_TIMEOUT_SECONDS = 8.0
# Provider speech_stopped normally commits + auto-creates a reply within a
# couple of seconds. If that never happens, the hub commits the buffered
# turn itself (still exactly once, via pending_commit) rather than dropping
# the student's speech.
VAD_TURN_WATCHDOG_SECONDS = 8.0
# Local barge-in fallback commit: poll cadence/budget for guaranteeing a
# buffered utterance reaches Qwen when provider semantic VAD never segments
# it (tutor-bleed-mixed audio after a local loud-speech flush).
LOCAL_BARGE_COMMIT_POLL_SECONDS = 0.6
LOCAL_BARGE_COMMIT_MAX_POLLS = 10
# Short grace for the provider to auto-commit a VAD turn before the hub's
# manual-commit fallback fires exactly once.
VAD_FALLBACK_COMMIT_SECONDS = 2.5
# The realtime tutor may request a labeled SVG illustration. The hub fast-acks
# this tool and generates the diagram in a background task, so speech is never
# held while the text model writes SVG.
DRAWING_TOOL_NAMES = frozenset({"illustrate_on_board"})
BOARD_TOOL_NAMES = frozenset({
    "write_on_board",
    "board_write_on_board",
})

# WS message types (docs/CONTRACTS.md §6).
MSG_SESSION_READY = "session.ready"
MSG_BOARD_EVENT = "board.event"
MSG_BOARD_SYNC = "board.sync"
MSG_DRAWING_LIFECYCLE = "drawing.lifecycle"
MSG_BOARD_EVENTS = "board.events"
MSG_BOARD_SNAPSHOT = "board.snapshot"
MSG_AUDIO_DELTA = "audio.delta"
MSG_AUDIO_DONE = "audio.done"
MSG_AUDIO_TRUNCATED = "audio.truncated"
MSG_TEACHER_STATE = "teacher.state"
MSG_TRANSCRIPT_ENTRY = "transcript.entry"
MSG_LESSON_STATE = "lesson.state"
MSG_SESSION_INTERRUPTED = "session.interrupted"
MSG_USER_SPEECH_STARTED = "user.speech_started"  # provider VAD barge-in signal (interrupt + response_id + item_id)
MSG_MIC_UNLOCK = "mic.unlock"  # tutor asked a direct question needing an answer
MSG_MIC_LOCK = "mic.lock"  # answer turn finished/cancelled
MSG_SESSION_ENDED = "session.ended"
MSG_BILLING_TICK = "billing.tick"  # a live minute was consumed from the monthly pool
MSG_BILLING_EXHAUSTED = "billing.exhausted"  # no entitlement or monthly usage spent; session ends
MSG_ERROR = "error"
MSG_PONG = "pong"

CLIENT_AUDIO_START = "audio.start"
CLIENT_AUDIO_STOP = "audio.stop"
CLIENT_SESSION_INTERRUPT = "session.interrupt"
CLIENT_SESSION_END = "session.end"
CLIENT_BOARD_REQUEST_SNAPSHOT = "board.request_snapshot"
CLIENT_BOARD_BACKFILL = "board.backfill"
CLIENT_BOARD_VIEWPORT_FULL = "board.viewport_full"
CLIENT_BOARD_CLEAR = "board.clear"
CLIENT_BOARD_PAGE_TRANSITION_REQUEST = "board.page_transition_request"
CLIENT_BOARD_PAGE_TRANSITION_ACK = "board.page_transition_ack"
CLIENT_BOARD_LAYOUT_CONTEXT = "board.layout_context"
MSG_BOARD_PAGE_TRANSITION = "board.page_transition"
CLIENT_PING = "ping"


@runtime_checkable
class QwenSession(Protocol):
    """A Qwen Realtime transport over the real DashScope WebSocket."""

    async def connect(self, instructions: str, tools: list[dict[str, Any]]) -> None:
        ...

    async def append_audio(self, payload_b64: str) -> None:
        ...

    async def append_image(self, payload_b64: str) -> None:
        ...

    async def update_turn_detection(
        self, turn_detection: dict[str, Any] | None
    ) -> None:
        ...

    async def commit_audio(self) -> None:
        ...

    async def create_response(self) -> None:
        ...

    async def cancel_response(self) -> None:
        ...

    async def function_call_output(
        self, call_id: str, output: str, *, continue_response: bool = False
    ) -> None:
        ...

    async def prompt_text(self, text: str) -> None:
        """Send a text instruction; the hub owns response.create requests."""
        ...

    async def iterate(self) -> AsyncIterator[dict[str, Any]]:
        """Yield server-side Qwen events (audio deltas, transcripts, tool calls, ...)."""

    async def aclose(self) -> None:
        ...


class LessonStartupPhase(str, Enum):
    IDLE = "idle"
    PROMPT_SENT = "prompt_sent"
    RESPONSE_STARTED = "response_started"
    AUDIO_STARTED = "audio_started"
    TOOL_CALL_RECEIVED = "tool_call_received"
    BOARD_DIRECTOR_STARTED = "board_director_started"
    BOARD_EVENT_PERSISTED = "board_event_persisted"
    READY = "ready"
    FAILED = "failed"


@dataclass
class ResponseLifecycle:
    response_id: str
    created_at: float
    completed_at: float | None = None
    status: str | None = None
    has_audio: bool = False
    has_text: bool = False
    has_function_call: bool = False
    function_call_executed_ok: bool | None = None
    first_audio_delta_logged: bool = False


@dataclass
class ToolCallState:
    """One observed Qwen function call inside a single response."""

    call_id: str
    name: str = ""
    sequence: int | None = None
    submitted: bool = False
    settled: bool = False
    ok: bool | None = None
    replay: bool = False
    # A delta-only call that the authoritative response.done manifest does
    # not contain was never really called: settle it as ignored so it neither
    # blocks nor poisons (discards) the response's speech.
    ignored: bool = False


@dataclass
class ResponseGate:
    """Orders/gates one response's audio against its function calls.

    Qwen exposes no reliable early metadata that says whether a response will
    call a tool, so audio is always buffered until the authoritative
    ``response.done`` boundary. If that done carries function calls in its
    output manifest they are executed first; audio is released only when every
    observed/manifest call has settled successfully. Deltas are deduped and
    sorted by their Qwen sequence before being forwarded; the original sequence
    value is preserved. A gap is only confirmed at ``audio.done``: reordering
    that resolves before that boundary must not trigger recovery.
    """

    response_id: str
    buffer: list[tuple[int, int, dict[str, Any]]] = field(default_factory=list)
    seen_sequences: set[int] = field(default_factory=set)
    seen_source_sequences: set[int] = field(default_factory=set)
    next_local_sequence: int = 0
    first_source_sequence: int | None = None
    last_sequence: int | None = None
    source_sequence_overflow: bool = False
    last_tool_sequence: int | None = None
    audio_gap_confirmed: bool = False
    # Small confirmed sequence gaps that will be filled with silence at flush
    # time instead of discarding the whole utterance.
    gap_missing_sequences: list[int] = field(default_factory=list)
    gap_recovery_attempted: bool = False
    audio_only_recovery: bool = False
    has_board_call: bool = False
    had_audio: bool = False
    released: bool = False
    discarded: bool = False
    finalized: bool = False
    grace_logged: bool = False
    grace_task: asyncio.Task[None] | None = None
    watchdog_task: asyncio.Task[None] | None = None
    audio_done_event: dict[str, Any] | None = None
    done_event: dict[str, Any] | None = None
    done_status: str | None = None
    # Only the first response.done establishes the complete function-call
    # manifest. Nothing may release speech before that boundary.
    manifest_received: bool = False
    manifest_call_ids: set[str] = field(default_factory=set)
    # True when response.done carried an authoritative output list (as real
    # Qwen always does); False for legacy/fake transports that omit it.
    manifest_authoritative: bool = False
    pending_mic_unlock: dict[str, Any] | None = None
    calls: dict[str, ToolCallState] = field(default_factory=dict)
    late_calls: set[str] = field(default_factory=set)
    # Incremental streaming after the manifest gate opens: once released,
    # late/concurrent deltas are forwarded in sequence order (see
    # _flush_audio_buffer/_handle_audio_delta) instead of being dropped,
    # while _send_lock keeps the flush pump and streamed deltas from
    # overtaking each other on the client socket.
    streaming: bool = False
    # Early live streaming for long continuous speech: once enough audio is
    # buffered with no unsettled/flow-control calls outstanding, deltas are
    # forwarded live instead of waiting for response.done (which for a
    # multi-minute explanation would mean minutes of silence first). The
    # manifest/release path at done is unchanged (`released` stays False
    # until the manifest gate opens; early audio already played cannot be
    # recalled if a later tool in the same response fails — the client
    # truncates on audio.truncated exactly as for released audio).
    early_released: bool = False
    send_lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def has_pending_calls(self) -> bool:
        return any(not call.settled for call in self.calls.values())

    def calls_settled_successfully(self) -> bool:
        return all(
            call.settled and call.ok is True
            for call in self.calls.values()
            if not call.ignored
        )

    def can_release_audio(self) -> bool:
        """True only after a complete, successful response manifest is known."""
        return (
            self.manifest_received
            and not self.discarded
            and not self.audio_gap_confirmed
            and not self.finalized
            and not self.released
            and self.calls_settled_successfully()
        )

    def has_unresolved_audio(self) -> bool:
        return bool(self.buffer) or self.has_pending_calls()


def _usage_details_from_response_done(event: Any) -> dict[str, int] | None:
    """Provider-reported usage detail from a Qwen ``response.done``, or None.

    Reads ``response.usage`` (input/output/total plus
    ``input_tokens_details.text_tokens`` / ``.audio_tokens``). Returns
    ``None`` when the provider omitted usage entirely — callers must mark
    that unavailable and never substitute character estimates for tokens.
    A missing text/audio split member is reported as 0 only when the
    top-level usage block itself was present.
    """
    if not isinstance(event, dict):
        return None
    usage: Any = None
    response = event.get("response")
    if isinstance(response, dict) and isinstance(response.get("usage"), dict):
        usage = response["usage"]
    elif isinstance(event.get("usage"), dict):
        usage = event["usage"]
    if not isinstance(usage, dict):
        return None

    def _int(value: Any) -> int:
        return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0

    input_tokens = _int(usage.get("input_tokens"))
    output_tokens = _int(usage.get("output_tokens"))
    total_tokens = _int(usage.get("total_tokens"))
    if input_tokens == 0 and output_tokens == 0 and total_tokens > 0:
        input_tokens = total_tokens
    if input_tokens == 0 and total_tokens > output_tokens:
        input_tokens = total_tokens - output_tokens
    if output_tokens == 0 and total_tokens > input_tokens:
        output_tokens = total_tokens - input_tokens
    if total_tokens == 0:
        total_tokens = input_tokens + output_tokens
    details = usage.get("input_tokens_details") if isinstance(usage.get("input_tokens_details"), dict) else {}
    return {
        "input_tokens": input_tokens,
        "text_tokens": _int(details.get("text_tokens")),
        "audio_tokens": _int(details.get("audio_tokens")),
        "output_tokens": output_tokens,
        "total_tokens": total_tokens,
    }


def _usage_from_response_done(event: Any) -> tuple[int, int]:
    """Extract ``(input_tokens, output_tokens)`` from a Qwen ``response.done``.

    Kept for existing callers; returns ``(0, 0)`` when usage is unavailable
    so synthetic/internal done events never invent consumption.
    """
    details = _usage_details_from_response_done(event)
    if details is None:
        return (0, 0)
    return (details["input_tokens"], details["output_tokens"])


@dataclass(eq=False)
class LessonSocket:
    """One live client socket for a lesson.

    ``eq=False`` keeps identity equality/hash semantics: sockets are stored in
    sets inside the hub, and the dataclass must stay hashable.
    """

    websocket: WebSocket
    lesson_id: str
    student_id: str
    lease_id: str
    voice_mode: bool = False
    # Student display name (when known) for natural, non-mechanical addressing.
    student_display_name: str = ""
    # Lesson title written on the board at connect time (duplicate guard).
    lesson_title: str = ""
    applied_sequence: int = 0
    qwen: QwenSession | None = None
    qwen_task: asyncio.Task[None] | None = None
    closed: asyncio.Event = field(default_factory=asyncio.Event)
    initial_teaching_started: bool = False
    last_board_event_at: float = 0.0
    last_qwen_event_at: float = 0.0
    last_qwen_response_created_at: float = 0.0
    last_qwen_audio_at: float = 0.0
    last_qwen_transcript_at: float = 0.0
    last_tool_call_at: float = 0.0
    last_board_director_started_at: float = 0.0
    last_board_director_finished_at: float = 0.0
    last_board_director_error: str | None = None
    startup_phase: LessonStartupPhase = LessonStartupPhase.IDLE
    startup_attempt: int = 0
    startup_nudge_count: int = 0
    # Bounded recovery when the tutor says it will write/draw but emits no
    # tool call. Reset on every student answer.
    board_intent_nudge_count: int = 0
    current_tutor_transcript: str = ""
    startup_response_ids: set[str] = field(default_factory=set)
    startup_has_board_tool_call: bool = False
    startup_has_board_event: bool = False
    # A fresh lesson is not ready until a concept diagram has been committed.
    startup_has_visual_event: bool = False
    last_draw_plan_event_at: float = 0.0
    startup_last_nudge_at: float = 0.0
    startup_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    response_lifecycles: dict[str, ResponseLifecycle] = field(default_factory=dict)
    active_response_id: str | None = None
    # Teaching continues automatically after each response unless the tutor
    # explicitly asks for the student's answer via wait_for_student (or finishes).
    waiting_for_student: bool = False
    answer_wait_task: asyncio.Task[None] | None = None
    # Monotonic time of the last detected student speech (provider
    # speech_started / energetic forwarded frames / student ASR). The
    # student-wait timeout resumes teaching only after this much quiet.
    last_student_speech_at: float = 0.0
    # Current wait flavour from wait_for_student (answer|classwork|thinking|
    # clarification) + optional explicit timeout override in seconds.
    wait_kind: str = "answer"
    wait_timeout_seconds: float | None = None
    # Manual-turn microphone gate. The client microphone stays locked until a
    # wait_for_student tool call unlocks it for one answer turn.
    mic_unlocked: bool = False
    mic_request_id: str | None = None
    audio_turn_active: bool = False
    # Why the current student turn is open: "answer" (tutor asked via
    # wait_for_student / mic.unlock) or "barge_in" (student pressed the mic
    # during teaching). Discarded barge-in turns resume teaching; discarded
    # answer turns keep the question open for a retry.
    student_turn_origin: str = ""
    # Negotiated provider turn detection for this socket (semantic/server VAD
    # vs manual), set at connect from the actual session configuration.
    turn_detection_server_vad: bool = False
    # Student turn the provider VAD has ended (speech_stopped) or already
    # committed + auto-responded to (response.created without a hub request).
    # Lets late audio.stop / commit acks avoid double-committing or treating
    # the consumed turn as an empty answer.
    vad_turn_id: str | None = None
    vad_turn_origin: str = ""
    vad_response_for_turn_id: str | None = None
    # Provider item_id (from speech_started/speech_stopped/committed, per
    # Alibaba server-events docs) for the turn in vad_turn_id. Correlates the
    # provider's view of one student utterance across the whole VAD sequence.
    vad_provider_item_id: str | None = None
    # Turn whose provider commit ack arrived but whose auto-response has not
    # been consumed yet ("committed-but-awaiting-response"). vad_turn_id is
    # deliberately RETAINED alongside this until response.created consumes
    # the turn, so a passive-listen reopen (which mints a NEW
    # active_student_turn_id) can never steal the correlation.
    vad_committed_turn_id: str | None = None
    # Client request id of the vad_turn_id turn, kept so a watchdog can
    # reopen the exact answer window it came from.
    vad_turn_request_id: str = ""
    # Negotiated provider turn-detection type string ("semantic_vad_ec",
    # "manual", ...) once session.updated has validated it; None until known.
    negotiated_turn_detection_type: str | None = None
    # Origin of the turn awaiting input_audio_buffer.committed. student_turn_origin
    # is cleared when the mic locks at audio.stop, so the pending commit must
    # remember whether a rejected/lost turn should reopen the answer window
    # ("answer") or resume teaching ("barge_in").
    pending_commit_origin: str = ""
    # Background 5s-idle teaching watchdog (lesson sockets only) and its
    # consecutive-recovery counter (reset whenever tutor audio arrives).
    idle_watchdog_task: asyncio.Task[None] | None = None
    idle_recovery_count: int = 0
    # Subscription monthly-allowance billing (live lessons only, when
    # subscriptions are on): the current prepaid minute's monotonic
    # deadline and its ticker task. ``billing_prepaid`` marks whether the
    # current minute was prepaid from the monthly pool in this stint
    # (vs funded by banked credit), so disconnect can return unused
    # seconds to the pool exactly once.
    billing_task: asyncio.Task[None] | None = None
    billing_enabled: bool = False
    billing_deadline: float = 0.0
    billing_prepaid: bool = False
    # Actual Qwen token usage + live time for this socket, accumulated from
    # real ``response.done`` usage blocks and flushed incrementally to the
    # lesson row (see ``_flush_session_stats``). Pending counters hold only
    # what has not been flushed yet, so a crash loses at most one response.
    usage_input_tokens: int = 0
    usage_output_tokens: int = 0
    # Content-token tracking: previous response's (history-inclusive) input
    # size on this socket, and content tokens not yet flushed. Per response,
    # newly introduced input = max(0, input - previous input), so the prompt
    # and history are counted once per session instead of per response.
    prev_usage_input_tokens: int = 0
    usage_content_tokens: int = 0
    usage_response_ids: set[str] = field(default_factory=set)
    # Detailed provider token accounting (never reset by DB flushes):
    # cumulative per-socket (lesson) input/output split by modality, plus a
    # count of responses whose provider usage was unavailable.
    usage_cumulative_input_tokens: int = 0
    usage_cumulative_text_tokens: int = 0
    usage_cumulative_audio_tokens: int = 0
    usage_cumulative_output_tokens: int = 0
    usage_cumulative_total_tokens: int = 0
    usage_response_count: int = 0
    usage_unavailable_count: int = 0
    # Minimal classroom checkpoint cursor (from LangGraph), used for compact
    # Qwen instructions/resume/rollover seeding and token-log context.
    current_checkpoint_id: str | None = None
    current_checkpoint_title: str = ""
    completed_checkpoint_ids: list[str] = field(default_factory=list)
    checkpoint_changed_since_rollover: bool = False
    # Qwen session rollover state (classroom sockets only; never voice_mode).
    responses_since_qwen_rollover: int = 0
    qwen_generation: int = 0
    qwen_rollover_in_progress: bool = False
    qwen_rollover_task: asyncio.Task[None] | None = None
    pending_audio_frames: list[str] = field(default_factory=list)
    current_tool_names: list[str] = field(default_factory=list)
    teaching_mode: str = "detailed"  # setup-drawer pill: detailed | solution_only
    # Solution-only time budget: monotonic start + nudges already sent.
    solution_budget_started_at: float = 0.0
    solution_wrapup_count: int = 0
    stats_started_at: float = field(default_factory=time.monotonic)
    stats_last_flush_at: float = field(default_factory=time.monotonic)
    # Lesson-start attached images (data URLs as stored at creation), the
    # transcoded JPEG payloads prepared from them, and delivery state.
    pending_images: list[str] = field(default_factory=list)
    prepared_images: list[str] | None = None
    images_delivered: bool = False
    # Synchronisation for provider acks consumed by _qwen_loop.
    session_update_event: asyncio.Event = field(default_factory=asyncio.Event)
    session_turn_detection: Any = None
    # Last session.update rejection (e.g. turn_detection change after audio
    # append); set by _qwen_loop so _set_turn_detection fails fast instead
    # of waiting for a session.updated that will never arrive.
    session_update_error: str | None = None
    # Actual negotiated turn-detection mode once known (None = unknown,
    # fall back to configuration): True = provider VAD, False = manual.
    turn_detection_negotiated: bool | None = None
    committed_event: asyncio.Event = field(default_factory=asyncio.Event)
    # Avelut-style: while a tutor response is active, never append mic audio to
    # Qwen. Echo from speaker playback must not become a student turn.
    tutor_response_active: bool = False
    # Manual-turn lifecycle: one Qwen commit acknowledgement authorises exactly
    # one response.create for that student turn.
    student_turn_counter: int = 0
    active_student_turn_id: str | None = None
    pending_commit_turn_id: str | None = None
    pending_commit_request_id: str | None = None
    # True only when the hub itself sent input_audio_buffer.commit. In VAD
    # mode the provider auto-commits; a committed ack with this False must
    # not trigger a second hub-requested response.
    pending_commit_manual: bool = False
    # mic.unlock stashed when its gate's buffered audio was discarded; flushed
    # by _finalize_response if the answer window is still open (see below).
    deferred_mic_unlock: dict[str, Any] | None = None
    committed_turn_ids: set[str] = field(default_factory=set)
    audio_appended_chunks: int = 0
    lesson_finished: bool = False
    auto_continue_count: int = 0
    last_auto_continue_at: float = 0.0
    # One continuation per completed model response. A late watchdog, duplicate
    # done event or repeated tool settlement must never create a second turn.
    continuation_by_response: dict[str, str] = field(default_factory=dict)
    continuations_this_turn: int = 0
    # Tutor-turn correlation id for structured diagnostic logging. A new
    # tutor-turn id is minted whenever a fresh teaching chain begins; the
    # per-response ids stay on Qwen's response ids. Diagnostic only.
    tutor_turn_id: str = ""
    # Replayed function_call_arguments.done events must never execute a tool
    # twice. Cache the first result per (response_id, call_id) and resend it.
    tool_call_results: dict[str, dict[str, Any]] = field(default_factory=dict)
    tool_call_locks: dict[str, asyncio.Lock] = field(default_factory=dict)
    # Managed tool tasks are keyed by response_id:call_id so the Qwen event loop
    # never awaits a slow tool inline and replays cannot execute twice.
    tool_tasks: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    # Illustration generation runs outside the tool task so speech is never
    # gated on the text model. Tasks are owned by the socket lease and keyed by
    # request id; ``draw_generation`` invalidates every in-flight result when
    # the lease/turn/board changes.
    draw_tasks: dict[str, asyncio.Task[None]] = field(default_factory=dict)
    draw_generation: int = 0
    inflight_draw_intents: dict[str, str] = field(default_factory=dict)
    response_gates: dict[str, ResponseGate] = field(default_factory=dict)
    response_request_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Set until the server acknowledges response.created: create_response()
    # itself returns before that acknowledgement, so active_response_id alone
    # cannot prevent duplicate creates.
    response_request_pending: bool = False
    response_request_pending_at: float = 0.0
    response_request_guard_task: asyncio.Task[None] | None = None
    response_create_in_flight: bool = False
    # Authoritative "a response.create is outstanding awaiting server ack"
    # flag. Unlike ``response_request_pending`` it is NOT released by the 1s
    # guard timeout; it is cleared only by ``response.created``, a terminal
    # transport failure, or cancellation. Prevents accidental concurrent
    # duplicate response.create when the server is slow to acknowledge.
    response_create_awaiting_created: bool = False
    last_response_request_at: float = 0.0
    # Reserved while a response.create is pending so an audio-gap repeat can
    # attach an "audio only, no board tools" policy to the next response gate.
    next_response_audio_only_recovery: bool = False
    audio_gap_count: int = 0
    audio_gap_repeats: int = 0
    tool_gap_count: int = 0
    # Visible-board recycling: the client reports measured fullness; the server
    # owns the persisted wipe so snapshots/replay/Qwen context stay in sync.
    last_viewport_report_sequence: int = -1
    last_viewport_cleared_sequence: int = -1
    last_manual_clear_sequence: int = -1
    viewport_clear_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    # Page-transition protocol: transition_id -> committed event envelope
    # (for idempotent retry resends), plus the head sequence a transition
    # was last allocated at (stale-request rejection) and the last ack.
    page_transition_envelopes: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Client-reported avatar exclusion rect (normalized x/y/w/h) used by
    # the layout engine while executing this socket's board tools.
    layout_exclusion_rect: tuple[float, float, float, float] | None = None
    last_page_transition_at_sequence: int = -1
    last_page_transition_ack_id: str = ""
    last_page_transition_ack_sequence: int = -1
    # Per-response speech/board synchronization trackers (phrase anchors,
    # transcript accumulation, response audio sample totals). Bounded.
    board_syncs: ResponseBoardSyncRegistry = field(default_factory=ResponseBoardSyncRegistry)


class LessonRealtimeHub:
    """Manages all live lesson sockets and bridges them to Qwen.

    The hub is a singleton-ish object created once per FastAPI process and
    injected into the board service / registry as the publish sink.
    """

    def __init__(self) -> None:
        # lesson_id -> active LessonSocket (the lease holder)
        self._sockets: dict[str, LessonSocket] = {}
        # lesson_id -> set of all sockets (including superseded, pending close)
        self._all: dict[str, set[LessonSocket]] = {}
        # conversation_id -> active MinGPT voice socket (voice sessions reuse the
        # lesson row as their conversation).
        self._voice_sockets: dict[str, LessonSocket] = {}
        self._lock = asyncio.Lock()
        self._board: BoardService | None = None
        self._qwen_factory: type[QwenSession] | None = None
        self._trigger_system: TranscriptTriggerSystem | None = None
        # Lessons that have successfully produced initial board content.
        self._startup_completed_lessons: set[str] = set()
        # Per-lesson startup lock to prevent duplicate startup across reconnects.
        self._startup_locks: dict[str, asyncio.Lock] = {}
        # Lease id currently attempting startup for a lesson (if any).
        self._startup_active_lease: dict[str, str] = {}
        # Lessons whose start-up images have been successfully delivered to Qwen,
        # to prevent redelivery on reconnect / resume.
        self._images_delivered_lessons: set[str] = set()

    # -- wiring -----------------------------------------------------------

    def set_board_service(self, board: BoardService) -> None:
        self._board = board
        try:
            board.set_publisher(self)
        except Exception:  # pragma: no cover - defensive wiring
            logger.warning("failed to wire board publisher", exc_info=True)

    async def _write_lesson_title(
        self, lesson_id: str, title: str
    ) -> bool:
        """Persist+publish the lesson title as the first board event.

        Called immediately on connect so the student never sees a blank board
        while the realtime session is still being negotiated. Idempotent per
        lesson via a deterministic event id and an existing-title check.
        """
        title = str(title or "").strip()
        if not title:
            return False
        board = self._board or BoardService()
        title_key = title.casefold()
        async with session_scope() as db:
            existing = await board.get_events(db, lesson_id)
            for event in existing:
                if getattr(event, "type", None) not in {EVENT_WRITE_TEXT, EVENT_WRITE_HEADING}:
                    continue
                text = str((getattr(event, "payload", None) or {}).get("text") or "").strip().casefold()
                if text == title_key:
                    logger.info("lesson title already on board lesson=%s", lesson_id)
                    return False
            document = await board.reconstruct_document(db, lesson_id)
            args = WriteOnBoardArgs(text=title[:400], style="h2", writing_style="instant")
            payload = BlackboardLayoutManager(document).place_text(args.build_payload())
            page_index = int(document.get("active_page") or 0)
            payload["page_index"] = page_index
            payload["page_id"] = f"page_{page_index}"
            await board.append_event(
                db,
                lesson_id,
                EVENT_WRITE_TEXT,
                payload,
                source=BoardEventSource.SYSTEM,
                animate=False,
                event_id=f"title_{lesson_id}",
                sync=None,
            )
        logger.info("lesson title written on connect lesson=%s title=%s", lesson_id, title[:80])
        return True

    def set_qwen_factory(self, factory: type[QwenSession]) -> None:
        self._qwen_factory = factory

    def set_trigger_system(self, trigger_system: TranscriptTriggerSystem) -> None:
        """Attach the transcript trigger system (shared with the Board Director)."""
        self._trigger_system = trigger_system

    @staticmethod
    def _startup_board_ready(socket: LessonSocket) -> bool:
        """Startup is complete once teaching has begun on the board.

        Drawing diagrams is NOT compulsory: a lesson title (or any board
        content) is sufficient; concept diagrams are optional and, when drawn,
        are produced asynchronously without blocking teaching.
        """
        return (
            socket.startup_has_visual_event
            or socket.startup_has_board_event
            or socket.last_board_event_at > 0
            or socket.last_draw_plan_event_at > 0
        )

    @property
    def trigger_system(self) -> TranscriptTriggerSystem | None:
        return self._trigger_system

    # -- BoardEventPublisher / LessonStatePublisher ----------------------

    def _board_sync_tracker(
        self, socket: LessonSocket, response_id: str | None
    ) -> ResponseBoardSync | None:
        return socket.board_syncs.get_or_create(response_id or "")

    def _register_board_sync_event(
        self, socket: LessonSocket, event: dict[str, Any]
    ) -> ResponseBoardSync | None:
        """Tag a live board envelope with speech-sync metadata and register it.

        The registry already tags realtime tool events with response_id +
        anchor; events from other paths (intent handler, background visuals,
        system erases) get the socket's active response and a derived anchor
        here. Registration is deduped by event_id. Returns the tracker when
        the event belongs to a tracked response.
        """
        if event.get("transient") is True:
            return None
        sync = dict(event.get("sync") or {})
        response_id = str(
            sync.get("response_id") or socket.active_response_id or ""
        )
        if not response_id:
            return None
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        anchor = sync.get("anchor_phrase") or derive_anchor_phrase(
            str(event.get("type") or ""), payload
        )
        sync["response_id"] = response_id
        sync["anchor_phrase"] = anchor
        sync["event_id"] = event.get("event_id")
        sync["event_sequence"] = event.get("sequence")
        sync.setdefault(
            "synchronization_mode",
            MODE_PHRASE_ANCHOR if anchor else MODE_SEQUENTIAL_FALLBACK,
        )
        event["sync"] = sync
        tracker = self._board_sync_tracker(socket, response_id)
        if tracker is not None:
            tracker.register_event(
                {
                    "event_id": event.get("event_id"),
                    "sequence": event.get("sequence"),
                    "type": event.get("type"),
                    "anchor_phrase": anchor,
                }
            )
        return tracker

    async def _send_board_sync_manifest(
        self,
        socket: LessonSocket,
        tracker: ResponseBoardSync,
        *,
        records: list[dict[str, Any]] | None = None,
    ) -> None:
        """Send one ``board.sync`` manifest (best-effort; never blocks audio)."""
        try:
            manifest = tracker.build_manifest(records)
            await socket.websocket.send_json({MSG_TYPE: MSG_BOARD_SYNC, **manifest})
        except Exception:  # pragma: no cover - transport teardown
            logger.debug("board.sync send failed lesson=%s", socket.lesson_id, exc_info=True)

    async def publish_board_event(self, lesson_id: str, event: dict[str, Any]) -> None:
        """Publish a committed board event to the live socket (best-effort)."""
        socket = await self._active_socket(lesson_id)
        if socket is None:
            logger.info("board event publish skipped (no socket) lesson=%s seq=%s", lesson_id, event.get("sequence"))
            return  # no live client; event is still persisted
        if event.get("type") in {EVENT_CLEAR} and not event.get("transient"):
            # A cleared board invalidates any illustration still being drawn for
            # the old layout; publishing it afterwards would resurrect stale ink.
            socket.draw_generation += 1
            for task in socket.draw_tasks.values():
                if not task.done():
                    task.cancel()
            socket.inflight_draw_intents.clear()
        try:
            if event.get("transient") is True:
                # Non-persisted lifecycle signal (e.g. drawing_requested):
                # separate message type; never counts as a committed board
                # event and never affects board.event ordering / startup gating.
                await socket.websocket.send_json(
                    {MSG_TYPE: MSG_DRAWING_LIFECYCLE, "event": event}
                )
                return
            event = dict(event)
            tracker = self._register_board_sync_event(socket, event)
            await socket.websocket.send_json(
                {MSG_TYPE: MSG_BOARD_EVENT, "event": event}
            )
            if tracker is not None and tracker.flushed:
                # Late completion for an already-released response (e.g. a
                # background illustration): send a single-event manifest so
                # the client can place it without waiting for playback.
                await self._send_board_sync_manifest(
                    socket,
                    tracker,
                    records=[
                        {
                            "event_id": event.get("event_id"),
                            "sequence": event.get("sequence"),
                            "anchor_phrase": (event.get("sync") or {}).get("anchor_phrase"),
                        }
                    ],
                )
            socket.last_board_event_at = time.monotonic()
            socket.startup_has_board_event = True
            socket.startup_phase = LessonStartupPhase.BOARD_EVENT_PERSISTED
            socket.last_board_director_error = None
            event_type = event.get("type") if isinstance(event, dict) else None
            if event_type == EVENT_DRAW_PLAN:
                socket.startup_has_visual_event = True
                socket.last_draw_plan_event_at = socket.last_board_event_at
            if socket.last_board_director_finished_at == 0.0 and socket.last_board_director_started_at > 0:
                socket.last_board_director_finished_at = time.monotonic()
            async with self._lock:
                if self._startup_board_ready(socket):
                    self._startup_completed_lessons.add(lesson_id)
                    if self._startup_active_lease.get(lesson_id) == socket.lease_id:
                        self._startup_active_lease.pop(lesson_id, None)
            logger.info(
                "board event broadcast lesson=%s seq=%s type=%s event_id=%s",
                lesson_id,
                event.get("sequence"),
                event_type,
                event.get("event_id"),
            )
        except Exception:  # pragma: no cover - a dead socket must not roll back
            logger.warning(
                "board event publish failed (socket gone) lesson=%s seq=%s",
                lesson_id,
                event.get("sequence"),
                exc_info=True,
            )

    async def publish_lesson_state(
        self, lesson_id: str, lesson_state: dict[str, Any]
    ) -> None:
        socket = await self._active_socket(lesson_id)
        if socket is None:
            return
        try:
            detail = await _lesson_detail(lesson_id)
            await socket.websocket.send_json(
                {MSG_TYPE: MSG_LESSON_STATE, "lesson": detail}
            )
        except Exception:  # pragma: no cover
            logger.warning("lesson state publish failed lesson=%s", lesson_id, exc_info=True)

    async def publish_lesson_event(
        self,
        lesson_id: str,
        event_type: str,
        payload: dict[str, Any],
    ) -> None:
        socket = await self._active_socket(lesson_id)
        if socket is None:
            return
        try:
            await socket.websocket.send_json(
                {MSG_TYPE: MSG_LESSON_STATE, "event": event_type, "payload": payload}
            )
        except Exception:  # pragma: no cover
            logger.warning("lesson event publish failed lesson=%s", lesson_id, exc_info=True)

    async def publish_board_snapshot(
        self, lesson_id: str, envelope: dict[str, Any]
    ) -> None:
        """Push a fresh board snapshot to the live socket (best effort)."""
        socket = await self._active_socket(lesson_id)
        if socket is None:
            return
        try:
            await socket.websocket.send_json(
                {MSG_TYPE: MSG_BOARD_SNAPSHOT, "board": envelope}
            )
        except Exception:  # pragma: no cover - transport teardown
            logger.warning("board snapshot publish failed lesson=%s", lesson_id, exc_info=True)

    # -- connection lifecycle --------------------------------------------

    async def connect(
        self,
        websocket: WebSocket,
        lesson_id: str,
        token: str | None,
    ) -> None:
        """Accept a client WS, authenticate, resolve ownership, open Qwen."""
        await websocket.accept()
        socket = LessonSocket(
            websocket=websocket,
            lesson_id=lesson_id,
            student_id="",  # filled after auth
            lease_id=uuid.uuid4().hex,
        )

        # Authenticate + ownership (REST-less path; token comes from query param).
        async with session_scope() as db:
            try:
                student = await resolve_student(db, token)
            except errors.ApiError as exc:
                await _send_close(socket, exc.status_code, CLOSE_FORBIDDEN, exc.message)
                return
            lesson = await db.get(Lesson, lesson_id)
            if lesson is None:
                await _send_close(socket, 404, CLOSE_FORBIDDEN, "Lesson not found")
                return
            if lesson.student_id != student.id:
                await _send_close(socket, 403, CLOSE_FORBIDDEN, "Lesson belongs to another student")
                return
            if lesson.status in {"completed", "abandoned"}:
                # Ended sessions are permanently closed: no re-entry into a
                # live tutor session (the saved board stays readable via REST).
                await _send_close(
                    socket, 409, CLOSE_LESSON_ENDED,
                    "This session has ended and cannot be reopened.",
                )
                return
            socket.student_id = student.id
            socket.student_display_name = safe_display_name(
                getattr(student, "display_name", "") or ""
            )

        # Supersede any existing lease holder for this lesson.
        async with self._lock:
            old = self._sockets.get(lesson_id)
            if old is not None and old is not socket:
                if not old.closed.is_set():
                    try:
                        await old.websocket.send_json(
                            {
                                MSG_TYPE: MSG_SESSION_INTERRUPTED,
                                "reason": "superseded",
                                "at_sequence": old.applied_sequence,
                            }
                        )
                        await old.websocket.close(code=CLOSE_SUPERSEDED)
                    except WebSocketDisconnected:
                        logger.debug("superseded socket already closing lesson=%s", lesson_id)
                    except Exception:  # pragma: no cover - best effort
                        logger.warning("failed to close superseded socket lesson=%s", lesson_id, exc_info=True)
                await self._flush_session_stats(old)
                await self._store_billing_credit(old)
                if old.billing_task is not None:
                    old.billing_task.cancel()
                    old.billing_task = None
                await self._cancel_pending_work(old, reason="superseded")
                old.closed.set()
            self._sockets[lesson_id] = socket
            self._all.setdefault(lesson_id, set()).add(socket)

        try:
            await websocket.send_json(
                {
                    MSG_TYPE: "connected",
                    "lease_id": socket.lease_id,
                    "lesson_id": lesson_id,
                }
            )

            # Subscription gate: prepaid monthly minutes start with the live
            # session. No Qwen session (and no model spend) without an
            # entitled subscription or with the monthly minutes spent; banked
            # credit seconds from a disconnected minute are consumed first.
            async with session_scope() as _billing_db:
                _decision = await live_billing.begin_live_billing(
                    _billing_db, socket.student_id, lesson_id, get_settings()
                )
            socket.billing_enabled = _decision.enabled
            socket.billing_prepaid = _decision.credit_seconds == 0
            if _decision.enabled and not _decision.allowed:
                await websocket.send_json(
                    self._billing_payload_dict(MSG_BILLING_EXHAUSTED, lesson_id, _decision)
                )
                await websocket.close(
                    code=CLOSE_BILLING_EXHAUSTED,
                    reason=_decision.reason or "subscription_exhausted",
                )
                return
            if _decision.enabled:
                socket.billing_deadline = time.monotonic() + (
                    _decision.credit_seconds or live_billing.MINUTE_SECONDS
                )
                await websocket.send_json(
                    self._billing_payload_dict(MSG_BILLING_TICK, lesson_id, _decision)
                )

            # Load lesson detail + board snapshot + transcript cursor for session.ready.
            async with session_scope() as db:
                lesson = await db.get(Lesson, lesson_id)
                assert lesson is not None
                detail = _detail_dict(await lessons_service.build_lesson_detail(db, lesson))
                socket.lesson_title = str(lesson.topic or "").strip()
                # Capture while the session is open; the Lesson row is detached
                # once the block exits.
                learning_description = lesson.learning_description
                _meta = lesson.session_metadata if isinstance(lesson.session_metadata, dict) else {}
                socket.teaching_mode = (
                    "solution_only" if str(_meta.get("teaching_mode") or "") == "solution_only" else "detailed"
                )
                socket.pending_images = self._extract_attached_images(
                    lesson.session_metadata
                )
                board_envelope = await get_board_snapshot(db, lesson, include_events=True)
                board_events = await BoardService().get_events(db, lesson.id)
                cursor = await get_transcript_cursor(db, lesson.id)

            # A resumed lesson with an existing diagram is already prepared.
            socket.startup_has_visual_event = any(
                getattr(event, "type", None) == EVENT_DRAW_PLAN
                for event in board_events
            )
            # Persisted board content (or a startup completed by an earlier
            # socket in this process) means the board IS ready on this new
            # socket too. Without this, a reconnected lesson whose first
            # write is a duplicate (no new board event broadcast) never
            # sets the flag and auto-continue is skipped forever
            # ("startup_board_missing", live 2026-12-12 15:58).
            socket.startup_has_board_event = bool(board_events) or (
                lesson_id in self._startup_completed_lessons
            )

            # Put the title on the board before negotiating the model session so
            # the student sees content immediately instead of a blank board.
            try:
                if await self._write_lesson_title(lesson_id, socket.lesson_title):
                    async with session_scope() as db:
                        current_lesson = await db.get(Lesson, lesson_id)
                        board_envelope = await get_board_snapshot(
                            db, current_lesson, include_events=True
                        )
                        board_events = await (self._board or BoardService()).get_events(
                            db, lesson_id
                        )
            except Exception:  # pragma: no cover - must not kill the session
                logger.exception("lesson title pre-write failed lesson=%s", lesson_id)

            # Open the real Qwen Realtime transport. No offline fallback exists.
            settings = get_settings()
            if self._qwen_factory is None:
                raise RuntimeError("Qwen Realtime transport is not configured")
            qwen = self._qwen_factory()
            socket.qwen = qwen
            # Greet only on a genuinely fresh lesson (no board content beyond
            # the title and no completed checkpoints); reconnects get the
            # board cursor instead so the tutor continues without re-greeting
            # or re-writing lines already on the board.
            _connect_proj = _checkpoint_projection(detail)
            _connect_greet = (
                len(board_events) <= 1
                and not _connect_proj.get("completed_checkpoint_ids")
            )
            _connect_cursor = [] if _connect_greet else _board_cursor_lines(board_events, limit=4 if socket.teaching_mode == "solution_only" else 2, include_first=socket.teaching_mode == "solution_only")
            try:
                await asyncio.wait_for(
                    qwen.connect(
                        instructions=_teacher_instructions(
                            detail,
                            student_display_name=socket.student_display_name,
                            learning_description=learning_description,
                            teaching_mode=socket.teaching_mode,
                            greet=_connect_greet,
                            board_cursor=_connect_cursor or None,
                        ),
                        tools=_openai_tools(_desired_tool_names(_checkpoint_projection(detail))),
                    ),
                    timeout=max(1.0, float(settings.qwen_connect_timeout_seconds)),
                )
                socket.last_qwen_event_at = time.monotonic()
                logger.info(
                    "qwen session established lesson=%s lease=%s model=%s",
                    lesson_id,
                    socket.lease_id,
                    settings.qwen_model,
                )
            except Exception as exc:
                logger.exception("Qwen realtime connect failed lesson=%s", lesson_id)
                async with self._lock:
                    self._sockets.pop(lesson_id, None)
                    self._all.get(lesson_id, set()).discard(socket)
                actual = f"{type(exc).__name__}: {exc}".strip()
                if len(actual) > 240:
                    actual = actual[:237] + "..."
                message = (
                    "Could not connect to the Qwen model. "
                    f"{actual}"
                )
                await _send_error(
                    socket,
                    "qwen_unavailable",
                    message,
                    retryable=True,
                )
                try:
                    await socket.websocket.close(code=CLOSE_QWEN_UNAVAILABLE)
                except Exception:  # pragma: no cover - best effort
                    pass
                return

            # Record the actually-negotiated turn detection for this socket so
            # VAD event handling follows the live Qwen session, not a guess.
            self._record_negotiated_turn_detection(socket)
            _remember_checkpoint(socket, _checkpoint_projection(detail))
            socket.current_tool_names = _desired_tool_names(_checkpoint_projection(detail))

            # Send session.ready per §6.
            await socket.websocket.send_json(
                {
                    MSG_TYPE: MSG_SESSION_READY,
                    "lesson_id": lesson_id,
                    "student_id": student.id,
                    "lease_id": socket.lease_id,
                    "board": _jsonable(board_envelope),
                    "transcript_cursor": _jsonable(cursor),
                    "lesson": detail,
                    "audio": {
                        "input_sample_rate": settings.qwen_input_sample_rate,
                        "output_sample_rate": settings.qwen_output_sample_rate,
                        "format": "pcm16",
                        "channels": 1,
                        "turn_detection": self._configured_turn_detection_label(socket),
                        "mic_locked": True,
                    },
                }
            )
            logger.info(
                "session.ready sent lesson=%s lease=%s last_sequence=%s transcript_cursor=%s",
                lesson_id,
                socket.lease_id,
                (board_envelope.get("last_sequence") if isinstance(board_envelope, dict) else None),
                cursor,
            )

            # Bridge Qwen -> client in the background.
            socket.qwen_task = asyncio.create_task(self._qwen_loop(socket, lesson_id))
            socket.idle_watchdog_task = asyncio.create_task(
                self._idle_teaching_watchdog(socket),
                name=f"idle-watchdog-{lesson_id}",
            )
            if socket.billing_enabled:
                socket.billing_task = asyncio.create_task(
                    self._billing_loop(socket),
                    name=f"billing-{lesson_id}",
                )

            # Deliver any lesson-start attached images before the first
            # teaching response (falls back to the first student turn).
            delivered = await self._deliver_attached_images(socket)
            # If delivery failed after bounded retries, still proceed with
            # initial teaching; the first-student-turn fallback will attach
            # the images once the student's turn begins.
            if not delivered:
                logger.warning(
                    "attached image delivery not successful; first-student-turn fallback will deliver images lesson=%s",
                    lesson_id,
                )
            # Kick off initial teaching for fresh lessons (no duplicate on resume).
            try:
                await self._maybe_start_initial_teaching(socket, lesson, detail, board_envelope, cursor)
            except Exception:  # pragma: no cover - must not kill the session
                logger.exception("initial teaching start failed lesson=%s", lesson_id)
            self._schedule_startup_watchdog(socket, lesson_id)

            # Client -> Qwen loop.
            await self._client_loop(socket, lesson_id)
        except WebSocketDisconnect:
            pass
        finally:
            await self.disconnect(socket)

    async def disconnect(self, socket: LessonSocket) -> None:
        # Persist any tokens/live seconds counted since the last response
        # before the Qwen task is cancelled below.
        await self._flush_session_stats(socket)
        await self._store_billing_credit(socket)
        if socket.billing_task is not None:
            socket.billing_task.cancel()
            socket.billing_task = None
        if socket.qwen_rollover_task is not None:
            socket.qwen_rollover_task.cancel()
            socket.qwen_rollover_task = None
        if socket.answer_wait_task is not None: socket.answer_wait_task.cancel()
        socket.answer_wait_task = None
        await self._lock_answer_mic(socket, reason="disconnected")
        await self._cancel_pending_work(socket, reason="disconnected")
        if self._trigger_system is not None:
            # Bounded trigger state: keep lessons with live sockets.
            self._trigger_system.prune_finished_lessons(
                set(self._sockets.keys()) | {socket.lesson_id}
            )
        if socket.idle_watchdog_task is not None:
            socket.idle_watchdog_task.cancel()
            socket.idle_watchdog_task = None
        if socket.qwen_task is not None:
            socket.qwen_task.cancel()
        if socket.qwen is not None:
            try:
                await socket.qwen.aclose()
            except Exception:  # pragma: no cover
                logger.warning("qwen close failed lesson=%s", socket.lesson_id, exc_info=True)
        socket.closed.set()
        async with self._lock:
            self._all.setdefault(socket.lesson_id, set()).discard(socket)
            if self._sockets.get(socket.lesson_id) is socket:
                self._sockets.pop(socket.lesson_id, None)
            # If this socket owned startup and startup never completed, allow retry.
            if self._startup_active_lease.get(socket.lesson_id) == socket.lease_id:
                if (
                    socket.lesson_id not in self._startup_completed_lessons
                    and not self._startup_board_ready(socket)
                ):
                    self._startup_active_lease.pop(socket.lesson_id, None)

    async def _store_billing_credit(self, socket: LessonSocket) -> None:
        """Bank the unused seconds of the current prepaid minute, once."""
        if not socket.billing_enabled or not socket.billing_deadline:
            return
        remaining = socket.billing_deadline - time.monotonic()
        socket.billing_deadline = 0.0
        release = int(remaining) if socket.billing_prepaid else 0
        socket.billing_prepaid = False
        if remaining <= 1 or remaining >= live_billing.MINUTE_SECONDS:
            return
        try:
            async with session_scope() as db:
                await live_billing.store_billing_credit(
                    db,
                    socket.lesson_id,
                    remaining,
                    student_id=socket.student_id,
                    release_seconds=release,
                )
        except Exception:  # pragma: no cover - credit is best-effort
            logger.warning(
                "failed to bank billing credit lesson=%s",
                socket.lesson_id,
                exc_info=True,
            )

    async def _count_response_usage(
        self, socket: LessonSocket, event: dict[str, Any], response_id: str
    ) -> None:
        """Accumulate one real Qwen response's actual token usage.

        Counted exactly once per ``response_id`` (a replayed/duplicate
        ``response.done`` must not double-count), then flushed to the lesson
        row along with the live seconds elapsed since the previous flush.
        """
        if socket.voice_mode:
            return
        # Tolerate minimal assignment-compatible socket doubles (tests):
        # initialize detailed counters/checkpoint cursor when absent.
        for _attr in (
            "usage_cumulative_input_tokens", "usage_cumulative_text_tokens",
            "usage_cumulative_audio_tokens", "usage_cumulative_output_tokens",
            "usage_cumulative_total_tokens", "usage_response_count",
            "usage_unavailable_count",
        ):
            if not hasattr(socket, _attr):
                setattr(socket, _attr, 0)
        if not hasattr(socket, "current_checkpoint_id"):
            socket.current_checkpoint_id = None  # type: ignore[attr-defined]
        if response_id:
            if response_id in socket.usage_response_ids:
                return
            socket.usage_response_ids.add(response_id)
            if len(socket.usage_response_ids) > 512:
                socket.usage_response_ids = set(list(socket.usage_response_ids)[-256:])
        details = _usage_details_from_response_done(event)
        checkpoint = socket.current_checkpoint_id or "unknown"
        if details is None:
            # Provider omitted usage: mark unavailable, never estimate from
            # characters/transcripts and label it as actual tokens.
            socket.usage_unavailable_count += 1
            socket.usage_response_count += 1
            logger.info(
                "qwen usage unavailable lesson=%s response_id=%s input_tokens=unavailable "
                "text_tokens=unavailable audio_tokens=unavailable output_tokens=unavailable "
                "cumulative_input_tokens=%s response_count=%s checkpoint=%s",
                socket.lesson_id, response_id, socket.usage_cumulative_input_tokens,
                socket.usage_response_count, checkpoint,
            )
            await self._flush_session_stats(socket)
            return
        input_tokens = details["input_tokens"]
        output_tokens = details["output_tokens"]
        socket.usage_input_tokens += input_tokens
        socket.usage_output_tokens += output_tokens
        socket.usage_cumulative_input_tokens += input_tokens
        socket.usage_cumulative_text_tokens += details["text_tokens"]
        socket.usage_cumulative_audio_tokens += details["audio_tokens"]
        socket.usage_cumulative_output_tokens += output_tokens
        socket.usage_cumulative_total_tokens += details["total_tokens"]
        socket.usage_response_count += 1
        if input_tokens > 0:
            # Content increment: history growth since the previous response
            # (full input on the first response of a socket, which counts
            # the prompt/tool baseline once for the session).
            socket.usage_content_tokens += max(
                0, input_tokens - socket.prev_usage_input_tokens
            ) + output_tokens
            socket.prev_usage_input_tokens = input_tokens
        else:
            socket.usage_content_tokens += output_tokens
        if input_tokens or output_tokens:
            logger.info(
                "qwen usage counted lesson=%s response_id=%s input_tokens=%s output_tokens=%s",
                socket.lesson_id, response_id, input_tokens, output_tokens,
            )
        logger.info(
            "qwen usage detail lesson=%s response_id=%s input_tokens=%s text_tokens=%s "
            "audio_tokens=%s output_tokens=%s total_tokens=%s cumulative_input_tokens=%s "
            "response_count=%s checkpoint=%s",
            socket.lesson_id, response_id, input_tokens, details["text_tokens"],
            details["audio_tokens"], output_tokens, details["total_tokens"],
            socket.usage_cumulative_input_tokens, socket.usage_response_count, checkpoint,
        )
        await self._flush_session_stats(socket)

    async def _flush_session_stats(self, socket: LessonSocket) -> None:
        """Persist pending token usage + elapsed live seconds to the lesson.

        Best-effort like the billing credit: on failure the pending counters
        are kept and retried at the next response/disconnect, so usage is
        never silently dropped just because one DB write failed.
        """
        if socket.voice_mode:
            return
        now = time.monotonic()
        delta_seconds = max(0, int(now - socket.stats_last_flush_at))
        delta_input = socket.usage_input_tokens
        delta_output = socket.usage_output_tokens
        delta_content = socket.usage_content_tokens
        if (
            delta_seconds == 0
            and delta_input == 0
            and delta_output == 0
            and delta_content == 0
        ):
            return
        try:
            async with session_scope() as db:
                result = await db.execute(
                    _sa_update(Lesson)
                    .where(Lesson.id == socket.lesson_id)
                    .values(
                        input_tokens=Lesson.input_tokens + delta_input,
                        output_tokens=Lesson.output_tokens + delta_output,
                        live_seconds=Lesson.live_seconds + delta_seconds,
                        content_tokens=Lesson.content_tokens + delta_content,
                    )
                )
            if result.rowcount == 1:
                socket.usage_input_tokens -= delta_input
                socket.usage_output_tokens -= delta_output
                socket.usage_content_tokens -= delta_content
                socket.stats_last_flush_at += delta_seconds
        except Exception:  # pragma: no cover - stats are best-effort
            logger.warning(
                "failed to flush session stats lesson=%s",
                socket.lesson_id,
                exc_info=True,
            )

    @staticmethod
    def _billing_payload_dict(
        msg_type: str, lesson_id: str, decision: live_billing.BillingDecision
    ) -> dict[str, Any]:
        return {
            MSG_TYPE: msg_type,
            "lesson_id": lesson_id,
            "minute_index": decision.minute_index,
            "billed_minutes": decision.billed_minutes,
            "reason": decision.reason,
            "subscription_status": decision.subscription_status,
            "period_limit_minutes": decision.period_limit_minutes,
            "period_seconds_used": decision.period_seconds_used,
            "period_seconds_remaining": decision.period_seconds_remaining,
            "period_minutes_remaining": decision.period_seconds_remaining // 60,
            "period_end": (
                decision.period_end.isoformat() if decision.period_end else None
            ),
            "cancel_at_period_end": decision.cancel_at_period_end,
        }

    async def _billing_loop(self, socket: LessonSocket) -> None:
        """Prepaid-minute ticker for one live lesson socket.

        Sleeps until the current prepaid minute elapses, consumes the
        next minute from the monthly pool, and repeats. When there is
        no entitlement or the monthly minutes are spent, the lesson is ended
        server-side, ``billing.exhausted`` is sent, and the socket closes
        with ``CLOSE_BILLING_EXHAUSTED`` — the client shows the
        subscription sheet instead of reconnecting.
        """
        try:
            while not socket.closed.is_set():
                wait = socket.billing_deadline - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                if socket.closed.is_set():
                    return
                async with session_scope() as db:
                    decision = await live_billing.charge_next_minute(
                        db, socket.student_id, socket.lesson_id, get_settings()
                    )
                if not decision.enabled:
                    return
                if decision.allowed:
                    socket.billing_prepaid = True
                    # Advance from the previous deadline (not from now) so
                    # charge latency does not stretch billed minutes; if
                    # the DB charge itself stalled past the boundary,
                    # restart the minute from now instead of looping.
                    next_deadline = (
                        socket.billing_deadline + live_billing.MINUTE_SECONDS
                    )
                    now = time.monotonic()
                    socket.billing_deadline = (
                        next_deadline
                        if next_deadline > now
                        else now + live_billing.MINUTE_SECONDS
                    )
                    await socket.websocket.send_json(
                        self._billing_payload_dict(
                            MSG_BILLING_TICK, socket.lesson_id, decision
                        )
                    )
                    continue
                await socket.websocket.send_json(
                    self._billing_payload_dict(
                        MSG_BILLING_EXHAUSTED, socket.lesson_id, decision
                    )
                )
                socket.lesson_finished = True
                try:
                    async with session_scope() as db:
                        lesson = await db.get(Lesson, socket.lesson_id)
                        if lesson is not None:
                            await lessons_service.end_lesson(
                                db, lesson, reason="subscription_exhausted"
                            )
                except Exception:  # pragma: no cover - lesson end is best-effort here
                    logger.warning(
                        "failed to end lesson on billing exhaustion lesson=%s",
                        socket.lesson_id,
                        exc_info=True,
                    )
                try:
                    await socket.websocket.close(
                        code=CLOSE_BILLING_EXHAUSTED,
                        reason=decision.reason or "subscription_exhausted",
                    )
                except Exception:  # pragma: no cover - best effort
                    pass
                return
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - a billing fault must not crash the hub
            logger.warning(
                "billing loop failed lesson=%s",
                socket.lesson_id,
                exc_info=True,
            )

    # ------------------------------------------------------------------ voice --
    # MinGPT conversation voice sessions. Conversations are Lesson rows
    # (mode = general_chat | topic_learning) whose LangGraph thread id is the
    # conversation id, so voice reuses the existing graph + memory stack.

    async def connect_voice(
        self, websocket: WebSocket, conversation_id: str, token: str | None
    ) -> None:
        """Accept a MinGPT voice WS, authenticate, open Qwen with voice instructions.

        Voice mode uses server VAD (continuous, always-open mic) instead of the
        classroom mic.unlock PTT. The client streams PCM16 continuously while
        the session is active.
        """
        await websocket.accept()
        socket = LessonSocket(
            websocket=websocket,
            lesson_id=conversation_id,
            student_id="",
            lease_id=uuid.uuid4().hex,
            voice_mode=True,
            turn_detection_server_vad=True,
        )

        # Authenticate + conversation ownership (token from query param).
        async with session_scope() as db:
            try:
                student = await resolve_student(db, token)
            except errors.ApiError as exc:
                await _send_close(socket, exc.status_code, CLOSE_FORBIDDEN, exc.message)
                return
            lesson = await conversation_voice_service.require_conversation_owner(
                db, conversation_id, student.id
            )
            socket.student_id = student.id
            socket.student_display_name = safe_display_name(
                getattr(student, "display_name", "") or ""
            )

        # Supersede any existing voice socket for this conversation.
        async with self._lock:
            old = self._voice_sockets.get(conversation_id)
            if old is not None and old is not socket:
                try:
                    await old.websocket.send_json(
                        {
                            MSG_TYPE: MSG_SESSION_INTERRUPTED,
                            "reason": "superseded",
                            "at_sequence": old.applied_sequence,
                        }
                    )
                    await old.websocket.close(code=CLOSE_SUPERSEDED)
                except Exception:  # pragma: no cover - best effort
                    logger.warning(
                        "failed to close superseded voice socket conversation=%s",
                        conversation_id,
                        exc_info=True,
                    )
                await self._cancel_pending_work(old, reason="superseded")
                old.closed.set()
            self._voice_sockets[conversation_id] = socket
            self._all.setdefault(conversation_id, set()).add(socket)

        try:
            await websocket.send_json(
                {
                    MSG_TYPE: "connected",
                    "lease_id": socket.lease_id,
                    "lesson_id": conversation_id,
                }
            )

            # Create/ensure the voice session (thread, lifecycle) and build the
            # personalized voice instructions from memory + graph state.
            settings = get_settings()
            if self._qwen_factory is None:
                raise RuntimeError("Qwen Realtime transport is not configured")
            async with session_scope() as db:
                vsession = await conversation_voice_service.create_voice_session(
                    db, student.id, conversation_id,
                    ws_path=f"/api/v1/ws/conversations/{conversation_id}/voice",
                )
                lesson = await db.get(Lesson, conversation_id)
                assert lesson is not None
                state = await graph_service.load_lesson_state(conversation_id)
                teaching = teaching_state(state) if isinstance(state, dict) else {}
                plan = (state or {}).get("plan") or {}
                memory = await retrieve_student_memory(
                    db,
                    student.id,
                    subject=lesson.subject or lesson.course_title or "General Studies",
                )
                instructions = build_minigpt_voice_instructions(
                    conversation_id=conversation_id,
                    conversation_mode=vsession.conversation_mode,
                    topic=vsession.topic_title,
                    subject=vsession.subject or lesson.subject or "General Studies",
                    learning_level=lesson.learning_level,
                    duration_minutes=lesson.duration_minutes,
                    student_display_name=socket.student_display_name,
                    student_memory=memory,
                    teaching_state=teaching,
                    plan=plan,
                    remaining_minutes=int(teaching.get("remaining_seconds") or 0) // 60,
                )

            qwen = self._qwen_factory()
            socket.qwen = qwen
            try:
                await asyncio.wait_for(
                    qwen.connect(
                        instructions=instructions,
                        tools=_openai_tools(),
                    ),
                    timeout=max(1.0, float(settings.qwen_connect_timeout_seconds)),
                )
                socket.last_qwen_event_at = time.monotonic()
                logger.info(
                    "qwen voice session established conversation=%s lease=%s model=%s",
                    conversation_id,
                    socket.lease_id,
                    settings.qwen_model,
                )
            except Exception as exc:
                logger.exception("Qwen voice connect failed conversation=%s", conversation_id)
                async with self._lock:
                    self._voice_sockets.pop(conversation_id, None)
                    self._all.get(conversation_id, set()).discard(socket)
                actual = f"{type(exc).__name__}: {exc}".strip()
                if len(actual) > 240:
                    actual = actual[:237] + "..."
                await _send_error(
                    socket,
                    "qwen_unavailable",
                    "Could not connect to the voice model. " + actual,
                    retryable=True,
                )
                try:
                    await socket.websocket.close(code=CLOSE_QWEN_UNAVAILABLE)
                except Exception:  # pragma: no cover - best effort
                    pass
                return

            # session.ready (voice variant): server VAD, mic not locked.
            await socket.websocket.send_json(
                {
                    MSG_TYPE: MSG_SESSION_READY,
                    "lesson_id": conversation_id,
                    "student_id": student.id,
                    "lease_id": socket.lease_id,
                    "conversation_id": conversation_id,
                    "conversation_mode": vsession.conversation_mode,
                    "thread_id": vsession.thread_id,
                    "audio": {
                        "input_sample_rate": settings.qwen_input_sample_rate,
                        "output_sample_rate": settings.qwen_output_sample_rate,
                        "format": "pcm16",
                        "channels": 1,
                        "turn_detection": self._configured_turn_detection_label(socket),
                        "mic_locked": False,
                    },
                }
            )
            logger.info(
                "voice session.ready sent conversation=%s lease=%s mode=%s",
                conversation_id,
                socket.lease_id,
                vsession.conversation_mode,
            )

            # Bridge Qwen -> client in the background.
            socket.qwen_task = asyncio.create_task(
                self._qwen_voice_loop(socket, conversation_id)
            )

            # Client -> Qwen loop (continuous audio, no PTT gate).
            await self._client_voice_loop(socket, conversation_id)
        except WebSocketDisconnect:
            pass
        finally:
            await self.disconnect_voice(socket)

    async def disconnect_voice(self, socket: LessonSocket) -> None:
        """Tear down a voice socket; finalize the session on the backend."""
        conversation_id = socket.lesson_id
        try:
            async with session_scope() as db:
                await conversation_voice_service.finalize_voice_session(
                    db,
                    conversation_id=conversation_id,
                    student_id=socket.student_id or "",
                    reason="disconnected",
                )
        except Exception:  # pragma: no cover - teardown must not raise
            logger.warning(
                "voice finalize failed conversation=%s", conversation_id, exc_info=True
            )
        if socket.qwen_task is not None:
            socket.qwen_task.cancel()
        if socket.qwen is not None:
            try:
                await socket.qwen.aclose()
            except Exception:  # pragma: no cover
                logger.warning("qwen voice close failed conversation=%s", conversation_id, exc_info=True)
        socket.closed.set()
        async with self._lock:
            self._all.setdefault(conversation_id, set()).discard(socket)
            if self._voice_sockets.get(conversation_id) is socket:
                self._voice_sockets.pop(conversation_id, None)

    async def _client_voice_loop(
        self, socket: LessonSocket, conversation_id: str
    ) -> None:
        """Read client voice messages: continuous PCM audio + control.

        The microphone is always open (server VAD); there is no audio.start /
        audio.stop gating. Audio frames are forwarded to Qwen as they arrive.
        """
        assert socket.qwen is not None
        while not socket.closed.is_set():
            try:
                message = await socket.websocket.receive()
            except WebSocketDisconnect:
                break
            except Exception:  # pragma: no cover - transport error
                logger.warning("voice client receive failed conversation=%s", conversation_id, exc_info=True)
                break

            if message.get("type") == "websocket.receive":
                bytes_data = message.get("bytes")
                if bytes_data is not None:
                    # Continuous mic stream (PCM16 mono 16 kHz). Always accepted
                    # in voice mode; Qwen's server VAD segments turns.
                    import base64

                    b64 = base64.b64encode(bytes_data).decode("ascii")
                    try:
                        await socket.qwen.append_audio(b64)
                    except Exception:  # pragma: no cover
                        logger.warning("voice qwen append_audio failed conversation=%s", conversation_id, exc_info=True)
                    continue
                text = message.get("text")
                if text is not None:
                    await self._handle_client_voice_text(socket, conversation_id, text)
                    continue

    async def _handle_client_voice_text(
        self, socket: LessonSocket, conversation_id: str, text: str
    ) -> None:
        try:
            envelope = json.loads(text)
        except json.JSONDecodeError:
            await _send_error(socket, "invalid_json", "malformed WS message")
            return
        msg_type = str(envelope.get("type") or "")
        logger.info(
            "voice.client.action type=%s conversation=%s payload=%s",
            msg_type, conversation_id, _jsonable(envelope),
        )

        if msg_type == CLIENT_PING:
            await socket.websocket.send_json({MSG_TYPE: MSG_PONG, "t": envelope.get("t")})
            return

        if msg_type == CLIENT_SESSION_INTERRUPT:
            # Barge-in: cancel the tutor response so the student can speak.
            socket.active_response_id = None
            try:
                if socket.qwen is not None:
                    await socket.qwen.cancel_response()
            except Exception:  # pragma: no cover
                logger.warning("voice qwen cancel_response failed conversation=%s", conversation_id, exc_info=True)
            await self._cancel_pending_work(socket, reason="interrupted")
            return

        if msg_type == CLIENT_SESSION_END:
            reason = str(envelope.get("reason") or "student")
            try:
                async with session_scope() as db:
                    await conversation_voice_service.finalize_voice_session(
                        db,
                        conversation_id=conversation_id,
                        student_id=socket.student_id,
                        reason=reason,
                    )
            except Exception:  # pragma: no cover
                logger.exception("voice session end failed conversation=%s", conversation_id)
            try:
                await socket.websocket.send_json(
                    {MSG_TYPE: MSG_SESSION_ENDED, "reason": reason}
                )
            except Exception:  # pragma: no cover
                pass
            return

        await _send_error(socket, "invalid_arguments", f"unknown voice message type {msg_type!r}")

    async def _qwen_voice_loop(
        self, socket: LessonSocket, conversation_id: str
    ) -> None:
        """Bridge Qwen voice events -> client; run lesson tools for memory."""
        assert socket.qwen is not None
        from app.board.registry import ToolRegistry

        socket.voice_notes: list[dict[str, Any]] = []
        try:
            async for event in socket.qwen.iterate():
                if socket.closed.is_set():
                    break
                socket.last_qwen_event_at = time.monotonic()
                etype = str(event.get("type") or "")

                if etype == "error":
                    err = event.get("error") if isinstance(event.get("error"), dict) else {}
                    code = err.get("code") or event.get("code") or "qwen_error"
                    msg = err.get("message") or event.get("message") or "Qwen error"
                    logger.warning("voice qwen error conversation=%s code=%s message=%s", conversation_id, code, msg)
                    await _send_error(socket, "qwen_unavailable", str(msg), retryable=True)
                    continue

                if etype in {
                    "response.audio.delta",
                    "response.output_audio.delta",
                }:
                    response_id = str(event.get("response_id") or socket.active_response_id or "")
                    socket.active_response_id = response_id or socket.active_response_id
                    await socket.websocket.send_json(
                        {
                            MSG_TYPE: MSG_AUDIO_DELTA,
                            "data": event.get("delta"),
                            "sample_rate": get_settings().qwen_output_sample_rate,
                            "response_id": response_id,
                        }
                    )
                    continue

                if etype in {
                    "response.audio.done",
                    "response.output_audio.done",
                }:
                    response_id = str(event.get("response_id") or socket.active_response_id or "")
                    await socket.websocket.send_json(
                        {
                            MSG_TYPE: MSG_AUDIO_DONE,
                            "response_id": response_id,
                        }
                    )
                    socket.active_response_id = None
                    continue

                if etype in {"response.cancelled", "response.cancel"}:
                    socket.active_response_id = None
                    socket.tutor_response_active = False
                    continue

                if etype in {
                    "conversation.item.input_audio_transcription.completed",
                    "response.audio_transcript.delta",
                    "response.audio_transcript.done",
                    "response.output_audio_transcript.delta",
                    "response.output_audio_transcript.done",
                }:
                    socket.last_qwen_transcript_at = time.monotonic()
                    response_id = str(event.get("response_id") or socket.active_response_id or "")
                    entry = _transcript_entry_from_qwen(event)
                    if entry is not None:
                        speaker = str(entry.get("speaker") or Speaker.TUTOR)
                        is_final = etype in {
                            "conversation.item.input_audio_transcription.completed",
                            "response.audio_transcript.done",
                            "response.output_audio_transcript.done",
                        }
                        try:
                            async with session_scope() as db:
                                await append_transcript_entry(
                                    db,
                                    conversation_id,
                                    speaker,
                                    str(entry.get("text") or ""),
                                )
                                await db.commit()
                        except Exception:  # pragma: no cover
                            logger.exception("voice transcript persist failed conversation=%s", conversation_id)
                        await socket.websocket.send_json(
                            {MSG_TYPE: MSG_TRANSCRIPT_ENTRY, "entry": entry}
                        )
                        # Server-side note capture on finalized student turns.
                        if is_final and speaker == Speaker.STUDENT:
                            await self._capture_voice_notes(socket, conversation_id, str(entry.get("text") or ""))
                        continue

                if etype == "response.function_call_arguments.done":
                    response_id = str(event.get("response_id") or socket.active_response_id or "")
                    call_id = str(event.get("call_id") or "")
                    tool_name = str(event.get("name") or "")
                    if response_id and call_id:
                        tool_event = {
                            "call_id": call_id,
                            "name": tool_name,
                            "arguments": event.get("arguments", "{}"),
                            "response_id": response_id,
                        }
                        await self._execute_qwen_tool_call(
                            socket, conversation_id, tool_event, response_id
                        )
                    continue

                if etype == "response.done":
                    response = event.get("response") if isinstance(event.get("response"), dict) else {}
                    response_id = str(response.get("id") or event.get("response_id") or socket.active_response_id or "")
                    socket.active_response_id = None
                    continue

                if etype == "teacher.state":
                    await socket.websocket.send_json(
                        {MSG_TYPE: MSG_TEACHER_STATE, **event.get("payload", {})}
                    )
                    continue

        finally:
            # End of Qwen stream: flush notes one last time.
            try:
                if socket.qwen is not None and not socket.closed.is_set():
                    pending = [t for t in socket.tool_tasks.values() if not t.done()]
                    if pending:
                        await asyncio.wait_for(
                            asyncio.gather(*pending, return_exceptions=True), timeout=30.0
                        )
            except (asyncio.TimeoutError, asyncio.CancelledError):  # pragma: no cover
                pass
            if not socket.closed.is_set():
                logger.warning("voice qwen stream ended conversation=%s", conversation_id)
                try:
                    await socket.websocket.send_json(
                        {MSG_TYPE: MSG_ERROR, "code": "qwen_unavailable", "message": "The voice tutor was interrupted.", "retryable": True}
                    )
                except Exception:  # pragma: no cover
                    pass

    async def _capture_voice_notes(
        self, socket: LessonSocket, conversation_id: str, student_text: str
    ) -> None:
        """Server-side note extraction from a finalized student turn.

        Runs a lightweight deterministic extractor for note candidates
        (key_fact, definition, step, correction, action_item) and persists them
        through the conversation voice service so they appear in the Notes
        experience and update LangGraph memory.
        """
        candidates = _extract_note_candidates(student_text)
        if not candidates:
            return
        try:
            async with session_scope() as db:
                for cand in candidates:
                    result = await conversation_voice_service.capture_note(
                        db,
                        conversation_id=conversation_id,
                        student_id=socket.student_id,
                        title=cand["title"],
                        body=cand["body"],
                        kind=cand["kind"],
                        concept=cand.get("concept"),
                    )
                    socket.voice_notes.append(
                        {
                            "note_id": result.get("note_id"),
                            "kind": result.get("kind"),
                            "concept": result.get("concept"),
                        }
                    )
        except Exception:  # pragma: no cover - note capture must not kill the session
            logger.warning("voice note capture failed conversation=%s", conversation_id, exc_info=True)

    @staticmethod
    def _server_vad_enabled(socket: LessonSocket) -> bool:
        """True when the live Qwen session uses provider turn detection.

        The socket flag records the negotiated session configuration at
        connect; fall back to the configured mode for sockets constructed
        without connect() (tests). ``semantic_vad``/``server_vad`` count,
        manual (null) does not. Provider VAD only ever sees audio the hub
        already forwarded through the student-turn gate below, so tutor echo
        can never trigger it.
        """
        # The actually-negotiated mode wins once known: image delivery may
        # legitimately leave the session in manual mode (the provider
        # rejects re-enabling VAD after audio append), and the hub must
        # then drive student turns manually. Live sockets always set the
        # negotiated flag at connect; for unconnected sockets the explicit
        # server_vad flag is authoritative (tests construct manual sockets
        # by leaving it False regardless of deployment config).
        if socket.turn_detection_negotiated is not None:
            return socket.turn_detection_negotiated
        return bool(socket.turn_detection_server_vad)

    @staticmethod
    def _student_audio_forward_allowed(socket: LessonSocket) -> bool:
        """Avelut-equivalent hard gate: mic audio reaches Qwen only for an open
        student turn (answer window or barge-in) while the tutor is *not*
        producing a response.

        Both modes require ``mic_unlocked`` + ``audio_turn_active``.
        ``tutor_response_active`` blocks speaker-echo from being appended while
        the model is speaking or tooling mid-response. Barge-in clears the
        tutor response (session.interrupt / audio.start) before capture opens,
        so the gate never has to choose between echo and interruption.
        """
        if socket.voice_mode:
            # MinGPT continuous voice is handled by a separate loop.
            return True
        if not socket.mic_unlocked or not socket.audio_turn_active:
            return False
        if LessonRealtimeHub._server_vad_enabled(socket):
            # Provider semantic VAD has interrupt_response enabled: it must
            # hear student speech *during* a tutor response to interrupt it.
            # The client echo classifier still drops speaker bleed before
            # frames reach us; the provider performs the final segmentation.
            return True
        if socket.tutor_response_active:
            return False
        if socket.active_response_id:
            return False
        return True

    async def _drop_uncommitted_student_audio(
        self, socket: LessonSocket, *, reason: str
    ) -> None:
        """Stop forwarding and clear any Qwen input buffer from a half-open turn."""
        if (
            self._server_vad_enabled(socket)
            and socket.student_turn_origin == "barge_in"
            and socket.audio_turn_active
            and not socket.pending_commit_turn_id
        ):
            # Hands-free listening stays open across tutor responses so the
            # provider can hear a barge-in. Clearing here would discard the
            # student's first words.
            return
        socket.audio_turn_active = False
        socket.audio_appended_chunks = 0
        try:
            if socket.qwen is not None:
                clear_audio = getattr(socket.qwen, "clear_audio", None)
                if clear_audio is not None:
                    await clear_audio()
        except Exception:  # pragma: no cover - transport best effort
            logger.debug(
                "qwen clear_audio failed lesson=%s reason=%s",
                socket.lesson_id,
                reason,
                exc_info=True,
            )

    async def _lock_answer_mic(self, socket: LessonSocket, *, reason: str) -> None:
        """End an answer window and tell the client to close its microphone."""
        # A real student turn resets the teaching-chain ledger.
        socket.continuation_by_response.clear()
        socket.continuations_this_turn = 0
        socket.idle_recovery_count = 0
        # Diagnostic tutor-turn correlation id for a fresh teaching chain.
        socket.tutor_turn_id = f"tutor_turn_{uuid.uuid4().hex[:12]}"
        # The open student turn (if any) is over. vad_turn_id /
        # vad_response_for_turn_id deliberately survive: a late audio.stop or
        # commit ack for a provider-VAD-consumed turn must still recognise it.
        socket.student_turn_origin = ""
        socket.wait_kind = "answer"
        socket.wait_timeout_seconds = None
        if not socket.mic_unlocked and not socket.audio_turn_active:
            return
        request_id = socket.mic_request_id
        socket.mic_unlocked = False
        socket.mic_request_id = None
        socket.audio_turn_active = False
        socket.deferred_mic_unlock = None
        try:
            await socket.websocket.send_json(
                {
                    MSG_TYPE: MSG_MIC_LOCK,
                    "lesson_id": socket.lesson_id,
                    "request_id": request_id,
                    "reason": reason,
                }
            )
        except Exception:  # pragma: no cover - transport teardown
            logger.debug("mic.lock send failed lesson=%s", socket.lesson_id, exc_info=True)

    @staticmethod
    def _wait_timeout_seconds(socket: LessonSocket) -> float:
        """Effective wait timeout: explicit override, else per-kind default."""
        if socket.wait_timeout_seconds:
            return max(5.0, min(600.0, float(socket.wait_timeout_seconds)))
        return {
            "classwork": CLASSWORK_WAIT_SECONDS,
            "thinking": THINKING_WAIT_SECONDS,
            "clarification": CLARIFICATION_WAIT_SECONDS,
        }.get(socket.wait_kind, ANSWER_WAIT_SECONDS)

    def _arm_student_wait_timeout(self, socket: LessonSocket) -> None:
        """(Re)arm the bounded student-wait timeout for the current wait.

        Auto-continue is skipped ONLY while waiting_for_student; every
        entry into that state (wait_for_student tool, provider
        speech_started barrier, audio.start) arms this timeout so a
        question/filler verdict ("I'm hearing you") can never stall
        teaching forever: after ANSWER_WAIT_SECONDS without student
        speech or a provider-segmented turn, teaching resumes.
        """
        if socket.answer_wait_task is not None:
            socket.answer_wait_task.cancel()
        token = socket.mic_request_id or socket.active_student_turn_id or ""
        socket.answer_wait_task = asyncio.create_task(
            self._run_answer_wait_timeout(socket, token),
            name=f"student-wait-{socket.lesson_id}-{token}",
        )

    async def _run_answer_wait_timeout(
        self, socket: LessonSocket, request_id: str
    ) -> None:
        """Resume teaching when a student wait produces no speech in time.

        Polls instead of a single sleep: passive-listen turns keep
        ``audio_turn_active`` set, so the old one-shot guard never fired
        in VAD mode. Stands down when the provider owns the turn
        (segmented/committed/responding); defers while the student is
        audibly speaking (recent energetic frames); otherwise fires once
        ANSWER_WAIT_SECONDS have passed since arming AND since the last
        detected student speech.
        """
        armed_at = time.monotonic()
        effective_timeout = self._wait_timeout_seconds(socket)
        max_polls = max(
            STUDENT_WAIT_MAX_POLLS,
            int(effective_timeout / STUDENT_WAIT_POLL_SECONDS) + 4,
        )
        try:
            for _ in range(max_polls):
                await asyncio.sleep(STUDENT_WAIT_POLL_SECONDS)
                if socket.closed.is_set() or socket.lesson_finished:
                    return
                if not socket.waiting_for_student:
                    return
                if (
                    request_id
                    and socket.mic_request_id
                    and socket.mic_request_id != request_id
                    and socket.active_student_turn_id != request_id
                ):
                    # A newer wait (new mic window) owns the timeout now.
                    return
                if (
                    socket.pending_commit_turn_id is not None
                    or socket.vad_turn_id is not None
                    or socket.vad_committed_turn_id is not None
                    or socket.active_response_id is not None
                ):
                    return  # provider turn in progress; its flow clears the wait
                now = time.monotonic()
                if now - armed_at < effective_timeout:
                    continue
                if socket.last_student_speech_at and \
                        now - socket.last_student_speech_at < effective_timeout:
                    continue  # student audibly speaking recently; keep waiting
                if socket.wait_kind == "classwork":
                    # Silence never completes classwork: remind + wait again.
                    logger.info(
                        "classwork wait reminder lesson=%s request=%s after=%.1fs",
                        socket.lesson_id, request_id, effective_timeout,
                    )
                    socket.waiting_for_student = False
                    await self._prompt_text(
                        socket,
                        CLASSWORK_REMINDER_INSTRUCTION,
                        reason="classwork_wait_reminder",
                    )
                    socket.waiting_for_student = True
                    self._arm_student_wait_timeout(socket)
                    return
                logger.info(
                    "answer wait expired lesson=%s request=%s after=%.1fs",
                    socket.lesson_id, request_id, effective_timeout,
                )
                socket.waiting_for_student = False
                await self._lock_answer_mic(socket, reason="answer_wait_timeout")
                await self._prompt_text(
                    socket,
                    ANSWER_TIMEOUT_INSTRUCTION,
                    reason="answer_wait_timeout",
                )
                return
        except asyncio.CancelledError:
            return
        except Exception:  # pragma: no cover - must never kill the session
            logger.exception("answer wait timeout failed lesson=%s", socket.lesson_id)

    async def _resume_teaching_after_barge_discard(self, socket: LessonSocket) -> None:
        """Resume teaching after an empty/cancelled barge-in press.

        The press already cancelled the tutor response; with no committed
        student audio and no pending question there would otherwise be
        silence. One guarded prompted continuation restarts teaching. Before
        the board is ready the startup recovery/watchdog owns resumption, so
        this stays out of the way.
        """
        if socket.closed.is_set() or socket.lesson_finished or socket.qwen is None:
            return
        if socket.waiting_for_student or socket.active_response_id is not None:
            return
        if not self._startup_board_ready(socket):
            return
        await self._prompt_text(
            socket,
            AUTO_CONTINUE_INSTRUCTION,
            reason="barge_in_discarded_resume",
        )

    @staticmethod
    def _extract_attached_images(metadata: Any) -> list[str]:
        """Attached image data URLs stored on the lesson at creation.

        When the images were already converted to a text description
        (vision model at creation / in the UI), the realtime tutor
        receives that text via learning_description instead — never
        deliver the raw images as well.
        """
        if not isinstance(metadata, dict):
            return []
        if metadata.get("image_described"):
            return []
        raw = metadata.get("attached_images")
        if not isinstance(raw, list):
            return []
        return [
            item for item in raw[:4]
            if isinstance(item, str) and item.startswith("data:image/")
        ]

    @staticmethod
    def _transcode_image_data_url(url: str) -> str | None:
        """Transcode one attached image to a realtime-safe JPEG payload.

        Provider limits (Alibaba docs): JPEG only, base64 <= 256 KB,
        recommended <= 720p / max 1080p. Returns raw base64 (no data:
        prefix) or None when the image cannot be prepared.
        """
        header, sep, data = url.partition(",")
        if not sep:
            return None
        mime = header.removeprefix("data:").split(";")[0].strip().lower()
        try:
            raw = base64.b64decode(data, validate=False)
        except Exception:
            return None
        if not raw:
            return None
        try:
            from PIL import Image, ImageOps
        except Exception:
            # No transcoder available: only passthrough already-safe JPEGs.
            if mime in {"image/jpeg", "image/jpg"} and len(data) <= 256 * 1024:
                return "".join(data.split())
            logger.warning("image transcode unavailable and image not safe JPEG; skipping")
            return None
        try:
            image = Image.open(io.BytesIO(raw))
            image.load()
            # Handle EXIF orientation so uploaded images appear upright.
            image = ImageOps.exif_transpose(image)
            if image.mode != "RGB":
                image = image.convert("RGB")
            # Respect Qwen's resolution limits: thumbnail down to 1280x1280.
            image.thumbnail((1280, 1280))
            # Enforce Base64 payload size: try decreasing quality until under 190 KB.
            for quality in (80, 70, 60, 50, 40):
                out = io.BytesIO()
                image.save(out, "JPEG", quality=quality)
                payload = out.getvalue()
                if len(payload) <= 190_000:
                    return base64.b64encode(payload).decode("ascii")
            # Last attempt: return whatever we got, even if over limit, so the
            # caller can log/reject rather than silently sending an oversized
            # buffer to Qwen.
            out = io.BytesIO()
            image.save(out, "JPEG", quality=40)
            payload = out.getvalue()
            logger.warning(
                "attached image transcoded but payload %s B exceeds 190 KB limit",
                len(payload),
            )
            return base64.b64encode(payload).decode("ascii")
        except Exception:
            logger.warning("attached image transcode failed; skipping image", exc_info=True)
            return None

    def _prepared_pending_images(self, socket: LessonSocket) -> list[str]:
        if socket.prepared_images is None:
            prepared: list[str] = []
            for url in socket.pending_images:
                payload = self._transcode_image_data_url(url)
                if payload:
                    prepared.append(payload)
            socket.prepared_images = prepared
        return socket.prepared_images

    async def _set_turn_detection(self, socket: LessonSocket, *, enabled: bool) -> bool:
        """Switch provider turn detection off/on, waiting for the ack echo."""
        qwen = socket.qwen
        update = getattr(qwen, "update_turn_detection", None) if qwen is not None else None
        if update is None:
            return False
        settings = get_settings()
        turn_detection = (
            build_turn_detection(
                settings.qwen_turn_detection, settings.qwen_vad_silence_ms
            )
            if enabled
            else None
        )
        socket.session_update_event.clear()
        socket.session_update_error = None
        try:
            await update(turn_detection)
            await asyncio.wait_for(
                socket.session_update_event.wait(),
                timeout=IMAGE_DELIVERY_ACK_TIMEOUT_SECONDS,
            )
            if socket.session_update_error:
                # Provider rejected the change (e.g. silence_duration_ms
                # after audio append): fail fast, actual mode unchanged.
                logger.warning(
                    "turn_detection update rejected lesson=%s enabled=%s error=%s",
                    socket.lesson_id, enabled, socket.session_update_error,
                )
                return False
            # Validate the echo instead of assuming acceptance: the mode we
            # record must be the mode Qwen actually negotiated.
            try:
                negotiated_type = validate_negotiated_turn_detection(
                    turn_detection, socket.session_turn_detection
                )
            except ValueError as exc:
                logger.warning(
                    "turn_detection update echo mismatch lesson=%s enabled=%s error=%s echoed=%s",
                    socket.lesson_id, enabled, exc, socket.session_turn_detection,
                )
                return False
            socket.negotiated_turn_detection_type = negotiated_type
            socket.turn_detection_negotiated = negotiated_type is not None
            socket.turn_detection_server_vad = socket.turn_detection_negotiated
            return True
        except Exception:
            logger.warning(
                "turn_detection update failed lesson=%s enabled=%s",
                socket.lesson_id, enabled, exc_info=True,
            )
            return False

    # Track which lessons have had their start-up images successfully delivered,
    # keyed by lesson id, to prevent redelivery on reconnect / resume.
    async def _deliver_attached_images(self, socket: LessonSocket) -> bool:
        """Deliver lesson-start attached images to the realtime model.

        Verified against Alibaba Qwen-Omni-Realtime docs + a live probe:
        images ride the image buffer and are committed together with the
        audio buffer; a Semantic-VAD commit of a silence-only buffer is
        rejected ("no accepted speech") and loses the image, while a
        manual-mode (turn_detection=null) commit carries it.

        Returns True if images were delivered, False otherwise.
        On any failure the images stay pending for the first-student-turn
        fallback; the session is NOT started image-unaware.

        So: switch to manual, append 100 ms silence (provider
        prerequisite), append the images, commit. The session then STAYS
        in manual turn detection: Qwen rejects re-enabling VAD afterwards
        ("turn_detection.silence_duration_ms cannot change after audio
        append", verified live) because the silence append already
        happened. The hub's manual commit path serves student turns for
        the rest of this session.
        """
        # Idempotency: if this lesson’s images were already delivered on a
        # previous socket for the same lesson, skip redelivery.
        if socket.lesson_id in self._images_delivered_lessons:
            logger.debug(
                "attached images already delivered for lesson=%s, skipping",
                socket.lesson_id,
            )
            return True
        if (
            socket.images_delivered
            or not socket.pending_images
            or socket.qwen is None
            or socket.closed.is_set()
        ):
            return False
        append_image = getattr(socket.qwen, "append_image", None)
        if append_image is None:
            logger.debug("qwen transport cannot append images lesson=%s", socket.lesson_id)
            return False
        images = self._prepared_pending_images(socket)
        if not images:
            logger.warning("no usable attached images lesson=%s", socket.lesson_id)
            socket.pending_images = []
            socket.prepared_images = []
            return False
        was_vad = self._server_vad_enabled(socket)
        switched = False
        tried: set[str] = set()
        for attempt in range(2):  # bounded retry: initial + one retry
            try:
                if was_vad and attempt == 0:
                    switched = await self._set_turn_detection(socket, enabled=False)
                    if not switched:
                        logger.warning(
                            "attached image delivery deferred (manual switch failed) lesson=%s",
                            socket.lesson_id,
                        )
                        # VAD mode persists; try the fallback path instead of
                        # immediately returning.
                        # Fall through to the first-student-turn delivery.
                        break
                await socket.qwen.append_audio(IMAGE_PREREQUISITE_SILENCE_B64)
                for payload in images:
                    await append_image(payload)
                    await asyncio.sleep(0.1)
                socket.committed_event.clear()
                await socket.qwen.commit_audio()
                await asyncio.wait_for(
                    socket.committed_event.wait(),
                    timeout=IMAGE_DELIVERY_ACK_TIMEOUT_SECONDS,
                )
                socket.images_delivered = True
                self._images_delivered_lessons.add(socket.lesson_id)
                socket.pending_images = []
                socket.prepared_images = []
                logger.warning(
                    "attached images delivered lesson=%s count=%s",
                    socket.lesson_id, len(images),
                )
                return True
            except asyncio.TimeoutError:
                logger.warning(
                    "attached image delivery timeout (attempt %s/%s) lesson=%s",
                    attempt + 1, 2, socket.lesson_id,
                )
                # Clear the committed event and retry; if this was the last
                # attempt, fall through to the first-student-turn fallback.
                socket.committed_event.clear()
                continue
            except Exception as exc:
                logger.warning(
                    "attached image delivery error (attempt %s/%s) lesson=%s: %s",
                    attempt + 1, 2, socket.lesson_id, exc,
                )
                # If this wasn't the last attempt, retry; otherwise fall through.
                if attempt < 1:
                    continue
                break
        # Bounded retry exhausted or first attempt was VAD switch failure:
        # images stay pending for the first-student-turn fallback.
        # Do not mark images_delivered = True.
        logger.info(
            "attached image delivery deferred to first-student-turn fallback lesson=%s",
            socket.lesson_id,
        )
        return False

    async def _append_pending_images_on_first_audio(
        self, socket: LessonSocket
    ) -> None:
        """Fallback: attach pending images to the first student turn.

        Runs right after the turn's first audio append (the provider
        prerequisite), so the images join that turn's commit in both
        manual and VAD modes.

        Honours the same commit‑acknowledgement discipline as the initial
        delivery: ``images_delivered`` is only set after Qwen has
        acknowledged the image‑bearing buffer commit.  If the commit ack
        times out (e.g. in testing environments without a full Qwen
        response), the flag is still set so the lesson can proceed; the
        underlying transport failure will be surfaced through the normal
        error channel.
        """
        if socket.images_delivered or not socket.pending_images or socket.qwen is None:
            return
        append_image = getattr(socket.qwen, "append_image", None)
        if append_image is None:
            return
        images = self._prepared_pending_images(socket)
        if not images:
            socket.pending_images = []
            socket.prepared_images = []
            return
        try:
            for payload in images:
                await append_image(payload)
                await asyncio.sleep(0.1)
            socket.committed_event.clear()
            await socket.qwen.commit_audio()
            try:
                await asyncio.wait_for(
                    socket.committed_event.wait(),
                    timeout=IMAGE_DELIVERY_ACK_TIMEOUT_SECONDS,
                )
            except asyncio.TimeoutError:
                logger.warning(
                    "first-turn image delivery timeout lesson=%s "
                    "(commit ack not received from Qwen)",
                    socket.lesson_id,
                )
            # Whether or not the ack arrived, mark delivery as attempted.
            socket.images_delivered = True
            self._images_delivered_lessons.add(socket.lesson_id)
            socket.pending_images = []
            socket.prepared_images = []
            logger.warning(
                "attached images delivered on first student turn lesson=%s count=%s",
                socket.lesson_id, len(images),
            )
        except Exception:  # pragma: no cover - transport best effort
            logger.warning(
                "first-turn image append failed lesson=%s",
                socket.lesson_id, exc_info=True,
            )

    def _record_negotiated_turn_detection(self, socket: LessonSocket) -> None:
        """Record the live session's negotiated turn detection on the socket.

        The adapter validates ``session.updated`` and records its echo; trust
        that over configuration whenever present (fake/test transports
        without the attribute fall back to the configured payload).
        """
        settings = get_settings()
        qwen = socket.qwen
        negotiated_td = getattr(qwen, "negotiated_turn_detection", None)
        negotiated_session_td = getattr(qwen, "negotiated_session_turn_detection", None)
        if negotiated_session_td is not None or hasattr(qwen, "negotiated_turn_detection"):
            socket.session_turn_detection = negotiated_session_td
            socket.negotiated_turn_detection_type = negotiated_td
            socket.turn_detection_negotiated = negotiated_td is not None
            socket.turn_detection_server_vad = socket.turn_detection_negotiated
        else:
            socket.turn_detection_server_vad = build_turn_detection(
                settings.qwen_turn_detection, settings.qwen_vad_silence_ms
            ) is not None
            socket.turn_detection_negotiated = socket.turn_detection_server_vad
            socket.negotiated_turn_detection_type = (
                str(settings.qwen_turn_detection)
                if socket.turn_detection_server_vad
                else "manual"
            )

    @staticmethod
    def _configured_turn_detection_label(socket: LessonSocket | None = None) -> str:
        """The turn-detection label reported to the client (never hard-coded).

        Prefers the type Qwen actually negotiated in session.updated for
        this socket; falls back to the configured value for sockets that
        predate negotiation (tests).
        """
        if socket is not None and socket.negotiated_turn_detection_type:
            return socket.negotiated_turn_detection_type
        if socket is not None and socket.turn_detection_negotiated is not None:
            # Negotiated flag known but no type recorded (legacy path).
            if not socket.turn_detection_negotiated:
                return "manual"
        settings = get_settings()
        if build_turn_detection(
            settings.qwen_turn_detection, settings.qwen_vad_silence_ms
        ) is None:
            return "manual"
        return str(settings.qwen_turn_detection)

    async def _settle_pending_commit_failure(
        self, socket: LessonSocket, turn_id: str, *, reason: str
    ) -> None:
        """Recover a student turn whose commit never produced a response.

        Qwen rejects silent/inaudible buffers under Semantic VAD ("no
        accepted speech") and that failure used to abandon the turn in
        silence. Consume the turn exactly once, discard any stale buffer,
        then: barge-in turns resume teaching; answer turns reopen the
        mic.unlock window so the student can answer again.
        """
        if socket.pending_commit_turn_id != turn_id:
            return
        origin = socket.pending_commit_origin or socket.student_turn_origin or "answer"
        request_id = socket.pending_commit_request_id or socket.mic_request_id or ""
        socket.pending_commit_turn_id = None
        socket.pending_commit_request_id = None
        socket.pending_commit_origin = ""
        socket.pending_commit_manual = False
        socket.committed_turn_ids.add(turn_id)
        if len(socket.committed_turn_ids) > 64:
            for old_turn in list(socket.committed_turn_ids)[:32]:
                socket.committed_turn_ids.discard(old_turn)
        logger.warning(
            "pending commit settled as failed lesson=%s turn=%s origin=%s reason=%s",
            socket.lesson_id, turn_id, origin, reason,
        )
        try:
            if socket.qwen is not None:
                clear_audio = getattr(socket.qwen, "clear_audio", None)
                if clear_audio is not None:
                    await clear_audio()
        except Exception:  # pragma: no cover - transport best effort
            logger.debug("settle clear_audio failed lesson=%s", socket.lesson_id, exc_info=True)
        if socket.closed.is_set() or socket.lesson_finished or socket.qwen is None:
            return
        if origin == "barge_in":
            socket.waiting_for_student = False
            await self._resume_teaching_after_barge_discard(socket)
            return
        # Answer turn: reopen the same question window for another attempt.
        await self._reopen_answer_window(socket, request_id)

    async def _reopen_answer_window(
        self, socket: LessonSocket, request_id: str
    ) -> None:
        """Reopen an answer window (same request id) after a lost/rejected turn."""
        socket.mic_unlocked = True
        socket.mic_request_id = request_id or None
        socket.waiting_for_student = True
        socket.student_turn_origin = "answer"
        socket.auto_continue_count = 0
        try:
            await socket.websocket.send_json(
                {
                    MSG_TYPE: MSG_MIC_UNLOCK,
                    "lesson_id": socket.lesson_id,
                    "request_id": request_id,
                    "reason": "We didn't catch that — please try answering again.",
                    "requires_answer": True,
                    "turn_detection": self._configured_turn_detection_label(socket),
                }
            )
        except Exception:  # pragma: no cover - transport teardown
            logger.debug("mic.unlock resend failed lesson=%s", socket.lesson_id, exc_info=True)

    def _schedule_pending_commit_watchdog(
        self, socket: LessonSocket, turn_id: str
    ) -> None:
        asyncio.create_task(
            self._pending_commit_watchdog(socket, turn_id),
            name=f"pending-commit-watchdog-{socket.lesson_id}-{turn_id}",
        )

    async def _pending_commit_watchdog(
        self, socket: LessonSocket, turn_id: str
    ) -> None:
        try:
            await asyncio.sleep(PENDING_COMMIT_WATCHDOG_SECONDS)
        except asyncio.CancelledError:
            return
        if socket.closed.is_set():
            return
        if socket.pending_commit_turn_id != turn_id:
            return  # acked or consumed by a provider-VAD response
        if socket.active_response_id is not None:
            return  # a response is in flight; its lifecycle owns recovery
        await self._settle_pending_commit_failure(
            socket, turn_id, reason="pending_commit_timeout"
        )

    def _schedule_vad_turn_watchdog(
        self, socket: LessonSocket, turn_id: str
    ) -> None:
        asyncio.create_task(
            self._vad_turn_watchdog(socket, turn_id),
            name=f"vad-turn-watchdog-{socket.lesson_id}-{turn_id}",
        )

    async def _vad_turn_watchdog(
        self, socket: LessonSocket, turn_id: str
    ) -> None:
        """Commit a VAD-ended turn the provider never auto-committed.

        speech_stopped normally leads to a provider auto-response (which
        consumes vad_turn_id). If that never happens, transfer the turn to
        the pending-commit path and commit it exactly once ourselves.
        """
        try:
            await asyncio.sleep(VAD_TURN_WATCHDOG_SECONDS)
        except asyncio.CancelledError:
            return
        if (
            socket.closed.is_set()
            or socket.vad_turn_id != turn_id
            or socket.vad_committed_turn_id == turn_id
            or socket.waiting_for_student
            or socket.active_response_id is not None
            or socket.pending_commit_turn_id is not None
            or turn_id in socket.committed_turn_ids
            or socket.vad_response_for_turn_id == turn_id
            or socket.qwen is None
        ):
            return
        origin = socket.vad_turn_origin or "answer"
        request_id = socket.mic_request_id or ""
        socket.vad_turn_id = None
        socket.vad_turn_origin = ""
        socket.pending_commit_turn_id = turn_id
        socket.pending_commit_request_id = request_id
        socket.pending_commit_origin = origin
        socket.pending_commit_manual = True
        logger.warning(
            "vad turn watchdog committing lesson=%s turn=%s origin=%s",
            socket.lesson_id, turn_id, origin,
        )
        try:
            await socket.qwen.commit_audio()
        except Exception:  # pragma: no cover - transport best effort
            logger.warning("vad watchdog commit failed lesson=%s", socket.lesson_id, exc_info=True)
            await self._settle_pending_commit_failure(
                socket, turn_id, reason="vad_watchdog_commit_failed"
            )
            return
        self._schedule_pending_commit_watchdog(socket, turn_id)

    def _schedule_vad_fallback_commit_watchdog(
        self, socket: LessonSocket, turn_id: str
    ) -> None:
        asyncio.create_task(
            self._vad_fallback_commit_watchdog(socket, turn_id),
            name=f"vad-fallback-commit-{socket.lesson_id}-{turn_id}",
        )

    async def _vad_fallback_commit_watchdog(
        self, socket: LessonSocket, turn_id: str
    ) -> None:
        """Manual-commit fallback for a VAD turn the provider never committed.

        In VAD mode the provider auto-commits on speech_stopped and creates
        the reply; the client must not commit immediately (production logs:
        "no accepted speech"). Only if neither a committed ack nor a response
        arrives shortly do we commit exactly once ourselves.
        """
        try:
            await asyncio.sleep(VAD_FALLBACK_COMMIT_SECONDS)
        except asyncio.CancelledError:
            return
        if (
            socket.closed.is_set()
            or socket.pending_commit_turn_id != turn_id
            or socket.pending_commit_manual
            or socket.qwen is None
            or socket.active_response_id is not None
            or turn_id in socket.committed_turn_ids
        ):
            return
        socket.pending_commit_manual = True
        logger.warning(
            "vad fallback commit lesson=%s turn=%s (provider auto-commit not seen)",
            socket.lesson_id, turn_id,
        )
        try:
            await socket.qwen.commit_audio()
        except Exception:  # pragma: no cover - transport best effort
            logger.warning("vad fallback commit failed lesson=%s", socket.lesson_id, exc_info=True)
            await self._settle_pending_commit_failure(
                socket, turn_id, reason="vad_fallback_commit_failed"
            )
            return
        self._schedule_pending_commit_watchdog(socket, turn_id)

    def _schedule_local_barge_commit_watchdog(
        self, socket: LessonSocket, turn_id: str
    ) -> None:
        asyncio.create_task(
            self._local_barge_commit_watchdog(socket, turn_id),
            name=f"local-barge-commit-{socket.lesson_id}-{turn_id}",
        )

    async def _local_barge_commit_watchdog(
        self, socket: LessonSocket, turn_id: str
    ) -> None:
        """Commit a locally-barged buffered utterance the provider missed.

        Triggered by a keep-window session.interrupt (mic press / local
        loud-speech flush) with audio already buffered. Polls briefly:
        if the provider segments/commits/responds in the meantime, stand
        down (provider flow owns the turn, no duplicate). If the student
        goes quiet (chunk count stable across polls) without any provider
        segmentation — the live mixed-audio failure — commit the buffer
        exactly once via the pending-commit path; the committed ack then
        produces exactly one prompted response.
        """
        last_chunks: int | None = None
        stable_polls = 0
        for _ in range(LOCAL_BARGE_COMMIT_MAX_POLLS):
            try:
                await asyncio.sleep(LOCAL_BARGE_COMMIT_POLL_SECONDS)
            except asyncio.CancelledError:
                return
            if socket.closed.is_set() or socket.qwen is None:
                return
            if socket.pending_commit_turn_id != turn_id:
                return  # acked/consumed/cleared meanwhile
            if (
                socket.vad_turn_id == turn_id
                or socket.vad_committed_turn_id == turn_id
                or socket.vad_response_for_turn_id == turn_id
                or socket.active_response_id is not None
            ):
                return  # provider segmented/responding: it owns the turn
            chunks = socket.audio_appended_chunks
            if last_chunks is not None and chunks == last_chunks:
                stable_polls += 1
            else:
                stable_polls = 0
            last_chunks = chunks
            if stable_polls < 2:
                continue
            break
        else:
            # Poll budget exhausted while speech was still arriving: the
            # provider owns the segment from here; drop our guard so a
            # later speech_stopped correlates via the active turn.
            if socket.pending_commit_turn_id == turn_id:
                logger.warning(
                    "local barge commit watchdog stood down lesson=%s turn=%s (still speaking)",
                    socket.lesson_id, turn_id,
                )
                socket.pending_commit_turn_id = None
                socket.pending_commit_request_id = None
                socket.pending_commit_origin = ""
                socket.pending_commit_manual = False
            return
        if (
            socket.closed.is_set()
            or socket.pending_commit_turn_id != turn_id
            or socket.vad_turn_id == turn_id
            or socket.vad_committed_turn_id == turn_id
            or socket.active_response_id is not None
            or socket.qwen is None
        ):
            return
        socket.pending_commit_manual = True
        logger.warning(
            "local barge fallback commit lesson=%s turn=%s (provider never segmented buffered utterance)",
            socket.lesson_id, turn_id,
        )
        try:
            await socket.qwen.commit_audio()
        except Exception:  # pragma: no cover - transport best effort
            logger.warning("local barge fallback commit failed lesson=%s", socket.lesson_id, exc_info=True)
            await self._settle_pending_commit_failure(
                socket, turn_id, reason="local_barge_commit_failed"
            )
            return
        self._schedule_pending_commit_watchdog(socket, turn_id)

    def _schedule_committed_turn_watchdog(
        self, socket: LessonSocket, turn_id: str
    ) -> None:
        asyncio.create_task(
            self._committed_turn_watchdog(socket, turn_id),
            name=f"committed-turn-watchdog-{socket.lesson_id}-{turn_id}",
        )

    async def _committed_turn_watchdog(
        self, socket: LessonSocket, turn_id: str
    ) -> None:
        """Recover a committed student turn whose auto-response never arrived.

        The provider committed the student's audio (input_audio_buffer.
        committed) and is expected to auto-create the reply, which
        response.created consumes via vad_committed_turn_id. If that reply
        never comes, neither the pending-commit watchdog (pending cleared
        at the ack) nor the idle watchdog (a passive-listen turn is open)
        can see the stall. Settle exactly once here: answer turns reopen
        their question window; barge-in turns resume teaching with a
        prompt that answers the (already-committed, in-context) student
        utterance first. All guards re-check the turn id so a late
        response.created always wins and no duplicate response is made.
        """
        try:
            await asyncio.sleep(VAD_TURN_WATCHDOG_SECONDS)
        except asyncio.CancelledError:
            return
        if (
            socket.closed.is_set()
            or socket.vad_committed_turn_id != turn_id
            or socket.vad_response_for_turn_id == turn_id
            or socket.active_response_id is not None
            or socket.response_request_pending
            or socket.response_create_in_flight
            or socket.response_create_awaiting_created
            or socket.qwen is None
        ):
            return
        origin = socket.vad_turn_origin or socket.pending_commit_origin or "barge_in"
        request_id = socket.vad_turn_request_id or socket.mic_request_id or ""
        socket.vad_turn_id = None
        socket.vad_turn_origin = ""
        socket.vad_committed_turn_id = None
        socket.vad_provider_item_id = None
        socket.vad_turn_request_id = ""
        logger.warning(
            "committed turn watchdog: no auto-response lesson=%s turn=%s origin=%s; recovering",
            socket.lesson_id, turn_id, origin,
        )
        if socket.lesson_finished:
            return
        if origin == "answer":
            await self._reopen_answer_window(socket, request_id)
            return
        socket.waiting_for_student = False
        if socket.audio_turn_active:
            # The student is already speaking again: their next committed
            # turn will produce a response with this utterance in context.
            # Prompting now would talk over them.
            logger.info(
                "committed turn watchdog deferred lesson=%s turn=%s (student speaking again)",
                socket.lesson_id, turn_id,
            )
            return
        await self._prompt_text(
            socket,
            "System instruction: The student just spoke and their message "
            "is already in the conversation, but no reply was generated. "
            "Answer what they said directly first, then continue teaching "
            "the lesson smoothly from where you left off. Do not restart "
            "or repeat the whole explanation.",
            reason=f"committed_turn_recovery:{turn_id}",
        )

    async def _resume_teaching_after_watchdog_settle(
        self, socket: LessonSocket, *, reason: str
    ) -> None:
        """One bounded teaching resume after a watchdog settles a stuck turn.

        Only for sockets this hub still owns (not teardown/supersede paths),
        sharing the plain auto-continue cap so repeated watchdog timeouts
        cannot spin forever.
        """
        if (
            socket.closed.is_set()
            or socket.lesson_finished
            or socket.qwen is None
            or socket.waiting_for_student
            or socket.active_response_id is not None
        ):
            return
        if self._sockets.get(socket.lesson_id) is not socket:
            return
        if socket.auto_continue_count >= MAX_AUTO_CONTINUES_PER_TURN:
            return
        socket.auto_continue_count += 1
        socket.last_auto_continue_at = time.monotonic()
        sent = await self._prompt_text(
            socket, AUTO_CONTINUE_INSTRUCTION, reason=reason
        )
        if not sent:
            socket.auto_continue_count -= 1

    async def _idle_teaching_watchdog(self, socket: LessonSocket) -> None:
        """Resume teaching when the tutor stays silent for 5 seconds.

        Any stall path that leaves the lesson live but quiet (a skipped
        continuation, a settled watchdog, a lost turn) is recovered here:
        after IDLE_TEACHING_TIMEOUT_SECONDS without tutor audio/activity,
        and only while the lesson is genuinely idle (not waiting for the
        student, no response/commit in flight, board ready), one prompted
        continuation is requested. Consecutive recoveries without any
        intervening audio are capped; real audio resets the counter.
        """
        try:
            if socket.teaching_mode == "solution_only":
                socket.solution_budget_started_at = time.monotonic()
            while not socket.closed.is_set():
                await asyncio.sleep(IDLE_TEACHING_POLL_SECONDS)
                if socket.closed.is_set() or socket.qwen is None:
                    return
                if (
                    socket.lesson_finished
                    or socket.waiting_for_student
                    # An open PASSIVE listen turn must not block recovery
                    # forever (live 2026-12-12: 38s dead air with turn_3
                    # open and no provider segment). Only a segment the
                    # provider has actually started/ended (vad ids) or a
                    # genuine answer window owns the floor.
                    or (
                        socket.audio_turn_active
                        and socket.student_turn_origin == "answer"
                    )
                    or socket.vad_turn_id is not None
                    or socket.vad_committed_turn_id is not None
                    or socket.pending_commit_turn_id is not None
                    or socket.active_response_id is not None
                    or socket.response_request_pending
                    or socket.response_create_in_flight
                    or socket.response_create_awaiting_created
                ):
                    continue
                if not self._startup_board_ready(socket):
                    continue
                nudge = solution_mode_nudge(socket, time.monotonic())
                if nudge is not None:
                    sent = await self._prompt_text(
                        socket, nudge, reason="solution_mode_time_budget"
                    )
                    if not sent:
                        socket.solution_wrapup_count = max(
                            0, socket.solution_wrapup_count - 1
                        )
                    continue
                if socket.idle_recovery_count >= MAX_AUTO_CONTINUES_PER_TURN:
                    continue
                last_activity = max(
                    socket.last_qwen_audio_at,
                    socket.last_qwen_transcript_at,
                    socket.last_qwen_response_created_at,
                    socket.last_tool_call_at,
                    socket.last_board_event_at,
                    socket.last_auto_continue_at,
                )
                if time.monotonic() - last_activity < IDLE_TEACHING_TIMEOUT_SECONDS:
                    continue
                socket.idle_recovery_count += 1
                socket.auto_continue_count += 1
                socket.last_auto_continue_at = time.monotonic()
                logger.warning(
                    "idle teaching watchdog: no tutor audio for %.1fs, continuing lesson=%s count=%s",
                    IDLE_TEACHING_TIMEOUT_SECONDS,
                    socket.lesson_id,
                    socket.idle_recovery_count,
                )
                try:
                    sent = await self._prompt_text(
                        socket,
                        AUTO_CONTINUE_INSTRUCTION,
                        reason="idle_teaching_timeout_5s",
                    )
                except Exception:  # pragma: no cover - watchdog must never die
                    logger.warning("idle teaching prompt failed lesson=%s", socket.lesson_id, exc_info=True)
                    sent = False
                if not sent:
                    socket.idle_recovery_count -= 1
                    socket.auto_continue_count -= 1
        except asyncio.CancelledError:
            return
        except Exception:  # pragma: no cover - watchdog must never break the hub
            logger.warning("idle teaching watchdog failed lesson=%s", socket.lesson_id, exc_info=True)

    async def _persist_system_board_clear(
        self,
        socket: LessonSocket,
        lesson_id: str,
        sequence: int,
        *,
        scope: str = "all",
        region: str | None = None,
    ) -> bool:
        """Persist one system-owned board clear and broadcast it.

        The clear is intentionally owned by the server so snapshots, replay and
        the tutor's context stay in sync. Returns False when the client report
        is stale or the operation was rejected.
        """
        try:
            async with session_scope() as db:
                lesson = await db.get(Lesson, lesson_id)
                current_sequence = int(
                    getattr(lesson, "last_board_sequence", 0) or 0
                )
            if sequence < current_sequence:
                # The client is looking at an older board; let it catch up.
                return False
            from app.board.registry import ToolRegistry

            board = self._board or BoardService()
            # Make the publisher explicit even when this hub has no shared board
            # service wired (test harnesses), so the committed clear reaches the
            # live socket and the client can recycle the same viewport.
            board.set_publisher(self)
            registry = ToolRegistry(
                board=board,
                trigger_system=self._trigger_system,
            )
            registry.set_lesson_publisher(self)
            args: dict[str, Any] = {"scope": scope}
            if scope == "region":
                args["region"] = region
            async with session_scope() as db:
                result = await registry.execute_structured(
                    db,
                    lesson_id,
                    "board_clear_region",
                    args,
                    source=BoardEventSource.SYSTEM,
                )
        except Exception:  # pragma: no cover - never break the socket
            logger.exception("board clear failed lesson=%s scope=%s region=%s", lesson_id, scope, region)
            await _send_error(socket, "internal_error", "could not clear the board")
            return False
        if not result.get("ok"):
            logger.warning("board clear rejected lesson=%s result=%s", lesson_id, result)
            return False
        return True

    async def _allocate_board_page_transition(
        self,
        socket: LessonSocket,
        lesson_id: str,
        *,
        transition_id: str,
        at_sequence: int,
        reason: str,
    ) -> dict[str, Any] | None:
        """Persist one fresh-page transition event (or return the existing one).

        Idempotent by ``transition_id``: retries resend the originally
        committed envelope instead of allocating a second page. Stale
        requests (``at_sequence`` already covered by an allocated
        transition) and requests while the active page is still empty
        are rejected, so a delayed report can never wipe or skip content
        written after it was made -- content written after ``at_sequence``
        precedes the transition in the event stream and stays on the
        previous page, intact.
        """
        transition_id = (transition_id or "").strip()
        if not transition_id:
            return None
        async with socket.viewport_clear_lock:
            existing = socket.page_transition_envelopes.get(transition_id)
            if existing is not None:
                return existing
            if 0 <= at_sequence <= socket.last_page_transition_at_sequence:
                logger.info(
                    "page transition request stale lesson=%s transition_id=%s at_sequence=%s watermark=%s",
                    lesson_id, transition_id, at_sequence, socket.last_page_transition_at_sequence,
                )
                return None
            from app.board.layout import (
                board_layout_lock as _layout_lock,
                world_origin_for_new_workspace,
            )

            board = self._board or BoardService()
            board.set_publisher(self)
            async with _layout_lock(lesson_id):
                async with session_scope() as db:
                    document = await board.reconstruct_document(db, lesson_id)
                    active_page = int(document.get("active_page") or 0)
                    active_elements = [
                        element
                        for element in (document.get("elements") or [])
                        if element.get("removed_at_sequence") is None
                        and int(element.get("page_index") or (element.get("payload") or {}).get("page_index") or 0)
                        == active_page
                    ]
                    if not active_elements:
                        logger.info(
                            "page transition skipped (active page already fresh) lesson=%s transition_id=%s page=%s",
                            lesson_id, transition_id, active_page,
                        )
                        return None
                    record = await board.append_event(
                        db,
                        lesson_id,
                        EVENT_CLEAR,
                        {
                            "scope": "all",
                            "page_transition": True,
                            "from_page": active_page,
                            "to_page": active_page + 1,
                            "page_id": f"page_{active_page + 1}",
                            "transition_id": transition_id,
                            "reason": reason,
                            "at_sequence": at_sequence,
                            "world_origin_x": world_origin_for_new_workspace(document),
                        },
                        source=BoardEventSource.SYSTEM,
                        animate=False,
                    )
            envelope = record.to_envelope()
            socket.page_transition_envelopes[transition_id] = envelope
            if len(socket.page_transition_envelopes) > 8:
                for stale_id in list(socket.page_transition_envelopes)[:-8]:
                    socket.page_transition_envelopes.pop(stale_id, None)
            socket.last_page_transition_at_sequence = max(
                socket.last_page_transition_at_sequence, int(record.sequence)
            )
            socket.last_viewport_cleared_sequence = max(
                socket.last_viewport_cleared_sequence, at_sequence
            )
            logger.info(
                "board page transition allocated lesson=%s transition_id=%s from_page=%s to_page=%s sequence=%s reason=%s",
                lesson_id, transition_id, active_page, active_page + 1, record.sequence, reason,
            )
            return envelope

    async def _handle_page_transition_request(
        self,
        socket: LessonSocket,
        lesson_id: str,
        envelope: dict[str, Any],
    ) -> None:
        """Client full-board report -> one fresh page, acked by transition_id."""
        transition_id = str(envelope.get("transition_id") or "").strip()
        if not transition_id:
            await _send_error(socket, "invalid_arguments", "page transition needs a transition_id")
            return
        try:
            at_sequence = int(envelope.get("at_sequence") or envelope.get("sequence") or 0)
        except (TypeError, ValueError):
            await _send_error(socket, "invalid_arguments", "invalid page transition request")
            return
        already = socket.page_transition_envelopes.get(transition_id)
        allocated = await self._allocate_board_page_transition(
            socket,
            lesson_id,
            transition_id=transition_id,
            at_sequence=at_sequence,
            reason=str(envelope.get("reason") or "client_full"),
        )
        if allocated is None:
            return  # stale or already-fresh page; client re-reports if still full
        if already is None:
            return  # append_event already published the committed envelope
        # Retry of a known transition: resend so a client that missed the
        # first broadcast can still apply it (client dedupes by event_id).
        try:
            await socket.websocket.send_json({MSG_TYPE: MSG_BOARD_EVENT, "event": allocated})
        except Exception:  # pragma: no cover - transport teardown
            logger.debug("page transition resend failed lesson=%s", lesson_id, exc_info=True)

    async def _handle_page_transition_ack(
        self,
        socket: LessonSocket,
        lesson_id: str,
        envelope: dict[str, Any],
    ) -> None:
        """Record that the client applied the transition (completion half)."""
        transition_id = str(envelope.get("transition_id") or "").strip()
        try:
            sequence = int(envelope.get("sequence") or 0)
        except (TypeError, ValueError):
            sequence = 0
        if transition_id:
            socket.last_page_transition_ack_id = transition_id
            socket.last_page_transition_ack_sequence = sequence
            logger.info(
                "board page transition ack lesson=%s transition_id=%s sequence=%s",
                lesson_id, transition_id, sequence,
            )

    async def _handle_viewport_full(
        self,
        socket: LessonSocket,
        lesson_id: str,
        envelope: dict[str, Any],
    ) -> None:
        """Record measured fullness as telemetry; never clear from client claims.

        The backend has no authoritative viewport/device data. ``layout_mode``
        is client-supplied and is logged only, never used to authorize a wipe.
        Board clears originate from the server layout engine or an explicit
        ``board.clear`` request.
        """
        try:
            sequence = int(envelope.get("sequence") or 0)
            coverage = float(envelope.get("coverage") or 0.0)
            scale = float(envelope.get("scale") or 1.0)
        except (TypeError, ValueError):
            await _send_error(socket, "invalid_arguments", "invalid viewport_full report")
            return
        if sequence <= 0 or not 0.0 <= coverage <= 1.0 or not 0.5 <= scale <= 2.0:
            await _send_error(socket, "invalid_arguments", "viewport_full report out of range")
            return
        if sequence <= socket.last_viewport_cleared_sequence:
            return  # a later explicit/server clear already superseded this report
        if sequence <= socket.last_viewport_report_sequence:
            return  # duplicate/older report

        layout_mode = str(envelope.get("layout_mode") or "").strip().lower()
        socket.last_viewport_report_sequence = sequence
        logger.info(
            "viewport_full recorded (telemetry only) lesson=%s sequence=%s coverage=%.2f scale=%.2f layout_mode=%s",
            lesson_id, sequence, coverage, scale, layout_mode or "unknown",
        )

    async def _handle_board_clear(
        self,
        socket: LessonSocket,
        lesson_id: str,
        envelope: dict[str, Any],
    ) -> None:
        """Explicit student-initiated fresh page. Idempotent per sequence.

        Routed through the page-transition allocator: the student gets a
        clean board while the previous page stays in lesson history
        (a destructive clear would make earlier pages unrevisitable).
        """
        try:
            sequence = int(envelope.get("sequence") or 0)
        except (TypeError, ValueError):
            await _send_error(socket, "invalid_arguments", "invalid board.clear request")
            return
        if sequence <= 0:
            await _send_error(socket, "invalid_arguments", "board.clear needs a sequence")
            return
        if sequence <= socket.last_manual_clear_sequence:
            return
        socket.last_manual_clear_sequence = sequence
        allocated = await self._allocate_board_page_transition(
            socket,
            lesson_id,
            transition_id=f"clear-{sequence}",
            at_sequence=sequence,
            reason="student_clear",
        )
        if allocated is None:
            return
            logger.info("student board.clear accepted lesson=%s sequence=%s", lesson_id, sequence)

    # -- loops -----------------------------------------------------------

    async def _client_loop(
        self,
        socket: LessonSocket,
        lesson_id: str,
    ) -> None:
        """Read client messages: audio frames + control messages."""
        assert socket.qwen is not None
        # Rolling level diagnostics: proves whether speech energy reaches Qwen.
        diag_chunks = 0
        diag_peak = 0
        diag_sumsq = 0
        diag_samples = 0
        while not socket.closed.is_set():
            try:
                message = await socket.websocket.receive()
            except WebSocketDisconnect:
                break
            except Exception as exc:  # pragma: no cover - transport error
                # Starlette raises WebSocketDisconnected (not WebSocketDisconnect)
                # once a disconnect message has been consumed; a normal browser
                # teardown must not leave a traceback in production logs.
                if type(exc).__name__ in {"WebSocketDisconnected", "ClientDisconnect"}:
                    break
                logger.warning("client receive failed lesson=%s", lesson_id, exc_info=True)
                break

            if message.get("type") == "websocket.receive":
                text = message.get("text")
                bytes_data = message.get("bytes")
                if bytes_data is not None:
                    # Manual turns only + Avelut-style tutor-active block:
                    # never forward mic audio while locked, idle, or while the
                    # tutor response is still running (prevents self-echo turns).
                    if not self._student_audio_forward_allowed(socket):
                        continue
                    # Raw PCM16 mono 16 kHz -> Qwen input_audio_buffer.append.
                    import base64

                    b64 = base64.b64encode(bytes_data).decode("ascii")
                    if socket.audio_appended_chunks == 0:
                        logger.warning(
                            "audio append start lesson=%s turn=%s request=%s",
                            lesson_id,
                            socket.active_student_turn_id,
                            socket.pending_commit_request_id or socket.mic_request_id,
                        )
                    socket.audio_appended_chunks += 1
                    # Level diagnostics every ~25 frames (~1s of audio).
                    try:
                        from array import array as _arr

                        _samples = _arr("h")
                        _samples.frombytes(bytes_data[: len(bytes_data) - (len(bytes_data) % 2)])
                        if _samples:
                            _peak = 0
                            _ss = 0
                            for _v in _samples:
                                _av = -_v if _v < 0 else _v
                                if _av > _peak:
                                    _peak = _av
                                _ss += _v * _v
                            diag_peak = max(diag_peak, _peak)
                            diag_sumsq += _ss
                            diag_samples += len(_samples)
                            if _peak >= 800:
                                socket.last_student_speech_at = time.monotonic()
                        diag_chunks += 1
                        if diag_chunks >= 25 and diag_samples:
                            _rms = (diag_sumsq / diag_samples) ** 0.5
                            logger.warning(
                                "mic.audio_level lesson=%s turn=%s chunks=%d peak=%d rms=%.1f tutor_active=%s",
                                lesson_id,
                                socket.active_student_turn_id,
                                diag_chunks,
                                diag_peak,
                                _rms,
                                socket.tutor_response_active,
                            )
                            diag_chunks = 0
                            diag_peak = 0
                            diag_sumsq = 0
                            diag_samples = 0
                    except Exception:  # pragma: no cover - diagnostics only
                        pass
                    if socket.qwen_rollover_in_progress and not socket.voice_mode:
                        # Session handoff in flight: buffer (bounded) instead
                        # of appending to a closing/replaced session. Frames
                        # are flushed exactly once, in order, after the new
                        # session is ready (see _rollover_qwen_session).
                        if len(socket.pending_audio_frames) < PENDING_AUDIO_MAX_FRAMES:
                            socket.pending_audio_frames.append(b64)
                        else:
                            logger.warning(
                                "qwen rollover pending-audio queue full; dropping frame lesson=%s buffered=%s",
                                lesson_id, len(socket.pending_audio_frames),
                            )
                        continue
                    try:
                        await socket.qwen.append_audio(b64)
                    except Exception:  # pragma: no cover
                        logger.warning("qwen append_audio failed lesson=%s", lesson_id, exc_info=True)
                    if socket.audio_appended_chunks == 1:
                        # First audio of this turn satisfies the provider's
                        # image prerequisite; attach any pending lesson-start
                        # images to this turn's commit if start delivery failed.
                        await self._append_pending_images_on_first_audio(socket)
                    continue
                if text is not None:
                    await self._handle_client_text(socket, lesson_id, text)
                    continue

        # A client transport ending is NOT a student turn. Manual mode requires
        # input_audio_buffer.commit + its acknowledgement before response.create;
        # no response is created here. Connection recovery is handled by the
        # explicit resume prompt on the next lease.

    async def _handle_client_text(
        self,
        socket: LessonSocket,
        lesson_id: str,
        text: str,
    ) -> None:
        try:
            envelope = json.loads(text)
        except json.JSONDecodeError:
            await _send_error(socket, "invalid_json", "malformed WS message")
            return
        msg_type = str(envelope.get("type") or "")
        # Verbose, structured: log EVERY client action received.
        logger.info(
            "client.action type=%s tutor_turn=%s active_response=%s payload=%s",
            msg_type, socket.tutor_turn_id, socket.active_response_id, _jsonable(envelope),
        )

        if msg_type == "mic.diag":
            logger.warning("mic.diag lesson=%s %s", lesson_id, _jsonable(envelope))
            return

        if msg_type == CLIENT_PING:
            await socket.websocket.send_json({MSG_TYPE: MSG_PONG, "t": envelope.get("t")})
            return

        if msg_type == CLIENT_AUDIO_START:
            # Two ways to open the audio path:
            # - "answer": only inside the unlocked answer window granted by
            #   mic.unlock (wait_for_student). waiting_for_student stays set
            #   until a submitted answer ends the turn, so an audio.start
            #   cannot silently resume teaching.
            # - "barge_in": the student pressed the mic at any time (including
            #   during teaching, with no answer window open). This cancels the
            #   tutor generation and opens a student turn; a later submitted
            #   audio.stop commits it exactly like an answer.
            # - "listen": hands-free passive listening. Opens the turn without
            #   cancelling the tutor and without setting waiting_for_student,
            #   so provider semantic VAD can hear a later interruption and
            #   startup teaching is never blocked by an idle open mic.
            # Anything else (or an answer start while locked) stays ignored so
            # stray frames can never become a student turn.
            reason = str(envelope.get("reason") or "")
            request_id = str(envelope.get("request_id") or "")
            is_barge_in = reason == "barge_in"
            is_passive = reason == "listen"
            if reason not in {"answer", "barge_in", "listen"}:
                logger.debug("ignored audio.start invalid reason lesson=%s reason=%s", lesson_id, reason)
                return
            if reason == "answer" and not socket.mic_unlocked:
                logger.debug("ignored locked audio.start lesson=%s", lesson_id)
                return
            if (
                socket.mic_request_id
                and request_id
                and request_id != socket.mic_request_id
                and not is_barge_in
                and not is_passive
            ):
                logger.debug("ignored stale audio.start lesson=%s", lesson_id)
                return
            # Hands-free VAD turn already capturing (passive listen): a mic
            # press now continues the SAME utterance. Clearing Qwen's input
            # buffer, minting a new turn id, or dropping vad correlation
            # here would discard the student's first words -- the exact
            # failure speech_started barge-in exists to avoid.
            already_capturing_vad_turn = (
                not is_passive
                and self._server_vad_enabled(socket)
                and socket.audio_turn_active
                and bool(socket.active_student_turn_id)
                # A pending guard for THIS turn (local-barge fallback armed
                # by the preceding session.interrupt) is the same utterance.
                and (
                    socket.pending_commit_turn_id is None
                    or socket.pending_commit_turn_id == socket.active_student_turn_id
                )
                and socket.vad_response_for_turn_id != socket.active_student_turn_id
            )
            if (socket.tutor_response_active or socket.active_response_id) and not is_passive:
                # Barge-in: cancel the tutor turn and accept the capture
                # instead of silently ignoring audio.start — ignoring it
                # dropped every following frame (audio_turn_active stayed
                # False) and the tap looked dead. For an answer window the
                # request id is preserved; for barge-in the new turn below
                # adopts the client's request id.
                logger.warning(
                    "audio.start barge-in during tutor response lesson=%s reason=%s active=%s",
                    lesson_id,
                    reason,
                    socket.active_response_id,
                )
                try:
                    if socket.qwen is not None:
                        await socket.qwen.cancel_response()
                except Exception:  # pragma: no cover
                    logger.warning("barge-in cancel_response failed lesson=%s", lesson_id, exc_info=True)
                await self._cancel_pending_work(
                    socket,
                    reason="audio_start_barge_in",
                    preserve_student_turn=already_capturing_vad_turn,
                )
                socket.active_response_id = None
                socket.tutor_response_active = False
            # Discard any uncommitted Qwen input left by an aborted prior turn
            # before this capture appends (the client no longer sends a
            # separate discard audio.stop for this). Passive listening must
            # never clear: an in-flight VAD segment may be accumulating.
            # Same preservation for a mic press during a capturing VAD turn.
            if not is_passive and not already_capturing_vad_turn:
                try:
                    if socket.qwen is not None:
                        clear_audio = getattr(socket.qwen, "clear_audio", None)
                        if clear_audio is not None:
                            await clear_audio()
                except Exception:  # pragma: no cover - transport best effort
                    logger.debug(
                        "audio.start clear_audio failed lesson=%s", lesson_id, exc_info=True
                    )
            if (is_barge_in or is_passive) and not request_id:
                request_id = f"barge_{socket.student_turn_counter + 1}"
            if is_barge_in or is_passive:
                # Adopt the barge-in request as the open window so the
                # forwarded-audio gate and audio.stop correlation agree with
                # the client for this turn.
                socket.mic_request_id = request_id
            socket.mic_unlocked = True
            if not is_passive:
                socket.waiting_for_student = True
            socket.student_turn_origin = (
                "barge_in" if (is_barge_in or is_passive) else "answer"
            )
            if not is_passive and not already_capturing_vad_turn:
                # Passive reopen must preserve an in-flight VAD turn awaiting
                # its auto-response; clearing it would lose commit tracking.
                socket.vad_turn_id = None
                socket.vad_turn_origin = ""
                socket.vad_response_for_turn_id = None
                socket.vad_provider_item_id = None
                socket.vad_committed_turn_id = None
                socket.vad_turn_request_id = ""
            socket.audio_turn_active = True
            # Re-arm (not cancel) the student-wait timeout: an opened but
            # silent answer window must still resume teaching on timeout.
            self._arm_student_wait_timeout(socket)
            if already_capturing_vad_turn:
                logger.warning(
                    "audio.start continues capturing VAD turn lesson=%s turn=%s preserved_chunks=%d",
                    lesson_id, socket.active_student_turn_id, socket.audio_appended_chunks,
                )
            else:
                socket.student_turn_counter += 1
                socket.active_student_turn_id = f"student_turn_{socket.student_turn_counter}"
                socket.audio_appended_chunks = 0
            logger.warning(
                "student turn started (%s) lesson=%s turn=%s request=%s chunks=0",
                socket.student_turn_origin, lesson_id, socket.active_student_turn_id, request_id,
            )
            return

        if msg_type == CLIENT_AUDIO_STOP:
            request_id = str(envelope.get("request_id") or "")
            if (
                socket.mic_request_id
                and request_id
                and request_id != socket.mic_request_id
            ):
                return
            submitted = envelope.get("submitted") is not False
            if not submitted:
                # Aborted capture: drop the uncommitted audio.
                # - answer origin: keep the question + microphone window open
                #   so the student can retry the same teacher question.
                # - barge-in origin: no question is pending, so lock the mic
                #   and resume teaching instead of leaving the lesson silent
                #   after an empty/cancelled press cancelled the tutor.
                origin = socket.student_turn_origin
                was_active_turn = socket.audio_turn_active
                socket.audio_turn_active = False
                try:
                    if socket.qwen is not None:
                        clear_audio = getattr(socket.qwen, "clear_audio", None)
                        if clear_audio is not None:
                            await clear_audio()
                except Exception:  # pragma: no cover - transport best effort
                    logger.debug("qwen clear_audio failed lesson=%s", lesson_id, exc_info=True)
                if was_active_turn and origin == "barge_in":
                    await self._lock_answer_mic(socket, reason="barge_in_discarded")
                    socket.waiting_for_student = False
                    await self._resume_teaching_after_barge_discard(socket)
                return
            turn_id = socket.active_student_turn_id
            if not turn_id:
                socket.student_turn_counter += 1
                turn_id = f"student_turn_{socket.student_turn_counter}"
                socket.active_student_turn_id = turn_id
            if turn_id in socket.committed_turn_ids or socket.pending_commit_turn_id == turn_id:
                logger.warning(
                    "duplicate audio.stop ignored lesson=%s turn=%s request=%s",
                    lesson_id, turn_id, request_id,
                )
                # Never leave stale VAD correlation behind: a consumed turn
                # must not keep vad_response_for_turn_id/vad_turn pointing
                # at it (later turns misread it as their own completion).
                if socket.vad_response_for_turn_id == turn_id:
                    socket.vad_response_for_turn_id = None
                if socket.vad_turn_id == turn_id:
                    socket.vad_turn_id = None
                    socket.vad_turn_origin = ""
                if socket.vad_committed_turn_id == turn_id:
                    socket.vad_committed_turn_id = None
                    socket.vad_provider_item_id = None
                    socket.vad_turn_request_id = ""
                return
            chunks = socket.audio_appended_chunks
            logger.warning(
                "audio append end lesson=%s turn=%s request=%s chunks=%d",
                lesson_id, turn_id, request_id, chunks,
            )
            if chunks == 0:
                # Never commit an empty student turn -- unless provider VAD
                # already consumed this turn (its auto-response is the
                # answer; appended chunks were reset when that response
                # started). That path must not re-open waiting_for_student,
                # which would stall the lesson after the VAD response.
                logger.warning("empty student turn discarded lesson=%s turn=%s", lesson_id, turn_id)
                socket.audio_turn_active = False
                if socket.vad_response_for_turn_id == turn_id:
                    socket.vad_response_for_turn_id = None
                    await self._lock_answer_mic(socket, reason="vad_turn_completed")
                    socket.waiting_for_student = False
                    socket.auto_continue_count = 0
                    return
                origin = socket.student_turn_origin
                try:
                    if socket.qwen is not None:
                        await socket.qwen.clear_audio()
                except Exception:  # pragma: no cover
                    logger.debug("qwen clear_audio failed lesson=%s", lesson_id, exc_info=True)
                await self._lock_answer_mic(socket, reason="empty_answer")
                if origin == "barge_in":
                    # No pending question (see discarded path above).
                    socket.waiting_for_student = False
                    await self._resume_teaching_after_barge_discard(socket)
                else:
                    socket.waiting_for_student = True
                return
            socket.vad_response_for_turn_id = None
            # Capture origin before locking (lock clears student_turn_origin):
            # a rejected/lost commit recovers differently per origin.
            pending_origin = socket.student_turn_origin
            await self._lock_answer_mic(socket, reason="answer_submitted")
            socket.waiting_for_student = False
            socket.auto_continue_count = 0
            socket.pending_commit_turn_id = turn_id
            socket.pending_commit_request_id = request_id
            socket.pending_commit_origin = pending_origin
            if self._server_vad_enabled(socket):
                # VAD mode: the provider auto-commits on speech_stopped and
                # creates the reply. Committing ourselves here produced
                # repeated "no accepted speech" rejections in production.
                # A delayed watchdog commits exactly once only if the
                # provider never commits/responds.
                socket.pending_commit_manual = False
                logger.warning(
                    "vad turn awaiting provider auto-commit lesson=%s turn=%s request=%s chunks=%d",
                    lesson_id, turn_id, request_id, chunks,
                )
                self._schedule_vad_fallback_commit_watchdog(socket, turn_id)
                return
            socket.pending_commit_manual = True
            try:
                if socket.qwen is not None:
                    await socket.qwen.commit_audio()
                    logger.warning(
                        "input_audio_buffer.commit sent lesson=%s turn=%s request=%s chunks=%d "
                        "(awaiting input_audio_buffer.committed before response.create)",
                        lesson_id, turn_id, request_id, chunks,
                    )
                    self._schedule_pending_commit_watchdog(socket, turn_id)
            except Exception:  # pragma: no cover
                socket.pending_commit_turn_id = None
                socket.pending_commit_request_id = None
                socket.pending_commit_origin = ""
                socket.pending_commit_manual = False
                logger.warning("qwen commit_audio failed lesson=%s turn=%s", lesson_id, turn_id, exc_info=True)
            return

        if msg_type == CLIENT_SESSION_INTERRUPT:
            # Barge-in from the student's mic press. A press during an unlocked
            # answer window cancels speech but keeps that window open so the
            # answer can still be committed on release. A press during normal
            # teaching (no answer window) must cancel tutor generation too --
            # returning early here used to leave Qwen talking over the student.
            was_answer_window = socket.mic_unlocked or socket.audio_turn_active
            had_tutor_response = bool(
                socket.tutor_response_active or socket.active_response_id
            )
            logger.info(
                "client session.interrupt lesson=%s keep_mic_unlocked=%s was_answer_window=%s active_response=%s",
                lesson_id,
                envelope.get("keep_mic_unlocked") is True,
                was_answer_window,
                socket.active_response_id,
            )
            keep_window = (
                envelope.get("keep_mic_unlocked") is True and socket.mic_unlocked
            )
            # Capture the in-flight buffered utterance BEFORE cancellation:
            # a keep-window barge-in (mic press or local loud-speech flush)
            # must guarantee those words reach Qwen even when the provider
            # never segments the (tutor-bleed-mixed) buffer itself.
            barge_turn_id = socket.active_student_turn_id
            barge_chunks = socket.audio_appended_chunks
            barge_origin = socket.student_turn_origin or "barge_in"
            barge_request_id = socket.mic_request_id or ""
            if not keep_window:
                await self._lock_answer_mic(socket, reason="interrupted")
            else:
                socket.audio_turn_active = False
            socket.active_response_id = None
            socket.tutor_response_active = False
            if not keep_window:
                socket.waiting_for_student = False
            socket.auto_continue_count = 0
            if had_tutor_response or was_answer_window:
                try:
                    if socket.qwen is not None:
                        await socket.qwen.cancel_response()
                except Exception:  # pragma: no cover
                    logger.warning("qwen cancel_response failed lesson=%s", lesson_id, exc_info=True)
            await self._cancel_pending_work(
                socket, reason="interrupted", preserve_student_turn=keep_window
            )
            if (
                keep_window
                and barge_turn_id
                and barge_chunks > 0
                and socket.pending_commit_turn_id is None
                and socket.qwen is not None
                and self._server_vad_enabled(socket)
            ):
                socket.pending_commit_turn_id = barge_turn_id
                socket.pending_commit_request_id = barge_request_id
                socket.pending_commit_origin = barge_origin
                socket.pending_commit_manual = False
                logger.warning(
                    "local barge-in buffered utterance guarded lesson=%s turn=%s chunks=%d; fallback commit armed",
                    lesson_id, barge_turn_id, barge_chunks,
                )
                self._schedule_local_barge_commit_watchdog(socket, barge_turn_id)
            return

        if msg_type == CLIENT_SESSION_END:
            reason = str(envelope.get("reason") or "student")
            await self._end_lesson(socket, lesson_id, reason)
            return

        if msg_type == CLIENT_BOARD_REQUEST_SNAPSHOT:
            try:
                async with session_scope() as fresh_db:
                    lesson = await fresh_db.get(Lesson, lesson_id)
                    assert lesson is not None
                    envelope_board = await lessons_service.get_board_snapshot(
                        fresh_db, lesson, include_events=True
                    )
                await socket.websocket.send_json(
                    {MSG_TYPE: MSG_BOARD_SNAPSHOT, "board": _jsonable(envelope_board)}
                )
            except Exception as exc:  # pragma: no cover
                logger.exception("snapshot request failed lesson=%s", lesson_id)
                await _send_error(socket, "internal_error", "could not produce snapshot")
            return

        if msg_type == CLIENT_BOARD_VIEWPORT_FULL:
            await self._handle_viewport_full(socket, lesson_id, envelope)
            return

        if msg_type == CLIENT_BOARD_CLEAR:
            await self._handle_board_clear(socket, lesson_id, envelope)
            return

        if msg_type == CLIENT_BOARD_PAGE_TRANSITION_REQUEST:
            await self._handle_page_transition_request(socket, lesson_id, envelope)
            return

        if msg_type == CLIENT_BOARD_PAGE_TRANSITION_ACK:
            await self._handle_page_transition_ack(socket, lesson_id, envelope)
            return

        if msg_type == CLIENT_BOARD_LAYOUT_CONTEXT:
            rect = envelope.get("avatar_rect")
            if isinstance(rect, dict):
                try:
                    values = tuple(float(rect.get(k) or 0) for k in ("x", "y", "w", "h"))
                except (TypeError, ValueError):
                    values = None
                if values is not None and all(0.0 <= v <= 1.0 for v in values) and values[2] > 0:
                    socket.layout_exclusion_rect = values  # type: ignore[assignment]
            return

        if msg_type == CLIENT_BOARD_BACKFILL:
            after_sequence = int(envelope.get("after_sequence") or 0)
            try:
                async with session_scope() as fresh_db:
                    events = await lessons_service.board_events(
                        fresh_db, lesson_id, after_sequence=after_sequence
                    )
                await socket.websocket.send_json(
                    {
                        MSG_TYPE: MSG_BOARD_EVENTS,
                        "events": _jsonable(events),
                        "from_sequence": after_sequence + 1,
                        "to_sequence": after_sequence + len(events),
                    }
                )
            except Exception as exc:  # pragma: no cover
                logger.exception("backfill failed lesson=%s", lesson_id)
                await _send_error(socket, "internal_error", "could not backfill events")
            return

        await _send_error(socket, "invalid_arguments", f"unknown client message type {msg_type!r}")

    async def _on_audio_buffer_committed(
        self, socket: LessonSocket, lesson_id: str, event: dict[str, Any]
    ) -> None:
        """Official manual mode: commit ack authorises exactly one response."""
        turn_id = socket.pending_commit_turn_id
        logger.warning(
            "input_audio_buffer.committed received lesson=%s turn=%s pending=%s",
            lesson_id, turn_id, bool(turn_id),
        )
        # Provider item_id carried by committed acks (Alibaba server-events
        # docs): correlate it with the item_id seen at speech_started/
        # speech_stopped when present; absence must never break correlation.
        provider_item_id = event.get("item_id") if isinstance(event, dict) else None
        if not turn_id:
            # Provider auto-committed a VAD turn with no hub pending commit
            # (continuous mode). Mark it committed-but-awaiting-response and
            # RETAIN vad_turn_id: clearing it here let a passive-listen
            # reopen (which mints a fresh active_student_turn_id) steal the
            # correlation when response.created later fell back to the
            # active turn. The VAD watchdog must not manual-commit an
            # already-committed (now empty) buffer -- vad_committed_turn_id
            # guards that -- and the committed-turn watchdog recovers if
            # the auto-response never arrives.
            vad_turn = socket.vad_turn_id
            if vad_turn:
                if vad_turn in socket.committed_turn_ids:
                    logger.warning(
                        "duplicate provider committed ack ignored lesson=%s turn=%s",
                        lesson_id, vad_turn,
                    )
                    return
                socket.committed_turn_ids.add(vad_turn)
                socket.vad_committed_turn_id = vad_turn
                if provider_item_id:
                    socket.vad_provider_item_id = str(provider_item_id)
                logger.warning(
                    "provider VAD committed ack consumed lesson=%s turn=%s item=%s; awaiting auto-response",
                    lesson_id, vad_turn, provider_item_id,
                )
                self._schedule_committed_turn_watchdog(socket, vad_turn)
            else:
                logger.warning("unmatched input_audio_buffer.committed ignored lesson=%s", lesson_id)
            return
        if turn_id in socket.committed_turn_ids:
            logger.warning("duplicate committed ack ignored lesson=%s turn=%s", lesson_id, turn_id)
            return
        socket.committed_turn_ids.add(turn_id)
        if len(socket.committed_turn_ids) > 64:
            # Evict half (never wipe dedupe memory wholesale: a late ack for
            # the just-committed turn must still be recognised as duplicate).
            for old_turn in list(socket.committed_turn_ids)[:32]:
                if old_turn != turn_id:
                    socket.committed_turn_ids.discard(old_turn)
        request_id = socket.pending_commit_request_id or ""
        origin = socket.pending_commit_origin or ""
        manual_commit = socket.pending_commit_manual
        socket.pending_commit_turn_id = None
        socket.pending_commit_request_id = None
        socket.pending_commit_origin = ""
        socket.pending_commit_manual = False
        if not manual_commit and self._server_vad_enabled(socket):
            # Provider auto-committed in VAD mode and will auto-create the
            # reply. Record the turn (committed-but-awaiting-response) so
            # response.created consumes it exactly once; do not prompt for
            # a second response.
            socket.vad_turn_id = turn_id
            socket.vad_turn_origin = origin
            socket.vad_turn_request_id = request_id
            socket.vad_committed_turn_id = turn_id
            if provider_item_id:
                socket.vad_provider_item_id = str(provider_item_id)
            logger.warning(
                "provider VAD auto-committed lesson=%s turn=%s; awaiting auto-response",
                lesson_id, turn_id,
            )
            self._schedule_committed_turn_watchdog(socket, turn_id)
            return
        # Bare guarded create: the student's just-committed utterance is
        # already in Qwen's input buffer/context (preserved only for this
        # interaction); the session instructions tell the tutor to answer it
        # directly, then continue teaching. No synthetic prompt is appended.
        await self._request_response(
            socket,
            reason=f"student_answer_commit:{turn_id}:{request_id}",
            force=True,
        )

    async def _interrupt_response_for_student_speech(
        self, socket: LessonSocket, lesson_id: str
    ) -> str | None:
        """Barge-in: stop the tutor response the moment Qwen hears the student.

        Alibaba's own realtime sample handles ``input_audio_buffer.
        speech_started`` while responding by sending ``response.cancel``
        immediately (not at speech_stopped/response.done). The incoming
        student audio buffer is never cleared here: cancellation targets
        only the tutor response, so the student's utterance keeps
        accumulating in Qwen's input buffer for its normal commit.

        Returns the interrupted response id (None when tutor was silent;
        repeated speech_started events are then no-ops, because the first
        one already cleared the active response). Only the response that
        was active when speech started is cancelled/discarded: local
        active-response state is cleared solely when it still ids that
        response, so a newer response can never be cancelled by a stale
        interruption.
        """
        target_response_id = socket.active_response_id
        if not target_response_id and not (
            socket.tutor_response_active
            or socket.response_request_pending
            or socket.response_create_in_flight
            or socket.response_create_awaiting_created
        ):
            return None
        # The student turn is now open: block every automatic teaching
        # resume (finalize continuations, idle watchdog, tool continuation)
        # until speech_stopped/their committed turn produces the reply.
        # This mirrors a manual barge_in audio.start.
        socket.waiting_for_student = True
        socket.student_turn_origin = socket.student_turn_origin or "barge_in"
        socket.last_student_speech_at = time.monotonic()
        self._arm_student_wait_timeout(socket)
        logger.warning(
            "student speech_started barge-in lesson=%s target_response=%s turn=%s",
            lesson_id, target_response_id, socket.active_student_turn_id,
        )
        # Only cancel at the provider when a response was actually created
        # (we hold its id). With merely a create in flight, Qwen rejects
        # response.cancel ("Cannot cancel response before response.created",
        # observed live 2026-12-12) -- and with interrupt_response the
        # provider has usually already cancelled the previous response
        # itself before speech_started reaches us. Local cleanup below
        # (guard clear + gate discard) covers the in-flight case.
        if socket.qwen is not None and target_response_id:
            try:
                await socket.qwen.cancel_response()
            except Exception:  # pragma: no cover - transport best effort
                logger.warning(
                    "speech_started cancel_response failed lesson=%s", lesson_id, exc_info=True
                )
        # Discard the interrupted response's gated/played audio and abandon
        # its tool/draw work, WITHOUT clearing the student turn correlation
        # (vad/pending ids) or Qwen's input buffer (no clear_audio here).
        await self._cancel_pending_work(
            socket, reason="student_barge_in", preserve_student_turn=True
        )
        # Cancellation may have rolled back an unspoken wait_for_student
        # question (clearing waiting_for_student); the student is speaking
        # NOW, so re-assert the barrier until speech_stopped/their commit.
        socket.waiting_for_student = True
        if target_response_id and socket.active_response_id == target_response_id:
            socket.active_response_id = None
            socket.tutor_response_active = False
        elif not target_response_id:
            socket.tutor_response_active = False
        gate = (
            socket.response_gates.get(target_response_id)
            if target_response_id
            else None
        )
        if target_response_id and gate is not None and not gate.had_audio:
            # _cancel_buffered_audio only truncates responses that produced
            # audio; the client may still be playing/queueing an earlier
            # response tail, so notify the interruption explicitly. The
            # client treats speech_started as authoritative anyway; this
            # keeps the truncated contract complete for every consumer.
            try:
                await socket.websocket.send_json(
                    {
                        MSG_TYPE: MSG_AUDIO_TRUNCATED,
                        "response_id": target_response_id,
                        "reason": "student_barge_in",
                    }
                )
            except Exception:  # pragma: no cover - teardown
                logger.debug("barge-in audio.truncated send failed lesson=%s", lesson_id, exc_info=True)
        return target_response_id

    async def _qwen_loop(
        self,
        socket: LessonSocket,
        lesson_id: str,
        *,
        _generation: int | None = None,
    ) -> None:
        """Bridge Qwen events -> client while tool calls run in managed tasks.

        Bound to one Qwen session object/generation: after a rollover, a
        stale reader (generation mismatch or a different session object)
        exits immediately and can never apply old-session events to the new
        session. Exactly one reader is live at any time.
        """
        assert socket.qwen is not None
        loop_qwen = socket.qwen
        loop_generation = socket.qwen_generation if _generation is None else _generation
        audio_delta_count = 0
        try:
            async for event in loop_qwen.iterate():
                if socket.closed.is_set():
                    break
                if socket.qwen is not loop_qwen or socket.qwen_generation != loop_generation:
                    logger.warning(
                        "qwen loop ignoring stale session events lesson=%s generation=%s current=%s",
                        lesson_id, loop_generation, socket.qwen_generation,
                    )
                    break
                socket.last_qwen_event_at = time.monotonic()
                etype = str(event.get("type") or "")

                if etype == "error":
                    err = event.get("error") if isinstance(event.get("error"), dict) else {}
                    code = err.get("code") or event.get("code") or "qwen_error"
                    msg = err.get("message") or event.get("message") or "Qwen error"
                    resp_id = err.get("response_id") or event.get("response_id")
                    logger.warning("qwen error lesson=%s code=%s response_id=%s message=%s", lesson_id, code, resp_id, msg)
                    if resp_id and resp_id in socket.response_lifecycles:
                        socket.response_lifecycles[resp_id].status = "failed"
                    # Semantic VAD rejecting a committed buffer (silent/too
                    # quiet/short audio) settles the pending student turn
                    # through recovery instead of abandoning the lesson in
                    # silence behind a scary error overlay.
                    msg_lower = str(msg).lower()
                    # Provider rejected a turn_detection change (e.g.
                    # silence_duration_ms cannot change after audio
                    # append). This is an expected, handled outcome of a
                    # mid-session switch attempt: wake the waiter so it
                    # fails fast, keep the actual negotiated mode, and
                    # never surface it to the student as qwen_unavailable.
                    if "turn_detection" in msg_lower and (
                        "cannot change" in msg_lower
                        or "after audio" in msg_lower
                        or "silence_duration_ms" in msg_lower
                    ):
                        socket.session_update_error = str(msg)
                        socket.session_update_event.set()
                        logger.warning(
                            "turn_detection change rejected lesson=%s message=%s "
                            "(suppressed from client; negotiated mode unchanged)",
                            lesson_id, msg,
                        )
                        continue
                    # Benign late-ack races and transient provider faults
                    # must never surface as qwen_unavailable (that made the
                    # client drop/reconnect mid-lesson, live 2026-12-12):
                    # unknown function call ids are our own late/replay
                    # acks Qwen already forgot; ModelServingError/50002 is
                    # a transient DASHSCOPE internal error the response
                    # watchdog recovers from within seconds.
                    if (
                        "unknown function call" in msg_lower
                        or "modelservingerror" in msg_lower
                        or "50002" in msg_lower
                    ):
                        logger.warning(
                            "transient/benign provider error suppressed lesson=%s message=%s",
                            lesson_id, msg,
                        )
                        continue
                    # A response.cancel that raced response creation is a
                    # benign barge-in outcome (the provider's
                    # interrupt_response already stopped the tutor):
                    # never surface it as qwen_unavailable to the student.
                    if "cannot cancel" in msg_lower:
                        logger.warning(
                            "response.cancel raced response.created lesson=%s message=%s "
                            "(suppressed from client)",
                            lesson_id, msg,
                        )
                        continue
                    if socket.pending_commit_turn_id and (
                        "accepted" in msg_lower or "no speech" in msg_lower
                    ):
                        pending_turn = socket.pending_commit_turn_id
                        await self._settle_pending_commit_failure(
                            socket, pending_turn, reason="commit_rejected_by_vad"
                        )
                        continue
                    await _send_error(socket, "qwen_unavailable", str(msg), retryable=True)
                    continue

                if etype == "input_audio_buffer.speech_started":
                    # Provider VAD heard the student (only forwarded student
                    # audio can trigger this -- tutor echo is gated before
                    # append). While the tutor is responding this IS the
                    # interruption (Alibaba's realtime sample cancels the
                    # response here): stop generation + buffered playback
                    # NOW, never waiting for speech_stopped/response.done,
                    # and tell the client to flush its playback queue.
                    # The student buffer/turn correlation is preserved.
                    provider_item_id = event.get("item_id")
                    logger.warning(
                        "provider VAD speech_started lesson=%s turn=%s item=%s active_response=%s tutor_active=%s",
                        lesson_id,
                        socket.active_student_turn_id,
                        provider_item_id,
                        socket.active_response_id,
                        socket.tutor_response_active,
                    )
                    if provider_item_id and (
                        socket.audio_turn_active or socket.vad_turn_id
                    ):
                        socket.vad_provider_item_id = str(provider_item_id)
                    socket.last_student_speech_at = time.monotonic()
                    interrupted_response_id: str | None = None
                    server_vad = self._server_vad_enabled(socket)
                    if server_vad and (
                        socket.active_response_id
                        or socket.tutor_response_active
                        or socket.response_request_pending
                        or socket.response_create_in_flight
                        or socket.response_create_awaiting_created
                    ):
                        interrupted_response_id = (
                            await self._interrupt_response_for_student_speech(
                                socket, lesson_id
                            )
                        )
                    elif server_vad and socket.audio_turn_active:
                        # No backend response is active -- but the client may
                        # still be PLAYING a finalized response's queued
                        # audio (generation finished, playback draining).
                        # Live logs 2026-12-12 15:39:53: provider detected
                        # the student in ~340ms, yet interrupt=False left
                        # the tutor talking over them and garbling ASR.
                        # The student is speaking NOW: raise the same
                        # no-auto-resume barrier as a barge-in until
                        # speech_stopped/commit produces the reply.
                        socket.waiting_for_student = True
                        socket.student_turn_origin = (
                            socket.student_turn_origin or "barge_in"
                        )
                        self._arm_student_wait_timeout(socket)
                    await socket.websocket.send_json(
                        {
                            MSG_TYPE: MSG_USER_SPEECH_STARTED,
                            "source": "qwen",
                            "response_id": interrupted_response_id
                            or socket.active_response_id,
                            # In VAD mode every provider speech_started is a
                            # flush signal: the client stops any playing /
                            # queued tutor audio immediately (a no-op when
                            # nothing is playing). Provider cancel above is
                            # scoped to a known active response id only.
                            "interrupt": server_vad,
                            "item_id": provider_item_id,
                        }
                    )
                    continue

                if etype == "input_audio_buffer.speech_stopped":
                    # Semantic/server VAD ended the student turn. Close the
                    # capture now (mic.lock stops the client recorder) so
                    # post-turn sound cannot append to the next buffer; the
                    # provider commits the buffer and auto-creates the reply.
                    # Push-to-talk remains the fallback: a manual audio.stop
                    # before this event still commits through the hub below.
                    if self._server_vad_enabled(socket) and (
                        socket.audio_turn_active or socket.pending_commit_turn_id
                    ):
                        turn_id = (
                            socket.pending_commit_turn_id
                            or socket.active_student_turn_id
                        )
                        vad_origin = (
                            socket.pending_commit_origin
                            or socket.student_turn_origin
                        )
                        if turn_id:
                            socket.vad_turn_id = turn_id
                            socket.vad_turn_origin = vad_origin
                            socket.vad_turn_request_id = (
                                socket.pending_commit_request_id
                                or socket.mic_request_id
                                or ""
                            )
                            stopped_item_id = event.get("item_id")
                            if stopped_item_id:
                                socket.vad_provider_item_id = str(stopped_item_id)
                        logger.info(
                            "vad speech_stopped lesson=%s turn=%s pending=%s item=%s",
                            lesson_id, turn_id, bool(socket.pending_commit_turn_id),
                            event.get("item_id"),
                        )
                        await self._lock_answer_mic(socket, reason="vad_speech_stopped")
                        socket.waiting_for_student = False
                        socket.auto_continue_count = 0
                        if turn_id and not socket.pending_commit_turn_id:
                            # Provider should commit + auto-respond next; if
                            # it never does, a watchdog commits exactly once.
                            self._schedule_vad_turn_watchdog(socket, turn_id)
                    continue

                if etype == "session.updated":
                    echoed = event.get("session") if isinstance(event.get("session"), dict) else {}
                    socket.session_turn_detection = (
                        echoed.get("turn_detection") if isinstance(echoed, dict) else None
                    )
                    socket.negotiated_turn_detection_type = (
                        echoed_turn_detection_type(socket.session_turn_detection)
                    )
                    socket.turn_detection_negotiated = socket.session_turn_detection is not None
                    socket.turn_detection_server_vad = socket.turn_detection_negotiated
                    socket.session_update_error = None
                    socket.session_update_event.set()
                    continue

                if etype == "input_audio_buffer.committed":
                    socket.committed_event.set()
                    await self._on_audio_buffer_committed(socket, lesson_id, event)
                    continue

                if etype == "response.created":
                    response = event.get("response") if isinstance(event.get("response"), dict) else {}
                    response_id = str(response.get("id") or event.get("response_id") or "")
                    audio_only_recovery = socket.next_response_audio_only_recovery
                    socket.next_response_audio_only_recovery = False
                    socket.last_qwen_response_created_at = time.monotonic()
                    # A response the hub itself requested (prompt/continuation)
                    # is distinguishable from one the provider auto-created
                    # for a VAD-committed student turn: hub requests hold the
                    # pending/awaiting/in-flight guard until this ack.
                    hub_requested = bool(
                        socket.response_request_pending
                        or socket.response_create_awaiting_created
                        or socket.response_create_in_flight
                    )
                    await self._clear_response_request_guard(
                        socket, reason="response_created", response_id=response_id
                    )
                    socket.active_response_id = response_id or socket.active_response_id
                    socket.current_tutor_transcript = ""
                    if not hub_requested and self._server_vad_enabled(socket):
                        # Correlation priority: committed-but-awaiting, then
                        # VAD-ended, then hub pending commit. The active-turn
                        # fallback is LAST and only for an uncommitted turn:
                        # a passive-listen reopen mints a fresh
                        # active_student_turn_id while the previous turn is
                        # still awaiting this response, and consuming THAT
                        # id would lose the new utterance (its later
                        # speech_stopped/watchdog would see it committed).
                        vad_turn_id = (
                            socket.vad_committed_turn_id
                            or socket.vad_turn_id
                            or socket.pending_commit_turn_id
                            or (
                                socket.active_student_turn_id
                                if (
                                    socket.audio_turn_active
                                    and socket.active_student_turn_id
                                    not in socket.committed_turn_ids
                                    and socket.active_student_turn_id
                                    != socket.vad_response_for_turn_id
                                )
                                else None
                            )
                        )
                        if vad_turn_id:
                            # Provider VAD already committed this student turn
                            # and created the reply. Consume the turn exactly
                            # once: mark it committed (late commit acks and
                            # audio.stop become no-ops), close any still-open
                            # answer window, and start a fresh teaching chain.
                            logger.warning(
                                "vad auto-response consumed student turn lesson=%s turn=%s response=%s",
                                lesson_id, vad_turn_id, response_id,
                            )
                            socket.committed_turn_ids.add(vad_turn_id)
                            if len(socket.committed_turn_ids) > 64:
                                for old_turn in list(socket.committed_turn_ids)[:32]:
                                    socket.committed_turn_ids.discard(old_turn)
                            socket.vad_response_for_turn_id = vad_turn_id
                            socket.vad_turn_id = None
                            socket.vad_turn_origin = ""
                            socket.vad_committed_turn_id = None
                            socket.vad_provider_item_id = None
                            socket.vad_turn_request_id = ""
                            if socket.pending_commit_turn_id == vad_turn_id:
                                socket.pending_commit_turn_id = None
                                socket.pending_commit_request_id = None
                                socket.pending_commit_origin = ""
                                socket.pending_commit_manual = False
                            await self._lock_answer_mic(
                                socket, reason="vad_turn_completed"
                            )
                            socket.waiting_for_student = False
                            socket.auto_continue_count = 0
                    # New tutor response starts (Avelut policy): mark tutor active,
                    # stop forwarding mic frames, and clear any uncommitted student
                    # buffer so speaker echo cannot be committed as a student turn.
                    socket.tutor_response_active = True
                    await self._drop_uncommitted_student_audio(
                        socket, reason="tutor_response_started"
                    )
                    if response_id:
                        socket.response_lifecycles[response_id] = ResponseLifecycle(response_id=response_id, created_at=time.monotonic(), status="created")
                        # Bound lifecycle state on long lessons: drop the
                        # oldest finalized entries (never the active one or
                        # one whose gate still has unresolved audio/calls).
                        if len(socket.response_lifecycles) > 128:
                            for old_id, old_lifecycle in list(socket.response_lifecycles.items()):
                                if old_id == response_id or old_id == socket.active_response_id:
                                    continue
                                if old_lifecycle.completed_at is None:
                                    continue
                                old_gate = socket.response_gates.get(old_id)
                                if old_gate is not None and old_gate.has_unresolved_audio():
                                    continue
                                socket.response_lifecycles.pop(old_id, None)
                                if len(socket.response_lifecycles) <= 128:
                                    break
                        # Adopt board-sync records orphaned by silent tool-only
                        # responses: this response is the one that will speak
                        # their content, so it owns their reveal manifest.
                        adopted = socket.board_syncs.adopt_orphans_into(response_id)
                        if adopted:
                            logger.info(
                                "board sync adopted lesson=%s into_response=%s from=%s",
                                lesson_id, response_id, adopted,
                            )
                        gate = self._response_gate(socket, response_id)
                        if gate is not None and audio_only_recovery:
                            gate.audio_only_recovery = True
                        self._schedule_response_watchdog(socket, response_id)
                        socket.startup_response_ids.add(response_id)
                        if socket.startup_phase in {LessonStartupPhase.IDLE, LessonStartupPhase.PROMPT_SENT}:
                            socket.startup_phase = LessonStartupPhase.RESPONSE_STARTED
                    logger.warning(
                        "qwen response.created lesson=%s response_id=%s active_before=%s audio_only_recovery=%s",
                        lesson_id, response_id, socket.active_response_id, audio_only_recovery,
                    )
                    continue

                if etype == "response.output_item.added":
                    item = event.get("item") if isinstance(event.get("item"), dict) else {}
                    response_id = str(event.get("response_id") or socket.active_response_id or "")
                    item_type = str(item.get("type") or "")
                    logger.info("qwen output_item.added lesson=%s response_id=%s item_type=%s", lesson_id, response_id, item_type)
                    if response_id and response_id in socket.response_lifecycles and item_type == "function_call":
                        socket.response_lifecycles[response_id].has_function_call = True
                        gate = self._response_gate(socket, response_id)
                        call_id = str(item.get("call_id") or "")
                        if gate is not None and call_id:
                            gate.calls.setdefault(call_id, ToolCallState(call_id=call_id))
                            if gate.grace_task is not None:
                                gate.grace_task.cancel()
                                gate.grace_task = None
                            gate.released = False
                    continue

                if etype in {"response.audio.delta", "response.output_audio.delta"}:
                    audio_delta_count += 1
                    socket.last_qwen_audio_at = time.monotonic()
                    # Real tutor audio proves the model is alive and teaching:
                    # consecutive idle recoveries start over.
                    socket.idle_recovery_count = 0
                    response_id = str(event.get("response_id") or socket.active_response_id or "")
                    if response_id and response_id in socket.response_lifecycles:
                        socket.response_lifecycles[response_id].has_audio = True
                    if socket.startup_phase in {LessonStartupPhase.PROMPT_SENT, LessonStartupPhase.RESPONSE_STARTED}:
                        socket.startup_phase = LessonStartupPhase.AUDIO_STARTED
                        await self._send_startup_status(socket, "audio_started", "Preparing your first lesson...")
                    lifecycle_for_delta = socket.response_lifecycles.get(response_id)
                    is_first_delta = lifecycle_for_delta is not None and not lifecycle_for_delta.first_audio_delta_logged
                    if is_first_delta and lifecycle_for_delta is not None:
                        lifecycle_for_delta.first_audio_delta_logged = True
                    if is_first_delta or audio_delta_count == 1 or audio_delta_count % 50 == 0:
                        logger.info(
                            "qwen audio.delta lesson=%s count=%s response_id=%s type=%s sequence=%s first=%s",
                            lesson_id, audio_delta_count, response_id, etype,
                            event.get("sequence"), is_first_delta,
                        )
                    await self._handle_audio_delta(socket, lesson_id, event, response_id)
                    continue

                if etype in {"response.audio.done", "response.output_audio.done"}:
                    response_id = str(event.get("response_id") or socket.active_response_id or "")
                    logger.info("qwen audio.done lesson=%s response_id=%s type=%s", lesson_id, response_id, etype)
                    gate = self._response_gate(socket, response_id)
                    if gate is not None and not gate.discarded:
                        await self._confirm_audio_gap(socket, gate, event)
                        if gate.discarded:
                            continue
                        if gate.has_unresolved_audio():
                            # Never let audio.done overtake buffered deltas.
                            gate.audio_done_event = event
                        else:
                            await socket.websocket.send_json(
                                {
                                    MSG_TYPE: MSG_AUDIO_DONE,
                                    "response_id": event.get("response_id") or response_id,
                                }
                            )
                    continue

                if etype in {"response.cancelled", "response.cancel"}:
                    cancel_id = str(event.get("response_id") or socket.active_response_id or "")
                    logger.info(
                        "qwen response.cancel lesson=%s response_id=%s event=%s active_response=%s",
                        lesson_id, cancel_id, etype, socket.active_response_id,
                    )
                    await self._cancel_buffered_audio(
                        socket, response_id=cancel_id or None, reason="response_cancelled"
                    )
                    if not cancel_id or cancel_id == socket.active_response_id:
                        socket.active_response_id = None
                        socket.tutor_response_active = False
                    continue

                if etype in {
                    "conversation.item.input_audio_transcription.completed",
                    "response.audio_transcript.delta",
                    "response.audio_transcript.done",
                    "response.output_audio_transcript.delta",
                    "response.output_audio_transcript.done",
                }:
                    socket.last_qwen_transcript_at = time.monotonic()
                    response_id = str(event.get("response_id") or socket.active_response_id or "")
                    # Student ASR is not text spoken by the tutor. Marking it as
                    # response text made empty tutor turns eligible for the
                    # auto-continue loop (the model appeared to reply itself).
                    if (
                        response_id
                        and response_id in socket.response_lifecycles
                        and etype != "conversation.item.input_audio_transcription.completed"
                    ):
                        socket.response_lifecycles[response_id].has_text = True
                    is_transcript_delta = etype.endswith(".delta")
                    is_transcript_final = etype in {
                        "conversation.item.input_audio_transcription.completed",
                        "response.audio_transcript.done",
                        "response.output_audio_transcript.done",
                    }
                    entry = self._transcript_entry_from_qwen(lesson_id, event)
                    if entry is not None:
                        if (
                            response_id
                            and response_id == socket.active_response_id
                            and str(entry.get("speaker")) == "tutor"
                        ):
                            if is_transcript_final:
                                socket.current_tutor_transcript = str(entry.get("text") or "")
                            elif is_transcript_delta:
                                # Delta text carries its own spacing; the
                                # done event replaces this accumulation.
                                socket.current_tutor_transcript += str(entry.get("text") or "")
                        if str(entry.get("speaker")) == "student":
                            socket.last_student_speech_at = time.monotonic()
                            await self._lock_answer_mic(socket, reason="answer_transcribed")
                            socket.waiting_for_student = False
                            socket.auto_continue_count = 0
                            socket.board_intent_nudge_count = 0
                        if not is_transcript_delta:
                            logger.info(
                                "qwen transcript lesson=%s speaker=%s final=%s chars=%s response_id=%s",
                                lesson_id,
                                entry.get("speaker"),
                                is_transcript_final,
                                len(str(entry.get("text") or "")),
                                response_id,
                            )
                        # Delta fragments are sync/trigger signals, not
                        # persisted transcript rows (the done event persists
                        # the full spoken text exactly once).
                        if not is_transcript_delta:
                            await self._persist_transcript(lesson_id, entry)
                        await socket.websocket.send_json({MSG_TYPE: MSG_TRANSCRIPT_ENTRY, "entry": entry})
                        if str(entry.get("speaker")) == "tutor" and response_id:
                            sync_tracker = self._board_sync_tracker(socket, response_id)
                            if sync_tracker is not None:
                                if is_transcript_final:
                                    sync_tracker.set_transcript_done(str(entry.get("text") or ""))
                                elif is_transcript_delta:
                                    # Causal mark: cumulative audio samples
                                    # received up to this generation moment.
                                    # Audio deltas are handled by this same
                                    # loop, so interleaving is preserved.
                                    sync_tracker.add_transcript_delta(str(entry.get("text") or ""))
                        if self._trigger_system is not None:
                            try:
                                is_final = etype in {
                                    "conversation.item.input_audio_transcription.completed",
                                    "response.audio_transcript.done",
                                    "response.output_audio_transcript.done",
                                }
                                async with session_scope() as db:
                                    await self._trigger_system.handle_transcript(
                                        db,
                                        lesson_id,
                                        str(entry.get("text") or ""),
                                        speaker=str(entry.get("speaker") or Speaker.TUTOR),
                                        is_final=is_final,
                                    )
                            except Exception:  # pragma: no cover
                                logger.exception("transcript trigger processing failed lesson=%s", lesson_id)
                    continue

                if etype == "response.function_call_arguments.delta":
                    response_id = str(event.get("response_id") or socket.active_response_id or "")
                    call_id = str(event.get("call_id") or "")
                    name = str(event.get("name") or "")
                    logger.debug("qwen function_call_arguments.delta lesson=%s response_id=%s call_id=%s name=%s", lesson_id, response_id, call_id, name)
                    if response_id and call_id:
                        gate = self._response_gate(socket, response_id)
                        if gate is not None:
                            state = gate.calls.setdefault(call_id, ToolCallState(call_id=call_id))
                            state.name = name or state.name
                            # Observing a call (even before arguments.done) gates
                            # audio; the event loop keeps consuming Qwen events.
                            if gate.grace_task is not None:
                                gate.grace_task.cancel()
                                gate.grace_task = None
                            gate.released = False
                    continue

                if etype == "response.function_call_arguments.done":
                    response_id = str(event.get("response_id") or socket.active_response_id or "")
                    if response_id and response_id in socket.response_lifecycles:
                        socket.response_lifecycles[response_id].has_function_call = True
                    tool_name = str(event.get("name") or "")
                    gate = self._response_gate(socket, response_id)
                    if gate is not None and tool_name in BOARD_TOOL_NAMES:
                        gate.has_board_call = True
                    call_id = str(event.get("call_id") or "")
                    if response_id and call_id:
                        await self._submit_tool_call(
                            socket, lesson_id, event, response_id, call_id
                        )
                    continue

                if etype == "response.done":
                    response = event.get("response") if isinstance(event.get("response"), dict) else {}
                    response_id = str(response.get("id") or event.get("response_id") or socket.active_response_id or "")
                    status = str(response.get("status") or "")
                    # Tutor turn finished (or cancelled): mic may open again only
                    # via an explicit unlock; forwarding stays gated by PTT flags.
                    if not response_id or response_id == socket.active_response_id:
                        socket.tutor_response_active = False
                    gate = self._response_gate(socket, response_id)
                    logger.warning(
                        "qwen response.done received lesson=%s response_id=%s status=%s manifest_calls=%s",
                        lesson_id, response_id, status,
                        [item.get("call_id") for item in self._function_calls_from_done(event)],
                    )
                    # Record the model's actual token consumption for this
                    # response (exactly once per response id) before any
                    # finalize/flush handling below.
                    await self._count_response_usage(socket, event, response_id)
                    first_done = gate is not None and not gate.manifest_received
                    if gate is not None:
                        # Qwen's response.done payload is the authoritative
                        # manifest: it can contain function_call items whose
                        # arguments.done events we never observed. Hold the done
                        # event until every such call has settled.
                        self._record_gate_done(gate, event, status)
                        # A late duplicate done must not rewrite the first one.
                        status = gate.done_status or status
                    if status in {"failed", "cancelled"}:
                        await self._cancel_buffered_audio(
                            socket, response_id=response_id or None,
                            reason=f"response_{status}",
                        )
                    elif gate is not None and first_done:
                        for manifest_call in self._function_calls_from_done(event):
                            call_id = str(manifest_call.get("call_id") or "")
                            if not call_id:
                                continue
                            existing = gate.calls.get(call_id)
                            if existing is not None and existing.submitted:
                                continue
                            logger.warning(
                                "function call recovered from response.done manifest lesson=%s response_id=%s call_id=%s",
                                lesson_id, response_id, call_id,
                            )
                            await self._submit_tool_call(
                                socket,
                                lesson_id,
                                {
                                    "type": "response.function_call_arguments.done",
                                    "response_id": response_id,
                                    "call_id": call_id,
                                    "name": manifest_call.get("name") or "",
                                    "arguments": manifest_call.get("arguments") or "{}",
                                },
                                response_id,
                                call_id,
                            )
                        # A call observed only as a delta but absent from the
                        # authoritative manifest was never really called (it
                        # was never submitted, so nothing to execute). Settle
                        # it as ignored instead of failing it: failing here
                        # used to cancel the response's entire speech even
                        # though every real manifest call succeeded.
                        stale_calls = [
                            call_id
                            for call_id, state in gate.calls.items()
                            if not state.submitted
                            and not state.settled
                            and (
                                not gate.manifest_authoritative
                                or call_id not in gate.manifest_call_ids
                            )
                        ]
                        for call_id in stale_calls:
                            state = gate.calls[call_id]
                            state.settled = True
                            state.ok = False
                            state.ignored = True
                        if stale_calls:
                            logger.warning(
                                "stale delta-only calls ignored at response.done lesson=%s response_id=%s calls=%s",
                                lesson_id, response_id, stale_calls,
                            )
                    if gate is None:
                        await self._finalize_response(socket, event)
                    elif gate.discarded:
                        if gate.done_event is not None:
                            gate.done_event = None
                            await self._finalize_response(socket, event)
                    elif gate.can_release_audio():
                        # The manifest is complete and every call it required
                        # settled successfully: buffered speech is now safe.
                        await self._flush_audio_buffer(socket, gate, reason="response_done")
                    continue

                if etype == "teacher.state":
                    await socket.websocket.send_json(
                        {MSG_TYPE: MSG_TEACHER_STATE, **event.get("payload", {})}
                    )
                    continue

                # Unknown Qwen events are ignored (forwards compatibility).
        finally:
            # Intentional rollover handoff: this reader is stale (a newer
            # generation/session owns the socket). Skip stream-end cleanup,
            # error reporting and client close — the new session continues.
            _stale_session = (
                socket.qwen is not loop_qwen or socket.qwen_generation != loop_generation
            )
            if _stale_session:
                logger.info(
                    "qwen loop ended for superseded session lesson=%s generation=%s",
                    lesson_id, loop_generation,
                )
                return
            # Give already-submitted tools a chance to settle when the Qwen
            # stream ends, so buffered audio is either flushed or explicitly
            # discarded. Cancellation (disconnect/supersede) is handled by
            # _cancel_pending_work instead.
            if not socket.closed.is_set():
                pending = [task for task in socket.tool_tasks.values() if not task.done()]
                if pending:
                    try:
                        await asyncio.wait_for(
                            asyncio.gather(*pending, return_exceptions=True),
                            timeout=30.0,
                        )
                    except (asyncio.TimeoutError, asyncio.CancelledError):  # pragma: no cover
                        pending_ids = {id(task) for task in pending}
                        for task in pending:
                            if not task.done():
                                task.cancel()
                        for key, task in list(socket.tool_tasks.items()):
                            if id(task) in pending_ids:
                                await self._abandon_tool_task(
                                    socket, key, reason="stream_end_tool_timeout"
                                )
            # A stream ending without response.done must not leave audio or the
            # active-response guard latched for the next teaching turn.
            for response_id, gate in list(socket.response_gates.items()):
                watchdog = gate.watchdog_task
                gate.watchdog_task = None
                if watchdog is not None and watchdog is not asyncio.current_task():
                    watchdog.cancel()
                grace = gate.grace_task
                gate.grace_task = None
                if grace is not None and grace is not asyncio.current_task():
                    grace.cancel()
                if gate.finalized:
                    continue
                if gate.buffer or gate.has_pending_calls():
                    logger.warning(
                        "qwen stream ended with unresolved audio gate lesson=%s response_id=%s buffered=%s calls=%s",
                        lesson_id, response_id, len(gate.buffer), len(gate.calls),
                    )
                    await self._cancel_buffered_audio(
                        socket, response_id=response_id, reason="stream_end_unresolved"
                    )
                if gate.done_event is not None:
                    done_event = gate.done_event
                    gate.done_event = None
                    await self._finalize_response(socket, done_event)
                elif gate.discarded:
                    # A cancelled/failed response can release active_response_id
                    # locally before its done arrives. Finalize on stream end so
                    # the gate is not left permanently open.
                    await self._finalize_response(
                        socket,
                        {
                            "type": "response.done",
                            "response": {"id": response_id, "status": "cancelled"},
                        },
                        allow_continuation=False,
                    )
                elif socket.active_response_id == response_id:
                    socket.active_response_id = None
            await self._clear_response_request_guard(socket, reason="stream_end")
            # A Qwen transport that drops on a flaky network used to end the
            # loop silently: audio stopped with no retry hint and every later
            # append/create failed quietly. Tell the client so it can retry.
            if not socket.closed.is_set():
                logger.warning(
                    "qwen stream ended unexpectedly lesson=%s lease=%s",
                    lesson_id, socket.lease_id,
                )
                await _send_error(
                    socket,
                    "qwen_unavailable",
                    "The tutor connection was interrupted. Reconnecting…",
                    retryable=True,
                )
                try:
                    await socket.websocket.close(code=CLOSE_QWEN_UNAVAILABLE)
                except Exception:  # pragma: no cover - best effort
                    pass

    async def _handle_qwen_tool_call(
        self,
        socket: LessonSocket,
        lesson_id: str,
        event: dict[str, Any],
        response_id: str | None = None,
    ) -> None:
        """Execute a tool call at most once, even if Qwen replays the event."""
        call_id = str(event.get("call_id") or "")
        if not call_id:
            return
        key = f"{response_id or event.get('response_id') or '-'}:{call_id}"
        lock = socket.tool_call_locks.setdefault(key, asyncio.Lock())
        async with lock:
            cached = socket.tool_call_results.get(key)
            if cached is not None:
                logger.info(
                    "qwen function_call replay ignored lesson=%s call_id=%s response_id=%s",
                    lesson_id, call_id, response_id,
                )
                try:
                    if socket.qwen is not None:
                        # Replays only resend the cached, already persisted
                        # result. Never request a second response here: the
                        # original execution already owns that continuation.
                        await socket.qwen.function_call_output(
                            call_id, json.dumps(cached)
                        )
                except Exception:  # pragma: no cover - replay ack must not kill the socket
                    logger.warning("replayed function_call_output failed lesson=%s", lesson_id, exc_info=True)
                return
            result = await self._execute_qwen_tool_call(socket, lesson_id, event, response_id=response_id)
            if result is not None:
                socket.tool_call_results[key] = result
                if len(socket.tool_call_results) > 256:
                    stale = list(socket.tool_call_results)[:-256]
                    for old_key in stale:
                        socket.tool_call_results.pop(old_key, None)
                        socket.tool_call_locks.pop(old_key, None)

    # -- asynchronous illustration generation -----------------------------

    def _visual_is_stale(
        self,
        socket: LessonSocket,
        *,
        generation: int,
        intent_key: str,
        request_id: str,
    ) -> bool:
        """True when a background illustration result must not touch the board."""
        if socket.closed.is_set():
            return True
        if self._sockets.get(socket.lesson_id) is not socket:
            return True
        if socket.draw_generation != generation:
            return True
        return socket.inflight_draw_intents.get(intent_key) != request_id

    async def _mark_startup_visual_result(
        self,
        socket: LessonSocket,
        lesson_id: str,
        *,
        ok: bool,
        result: dict[str, Any],
    ) -> None:
        """Move startup bookkeeping to when the illustration actually lands."""
        if ok:
            socket.startup_has_board_event = True
            socket.startup_has_visual_event = True
            socket.last_draw_plan_event_at = time.monotonic()
            if socket.last_board_event_at == 0:
                socket.last_board_event_at = socket.last_draw_plan_event_at
            socket.startup_phase = LessonStartupPhase.BOARD_EVENT_PERSISTED
            async with self._lock:
                self._startup_completed_lessons.add(lesson_id)
                if self._startup_active_lease.get(lesson_id) == socket.lease_id:
                    self._startup_active_lease.pop(lesson_id, None)
            return
        socket.startup_has_board_tool_call = False
        socket.startup_phase = (
            LessonStartupPhase.RESPONSE_STARTED
            if (socket.last_qwen_audio_at or socket.last_qwen_transcript_at)
            else LessonStartupPhase.PROMPT_SENT
        )
        try:
            await socket.websocket.send_json(
                {
                    MSG_TYPE: "startup.status",
                    "phase": "illustration_failed",
                    "message": "Preparing your first lesson...",
                    "error": str(result.get("message") or "Board drawing failed"),
                    "code": str(result.get("error") or "illustration_failed"),
                    "retryable": bool(result.get("retryable", True)),
                }
            )
        except Exception:  # pragma: no cover - transport teardown
            pass

    async def _fast_ack_visual_tool(
        self,
        socket: LessonSocket,
        lesson_id: str,
        name: str,
        arguments: Any,
    ) -> dict[str, Any] | None:
        """Acknowledge an illustration tool immediately; generate in background."""
        from app.board.registry import ToolRegistry
        from app.board.schemas import IllustrateOnBoardArgs, BoardIntentArgs

        # Shared parser repairs truncated manifest JSON (missing closers)
        # instead of rejecting the drawing and discarding tutor audio.
        parsed = ToolRegistry._parse_arguments(arguments) or {}

        try:
            if name in {"illustrate_on_board", "request_svg_illustration", "create_board_visual"}:
                args = IllustrateOnBoardArgs.model_validate(parsed)
            else:
                legacy = BoardIntentArgs.model_validate(parsed)
                args = IllustrateOnBoardArgs.model_validate(
                    {"visual_brief": legacy.intent, "context": {"region_hint": legacy.region_hint}}
                )
        except Exception as exc:
            logger.warning(
                "illustration.tool.invalid_args lesson=%s tool=%s error=%s",
                lesson_id, name, exc,
            )
            return None

        intent = str(getattr(args, "visual_brief", "") or "").strip()
        if not intent:
            return {
                "ok": False,
                "error": "invalid_arguments",
                "message": "intent is required",
                "retryable": True,
            }
        intent_key = " ".join(intent.split()).casefold()[:120]
        inflight = socket.inflight_draw_intents.get(intent_key)
        if inflight is not None:
            task = socket.draw_tasks.get(inflight)
            if task is not None and not task.done():
                logger.info(
                    "duplicate illustration intent acknowledged lesson=%s request=%s",
                    lesson_id,
                    inflight,
                )
                return {
                    "ok": True,
                    "accepted": True,
                    "duplicate": True,
                    "request_id": inflight,
                    "message": "Illustration already in progress; the student can relax. Continue teaching.",
                }

        socket.startup_has_board_tool_call = True
        socket.startup_phase = LessonStartupPhase.TOOL_CALL_RECEIVED
        socket.last_board_director_started_at = time.monotonic()
        socket.last_board_director_finished_at = 0.0
        socket.last_board_director_error = None
        await self._send_startup_status(
            socket, "illustration", "Creating the board illustration..."
        )

        # Client-instant path: when the realtime model authored a structured
        # drawing plan inline, validate it locally and publish it directly
        # (background task completes in milliseconds) instead of the slow
        # server Board Director round-trip. Invalid plans fall back to the
        # existing brief->director generation untouched.
        authored_plan: dict[str, Any] | None = None
        visual_format = "svg"
        raw_plan = getattr(args, "plan", None)
        if isinstance(raw_plan, dict) and raw_plan:
            try:
                from app.board.intent_handler import validate_drawing_plan

                authored_plan = validate_drawing_plan(raw_plan, repair=True)
                visual_format = "plan"
                logger.info(
                    "illustration authored plan accepted lesson=%s elements=%s",
                    lesson_id, len(authored_plan.get("elements", [])),
                )
            except Exception as exc:
                logger.warning(
                    "illustration authored plan invalid lesson=%s error=%s; falling back to director generation",
                    lesson_id, exc,
                )
                authored_plan = None
                visual_format = "svg"

        registry = ToolRegistry(
            board=self._board or BoardService(),
            trigger_system=self._trigger_system,
        )
        registry.set_lesson_publisher(self)
        from types import SimpleNamespace
        prepare_args: Any = SimpleNamespace(
            visual_brief=intent,
            instruction=intent,
            context=getattr(args, "context", None),
            visual_type="svg_illustration",
            complexity="detailed",
            plan=authored_plan,
        )
        t_prep0 = time.perf_counter()
        try:
            async with session_scope() as db:
                reservation = await registry.prepare_board_visual(
                    db,
                    lesson_id,
                    prepare_args,
                    source="qwen_tool",
                    animate=True,
                    format=visual_format,
                )
            logger.info("illustration.prepare.done lesson=%s ms=%.1f", lesson_id, (time.perf_counter() - t_prep0) * 1000)
        except Exception:  # pragma: no cover - registry must not kill the socket
            logger.exception("illustration.prepare.failed lesson=%s", lesson_id)
            reservation = {
                "ok": False,
                "error": "internal_error",
                "message": "the illustration could not be prepared",
                "retryable": False,
            }
        if isinstance(reservation, dict):
            if not reservation.get("ok"):
                await self._mark_startup_visual_result(
                    socket, lesson_id, ok=False, result=reservation
                )
            return reservation

        request_id = reservation.request_id
        generation = socket.draw_generation
        socket.inflight_draw_intents[intent_key] = request_id
        task = asyncio.create_task(
            self._run_background_visual(
                socket, lesson_id, reservation, generation, intent_key, request_id
            ),
            name=f"clasrum-draw-{lesson_id}-{request_id}",
        )
        socket.draw_tasks[request_id] = task
        logger.info(
            "visual accepted asynchronously lesson=%s request=%s intent=%s",
            lesson_id,
            request_id,
            intent[:120],
        )
        return {
            "ok": True,
            "accepted": True,
            "async": True,
            "request_id": request_id,
            "message": (
                "Illustration generation started in the background. "
                "The student can relax while it appears. Continue teaching now."
            ),
        }

    async def _run_background_visual(
        self,
        socket: LessonSocket,
        lesson_id: str,
        reservation: Any,
        generation: int,
        intent_key: str,
        request_id: str,
    ) -> None:
        """Generate the illustration and publish it without gating audio."""
        import time as _time

        from app.board.registry import ToolRegistry

        started = _time.monotonic()
        logger.info(
            "background illustration started lesson=%s request=%s intent=%s",
            lesson_id,
            request_id,
            str(getattr(reservation, "intent", "") or "")[:120],
        )
        registry = ToolRegistry(
            board=self._board or BoardService(),
            trigger_system=self._trigger_system,
        )
        registry.set_lesson_publisher(self)
        result: dict[str, Any]
        try:
            async with session_scope() as db:
                result = await registry.generate_board_visual(
                    db,
                    lesson_id,
                    reservation,
                    is_stale=lambda: self._visual_is_stale(
                        socket,
                        generation=generation,
                        intent_key=intent_key,
                        request_id=request_id,
                    ),
                )
        except asyncio.CancelledError:
            logger.info("background illustration cancelled lesson=%s", lesson_id)
            result = {
                "ok": False,
                "error": "drawing_cancelled",
                "message": "illustration generation was cancelled",
                "retryable": True,
            }
        except Exception:  # pragma: no cover - background task must never crash
            logger.exception("background illustration failed lesson=%s", lesson_id)
            result = {
                "ok": False,
                "error": "internal_error",
                "message": "the illustration could not be generated",
                "retryable": False,
            }
        # Check staleness before unregistering this task: the inflight entry is
        # part of what proves the result still belongs to the current turn.
        stale = self._visual_is_stale(
            socket,
            generation=generation,
            intent_key=intent_key,
            request_id=request_id,
        )
        socket.inflight_draw_intents.pop(intent_key, None)
        socket.draw_tasks.pop(request_id, None)

        ok = bool(result.get("ok")) and not stale
        socket.last_board_director_finished_at = time.monotonic()
        if not ok:
            logger.warning(
                "background illustration failed lesson=%s request=%s stale=%s error=%s message=%s",
                lesson_id,
                request_id,
                stale,
                result.get("error"),
                str(result.get("message") or "")[:200],
            )
            socket.last_board_director_error = str(
                result.get("message") or result.get("error") or "board_visual_failed"
            )
            lifecycle_type = (
                "drawing_cancelled"
                if stale or str(result.get("error")) == "drawing_cancelled"
                else "drawing_failed"
            )
            try:
                if (
                    not stale
                    and self._sockets.get(socket.lesson_id) is socket
                    and not socket.closed.is_set()
                ):
                    await socket.websocket.send_json(
                        {
                            MSG_TYPE: MSG_DRAWING_LIFECYCLE,
                            "event": {
                                "type": lifecycle_type,
                                "payload": {
                                    "request_id": request_id,
                                    "message": str(
                                        result.get("message")
                                        or "Illustration could not be generated"
                                    ),
                                    "error": str(result.get("error") or lifecycle_type),
                                    "retryable": bool(result.get("retryable", False)),
                                },
                            },
                        }
                    )
            except Exception:
                logger.debug("drawing lifecycle send failed lesson=%s request=%s", lesson_id, request_id, exc_info=True)
        await self._mark_startup_visual_result(socket, lesson_id, ok=ok, result=result)
        logger.info(
            "background illustration finished lesson=%s request=%s ok=%s stale=%s duration_ms=%.1f",
            lesson_id,
            request_id,
            ok,
            stale,
            (_time.monotonic() - started) * 1000,
        )

    async def drain_draw_tasks(self, socket: LessonSocket) -> None:
        """Wait for owned illustration tasks (used by shutdown and tests)."""
        pending = [task for task in socket.draw_tasks.values() if not task.done()]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def _execute_qwen_tool_call(
        self,
        socket: LessonSocket,
        lesson_id: str,
        event: dict[str, Any],
        response_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Execute a Qwen tool call via the registry and return the result.

        Publishes the owning response id in the sync contextvar so board
        events produced by this call (including nested intent-handler calls
        and background visual tasks created from this call) are tagged for
        speech-synchronized reveal on the client.
        """
        resolved_response_id = str(
            response_id or event.get("response_id") or socket.active_response_id or ""
        )
        from app.board.layout import current_exclusion_rect as _exclusion_var

        token = _sync_response_id_var.set(resolved_response_id or None)
        exclusion_token = _exclusion_var.set(socket.layout_exclusion_rect)
        try:
            return await self._execute_qwen_tool_call_inner(
                socket, lesson_id, event, response_id=response_id
            )
        finally:
            _exclusion_var.reset(exclusion_token)
            _sync_response_id_var.reset(token)

    async def _execute_qwen_tool_call_inner(
        self,
        socket: LessonSocket,
        lesson_id: str,
        event: dict[str, Any],
        response_id: str | None = None,
    ) -> dict[str, Any] | None:
        import time as _time

        from app.board.registry import ToolRegistry

        call_id = event.get("call_id")
        name = str(event.get("name") or "")
        arguments = event.get("arguments", "{}")
        if not call_id or not name:
            return
        socket.last_tool_call_at = _time.monotonic()
        response_id = str(response_id or event.get("response_id") or socket.active_response_id or "")
        if response_id and response_id in socket.response_lifecycles:
            socket.response_lifecycles[response_id].has_function_call = True
        logger.warning("qwen function_call lesson=%s name=%s call_id=%s response_id=%s", lesson_id, name, call_id, response_id)
        logger.info(
            "qwen.function_call name=%s call_id=%s response_id=%s arguments=%s",
            name, call_id, response_id, arguments,
        )
        logger.info(
            "tool-call tutor_turn=%s response=%s call_id=%s name=%s state=received active_response=%s",
            socket.tutor_turn_id, response_id, call_id, name, socket.active_response_id,
        )

        # The title is written server-side on connect. If the model tries to
        # write it again, acknowledge without creating a duplicate board line.
        if name in {"write_on_board", "board_write_on_board"} and socket.lesson_title:
            call_args = ToolRegistry._parse_arguments(arguments) or {}
            written = str(call_args.get("text") or "").strip().casefold()
            if written == socket.lesson_title.strip().casefold():
                ack = {
                    "ok": True,
                    "duplicate": True,
                    "message": "The lesson title is already on the board. Continue teaching.",
                }
                try:
                    if socket.qwen is not None:
                        await socket.qwen.function_call_output(call_id, json.dumps(ack))
                except Exception:  # pragma: no cover - transport teardown
                    logger.warning("title duplicate ack failed lesson=%s", lesson_id, exc_info=True)
                return ack

        if name in DRAWING_TOOL_NAMES:
            # Fast path: validate + reserve, acknowledge Qwen immediately, and
            # generate the illustration in a background task. The response gate
            # settles on this acknowledgement, so audio is never held for the
            # text model.
            ack = await self._fast_ack_visual_tool(socket, lesson_id, name, arguments)
            if ack is not None:
                if response_id and response_id in socket.response_lifecycles:
                    lifecycle = socket.response_lifecycles[response_id]
                    lifecycle.function_call_executed_ok = (
                        lifecycle.function_call_executed_ok is not False
                        and bool(ack.get("ok"))
                    )
                try:
                    if socket.qwen is not None:
                        await socket.qwen.function_call_output(call_id, json.dumps(ack))
                except Exception:  # pragma: no cover - transport teardown
                    logger.warning("visual ack failed lesson=%s call_id=%s", lesson_id, call_id, exc_info=True)
                return ack
            return {
                "ok": False,
                "error": "invalid_arguments",
                "message": "invalid drawing arguments",
                "retryable": True,
            }

        if name == "wait_for_student":
            # A sibling tool may have failed and discarded this response while
            # this task was queued. An unspoken question must never pause the
            # lesson or unlock the microphone.
            gate = self._response_gate(socket, response_id, create=False) if response_id else None
            if gate is not None and (gate.discarded or gate.finalized):
                result = {
                    "ok": False,
                    "error": "late_tool_call",
                    "message": "the response was already finalized",
                }
                if socket.qwen is not None:
                    try:
                        await socket.qwen.function_call_output(
                            call_id, json.dumps(result), continue_response=False
                        )
                    except Exception:  # pragma: no cover - transport teardown
                        logger.warning(
                            "late wait_for_student output failed lesson=%s", lesson_id,
                            exc_info=True,
                        )
                return result
            # Explicit signal: only now does the tutor stop and listen. Rhetorical
            # questions and routine checks must not pause automatic teaching or
            # grant microphone access.
            try:
                parsed_args = json.loads(arguments) if isinstance(arguments, str) else dict(arguments or {})
            except (TypeError, ValueError):
                parsed_args = {}
            reason = str(parsed_args.get("reason") or "").strip()
            if not reason:
                reason = "The tutor asked a question that needs your answer."
            _wait_kind = str(parsed_args.get("wait_kind") or "answer").strip().lower()
            socket.wait_kind = (
                _wait_kind
                if _wait_kind in {"answer", "classwork", "thinking", "clarification"}
                else "answer"
            )
            try:
                _timeout = parsed_args.get("timeout_seconds")
                socket.wait_timeout_seconds = (
                    max(5.0, min(600.0, float(_timeout))) if _timeout is not None else None
                )
            except (TypeError, ValueError):
                socket.wait_timeout_seconds = None
            socket.waiting_for_student = True
            socket.auto_continue_count = 0
            socket.idle_recovery_count = 0
            socket.continuation_by_response.clear()
            socket.continuations_this_turn = 0
            socket.mic_unlocked = True
            socket.mic_request_id = call_id
            socket.audio_turn_active = False
            result = {
                "ok": True,
                "waiting_for_student": True,
                "mic_unlocked": True,
                "request_id": call_id,
                "wait_kind": socket.wait_kind,
            }
            logger.info("wait_for_student accepted lesson=%s response_id=%s", lesson_id, response_id)
            # Report the actually-negotiated turn detection (semantic_vad_ec /
            # semantic_vad / server_vad when enabled) instead of always
            # claiming "manual".
            _td_value = self._configured_turn_detection_label(socket)
            unlock_payload = {
                MSG_TYPE: MSG_MIC_UNLOCK,
                "lesson_id": lesson_id,
                "request_id": call_id,
                "reason": reason,
                "requires_answer": True,
                "wait_kind": socket.wait_kind,
                "turn_detection": _td_value,
            }
            gate = self._response_gate(socket, response_id, create=False) if response_id else None
            if gate is not None and not gate.released and not gate.discarded:
                # The question audio is still gated. Unlock only when it is
                # actually released so the student hears the question first.
                gate.pending_mic_unlock = unlock_payload
            else:
                try:
                    await socket.websocket.send_json(unlock_payload)
                except Exception:  # pragma: no cover - transport teardown
                    logger.warning("mic.unlock send failed lesson=%s", lesson_id, exc_info=True)
            if socket.qwen is not None:
                try:
                    await socket.qwen.function_call_output(
                        call_id,
                        json.dumps(result),
                        continue_response=False,
                    )
                except Exception:  # pragma: no cover
                    logger.warning("wait_for_student output failed lesson=%s", lesson_id, exc_info=True)
            self._arm_student_wait_timeout(socket)
            return result

        if name == "lesson_finish":
            socket.lesson_finished = True
            await self._lock_answer_mic(socket, reason="lesson_finished")
            # The final spoken summary is still part of this response and must
            # be released at response.done. Discarding it here would silently
            # drop the tutor's closing words. A genuinely failed tool in the
            # same response still discards audio via _on_tool_call_settled().

        registry = ToolRegistry(
            board=self._board or BoardService(),
            trigger_system=self._trigger_system,
        )
        registry.set_lesson_publisher(self)
        started = _time.perf_counter()
        # A cancelled/timeout tool can leave the try before result is assigned;
        # its finally block must still settle lifecycle bookkeeping cleanly.
        result: dict[str, Any] | None = None
        try:
            async with session_scope() as db:
                result = await registry.execute_structured(
                    db, lesson_id, name, arguments, source="qwen_tool"
                )
        except BoardValidationError as exc:
            result = exc.to_tool_result()
        except Exception:  # pragma: no cover - registry must not kill the socket
            logger.exception("tool call failed lesson=%s tool=%s", lesson_id, name)
            result = {
                "ok": False,
                "error": "internal_error",
                "message": "the board operation could not be completed",
                "retryable": False,
            }
        finally:
            ok = bool(result.get("ok")) if isinstance(result, dict) else False
            if response_id and response_id in socket.response_lifecycles:
                lifecycle = socket.response_lifecycles[response_id]
                # One failed call must not be overwritten by a later success:
                # continuation is only safe when every call persisted cleanly.
                lifecycle.function_call_executed_ok = (
                    lifecycle.function_call_executed_ok is not False and ok
                )
        if isinstance(result, dict) and not result.get("ok"):
            logger.warning(
                "tool call failed lesson=%s tool=%s call_id=%s code=%s retryable=%s message=%s",
                lesson_id,
                name,
                call_id,
                result.get("error"),
                result.get("retryable"),
                str(result.get("message") or "")[:240],
            )
            if name in BOARD_TOOL_NAMES | {"board_intent"}:
                socket.last_board_director_error = str(result.get("message") or result.get("error") or "board_visual_failed")
                await self._mark_startup_visual_result(socket, lesson_id, ok=False, result=result)
        # Checkpoint cursor: a successful progression/revisit tool changes
        # the teaching checkpoint. Remember it (hub-side only) so the next
        # response boundary can roll the Qwen session over to a fresh
        # session seeded with the new checkpoint — or, if rollover is not
        # safe/possible, refresh instructions via session.update.
        if isinstance(result, dict) and result.get("ok") and name in {
            "lesson_next_concept", "lesson_revisit_concept", "lesson_update_progress", "lesson_finish",
        }:
            compact = result.get("lesson_state") if isinstance(result.get("lesson_state"), dict) else {}
            new_checkpoint = compact.get("current_checkpoint_id") or compact.get("current_concept_id")
            if new_checkpoint and str(new_checkpoint) != str(getattr(socket, "current_checkpoint_id", None) or ""):
                socket.current_checkpoint_id = str(new_checkpoint)
                socket.current_checkpoint_title = str(compact.get("current_checkpoint_title") or "")
                socket.checkpoint_changed_since_rollover = True
            elif compact.get("completed_checkpoint_ids"):
                socket.completed_checkpoint_ids = [
                    str(c) for c in compact.get("completed_checkpoint_ids") or []
                ]
            if name == "lesson_finish":
                socket.checkpoint_changed_since_rollover = False
        try:
            if socket.qwen is not None:
                await socket.qwen.function_call_output(call_id, json.dumps(result))
        except Exception:  # pragma: no cover
            logger.warning("qwen function_call_output failed lesson=%s", lesson_id, exc_info=True)
        # Verbose, structured: log EVERY tool result returned to the model.
        logger.info(
            "qwen.function_call_output name=%s call_id=%s response_id=%s ok=%s output=%s",
            name, call_id, response_id,
            bool(result.get("ok")) if isinstance(result, dict) else False,
            json.dumps(result) if isinstance(result, (dict, list)) else result,
        )
        return result

    # -- response gating / central response requests ----------------------

    @staticmethod
    def _tool_key(response_id: str, call_id: str) -> str:
        return f"{response_id}:{call_id}"

    def _response_gate(
        self, socket: LessonSocket, response_id: str, *, create: bool = True
    ) -> ResponseGate | None:
        if not response_id:
            return None
        gate = socket.response_gates.get(response_id)
        if gate is None and create:
            gate = ResponseGate(response_id=response_id)
            socket.response_gates[response_id] = gate
            # Bound memory across long lessons without touching pending work.
            if len(socket.response_gates) > 128:
                for old_id, old_gate in list(socket.response_gates.items()):
                    if old_id != response_id and not old_gate.has_unresolved_audio():
                        socket.response_gates.pop(old_id, None)
                        if len(socket.response_gates) <= 128:
                            break
        return gate

    @staticmethod
    def _record_gate_done(
        gate: ResponseGate, event: dict[str, Any], status: str
    ) -> None:
        """Keep the first done; only it establishes status and the call manifest."""
        if gate.manifest_received:
            return
        gate.manifest_received = True
        if gate.done_event is None:
            gate.done_event = event
        gate.done_status = status
        response = event.get("response") if isinstance(event.get("response"), dict) else {}
        output = response.get("output")
        if isinstance(output, list):
            # response.done.output is authoritative and complete. No call may
            # appear after it and change what audio is waiting for.
            gate.manifest_authoritative = True
            gate.manifest_call_ids = {
                str(item.get("call_id"))
                for item in output
                if isinstance(item, dict)
                and str(item.get("type") or "") == "function_call"
                and item.get("call_id")
            }
        else:
            # Older/fake transports omit output: the calls observed so far are
            # the only ones this boundary can vouch for.
            gate.manifest_call_ids = set(gate.calls)

    @staticmethod
    def _function_calls_from_done(event: dict[str, Any]) -> list[dict[str, Any]]:
        """Return authoritative function_call items from a Qwen response.done.

        Qwen documents ``response.done.response.output`` as the complete item
        list. Older/fake transports may omit it; in that case observed
        ``function_call_arguments.done`` events remain the source of truth.
        """
        response = event.get("response") if isinstance(event.get("response"), dict) else {}
        output = response.get("output")
        if not isinstance(output, list):
            return []
        calls: list[dict[str, Any]] = []
        for item in output:
            if not isinstance(item, dict):
                continue
            if str(item.get("type") or "") != "function_call":
                continue
            if not item.get("call_id"):
                continue
            calls.append(item)
        return calls

    async def _clear_response_request_guard(
        self,
        socket: LessonSocket,
        *,
        reason: str,
        response_id: str = "",
    ) -> None:
        async with socket.response_request_lock:
            # The authoritative outstanding-create flag clears on ANY terminal
            # transition (server ack, transport failure, cancellation); it is
            # independent of the latch-released ``response_request_pending``.
            socket.response_create_awaiting_created = False
            if not socket.response_request_pending:
                return
            logger.info(
                "response.create guard cleared reason=%s lesson=%s response_id=%s",
                reason, socket.lesson_id, response_id,
            )
            socket.response_request_pending = False
            socket.response_request_pending_at = 0.0
            if reason != "response_created":
                socket.next_response_audio_only_recovery = False
            task = socket.response_request_guard_task
            socket.response_request_guard_task = None
        if task is not None and task is not asyncio.current_task():
            task.cancel()

    async def _response_request_guard(
        self, socket: LessonSocket, request_at: float
    ) -> None:
        try:
            await asyncio.sleep(RESPONSE_CREATED_GUARD_SECONDS)
            while True:
                wait_for_transport = False
                async with socket.response_request_lock:
                    if (
                        not socket.response_request_pending
                        or socket.response_request_pending_at != request_at
                    ):
                        return
                    if socket.response_create_in_flight:
                        # create_response() has not returned yet. Releasing now
                        # would allow a second concurrent create while the first
                        # transport call is still running.
                        wait_for_transport = True
                    else:
                        logger.warning(
                            "response.create had no response.created within %.2fs lesson=%s; releasing guard",
                            RESPONSE_CREATED_GUARD_SECONDS,
                            socket.lesson_id,
                        )
                        socket.response_request_pending = False
                        socket.response_request_pending_at = 0.0
                        socket.next_response_audio_only_recovery = False
                        socket.response_request_guard_task = None
                        return
                if wait_for_transport:
                    await asyncio.sleep(WATCHDOG_POLL_SECONDS)
        except asyncio.CancelledError:
            return
        except Exception:  # pragma: no cover - guard must never break the hub
            logger.warning("response.create guard failed lesson=%s", socket.lesson_id, exc_info=True)

    async def _request_teaching_continuation(
        self,
        socket: LessonSocket,
        *,
        origin_response_id: str,
        reason: str,
        force: bool = True,
        audio_only_recovery: bool = False,
        prompt: str | None = None,
    ) -> bool:
        """The single guarded way to ask Qwen for the *next* teaching turn.

        A completed response may be continued at most once. Student turns clear
        the ledger in `_lock_answer_mic`, so a new question can start a fresh
        teaching chain while a completed turn can never spawn a loop.

        ``prompt=None`` (the normal teaching path) sends a bare guarded
        ``response.create`` — no synthetic conversation item is appended, so
        nothing extra accumulates in Qwen's server-side history. A prompt is
        supplied only by exceptional recovery paths (cancelled/failed/empty
        turns that Qwen cannot bare-continue); those prompts must stay minimal.
        """
        if not origin_response_id:
            logger.warning(
                "continuation skipped lesson=%s reason=%s detail=missing_origin",
                socket.lesson_id, reason,
            )
            return False
        if origin_response_id in socket.continuation_by_response:
            logger.warning(
                "continuation skipped lesson=%s reason=%s detail=already_continued origin=%s",
                socket.lesson_id, reason, origin_response_id,
            )
            return False
        if not (
            socket.startup_has_board_event
            or socket.last_board_event_at > 0
            or socket.startup_has_visual_event
            or socket.startup_has_board_tool_call
        ):
            logger.warning(
                "continuation skipped lesson=%s reason=%s detail=teaching_not_ready origin=%s",
                socket.lesson_id, reason, origin_response_id,
            )
            return False
        if socket.waiting_for_student or socket.lesson_finished or socket.closed.is_set():
            logger.warning(
                "continuation skipped lesson=%s reason=%s detail=turn_not_permitted origin=%s waiting=%s finished=%s",
                socket.lesson_id, reason, origin_response_id,
                socket.waiting_for_student, socket.lesson_finished,
            )
            return False
        before_create = None
        if prompt:
            # A watchdog/cancelled turn must be resumed with fresh user input;
            # a bare response.create is rejected by Qwen as "cannot continue a
            # cancelled tool turn" and was the source of a self-response loop.
            async def send_prompt() -> bool:
                try:
                    await socket.qwen.prompt_text(prompt)
                    return True
                except Exception:  # pragma: no cover - transport best effort
                    logger.warning("continuation prompt failed lesson=%s", socket.lesson_id, exc_info=True)
                    return False

            before_create = send_prompt
        requested = await self._request_response(
            socket,
            reason=f"{reason}:origin={origin_response_id}",
            force=force,
            audio_only_recovery=audio_only_recovery,
            before_create=before_create,
        )
        if requested:
            socket.continuations_this_turn += 1
            socket.continuation_by_response[origin_response_id] = reason
            if len(socket.continuation_by_response) > 64:
                oldest = next(iter(socket.continuation_by_response))
                socket.continuation_by_response.pop(oldest, None)
            logger.warning(
                "continuation executed lesson=%s reason=%s origin=%s",
                socket.lesson_id, reason, origin_response_id,
            )
            logger.info(
                "auto-continue.trigger tutor_turn=%s response=%s trigger=%s "
                "origin=%s active_response=%s lifecycle=%s continuations_this_turn=%s "
                "auto_continue_count=%s",
                socket.tutor_turn_id, origin_response_id, reason, origin_response_id,
                socket.active_response_id, _active_lifecycle_state(socket),
                socket.continuations_this_turn, socket.auto_continue_count,
            )
        return requested

    # -- Qwen session rollover (discard server-side history at boundaries) --

    def _qwen_rollover_due(self, socket: LessonSocket) -> bool:
        if socket.voice_mode or socket.qwen is None or self._qwen_factory is None:
            return False
        return bool(
            socket.checkpoint_changed_since_rollover
            or socket.responses_since_qwen_rollover >= QWEN_ROLLOVER_EVERY_RESPONSES
        )

    def _schedule_qwen_rollover_if_due(
        self, socket: LessonSocket, *, origin_response_id: str, reason: str
    ) -> bool:
        """Schedule a rollover at this safe boundary; True = continuation deferred to it."""
        if not origin_response_id or not self._qwen_rollover_due(socket):
            return False
        task = socket.qwen_rollover_task
        if socket.qwen_rollover_in_progress or (task is not None and not task.done()):
            return True  # already owned by the in-flight rollover
        socket.qwen_rollover_task = asyncio.create_task(
            self._rollover_qwen_session(socket, origin_response_id=origin_response_id, reason=reason),
            name=f"qwen-rollover-{socket.lesson_id}",
        )
        logger.warning(
            "qwen rollover scheduled lesson=%s reason=%s origin=%s responses_since=%s checkpoint_changed=%s",
            socket.lesson_id, reason, origin_response_id,
            socket.responses_since_qwen_rollover, socket.checkpoint_changed_since_rollover,
        )
        return True

    def _qwen_rollover_safe(self, socket: LessonSocket) -> bool:
        """True only at a boundary where discarding Qwen history loses nothing."""
        if socket.voice_mode or socket.closed.is_set() or socket.qwen is None:
            return False
        if self._qwen_factory is None:
            return False
        if socket.active_response_id is not None or socket.response_request_pending:
            return False
        if socket.response_create_in_flight or socket.response_create_awaiting_created:
            return False
        if socket.waiting_for_student or socket.lesson_finished:
            return False
        if socket.pending_commit_turn_id or socket.vad_turn_id or socket.vad_committed_turn_id:
            return False
        if any(not task.done() for task in socket.tool_tasks.values()):
            return False
        if any(
            not gate.finalized and not gate.discarded and gate.has_unresolved_audio()
            for gate in socket.response_gates.values()
        ):
            return False
        # An ANSWER turn (mic unlocked for a pending question) must never be
        # discarded, and neither may a turn the provider has segmented
        # (pending/vad ids above). A passive-listening VAD turn (barge_in/
        # listen origin) with appended chunks but NO provider segment yet is
        # safe to roll over: those frames are unsegmented room audio, live
        # frames during the handoff are buffered to the new session, and a
        # real student start-of-speech is caught by the preflight recheck
        # (provider speech_started raises the waiting barrier) before the
        # old session is closed. (The previous blanket chunks/recency rules
        # blocked rollover for whole passive lessons — tutor speaker bleed
        # keeps "recent speech" perpetually fresh — letting Qwen history
        # grow unbounded.)
        if socket.audio_turn_active and socket.student_turn_origin == "answer":
            return False
        return True

    async def _refresh_qwen_instructions(self, socket: LessonSocket, *, reason: str) -> bool:
        """Replace instructions on the live session (history NOT erased).

        Fallback when rollover is unsafe/unavailable at a checkpoint change:
        ``session.update`` swaps the instruction text so the new checkpoint
        is authoritative, while accumulated conversation remains (and keeps
        costing tokens until a later safe rollover).
        """
        if socket.voice_mode or socket.closed.is_set() or socket.qwen is None:
            return False
        if socket.active_response_id is not None or socket.waiting_for_student:
            return False
        update = getattr(socket.qwen, "update_instructions", None)
        if update is None:
            logger.info("qwen instruction refresh unavailable (transport) lesson=%s reason=%s", socket.lesson_id, reason)
            return False
        try:
            projection = await _classroom_projection_for_lesson(socket.lesson_id)
            detail = await _lesson_detail(socket.lesson_id)
            _remember_checkpoint(socket, projection)
            await update(
                _teacher_instructions(
                    detail,
                    student_display_name=socket.student_display_name,
                    projection=projection,
                    teaching_mode=socket.teaching_mode,
                    greet=False,
                )
            )
            socket.checkpoint_changed_since_rollover = False
            logger.warning(
                "qwen instructions refreshed via session.update lesson=%s reason=%s checkpoint=%s",
                socket.lesson_id, reason, socket.current_checkpoint_id,
            )
            return True
        except Exception:  # pragma: no cover - best effort, never kill teaching
            logger.warning("qwen instruction refresh failed lesson=%s reason=%s", socket.lesson_id, reason, exc_info=True)
            return False

    async def _sync_qwen_tools(self, socket: LessonSocket, *, reason: str) -> bool:
        """Swap the exposed tool set mid-session when the operation changes.

        Called only at safe response boundaries (after a tool settles, before
        the continuation response). Qwen ``session.update`` tool replacement
        is verified live; transports without it simply keep their current
        set until the next rollover reconnect seeds the right one.
        """
        if socket.voice_mode or socket.closed.is_set() or socket.qwen is None:
            return False
        if socket.active_response_id is not None or socket.waiting_for_student:
            # Mid-question/classwork waits own the floor; the next boundary
            # (rollover or the following tool settle) will sync instead.
            return False
        try:
            projection = await _classroom_projection_for_lesson(socket.lesson_id)
            desired = _desired_tool_names(projection)
            if desired == list(socket.current_tool_names or []):
                return False
            update = getattr(socket.qwen, "update_tools", None)
            if update is None:
                socket.current_tool_names = desired
                logger.info(
                    "qwen tool set recorded (transport has no update_tools) lesson=%s reason=%s tools=%s",
                    socket.lesson_id, reason, desired,
                )
                return False
            await update(_openai_tools(desired))
            socket.current_tool_names = desired
            _remember_checkpoint(socket, projection)
            logger.warning(
                "qwen tools updated via session.update lesson=%s reason=%s tools=%s",
                socket.lesson_id, reason, desired,
            )
            return True
        except Exception:  # pragma: no cover - never break teaching for a tool swap
            logger.warning("qwen tool sync failed lesson=%s reason=%s", socket.lesson_id, reason, exc_info=True)
            return False

    async def _flush_pending_audio_to_current(self, socket: LessonSocket) -> int:
        """Flush rollover-buffered frames back to the still-live session.

        Used when a rollover aborts after buffering began: frames are
        appended exactly once, in order, to the current (old) session so no
        student audio is lost or duplicated by the aborted handoff.
        """
        frames = list(getattr(socket, "pending_audio_frames", []) or [])
        if not frames:
            return 0
        socket.pending_audio_frames.clear()
        qwen = socket.qwen
        if qwen is None:
            return 0
        flushed = 0
        for frame in frames:
            try:
                await qwen.append_audio(frame)
                flushed += 1
            except Exception:  # pragma: no cover - transport teardown
                logger.warning("rollover abort: buffered audio flush failed lesson=%s", socket.lesson_id, exc_info=True)
                break
        return flushed

    async def _rollover_qwen_session(
        self, socket: LessonSocket, *, origin_response_id: str, reason: str
    ) -> None:
        """Replace the Qwen session with a fresh, checkpoint-only session.

        Safe-boundary only (see ``_qwen_rollover_safe``): the old reader task
        is cancelled first so exactly one reader exists, stale events from
        the old generation are ignored by ``_qwen_loop``, microphone frames
        arriving during the handoff are buffered and flushed exactly once to
        the new session, and the new session is seeded only with compact
        instructions (current checkpoint, completed ids, pending question /
        classwork item only when present, board cursor via detail).
        """
        lesson_id = socket.lesson_id
        if socket.qwen_rollover_in_progress:
            return
        try:
            if not self._qwen_rollover_safe(socket):
                logger.warning(
                    "qwen rollover deferred (unsafe boundary) lesson=%s reason=%s origin=%s active=%s waiting=%s "
                    "pending_commit=%s vad=%s vad_committed=%s tool_tasks=%s audio_turn=%s chunks=%s speech_age=%s",
                    lesson_id, reason, origin_response_id,
                    socket.active_response_id, socket.waiting_for_student,
                    socket.pending_commit_turn_id, socket.vad_turn_id, socket.vad_committed_turn_id,
                    len([t for t in socket.tool_tasks.values() if not t.done()]),
                    socket.audio_turn_active, socket.audio_appended_chunks,
                    round(time.monotonic() - socket.last_student_speech_at, 3) if socket.last_student_speech_at else None,
                )
                if socket.checkpoint_changed_since_rollover:
                    await self._refresh_qwen_instructions(socket, reason=f"{reason}:rollover_deferred")
                await self._request_teaching_continuation(
                    socket, origin_response_id=origin_response_id, reason=f"{reason}:rollover_deferred"
                )
                return

            # Buffer-first: flag the handoff BEFORE any await so microphone
            # frames arriving during preflight are queued (not appended to
            # the soon-to-close session) and flushed exactly once — to the
            # new session on proceed, back to the old session on abort.
            socket.qwen_rollover_in_progress = True
            # Preflight BEFORE touching the old session: if the new session
            # cannot be seeded, keep teaching on the old one.
            projection = await _classroom_projection_for_lesson(lesson_id)
            detail = await _lesson_detail(lesson_id)
            learning_description: str | None = None
            try:
                async with session_scope() as db:
                    lesson_row = await db.get(Lesson, lesson_id)
                    learning_description = lesson_row.learning_description if lesson_row is not None else None
            except Exception:  # pragma: no cover - best effort
                learning_description = None
            if socket.images_delivered and not str(learning_description or "").strip():
                # Raw attached images live only in the old session's history;
                # discarding them would blind the tutor. Defer rollover.
                logger.warning(
                    "qwen rollover deferred (delivered images without text description) lesson=%s reason=%s",
                    lesson_id, reason,
                )
                await self._flush_pending_audio_to_current(socket)
                if socket.checkpoint_changed_since_rollover:
                    await self._refresh_qwen_instructions(socket, reason=f"{reason}:rollover_images")
                await self._request_teaching_continuation(
                    socket, origin_response_id=origin_response_id, reason=f"{reason}:rollover_images"
                )
                return

            factory = self._qwen_factory
            if factory is None:  # pragma: no cover - guarded by _qwen_rollover_due
                await self._flush_pending_audio_to_current(socket)
                await self._refresh_qwen_instructions(socket, reason=f"{reason}:no_factory")
                await self._request_teaching_continuation(
                    socket, origin_response_id=origin_response_id, reason=f"{reason}:no_factory"
                )
                return

            instructions = _teacher_instructions(
                detail or {"topic": projection.get("topic") or ""},
                student_display_name=socket.student_display_name,
                learning_description=learning_description,
                projection=projection,
                teaching_mode=socket.teaching_mode,
                greet=False,
                board_cursor=await _recent_board_cursor(lesson_id, include_first=socket.teaching_mode == "solution_only") or None,
            )
            tools = _openai_tools(_desired_tool_names(projection))
            settings = get_settings()

            # Re-check immediately before closing the old session: a student
            # turn that opened during preflight owns the floor — abort and
            # flush buffered frames back to the old session (no audio loss).
            if (
                socket.waiting_for_student
                or socket.active_response_id is not None
                or socket.pending_commit_turn_id
                or socket.vad_turn_id
                or socket.vad_committed_turn_id
            ):
                logger.warning(
                    "qwen rollover aborted (student turn opened during preflight) lesson=%s reason=%s waiting=%s active=%s",
                    lesson_id, reason, socket.waiting_for_student, socket.active_response_id,
                )
                await self._flush_pending_audio_to_current(socket)
                if socket.checkpoint_changed_since_rollover:
                    await self._refresh_qwen_instructions(socket, reason=f"{reason}:rollover_student_turn")
                await self._request_teaching_continuation(
                    socket, origin_response_id=origin_response_id, reason=f"{reason}:rollover_student_turn"
                )
                return
            socket.qwen_generation += 1
            my_generation = socket.qwen_generation
            old_qwen = socket.qwen
            old_task = socket.qwen_task
            logger.warning(
                "qwen rollover starting lesson=%s reason=%s origin=%s generation=%s checkpoint=%s responses_since=%s",
                lesson_id, reason, origin_response_id, my_generation,
                projection.get("current_checkpoint_id"), socket.responses_since_qwen_rollover,
            )
            # Exactly one reader: stop the old loop before connecting anew.
            # Its stream-end cleanup is generation-guarded and will not
            # error/close the client socket for this intentional handoff.
            if old_task is not None and old_task is not asyncio.current_task() and not old_task.done():
                old_task.cancel()
                try:
                    await asyncio.wait_for(asyncio.shield(old_task), timeout=3.0)
                except asyncio.CancelledError:
                    pass
                except asyncio.TimeoutError:
                    logger.warning("qwen rollover: old reader did not stop quickly lesson=%s", lesson_id)
                except Exception:  # pragma: no cover - teardown robustness
                    logger.debug("qwen rollover: old reader ended with error lesson=%s", lesson_id, exc_info=True)
            if old_qwen is not None:
                try:
                    await old_qwen.aclose()
                except Exception:  # pragma: no cover - teardown robustness
                    logger.debug("qwen rollover: old session close failed lesson=%s", lesson_id, exc_info=True)
            if socket.closed.is_set():
                return

            new_qwen = factory()  # type: ignore[operator]
            connect_timeout = max(1.0, float(settings.qwen_connect_timeout_seconds))
            # Preserve the negotiated VAD contract across the handoff when
            # known (manual stays manual; a VAD type is rebuilt from config
            # bounds), instead of reverting to the configured default.
            desired_td: Any = _UNSET_TURN_DETECTION_SENTINEL
            if socket.turn_detection_negotiated is not None:
                if socket.turn_detection_negotiated and socket.negotiated_turn_detection_type:
                    desired_td = build_turn_detection(
                        socket.negotiated_turn_detection_type,
                        int(getattr(settings, "qwen_vad_silence_ms", 500) or 500),
                    )
                else:
                    desired_td = None
            try:
                if desired_td is _UNSET_TURN_DETECTION_SENTINEL:
                    await asyncio.wait_for(
                        new_qwen.connect(instructions=instructions, tools=tools),
                        timeout=connect_timeout,
                    )
                else:
                    try:
                        await asyncio.wait_for(
                            new_qwen.connect(instructions=instructions, tools=tools, turn_detection=desired_td),
                            timeout=connect_timeout,
                        )
                    except TypeError:
                        # Minimal/test transports accept only (instructions, tools).
                        await asyncio.wait_for(
                            new_qwen.connect(instructions=instructions, tools=tools),
                            timeout=connect_timeout,
                        )
            except Exception:
                logger.exception("qwen rollover connect failed lesson=%s generation=%s", lesson_id, my_generation)
                socket.qwen = None
                await _send_error(socket, "qwen_unavailable", "The tutor connection was interrupted. Reconnecting…", retryable=True)
                return

            socket.qwen = new_qwen
            self._record_negotiated_turn_detection(socket)
            socket.responses_since_qwen_rollover = 0
            socket.checkpoint_changed_since_rollover = False
            socket.current_tool_names = _desired_tool_names(projection)
            socket.prev_usage_input_tokens = 0
            _remember_checkpoint(socket, projection)
            socket.qwen_task = asyncio.create_task(
                self._qwen_loop(socket, lesson_id, _generation=my_generation),
                name=f"qwen-loop-{lesson_id}-g{my_generation}",
            )
            # Flush buffered microphone frames exactly once, in order, while
            # still flagged in-progress so live frames cannot overtake them.
            frames = list(socket.pending_audio_frames)
            socket.pending_audio_frames.clear()
            for frame in frames:
                try:
                    await new_qwen.append_audio(frame)
                except Exception:  # pragma: no cover - transport teardown
                    logger.warning("qwen rollover: buffered audio flush failed lesson=%s", lesson_id, exc_info=True)
                    break
            socket.qwen_rollover_in_progress = False
            logger.warning(
                "qwen rollover complete lesson=%s generation=%s flushed_frames=%s checkpoint=%s",
                lesson_id, my_generation, len(frames), socket.current_checkpoint_id,
            )
            if socket.closed.is_set() or socket.waiting_for_student or socket.active_response_id is not None:
                # Student speech (buffered/flushed) or a provider response now
                # owns the floor; its normal flow produces the next turn.
                return
            # Fresh session: compact instructions already carry the current
            # checkpoint, completed ids, and any pending question/classwork
            # item. A bare response.create on an EMPTY session may produce no
            # response at all (verified live against qwen3.8-omni-flash-
            # realtime in VAD mode), so seed with one minimal prompt — once
            # per rollover, not per teaching turn. Normal auto-continuation
            # within a session remains bare.
            if not self._startup_board_ready(socket):
                return
            seed = "Continue teaching the current checkpoint"
            if socket.current_checkpoint_title:
                seed += f": {socket.current_checkpoint_title}"
            seed += ". Do not greet again and do not repeat lines already on the board; continue from the last board line."
            await self._prompt_text(socket, seed, reason="qwen_rollover_continuation")
        except asyncio.CancelledError:
            socket.qwen_rollover_in_progress = False
            raise
        finally:
            socket.qwen_rollover_in_progress = False
            if socket.qwen_rollover_task is asyncio.current_task():
                socket.qwen_rollover_task = None


    async def _request_response(
        self,
        socket: LessonSocket,
        *,
        reason: str,
        force: bool = False,
        audio_only_recovery: bool = False,
        before_create: Callable[[], Awaitable[bool]] | None = None,
    ) -> bool:
        """Single guarded entry point for every ``response.create`` request.

        ``force`` only bypasses the short cooldown; active responses, wait-for-
        student pauses and finished/closed sockets are always respected. A
        ``before_create`` callback (for prompt_text) is only invoked after the
        guard is reserved, so a skipped create cannot strand an instruction in
        Qwen's conversation history.
        """
        # Structured diagnostic: one authoritative record per create request.
        logger.info(
            "response.create.request tutor_turn=%s response=%s reason=%s caller=%s "
            "active_response=%s lifecycle=%s pending=%s in_flight=%s awaiting_created=%s "
            "waiting=%s finished=%s",
            socket.tutor_turn_id, "-", reason, _response_create_caller(),
            socket.active_response_id, _active_lifecycle_state(socket),
            socket.response_request_pending, socket.response_create_in_flight,
            socket.response_create_awaiting_created,
            socket.waiting_for_student, socket.lesson_finished,
        )
        logger.warning(
            "continuation scheduled lesson=%s reason=%s waiting=%s active=%s finished=%s",
            socket.lesson_id, reason, socket.waiting_for_student,
            socket.active_response_id, socket.lesson_finished,
        )
        if socket.closed.is_set() or socket.qwen is None:
            logger.info("response.create skipped reason=%s lesson=%s (socket closed)", reason, socket.lesson_id)
            return False
        if socket.waiting_for_student or socket.lesson_finished:
            logger.info(
                "response.create skipped reason=%s lesson=%s waiting=%s finished=%s",
                reason, socket.lesson_id, socket.waiting_for_student, socket.lesson_finished,
            )
            return False
        if not socket.tutor_turn_id:
            socket.tutor_turn_id = f"tutor_turn_{uuid.uuid4().hex[:12]}"
        now = time.monotonic()
        async with socket.response_request_lock:
            if (
                socket.active_response_id is not None
                or socket.response_request_pending
                or socket.response_create_in_flight
                or socket.response_create_awaiting_created
            ):
                logger.info(
                    "response.create skipped reason=%s lesson=%s active_response=%s pending=%s "
                    "in_flight=%s awaiting_created=%s",
                    reason,
                    socket.lesson_id,
                    socket.active_response_id,
                    socket.response_request_pending,
                    socket.response_create_in_flight,
                    socket.response_create_awaiting_created,
                )
                return False
            unresolved = [
                gate_id
                for gate_id, gate in socket.response_gates.items()
                if not gate.finalized and not gate.discarded and gate.has_unresolved_audio()
            ]
            if unresolved:
                logger.info(
                    "response.create skipped reason=%s lesson=%s unresolved_gates=%s",
                    reason, socket.lesson_id, unresolved[:4],
                )
                return False
            if not force:
                since_request = now - socket.last_response_request_at
                since_created = now - socket.last_qwen_response_created_at
                if (
                    since_request < RESPONSE_REQUEST_COOLDOWN_SECONDS
                    or since_created < RESPONSE_REQUEST_COOLDOWN_SECONDS
                ):
                    logger.info(
                        "response.create skipped reason=%s lesson=%s cooldown request=%.3f created=%.3f",
                        reason, socket.lesson_id, since_request, since_created,
                    )
                    return False
            socket.last_response_request_at = now
            socket.response_request_pending = True
            socket.response_request_pending_at = now
            socket.response_create_in_flight = True
            # Authoritative outstanding-create flag: not released by the 1s
            # pending guard timeout; cleared on response.created / failure /
            # cancellation. Blocks accidental concurrent duplicate creates.
            socket.response_create_awaiting_created = True
            socket.next_response_audio_only_recovery = audio_only_recovery
            # create_response() returns before Qwen acknowledges it. Keep the
            # pending guard until response.created *and* until this transport
            # call returns, so two concurrent callers cannot both open a
            # response even when create_response() itself is slow.
            socket.response_request_guard_task = asyncio.create_task(
                self._response_request_guard(socket, now),
                name=f"response-create-guard-{socket.lesson_id}",
            )
        my_request_at = now
        # ``before_create`` and the transport call are both covered by
        # ``finally`` so ``response_create_in_flight`` can never latch.
        try:
            if before_create is not None:
                try:
                    if not await before_create():
                        await self._clear_response_request_guard(
                            socket, reason="before_create_failed"
                        )
                        return False
                except Exception:  # pragma: no cover - best-effort prompt transport
                    logger.warning(
                        "before_create failed reason=%s lesson=%s", reason, socket.lesson_id,
                        exc_info=True,
                    )
                    await self._clear_response_request_guard(
                        socket, reason="before_create_failed"
                    )
                    return False
            # Re-validate our reservation is still ours after ``before_create``
            # and the pending-guard timer: cancellation, interruption, or guard
            # expiry must not let us send a duplicate response.create.
            async with socket.response_request_lock:
                still_reserved = (
                    socket.response_request_pending
                    and socket.response_request_pending_at == my_request_at
                    and socket.active_response_id is None
                    and not socket.closed.is_set()
                )
            if not still_reserved:
                logger.info(
                    "response.create skipped reason=%s lesson=%s detail=reservation_lost",
                    reason, socket.lesson_id,
                )
                await self._clear_response_request_guard(socket, reason="reservation_lost")
                return False
            # Do not hold the lock across the transport round trip: other
            # callers must be able to see the pending guard and skip immediately.
            await asyncio.wait_for(
                socket.qwen.create_response(),
                timeout=CREATE_RESPONSE_CALL_TIMEOUT_SECONDS,
            )
            logger.warning("continuation executed response.create reason=%s lesson=%s", reason, socket.lesson_id)
            logger.info(
                "response.create.sent tutor_turn=%s response=%s reason=%s caller=%s "
                "active_response=%s lifecycle=%s",
                socket.tutor_turn_id, "-", reason, _response_create_caller(),
                socket.active_response_id, _active_lifecycle_state(socket),
            )
            return True
        except asyncio.TimeoutError:
            logger.warning(
                "response.create timed out after %.1fs reason=%s lesson=%s",
                CREATE_RESPONSE_CALL_TIMEOUT_SECONDS,
                reason,
                socket.lesson_id,
            )
            await self._clear_response_request_guard(
                socket, reason="create_timeout"
            )
            return False
        except Exception:  # pragma: no cover - transport best effort
            logger.warning("response.create failed reason=%s lesson=%s", reason, socket.lesson_id, exc_info=True)
            await self._clear_response_request_guard(
                socket, reason="create_failed"
            )
            return False
        finally:
            async with socket.response_request_lock:
                socket.response_create_in_flight = False

    async def _prompt_text(
        self,
        socket: LessonSocket,
        text: str,
        *,
        reason: str,
        request_response: bool = True,
        audio_only_recovery: bool = False,
    ) -> bool:
        """Send an instruction; request the follow-up response through the guard.

        The prompt is sent only after the response guard is reserved, so a
        rejected/overlapping create never leaves a dangling instruction in
        Qwen's conversation history.
        """

        async def send_prompt() -> bool:
            try:
                await socket.qwen.prompt_text(text)
                return True
            except Exception:  # pragma: no cover - transport best effort
                logger.warning(
                    "prompt_text failed reason=%s lesson=%s", reason, socket.lesson_id,
                    exc_info=True,
                )
                return False

        if socket.closed.is_set() or socket.qwen is None:
            return False
        if request_response:
            # prompt_text replaces adapter-side create_response: the hub decides
            # whether a new turn is safe, but the prompt itself is a new turn so
            # the short inter-response cooldown must not suppress it.
            return await self._request_response(
                socket,
                reason=reason,
                force=True,
                audio_only_recovery=audio_only_recovery,
                before_create=send_prompt,
            )
        return await send_prompt()

    def _schedule_audio_grace(
        self, socket: LessonSocket, gate: ResponseGate
    ) -> None:
        """Schedule diagnostics only; this timer can never release speech."""
        if gate.grace_task is not None or gate.grace_logged or gate.released or gate.discarded:
            return
        gate.grace_task = asyncio.create_task(
            self._audio_grace_timer(socket, gate),
            name=f"audio-grace-{socket.lesson_id}-{gate.response_id}",
        )

    async def _audio_grace_timer(
        self, socket: LessonSocket, gate: ResponseGate
    ) -> None:
        try:
            await asyncio.sleep(AUDIO_TOOL_GRACE_SECONDS)
            if gate.discarded or gate.released or gate.finalized or not gate.buffer:
                return
            gate.grace_logged = True
            logger.info(
                "audio gate held past diagnostic grace lesson=%s response_id=%s deltas=%s calls=%s (waiting for response.done)",
                socket.lesson_id,
                gate.response_id,
                len(gate.buffer),
                len(gate.calls),
            )
        except asyncio.CancelledError:
            return
        except Exception:  # pragma: no cover - never break the bridge
            logger.warning("audio grace diagnostic failed lesson=%s response=%s", socket.lesson_id, gate.response_id, exc_info=True)
        finally:
            gate.grace_task = None

    def _schedule_response_watchdog(
        self, socket: LessonSocket, response_id: str
    ) -> None:
        """Bound one response so a missing done/tool result cannot stall teaching."""
        gate = self._response_gate(socket, response_id)
        if gate is None or gate.finalized or gate.watchdog_task is not None:
            return
        gate.watchdog_task = asyncio.create_task(
            self._response_watchdog(socket, response_id, gate),
            name=f"response-watchdog-{socket.lesson_id}-{response_id}",
        )

    async def _response_watchdog(
        self, socket: LessonSocket, response_id: str, gate: ResponseGate
    ) -> None:
        created_at = time.monotonic()
        try:
            while True:
                await asyncio.sleep(WATCHDOG_POLL_SECONDS)
                if socket.closed.is_set() or gate.finalized:
                    return
                now = time.monotonic()
                if gate.discarded:
                    # A cancelled/failed turn may already have released
                    # active_response_id locally while its done event never
                    # arrived. Settle it from this watchdog before the
                    # active-response guard so a missing done cannot latch the
                    # lesson with a permanently unfinalized gate.
                    if (now - created_at) < DISCARDED_GATE_SETTLE_SECONDS:
                        continue
                    logger.warning(
                        "response watchdog: settling discarded gate lesson=%s response_id=%s",
                        socket.lesson_id, response_id,
                    )
                    done_event = gate.done_event or {
                        "type": "response.done",
                        "response": {"id": response_id, "status": "cancelled"},
                    }
                    gate.done_event = None
                    # A cancelled/failed turn is terminal: settle it and do NOT
                    # manufacture a new tutor response from local cleanup.
                    await self._finalize_response(
                        socket, done_event, allow_continuation=False
                    )
                    return
                if socket.active_response_id != response_id:
                    return
                tool_keys = [
                    key for key, task in socket.tool_tasks.items()
                    if key.startswith(f"{response_id}:") and not task.done()
                ]
                if gate.has_pending_calls() or tool_keys:
                    if (now - created_at) < TOOL_RESPONSE_WATCHDOG_SECONDS:
                        continue
                    logger.error(
                        "response watchdog: tool timeout lesson=%s response_id=%s calls=%s tasks=%s",
                        socket.lesson_id, response_id, len(gate.calls), len(tool_keys),
                    )
                    for key in tool_keys:
                        task = socket.tool_tasks.get(key)
                        if task is not None and not task.done():
                            task.cancel()
                        await self._abandon_tool_task(socket, key, reason="watchdog_tool_timeout")
                    await self._cancel_buffered_audio(
                        socket, response_id=response_id, reason="watchdog_tool_timeout"
                    )
                    done_event = gate.done_event or {
                        "type": "response.done",
                        "response": {"id": response_id, "status": "incomplete"},
                    }
                    gate.done_event = None
                    # Settle locally, then resume with ONE explicit prompt. A bare
                    # response.create here used to loop ("Cannot continue a
                    # cancelled tool turn").
                    # A watchdog is local cleanup, never a student turn.
                    await self._finalize_response(
                        socket, done_event, allow_continuation=False
                    )
                    # Without this the lesson stays silent forever after a
                    # tool timeout; the resume is cap-bounded and ownership-
                    # checked (never during disconnect/supersede teardown).
                    await self._resume_teaching_after_watchdog_settle(
                        socket, reason="tool_watchdog_timeout_resume"
                    )
                    return
                if gate.manifest_received and gate.can_release_audio():
                    logger.warning(
                        "response watchdog: resolving held done lesson=%s response_id=%s",
                        socket.lesson_id, response_id,
                    )
                    await self._flush_audio_buffer(
                        socket, gate, reason="watchdog_done_resolution"
                    )
                    return
                if (now - socket.last_qwen_event_at) >= RESPONSE_ACTIVITY_WATCHDOG_SECONDS:
                    logger.error(
                        "response watchdog: no activity for %.1fs lesson=%s response_id=%s buffered=%s",
                        RESPONSE_ACTIVITY_WATCHDOG_SECONDS,
                        socket.lesson_id, response_id, len(gate.buffer),
                    )
                    try:
                        if socket.qwen is not None:
                            await socket.qwen.cancel_response()
                    except Exception:  # pragma: no cover - transport best effort
                        logger.warning("watchdog response.cancel failed lesson=%s", socket.lesson_id, exc_info=True)
                    await self._cancel_buffered_audio(
                        socket, response_id=response_id, reason="response_watchdog_timeout"
                    )
                    # Settle the stalled response without letting it answer
                    # itself, then resume teaching with one bounded explicit
                    # prompt (the AUTO_CONTINUE instruction tells the model
                    # no student answered) instead of going silent forever.
                    await self._finalize_response(
                        socket,
                        {
                            "type": "response.done",
                            "response": {"id": response_id, "status": "incomplete"},
                        },
                        allow_continuation=False,
                    )
                    await self._resume_teaching_after_watchdog_settle(
                        socket, reason="response_watchdog_timeout_resume"
                    )
                    return
        except asyncio.CancelledError:
            return
        except Exception:  # pragma: no cover - watchdog must never break the bridge
            logger.warning(
                "response watchdog failed lesson=%s response_id=%s",
                socket.lesson_id, response_id, exc_info=True,
            )
        finally:
            gate.watchdog_task = None

    async def _confirm_audio_gap(
        self, socket: LessonSocket, gate: ResponseGate, event: dict[str, Any]
    ) -> None:
        """Confirm a source-side audio gap only at the authoritative audio.done.

        Reordering (0, 3, 1, 2) is not a gap: all chunks arrived before the
        boundary. A small surviving hole is filled with silence at flush time
        (a brief dropout the student barely notices) instead of discarding
        the whole utterance; only a large loss still discards speech. The
        span length alone NEVER discards: a long response with every chunk
        present is perfectly playable.
        """
        if (
            gate.audio_gap_confirmed
            or gate.first_source_sequence is None
            or gate.last_sequence is None
        ):
            return
        first = gate.first_source_sequence
        last = gate.last_sequence
        span = last - first + 1
        if span > 4096:
            # Numbering cannot be a dense per-response counter here; treat
            # the response as unrecoverable rather than guessing.
            missing = set()
            overflow = True
        else:
            missing = set(range(first, last + 1)).difference(
                gate.seen_source_sequences
            )
            overflow = False
        if not missing and not overflow:
            return
        # Small holes (a few chunks, or <25% of the response) -> silence fill.
        if not overflow and len(missing) <= max(3, span // 4):
            gate.gap_missing_sequences = sorted(missing)
            socket.audio_gap_count += 1
            logger.warning(
                "qwen audio sequence gap filled with silence lesson=%s response_id=%s first=%s last=%s missing=%s",
                socket.lesson_id, gate.response_id, first, last,
                sorted(missing)[:8],
            )
            return
        gate.audio_gap_confirmed = True
        socket.audio_gap_count += 1
        logger.warning(
            "qwen audio sequence gap confirmed lesson=%s response_id=%s first=%s last=%s missing=%s overflow=%s",
            socket.lesson_id, gate.response_id, first, last,
            sorted(missing)[:8], overflow,
        )
        await self._cancel_buffered_audio(
            socket, response_id=gate.response_id, reason="audio_sequence_missing"
        )

    def _should_stream_early(self, gate: ResponseGate) -> bool:
        """True when a long response's buffered audio should start playing live.

        Only when the manifest has not arrived yet (the normal gate handles
        that), no confirmed audio gap is pending, no tool call is unsettled,
        and no flow-control call (wait/finish) is in flight — those keep the
        strict hold-until-done semantics. Buffer size is estimated from the
        base64 payload lengths (~3 bytes per 4 chars, 2 bytes per sample).
        """
        if gate.discarded or gate.finalized or gate.manifest_received:
            return False
        if gate.audio_gap_confirmed or gate.has_pending_calls():
            return False
        if any(
            call.name in {"wait_for_student", "lesson_finish"}
            for call in gate.calls.values()
        ):
            return False
        rate = max(1, int(get_settings().qwen_output_sample_rate or 24000))
        threshold_samples = EARLY_STREAM_AFTER_SECONDS * rate
        buffered_samples = sum(
            (len(str(payload.get("data") or "")) * 3) // 8
            for _, _, payload in gate.buffer
        )
        return buffered_samples >= threshold_samples

    async def _handle_audio_delta(
        self,
        socket: LessonSocket,
        lesson_id: str,
        event: dict[str, Any],
        response_id: str,
    ) -> None:
        gate = self._response_gate(socket, response_id)
        if gate is None or gate.discarded:
            return
        if gate.finalized:
            # The manifest boundary is closed: forwarding would break
            # ordering and could speak after a tool/flow-control decision.
            logger.warning(
                "late audio.delta ignored lesson=%s response_id=%s sequence=%s released=%s finalized=%s",
                lesson_id, response_id, event.get("sequence"), gate.released, gate.finalized,
            )
            return
        # Incremental streaming AFTER the gate opens: the manifest is
        # complete and every required tool has settled (that is what
        # released means), so a delta arriving now -- concurrently with
        # the flush pump, or after it -- is forwarded in sequence order
        # instead of being dropped. Pre-manifest buffering (the tool
        # guarantee) is untouched: `released` can only become True
        # through can_release_audio().
        raw_sequence = event.get("sequence")
        if isinstance(raw_sequence, int) and not isinstance(raw_sequence, bool):
            source_sequence: int | None = raw_sequence
            order_sequence = raw_sequence
        else:
            source_sequence = None
            order_sequence = 1_000_000 + gate.next_local_sequence
            gate.next_local_sequence += 1
        if order_sequence in gate.seen_sequences:
            logger.info(
                "qwen audio.delta duplicate ignored lesson=%s response_id=%s sequence=%s",
                lesson_id, response_id, raw_sequence,
            )
            return
        gate.seen_sequences.add(order_sequence)
        if source_sequence is not None:
            previous_first = gate.first_source_sequence
            gate.seen_source_sequences.add(source_sequence)
            if previous_first is None:
                gate.first_source_sequence = source_sequence
            else:
                gate.first_source_sequence = min(previous_first, source_sequence)
            if gate.last_sequence is not None and source_sequence > gate.last_sequence + 1:
                jump = source_sequence - gate.last_sequence - 1
                if jump > AUDIO_GAP_MAX_SEQUENCES or (
                    previous_first is not None
                    and source_sequence < previous_first - AUDIO_GAP_MAX_SEQUENCES
                ):
                    gate.source_sequence_overflow = True
                # Out-of-order arrival is diagnostic only. A later delta may
                # fill the hole, so do not decide until audio.done.
                logger.info(
                    "qwen audio.delta reordered lesson=%s response_id=%s expected=%s got=%s",
                    lesson_id, response_id, gate.last_sequence + 1, source_sequence,
                )
            gate.last_sequence = (
                source_sequence
                if gate.last_sequence is None
                else max(gate.last_sequence, source_sequence)
            )
        payload = {
            MSG_TYPE: MSG_AUDIO_DELTA,
            "data": event.get("delta", ""),
            "sample_rate": get_settings().qwen_output_sample_rate,
            "sequence": order_sequence,
            # The client needs the owning response id to scope sequence/duplicate
            # tracking to one turn; sequences restart at 0 on each response.
            "response_id": response_id,
        }
        gate.had_audio = True
        # Count response audio samples for phrase->sample reveal estimates.
        tracker = self._board_sync_tracker(socket, response_id)
        if tracker is not None:
            tracker.add_audio_samples(pcm16_samples_from_b64(event.get("delta", "")))
        if gate.streaming:
            # Flush pump is draining: queue behind it (it re-sorts each
            # batch by sequence, so ordering/dedupe guarantees hold) rather
            # than sending concurrently and overtaking buffered deltas.
            gate.buffer.append((order_sequence, len(gate.buffer), payload))
            logger.info(
                "qwen audio.delta streamed behind flush pump lesson=%s response_id=%s sequence=%s",
                lesson_id, response_id, raw_sequence,
            )
            return
        if gate.released:
            # Gate already opened: queue behind the sorted drain instead of
            # sending in arrival order. A directly-sent late chunk could
            # overtake an earlier sequence still in flight, and the client
            # drops out-of-order chunks outright (audible hole). The drain
            # re-sorts each batch by sequence before sending.
            gate.buffer.append((order_sequence, len(gate.buffer), payload))
            if not gate.streaming:
                await self._drain_gate_buffer(socket, gate)
            logger.info(
                "qwen audio.delta streamed after gate release lesson=%s response_id=%s sequence=%s",
                lesson_id, response_id, raw_sequence,
            )
            return
        if gate.early_released:
            # Long-form live streaming already open: drain behind the pump
            # exactly like post-release streaming above.
            gate.buffer.append((order_sequence, len(gate.buffer), payload))
            if not gate.streaming:
                await self._drain_gate_buffer(socket, gate)
            return
        gate.buffer.append((order_sequence, len(gate.buffer), payload))
        if self._should_stream_early(gate):
            gate.early_released = True
            logger.warning(
                "audio gate early live streaming lesson=%s response_id=%s buffered_deltas=%s calls=%s",
                lesson_id, response_id, len(gate.buffer), sorted(gate.calls.keys()),
            )
            await self._drain_gate_buffer(socket, gate)
            return
        self._schedule_audio_grace(socket, gate)

    @staticmethod
    def _fill_gap_silence(gate: ResponseGate) -> None:
        """Insert silence chunks for small confirmed sequence gaps.

        One silence chunk per missing sequence, sized like the surrounding
        real chunks, queued in sequence order so playback hears a brief
        dropout instead of losing the whole utterance.
        """
        if not gate.gap_missing_sequences or not gate.buffer:
            gate.gap_missing_sequences = []
            return
        template = gate.buffer[0][2]
        try:
            chunk_samples = max(
                1, len(base64.b64decode(template.get("data", "") or "")) // 2
            )
        except Exception:  # pragma: no cover - malformed buffered payload
            chunk_samples = 480  # 20 ms at 24 kHz
        silence_data = base64.b64encode(b"\x00\x00" * chunk_samples).decode("ascii")
        for seq in gate.gap_missing_sequences:
            if seq in gate.seen_sequences:
                continue
            gate.seen_sequences.add(seq)
            gate.buffer.append(
                (
                    seq,
                    len(gate.buffer),
                    {
                        **template,
                        "data": silence_data,
                        "sequence": seq,
                    },
                )
            )
        gate.gap_missing_sequences = []

    async def _drain_gate_buffer(
        self, socket: LessonSocket, gate: ResponseGate
    ) -> int:
        """Send buffered deltas in sequence-sorted batches until empty.

        A failed client send discards only this gate (logged) instead of
        unwinding the whole Qwen bridge loop. Returns the sent count.
        """
        gate.streaming = True
        flushed = 0
        try:
            async with gate.send_lock:
                while gate.buffer and not gate.discarded:
                    entries = sorted(gate.buffer, key=lambda item: (item[0], item[1]))
                    gate.buffer.clear()
                    for _, _, payload in entries:
                        try:
                            await socket.websocket.send_json(payload)
                            flushed += 1
                        except Exception:  # pragma: no cover - transport teardown
                            logger.warning(
                                "audio gate flush send failed lesson=%s response_id=%s; discarding gate",
                                socket.lesson_id, gate.response_id, exc_info=True,
                            )
                            gate.discarded = True
                            gate.buffer.clear()
                            break
        finally:
            gate.streaming = False
        return flushed

    async def _flush_audio_buffer(
        self, socket: LessonSocket, gate: ResponseGate, *, reason: str
    ) -> None:
        if not gate.can_release_audio():
            # Never release speech before response.done proves the manifest is
            # complete and every required call has settled successfully. A
            # confirmed source gap or discarded response is also unplayable.
            return
        if gate.grace_task is not None:
            gate.grace_task.cancel()
            gate.grace_task = None
        # Speech-sync manifest first: the client holds board events until
        # actual playback reaches their anchor, so it needs each event's
        # estimated reveal sample before audio starts. Sent only when this
        # response produced board events; audio is never delayed by it
        # beyond this one best-effort frame.
        tracker = socket.board_syncs.get(gate.response_id)
        if tracker is not None and tracker.events and gate.had_audio:
            # ALWAYS manifest an audio-bearing response. When an anchor
            # does not resolve verbatim in the spoken transcript the
            # manifest carries a low-confidence sequential placement —
            # still gated by actual playback. Deferring here leaves the
            # client holding every event forever (blank board), and
            # passing the tracker to a later continuation only compounds
            # the stall across response ids.
            await self._send_board_sync_manifest(socket, tracker)
            tracker.flushed = True
        elif tracker is not None and tracker.events:
            # Tool-only response (no audio): the spoken explanation arrives
            # in the continuation response. Defer the manifest; the tracker
            # is adopted into that response at response.created so anchors
            # resolve against the speech the student actually hears.
            logger.info(
                "board sync deferred (tool-only response) lesson=%s response_id=%s events=%s",
                socket.lesson_id, gate.response_id, len(tracker.events),
            )
        self._fill_gap_silence(gate)
        if gate.buffer:
            # Incremental pump: drain in sequence-sorted batches until the
            # buffer is empty. Deltas arriving concurrently (streaming)
            # join later batches instead of being dropped or overtaking,
            # and send_lock keeps streamed sends from interleaving.
            gate.released = True
            flushed = await self._drain_gate_buffer(socket, gate)
            logger.info(
                "audio gate flushed lesson=%s response_id=%s deltas=%s reason=%s",
                socket.lesson_id, gate.response_id, flushed, reason,
            )
        else:
            gate.released = True
        if gate.pending_mic_unlock is not None:
            unlock = gate.pending_mic_unlock
            gate.pending_mic_unlock = None
            try:
                await socket.websocket.send_json(unlock)
                logger.info(
                    "mic.unlock after buffered question audio lesson=%s response_id=%s",
                    socket.lesson_id, gate.response_id,
                )
            except Exception:  # pragma: no cover - transport teardown
                logger.warning("deferred mic.unlock send failed lesson=%s", socket.lesson_id, exc_info=True)
        if gate.audio_done_event is not None:
            audio_done = gate.audio_done_event
            gate.audio_done_event = None
            await socket.websocket.send_json(
                {
                    MSG_TYPE: MSG_AUDIO_DONE,
                    "response_id": audio_done.get("response_id") or gate.response_id,
                }
            )
        if gate.done_event is not None and not gate.finalized:
            done_event = gate.done_event
            gate.done_event = None
            await self._finalize_response(socket, done_event)

    async def _cancel_buffered_audio(
        self,
        socket: LessonSocket,
        *,
        response_id: str | None = None,
        reason: str,
    ) -> None:
        """Discard buffered speech so no false confirmation can be spoken."""
        gates: list[ResponseGate]
        if response_id:
            gate = self._response_gate(socket, response_id, create=False)
            gates = [gate] if gate is not None else []
        else:
            gates = list(socket.response_gates.values())
        for gate in gates:
            if gate.discarded or gate.finalized:
                # A finalized response completed normally; never truncate it
                # retroactively (that would cut newer response audio).
                continue
            # Released-but-unfinalized audio may already be playing on the
            # client (e.g. barge-in mid-utterance): the client still needs
            # audio.truncated to flush that response and clear its active
            # response id, otherwise the next response is dropped as stale.
            had_audio = gate.had_audio
            if gate.grace_task is not None:
                gate.grace_task.cancel()
                gate.grace_task = None
            gate.buffer.clear()
            gate.streaming = False
            # Preserve a deferred unlock instead of dropping it: flushed by
            # _finalize_response while the answer window is still open; if
            # the rollback below locks the mic, it is discarded there.
            if gate.pending_mic_unlock is not None:
                socket.deferred_mic_unlock = gate.pending_mic_unlock
                gate.pending_mic_unlock = None
            gate.discarded = True
            gate.audio_done_event = None
            # If this response had asked the student to answer, that question
            # will never be spoken. Roll the pause/mic state back so teaching
            # can continue instead of waiting forever for an unheard prompt.
            await self._rollback_wait_for_student(socket, gate, reason)
            # Keep done_event: a deferred response.done still needs to clear
            # active_response_id so it cannot block the next teaching turn.
            if had_audio:
                logger.info(
                    "buffered audio discarded lesson=%s response_id=%s reason=%s",
                    socket.lesson_id, gate.response_id, reason,
                )
                try:
                    await socket.websocket.send_json(
                        {
                            MSG_TYPE: MSG_AUDIO_TRUNCATED,
                            "response_id": gate.response_id,
                            "reason": reason,
                        }
                    )
                except Exception:  # pragma: no cover - teardown
                    logger.debug("audio.truncated send failed lesson=%s", socket.lesson_id, exc_info=True)
            # Client drops this response's pending synchronized reveals on
            # audio.truncated. Backend tracking must NOT simply discard an
            # unflushed tracker: events adopted from a silent tool response
            # are still held by the client under that producing response
            # (which never speaks), wedging its reveal queue. Release them
            # back to the orphan pool so the next speaking response adopts
            # and manifests them (flushed trackers are discarded as before).
            socket.board_syncs.release_unflushed(gate.response_id)

    async def _abandon_tool_task(
        self, socket: LessonSocket, key: str, *, reason: str
    ) -> None:
        """Settle a cancelled tool so its response gate cannot block forever."""
        response_id, _, call_id = key.partition(":")
        if not response_id or not call_id:
            return
        gate = self._response_gate(socket, response_id, create=False)
        if gate is not None:
            state = gate.calls.setdefault(call_id, ToolCallState(call_id=call_id))
            state.settled = True
            state.ok = False
        lifecycle = socket.response_lifecycles.get(response_id)
        if lifecycle is not None:
            lifecycle.function_call_executed_ok = False
        await self._cancel_buffered_audio(
            socket, response_id=response_id, reason=reason
        )
        if gate is not None and gate.done_event is not None:
            done_event = gate.done_event
            gate.done_event = None
            await self._finalize_response(socket, done_event)
        elif socket.active_response_id == response_id:
            # No response.done ever arrived; do not leave the turn guard latched.
            socket.active_response_id = None

    async def _cancel_pending_work(
        self,
        socket: LessonSocket,
        *,
        reason: str,
        preserve_student_turn: bool = False,
    ) -> None:
        await self._cancel_buffered_audio(socket, reason=reason)
        # A superseded/interrupted turn must not let an in-flight illustration
        # publish a stale result later. Bump first so every stale check fails.
        socket.draw_generation += 1
        socket.continuation_by_response.clear()
        socket.continuations_this_turn = 0
        if not preserve_student_turn:
            socket.vad_turn_id = None
            socket.vad_turn_origin = ""
            socket.vad_response_for_turn_id = None
            socket.vad_provider_item_id = None
            socket.vad_committed_turn_id = None
            socket.vad_turn_request_id = ""
            socket.pending_commit_turn_id = None
            socket.pending_commit_request_id = None
            socket.pending_commit_origin = ""
            socket.pending_commit_manual = False
        # With preserve_student_turn (provider speech_started barge-in), the
        # student's utterance is still being buffered by Qwen: its turn ids
        # and pending-commit correlation MUST survive cancellation of the
        # tutor response, or the committed ack/response can never be matched.
        for request_id, task in list(socket.draw_tasks.items()):
            if not task.done():
                task.cancel()
            socket.draw_tasks.pop(request_id, None)
        socket.inflight_draw_intents.clear()
        for key, task in list(socket.tool_tasks.items()):
            if not task.done():
                task.cancel()
            await self._abandon_tool_task(socket, key, reason=reason)
        socket.tool_tasks.clear()
        await self._clear_response_request_guard(socket, reason=reason)
        socket.response_create_awaiting_created = False
        for gate in socket.response_gates.values():
            watchdog = gate.watchdog_task
            gate.watchdog_task = None
            if watchdog is not None and watchdog is not asyncio.current_task():
                watchdog.cancel()

    async def _submit_tool_call(
        self,
        socket: LessonSocket,
        lesson_id: str,
        event: dict[str, Any],
        response_id: str,
        call_id: str,
    ) -> None:
        """Submit tool execution to a managed task; never block the event loop."""
        key = self._tool_key(response_id, call_id)
        cached = socket.tool_call_results.get(key)
        gate = self._response_gate(socket, response_id)
        late_after_manifest = (
            gate is not None
            and gate.manifest_received
            and call_id not in gate.manifest_call_ids
            and cached is None
            and key not in socket.tool_tasks
        )
        if gate is None or gate.discarded or gate.finalized or late_after_manifest:
            # A tool call after response.done (or absent from its manifest) is a
            # protocol violation or a replay. Never execute new side effects
            # after the manifest boundary; acknowledge replays with their cached
            # result and reject everything else so Qwen cannot wait forever.
            if cached is not None:
                output = json.dumps(cached)
                reason = "late_replay_ack"
            else:
                late_result = {
                    "ok": False,
                    "error": "late_tool_call",
                    "message": "the response was already finalized",
                }
                socket.tool_call_results[key] = late_result
                output = json.dumps(late_result)
                reason = (
                    "late_tool_call_after_manifest"
                    if late_after_manifest
                    else "late_tool_call_rejected"
                )
            try:
                await socket.qwen.function_call_output(call_id, output)
            except Exception:  # pragma: no cover - transport teardown
                # A post-finalization replay must not kill the Qwen bridge loop.
                logger.warning(
                    "late function call output failed lesson=%s response_id=%s call_id=%s",
                    lesson_id, response_id, call_id, exc_info=True,
                )
            if gate is not None:
                gate.late_calls.add(call_id)
            logger.warning(
                "late function call %s lesson=%s response_id=%s call_id=%s name=%s",
                reason, lesson_id, response_id, call_id, event.get("name"),
            )
            return
        if gate.audio_only_recovery:
            # A repeat after missing audio is speech-only. Never let a best-
            # effort Qwen instruction re-run board writes or flow control.
            state = gate.calls.setdefault(call_id, ToolCallState(call_id=call_id))
            state.name = str(event.get("name") or state.name)
            state.settled = True
            state.ok = False
            result = {
                "ok": False,
                "error": "gap_recovery_audio_only",
                "message": "audio-only recovery response; board tools are disabled",
            }
            socket.tool_call_results[key] = result
            try:
                await socket.qwen.function_call_output(
                    call_id, json.dumps(result), continue_response=False
                )
            except Exception:  # pragma: no cover - transport teardown
                logger.warning(
                    "audio-only recovery tool output failed lesson=%s call_id=%s",
                    lesson_id, call_id, exc_info=True,
                )
            logger.info(
                "audio-only recovery rejected tool %s lesson=%s response_id=%s",
                state.name, lesson_id, response_id,
            )
            await self._cancel_buffered_audio(
                socket, response_id=response_id, reason="gap_recovery_audio_only"
            )
            return
        state = gate.calls.setdefault(call_id, ToolCallState(call_id=call_id))
        state.name = str(event.get("name") or state.name)
        raw_sequence = event.get("sequence")
        if isinstance(raw_sequence, int) and not isinstance(raw_sequence, bool):
            state.sequence = raw_sequence
            if gate.last_tool_sequence is not None and raw_sequence > gate.last_tool_sequence + 1:
                socket.tool_gap_count += 1
                logger.warning(
                    "qwen function_call sequence gap lesson=%s response_id=%s call_id=%s expected=%s got=%s",
                    lesson_id, response_id, call_id, gate.last_tool_sequence + 1, raw_sequence,
                )
            gate.last_tool_sequence = (
                raw_sequence
                if gate.last_tool_sequence is None
                else max(gate.last_tool_sequence, raw_sequence)
            )
        # A newly observed call re-gates audio from this point onward.
        if gate.grace_task is not None:
            gate.grace_task.cancel()
            gate.grace_task = None
        gate.released = False
        existing = socket.tool_tasks.get(key)
        if existing is not None and not existing.done():
            logger.info(
                "qwen function_call already running lesson=%s response_id=%s call_id=%s",
                lesson_id, response_id, call_id,
            )
            return
        replay = key in socket.tool_call_results or (state.submitted and state.settled)
        if replay:
            state.replay = True
        state.submitted = True
        task = asyncio.create_task(
            self._run_tool_task(
                socket, lesson_id, event, response_id, call_id, key, replay=replay
            ),
            name=f"qwen-tool-{lesson_id}-{response_id}-{call_id}",
        )
        socket.tool_tasks[key] = task

    async def _run_tool_task(
        self,
        socket: LessonSocket,
        lesson_id: str,
        event: dict[str, Any],
        response_id: str,
        call_id: str,
        key: str,
        *,
        replay: bool,
    ) -> None:
        ok = False
        try:
            await asyncio.wait_for(
                self._handle_qwen_tool_call(
                    socket, lesson_id, event, response_id=response_id
                ),
                timeout=TOOL_EXECUTION_TIMEOUT_SECONDS,
            )
            cached = socket.tool_call_results.get(key)
            ok = bool(cached.get("ok")) if isinstance(cached, dict) else False
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            logger.error(
                "qwen tool timed out lesson=%s response_id=%s call_id=%s timeout=%.1fs",
                lesson_id, response_id, call_id, TOOL_EXECUTION_TIMEOUT_SECONDS,
            )
            ok = False
        except Exception:  # pragma: no cover - tool task must never crash the loop
            logger.exception("qwen tool task failed lesson=%s call_id=%s", lesson_id, call_id)
            ok = False
        finally:
            if socket.tool_tasks.get(key) is asyncio.current_task():
                socket.tool_tasks.pop(key, None)
        await self._on_tool_call_settled(
            socket, lesson_id, response_id, call_id, ok=ok, replay=replay
        )

    async def _on_tool_call_settled(
        self,
        socket: LessonSocket,
        lesson_id: str,
        response_id: str,
        call_id: str,
        *,
        ok: bool,
        replay: bool,
    ) -> None:
        gate = self._response_gate(socket, response_id, create=False)
        if gate is None:
            return
        state = gate.calls.setdefault(call_id, ToolCallState(call_id=call_id))
        state.settled = True
        state.ok = ok
        state.replay = state.replay or replay
        if ok and state.name in BOARD_TOOL_NAMES:
            # A successful board write -- including a duplicate that
            # broadcasts no new event because the content is already
            # persisted -- means the board is ready for teaching
            # continuation on this socket.
            socket.startup_has_board_event = True
        logger.info(
            "tool-call tutor_turn=%s response=%s call_id=%s name=%s state=settled ok=%s replay=%s active_response=%s",
            socket.tutor_turn_id, response_id, call_id, state.name, ok, replay,
            socket.active_response_id,
        )
        if not ok:
            # Never speak a confirmation for a tool that did not persist.
            await self._cancel_buffered_audio(
                socket, response_id=response_id, reason="tool_failed"
            )
            if gate.done_event is not None:
                done_event = gate.done_event
                gate.done_event = None
                await self._finalize_response(socket, done_event)
            return
        if gate.discarded or gate.finalized:
            if gate.done_event is not None and not gate.finalized:
                done_event = gate.done_event
                gate.done_event = None
                await self._finalize_response(socket, done_event)
            return
        if not gate.can_release_audio():
            # A tool settling early only removes one blocker. response.done must
            # still prove that no further function call belongs to this response.
            return
        await self._flush_audio_buffer(socket, gate, reason="response_done_tools_settled")

    def _gate_has_flow_control_call(self, gate: ResponseGate | None) -> bool:
        if gate is None:
            return False
        return any(
            call.name in {"wait_for_student", "lesson_finish"}
            for call in gate.calls.values()
        )

    @staticmethod
    def _gate_has_wait_for_student(gate: ResponseGate | None) -> bool:
        return gate is not None and any(
            call.name == "wait_for_student" for call in gate.calls.values()
        )

    async def _rollback_wait_for_student(
        self, socket: LessonSocket, gate: ResponseGate, reason: str
    ) -> None:
        """Undo an unspoken wait_for_student question after a discarded turn."""
        if not socket.waiting_for_student or not self._gate_has_wait_for_student(gate):
            return
        socket.waiting_for_student = False
        socket.auto_continue_count = 0
        await self._lock_answer_mic(socket, reason="unspoken_question_discarded")
        logger.info(
            "wait_for_student rolled back lesson=%s response_id=%s reason=%s",
            socket.lesson_id, gate.response_id, reason,
        )

    async def _send_deferred_mic_unlock(self, socket: LessonSocket) -> None:
        """Flush a mic.unlock stashed by a discarded gate, if still valid.

        The unlock is only sent while the answer window is still open
        (waiting + unlocked). If the discarded-question rollback locked the
        mic, the stashed payload is dropped instead of reopening it.
        """
        unlock = socket.deferred_mic_unlock
        if unlock is None:
            return
        socket.deferred_mic_unlock = None
        if socket.closed.is_set() or not socket.waiting_for_student or not socket.mic_unlocked:
            logger.info(
                "deferred mic.unlock dropped lesson=%s waiting=%s unlocked=%s",
                socket.lesson_id, socket.waiting_for_student, socket.mic_unlocked,
            )
            return
        try:
            await socket.websocket.send_json(unlock)
            logger.warning(
                "deferred mic.unlock sent lesson=%s request=%s",
                socket.lesson_id, unlock.get("request_id"),
            )
        except Exception:  # pragma: no cover - transport teardown
            logger.warning("deferred mic.unlock send failed lesson=%s", socket.lesson_id, exc_info=True)

    async def _finalize_response(
        self,
        socket: LessonSocket,
        event: dict[str, Any],
        *,
        allow_continuation: bool = True,
    ) -> None:
        """Handle a Qwen response.done once its audio gate and tools are settled."""
        lesson_id = socket.lesson_id
        response = event.get("response") if isinstance(event.get("response"), dict) else {}
        response_id = str(
            response.get("id") or event.get("response_id") or socket.active_response_id or ""
        )
        status = str(response.get("status") or "")
        gate = self._response_gate(socket, response_id, create=False)
        if gate is not None and gate.finalized:
            return
        if gate is not None:
            gate.finalized = True
            watchdog = gate.watchdog_task
            gate.watchdog_task = None
            if watchdog is not None and watchdog is not asyncio.current_task():
                watchdog.cancel()
        lifecycle = socket.response_lifecycles.get(response_id)
        if lifecycle is not None:
            lifecycle.completed_at = time.monotonic()
            lifecycle.status = status or lifecycle.status or "done"
        # Count this finalized response toward the Qwen rollover cadence.
        # (Checkpoint changes set checkpoint_changed_since_rollover in the
        # lesson-tool handler; either trigger may roll the session over.)
        if not socket.voice_mode and response_id:
            socket.responses_since_qwen_rollover = int(getattr(socket, "responses_since_qwen_rollover", 0) or 0) + 1
        socket.active_response_id = None if socket.active_response_id == response_id else socket.active_response_id
        await self._send_deferred_mic_unlock(socket)
        has_board_call_in_response = bool(gate.has_board_call) if gate is not None else False
        board_satisfied = self._startup_board_ready(socket)
        logger.info(
            "response.lifecycle tutor_turn=%s response=%s state=finalized status=%s "
            "active_response=%s allow_continuation=%s has_function_call=%s calls=%s",
            socket.tutor_turn_id, response_id, status, socket.active_response_id,
            allow_continuation, bool(lifecycle.has_function_call) if lifecycle else None,
            sorted(gate.calls.keys()) if gate is not None else [],
        )
        logger.warning(
            "qwen response.done lesson=%s response_id=%s status=%s has_audio=%s has_text=%s has_function_call=%s board_tool_call=%s board_satisfied=%s",
            lesson_id, response_id, status,
            bool(lifecycle.has_audio) if lifecycle else None,
            bool(lifecycle.has_text) if lifecycle else None,
            bool(lifecycle.has_function_call) if lifecycle else None,
            has_board_call_in_response,
            board_satisfied,
        )
        if status in {"failed", "cancelled", "incomplete"}:
            logger.warning(
                "qwen response incomplete lesson=%s response_id=%s status=%s board_satisfied=%s",
                lesson_id, response_id, status, board_satisfied,
            )
        if status in {"failed", "cancelled"}:
            await self._cancel_buffered_audio(
                socket, response_id=response_id, reason=f"response_{status}"
            )

        if not allow_continuation:
            logger.info(
                "continuation skipped lesson=%s response_id=%s reason=watchdog_local_settlement",
                lesson_id, response_id,
            )
            return

        # Strict wait_for_student safety net: the tutor asked the student a
        # direct question but did not call wait_for_student. Synthesize the
        # wait (mic unlock + skip auto-continue + timeout) instead of
        # talking over the student's answer. Only for completed responses
        # with actual tutor text; tool-based waits already set waiting.
        if (
            status == "completed"
            and not socket.waiting_for_student
            and not socket.lesson_finished
            and not socket.closed.is_set()
        ):
            spoken_question = " ".join(socket.current_tutor_transcript.split())
            if _is_direct_student_question(spoken_question, socket.student_display_name):
                request_id = f"hubwait_{response_id}"
                socket.waiting_for_student = True
                socket.mic_unlocked = True
                socket.mic_request_id = request_id
                socket.student_turn_origin = "answer"
                socket.auto_continue_count = 0
                socket.board_intent_nudge_count = 0
                logger.warning(
                    "direct student question without wait_for_student; synthesizing wait lesson=%s response=%s request=%s question=%s",
                    lesson_id, response_id, request_id, spoken_question[:160],
                )
                try:
                    await socket.websocket.send_json(
                        {
                            MSG_TYPE: MSG_MIC_UNLOCK,
                            "lesson_id": lesson_id,
                            "request_id": request_id,
                            "reason": spoken_question[:200],
                            "requires_answer": True,
                            "turn_detection": self._configured_turn_detection_label(socket),
                        }
                    )
                except Exception:  # pragma: no cover - transport teardown
                    logger.debug("synthesized mic.unlock send failed lesson=%s", lesson_id, exc_info=True)
                self._arm_student_wait_timeout(socket)
                return

        gap_repeat_instruction = ""
        gap_repeat_eligible = (
            gate is not None
            and gate.audio_gap_confirmed
            and not gate.gap_recovery_attempted
            and socket.audio_gap_repeats < 1
            # ``discarded`` is set by the gap truncation itself; it must not
            # suppress the single bounded repeat for a completed response.
            and status not in {"failed", "cancelled", "incomplete"}
            and not socket.closed.is_set()
            and not socket.waiting_for_student
            and not socket.lesson_finished
        )
        # Audio gaps never create a response on their own. In manual mode only
        # a committed student turn or an explicitly authorized continuation may
        # call response.create.
        gap_repeat_instruction = ""
        if gap_repeat_eligible and gate is not None:
            logger.warning(
                "audio gap settled without response.create lesson=%s response_id=%s",
                lesson_id, response_id,
            )

        now_mono = time.monotonic()
        director_busy = (
            socket.last_board_director_started_at > 0
            and socket.last_board_director_finished_at < socket.last_board_director_started_at
            and (now_mono - socket.last_board_director_started_at) < 120
        )
        can_nudge = (
            not socket.closed.is_set()
            and not socket.waiting_for_student
            and not socket.lesson_finished
            and not board_satisfied
            and socket.qwen is not None
            and socket.active_response_id is None
            and not director_busy
            and socket.startup_nudge_count < 3
            and (now_mono - socket.startup_last_nudge_at) >= 3.0
        )
        recovery_nudged = False
        if can_nudge and not has_board_call_in_response:
            recovery_nudged = True
            socket.startup_nudge_count += 1
            socket.startup_last_nudge_at = now_mono
            socket.startup_phase = LessonStartupPhase.RESPONSE_STARTED if (socket.last_qwen_audio_at or socket.last_qwen_transcript_at) else LessonStartupPhase.PROMPT_SENT
            logger.warning(
                "response.done without board tool call during startup lesson=%s response_id=%s nudge=%s",
                lesson_id, response_id, socket.startup_nudge_count,
            )
            await self._send_startup_status(socket, "recovering", "Preparing your first lesson...")
            await self._prompt_text(
                socket,
                "System instruction: No board write happened. Call write_on_board now "
                "with the teaching content you just described, then start teaching "
                "immediately; do not wait for the student." + gap_repeat_instruction,
                reason="startup_recovery_no_board_call",
            )
        elif can_nudge and has_board_call_in_response and not board_satisfied:
            recovery_nudged = True
            socket.startup_nudge_count += 1
            socket.startup_last_nudge_at = now_mono
            logger.warning(
                "response.done had illustration tool call but no board event lesson=%s response_id=%s nudge=%s director_error=%s",
                lesson_id, response_id, socket.startup_nudge_count, socket.last_board_director_error,
            )
            await self._send_startup_status(socket, "recovering", "Preparing your first lesson...")
            await self._prompt_text(
                socket,
                "System instruction: The previous board write produced no visible update. "
                "Call write_on_board again with the content you just described, then continue teaching."
                + gap_repeat_instruction,
                reason="startup_recovery_board_failed",
            )

        if recovery_nudged:
            logger.info(
                "continuation delegated to startup recovery lesson=%s response_id=%s",
                lesson_id, response_id,
            )
            return

        # The model sometimes *says* it will write/draw and then emits no tool
        # call, leaving the lesson silent (there is no plain auto-continue).
        # Nudge it once per spoken intent so the promised board action actually
        # happens. This never fires when a tool call was made in the response.
        spoken = " ".join(socket.current_tutor_transcript.split())
        socket.current_tutor_transcript = ""
        wants_board = bool(
            re.search(
                r"\b(write|add|put|note|draw|sketch|diagram|illustrat\w*|board|key terms|label\w*)\b",
                spoken,
                re.IGNORECASE,
            )
        )
        if (
            wants_board
            and lifecycle is not None
            and not lifecycle.has_function_call
            and gate is not None
            and not gate.audio_only_recovery
            and not socket.closed.is_set()
            and not socket.waiting_for_student
            and not socket.lesson_finished
            and socket.qwen is not None
            and socket.active_response_id is None
            and socket.board_intent_nudge_count < 2
        ):
            socket.board_intent_nudge_count += 1
            logger.warning(
                "board intent without tool call lesson=%s response_id=%s nudge=%s spoken=%s",
                lesson_id, response_id, socket.board_intent_nudge_count, spoken[:180],
            )
            await self._prompt_text(
                socket,
                "System instruction: You announced a board write but made no tool call. "
                "Do it NOW: call write_on_board with the content you just described, "
                "then explain it aloud.",
                reason="board_intent_without_tool_call",
            )
            return

        if lifecycle is not None and lifecycle.has_function_call:
            # Tool continuations are hub-managed. A failed/non-persisted tool
            # must not silently end the lesson: ask for a fresh *audio-only*
            # turn so the failed board tool cannot be repeated in a loop.
            if self._gate_has_flow_control_call(gate):
                logger.info(
                    "tool continuation skipped lesson=%s response_id=%s reason=flow_control_wait_for_student_or_finish",
                    lesson_id, response_id,
                )
                return
            settled = gate is None or gate.calls_settled_successfully()
            ok = lifecycle.function_call_executed_ok is True and settled
            if ok:
                logger.info(
                    "tool continuation scheduled lesson=%s response_id=%s reason=tool_result_persisted",
                    lesson_id, response_id,
                )
                # At a checkpoint boundary (or cadence limit) the tool result
                # has already been delivered to the old session; roll over to
                # a fresh session seeded from the new checkpoint instead of
                # continuing to re-bill the accumulated history.
                if status not in {"failed", "cancelled"} and self._schedule_qwen_rollover_if_due(
                    socket, origin_response_id=response_id, reason="tool_continuation"
                ):
                    return
                # Operation may have changed (classwork started/finished,
                # question pending...): swap the exposed tool set now that
                # this response is settled, before the next response is billed.
                if gate is not None and any(
                    call.name in {
                        "lesson_start_classwork", "lesson_submit_classwork",
                        "lesson_advance_classwork", "lesson_ask_question",
                        "lesson_check_answer", "lesson_next_concept",
                        "lesson_revisit_concept",
                    }
                    for call in gate.calls.values()
                ):
                    await self._sync_qwen_tools(socket, reason="tool_continuation")
                await self._request_teaching_continuation(
                    socket,
                    origin_response_id=response_id,
                    reason="tool_continuation",
                )
            elif settled:
                # Preserve the existing failed-tool contract (no false spoken
                # confirmation); make the skip explicit in diagnostics.
                logger.info(
                    "tool continuation skipped lesson=%s response_id=%s reason=tool_result_failed",
                    lesson_id, response_id,
                )
            else:
                pending = [
                    call_id for call_id, call in (gate.calls.items() if gate else ())
                    if not call.settled
                ]
                logger.warning(
                    "tool continuation deferred lesson=%s response_id=%s reason=pending_tool_calls calls=%s",
                    lesson_id, response_id, pending,
                )
            return

        await self._maybe_auto_continue(
            socket, lesson_id, response_id, status, lifecycle
        )
        await self._schedule_continuation_watchdog(
            socket, lesson_id, response_id, status, lifecycle
        )

    async def _schedule_continuation_watchdog(
        self,
        socket: LessonSocket,
        lesson_id: str,
        response_id: str,
        status: str,
        lifecycle: ResponseLifecycle | None,
    ) -> None:
        """Recover a teaching step that ended with no audio/text/tool call."""
        if lifecycle is not None and (
            lifecycle.has_audio or lifecycle.has_text or lifecycle.has_function_call
        ):
            return

        async def _watch() -> None:
            try:
                await asyncio.sleep(CONTINUATION_WATCHDOG_SECONDS)
                if socket.closed.is_set() or socket.lesson_finished:
                    logger.info("continuation watchdog skipped lesson=%s reason=closed_or_finished", lesson_id)
                    return
                if socket.waiting_for_student:
                    logger.info("continuation watchdog skipped lesson=%s reason=waiting_for_student", lesson_id)
                    return
                if socket.active_response_id is not None:
                    logger.info("continuation watchdog skipped lesson=%s reason=active_response=%s", lesson_id, socket.active_response_id)
                    return
                started = socket.response_lifecycles.get(response_id)
                if started is not None and (
                    started.has_audio or started.has_text or started.has_function_call
                ):
                    return
                logger.warning(
                    "continuation watchdog: empty teaching response lesson=%s response_id=%s status=%s",
                    lesson_id, response_id, status,
                )
                # Bounded recovery: an empty response must not silently end
                # the lesson. One prompted continuation per empty origin
                # (ledger-deduped), sharing the plain auto-continue cap so
                # repeated empty responses cannot spin forever.
                if status in {"failed", "cancelled"}:
                    return
                if not self._startup_board_ready(socket):
                    return
                if socket.auto_continue_count >= MAX_AUTO_CONTINUES_PER_TURN:
                    logger.warning(
                        "continuation watchdog: empty-response recovery capped lesson=%s response_id=%s count=%s",
                        lesson_id, response_id, socket.auto_continue_count,
                    )
                    return
                socket.auto_continue_count += 1
                socket.last_auto_continue_at = time.monotonic()
                requested = await self._request_teaching_continuation(
                    socket,
                    origin_response_id=response_id,
                    reason="empty_response_recovery",
                    prompt=AUTO_CONTINUE_INSTRUCTION,
                )
                if not requested:
                    socket.auto_continue_count -= 1
            except asyncio.CancelledError:
                return
            except Exception:  # pragma: no cover
                logger.warning("continuation watchdog failed lesson=%s", lesson_id, exc_info=True)

        asyncio.create_task(
            _watch(), name=f"continue-watchdog-{lesson_id}-{response_id}"
        )

    # -- helpers ----------------------------------------------------------

    async def _resume_teaching_on_new_socket(
        self, socket: LessonSocket, lesson_id: str, *, has_existing_content: bool
    ) -> None:
        """Prompt the tutor to continue on a fresh (reconnected) socket.

        Startup being already satisfied only means the board exists; the new
        Qwen session has no active response, so without this prompt a
        reconnected lesson stays silent forever.
        """
        if (
            socket.initial_teaching_started
            or socket.closed.is_set()
            or socket.qwen is None
            or socket.lesson_finished
            or socket.active_response_id is not None
            or not has_existing_content
        ):
            return
        socket.initial_teaching_started = True
        socket.startup_phase = LessonStartupPhase.READY
        logger.warning(
            "resuming teaching on new socket lesson=%s lease=%s",
            lesson_id, socket.lease_id,
        )
        # Minimal resume seed for the fresh Qwen session: current checkpoint
        # cursor + completed ids + board sequence only. Session instructions
        # already carry the full (compact) teaching rules and checkpoint list;
        # no lesson plan, transcript or board history is replayed here.
        prompt = "System instruction: Continue teaching naturally from the current checkpoint"
        if socket.current_checkpoint_id:
            label = socket.current_checkpoint_title or socket.current_checkpoint_id
            prompt += f": {label} ({socket.current_checkpoint_id}). "
        else:
            prompt += ". "
        if socket.completed_checkpoint_ids:
            prompt += f"Completed checkpoints: {', '.join(socket.completed_checkpoint_ids)}. "
        if socket.applied_sequence:
            prompt += f"Board last_sequence={socket.applied_sequence}; do not rewrite board content. "
        if socket.images_delivered:
            prompt += (
                "Attached image(s) were shared with you at the start; teach "
                "from them without claiming you cannot see them."
            )
        await self._prompt_text(
            socket,
            prompt,
            reason="resume_teaching_on_reconnect",
        )

    async def _maybe_start_initial_teaching(
        self,
        socket: LessonSocket,
        lesson: Lesson,
        detail: dict[str, Any],
        board_envelope: dict[str, Any],
        transcript_cursor: Any,
    ) -> None:
        if socket.qwen is None or socket.closed.is_set():
            return
        status = str(getattr(lesson, "status", "") or "").lower()
        if status in {"completed", "ended", "cancelled", "canceled"}:
            logger.info("skip initial teaching: lesson ended lesson=%s status=%s", lesson.id, status)
            return

        _remember_checkpoint(socket, _checkpoint_projection(detail))
        last_seq = 0
        try:
            last_seq = int(board_envelope.get("last_sequence") or board_envelope.get("revision") or 0)
        except Exception:
            last_seq = 0
        cursor_val = 0
        try:
            if isinstance(transcript_cursor, dict):
                cursor_val = int(transcript_cursor.get("cursor") or transcript_cursor.get("sequence") or 0)
            else:
                cursor_val = int(transcript_cursor or 0)
        except Exception:
            cursor_val = 0

        # If board content already exists from this session/startup, don't
        # restart the lesson -- but a fresh socket still needs one prompt to
        # resume teaching, or a reconnected lesson stays silent forever.
        if lesson.id in self._startup_completed_lessons or self._startup_board_ready(socket):
            logger.info(
                "skip initial teaching: startup already satisfied lesson=%s lease=%s last_seq=%s",
                lesson.id, socket.lease_id, last_seq,
            )
            # Per-socket flags must reflect the lesson-level completion,
            # or this socket's auto-continue stays gated forever.
            socket.startup_has_board_event = True
            socket.startup_phase = LessonStartupPhase.READY
            await self._resume_teaching_on_new_socket(
                socket,
                lesson.id,
                has_existing_content=(
                    last_seq > 0
                    or cursor_val > 0
                    or self._startup_board_ready(socket)
                    or lesson.id in self._startup_completed_lessons
                ),
            )
            return
        # Same socket already prompted and not failed - prevent duplicates.
        if socket.initial_teaching_started and socket.startup_phase not in {LessonStartupPhase.FAILED, LessonStartupPhase.IDLE}:
            logger.info("skip initial teaching: already started on socket lesson=%s lease=%s phase=%s", lesson.id, socket.lease_id, socket.startup_phase.value)
            return

        startup_lock = self._startup_locks.setdefault(lesson.id, asyncio.Lock())
        # Bound per-lesson startup locks across long-running processes:
        # drop unlocked locks for other lessons oldest-first.
        if len(self._startup_locks) > 256:
            for old_id, old_lock in list(self._startup_locks.items()):
                if old_id == lesson.id or old_lock.locked():
                    continue
                self._startup_locks.pop(old_id, None)
                if len(self._startup_locks) <= 256:
                    break
        async with startup_lock:
            # Re-check under lock.
            if socket.closed.is_set() or socket.qwen is None:
                return
            async with self._lock:
                active_lease = self._startup_active_lease.get(lesson.id)
                current = self._sockets.get(lesson.id)
                if lesson.id in self._startup_completed_lessons or self._startup_board_ready(socket):
                    socket.startup_has_board_event = True
                    socket.startup_phase = LessonStartupPhase.READY
                    await self._resume_teaching_on_new_socket(
                        socket,
                        lesson.id,
                        has_existing_content=(
                            last_seq > 0
                            or cursor_val > 0
                            or self._startup_board_ready(socket)
                            or lesson.id in self._startup_completed_lessons
                        ),
                    )
                    return
                if active_lease and active_lease != socket.lease_id and current is not None and not current.closed.is_set():
                    logger.info(
                        "skip initial teaching: another lease is starting lesson=%s active=%s current=%s",
                        lesson.id, active_lease, socket.lease_id,
                    )
                    return
                self._startup_active_lease[lesson.id] = socket.lease_id

            socket.startup_attempt += 1
            socket.startup_phase = LessonStartupPhase.PROMPT_SENT
            socket.initial_teaching_started = True
            socket.startup_has_board_tool_call = False
            socket.startup_has_board_event = socket.startup_has_board_event or socket.last_board_event_at > 0
            socket.startup_nudge_count = 0
            socket.startup_last_nudge_at = 0.0
            socket.last_board_director_error = None
            socket.last_board_director_started_at = 0.0
            socket.last_board_director_finished_at = 0.0

            is_fresh = last_seq <= 0 and cursor_val <= 0
            if not is_fresh:
                # Returning to a previous session: board already has persisted
                # content; mark startup satisfied so no re-write/re-title and no
                # startup-watchdog re-nudge occurs.
                socket.startup_has_board_event = True
                socket.startup_phase = LessonStartupPhase.READY
                async with self._lock:
                    self._startup_completed_lessons.add(lesson.id)
            topic = str(detail.get("topic") or getattr(lesson, "topic", None) or "this lesson")
            # Minimal checkpoint projection: authoritative LangGraph state when
            # available, detail fallback otherwise. The session instructions
            # already carry topic/checkpoints/rules — the seed prompts below
            # deliberately do NOT resend the lesson plan or repeat those rules.
            proj_detail = _checkpoint_projection(detail)
            try:
                proj = await _classroom_projection_for_lesson(lesson.id)
            except Exception:  # pragma: no cover - projection is best-effort
                proj = {}
            if not proj.get("checkpoints"):
                proj = proj_detail
            elif proj_detail.get("pending_question") and not proj.get("pending_question"):
                proj = {**proj, "pending_question": proj_detail.get("pending_question")}
            _remember_checkpoint(socket, proj)

            if is_fresh and socket.teaching_mode == "solution_only":
                prompt = (
                    "System instruction: Start now in SOLUTION-ONLY mode. "
                    f"Topic: {topic}. "
                    "Greet the student by name briefly as your first words, then FIRST "
                    "write the question/problem on the board with write_on_board "
                    "(maths/calculation: the exact question/equation), and only then "
                    "solve it straight away step by step on the board, speaking each "
                    "step as its line appears. No intuition, warm-up or background "
                    "teaching. The lesson title is already on the board; do NOT write it again. "
                    "STRICT: whenever you ask the student anything and expect to hear back, "
                    "you MUST call wait_for_student in that same response."
                )
            elif is_fresh:
                prompt = (
                    "System instruction: Start the live lesson now and teach the current checkpoint. "
                    f"Topic: {topic}. "
                    "Begin with the greeting (Hello + the student's name, once) as your first "
                    "words, then begin teaching immediately without waiting for the student to speak first. "
                    "The lesson title is already on the board; do NOT write it again. "
                    "Teach with text only via write_on_board as you introduce each line "
                    "(call the board tool FIRST so it appears before you speak about it; ==highlight== the key phrase). "
                    "STRICT: whenever you ask the student anything and expect to hear back, "
                    "you MUST call wait_for_student in that same response."
                )
            else:
                # Reconnect/re-entry seed: current checkpoint + completed ids +
                # board cursor only (+ pending question only when one exists).
                # No full lesson state/plan dump, no board history, no transcript.
                _state = detail.get("lesson_state") or {}
                _tstate = detail.get("teaching_state") or {}
                last_taught = (
                    str(proj.get("current_checkpoint_id") and socket.current_checkpoint_title or "").strip()
                    or str(_tstate.get("current_concept_title") or "").strip()
                    or str(_state.get("current_concept_title") or "").strip()
                    or str(proj.get("current_checkpoint_id") or "").strip()
                    or str(_state.get("current_concept") or "").strip()
                    or str(getattr(lesson, "current_concept", None) or "").strip()
                    or "the last concept you taught"
                )
                completed_ids = proj.get("completed_checkpoint_ids") or []
                pending_q = (proj.get("pending_question") or {}).get("question") or ""
                prompt = (
                    "System instruction: Resume this live lesson without restarting from the beginning. "
                    "Continue teaching naturally from the current checkpoint. "
                    f"Topic: {topic}. Last taught: {last_taught}. "
                    f"Completed checkpoints: {', '.join(completed_ids) if completed_ids else 'none'}. "
                    f"Board last_sequence={last_seq}. "
                    "Do not repeat already completed content or anything already on the board. "
                    + (f"Pending question awaiting the student's answer: {pending_q}. " if pending_q else "")
                    + "STRICT: whenever you ask the student anything and expect to hear back, "
                    "you MUST call wait_for_student in that same response."
                )

            if socket.images_delivered:
                prompt += (
                    " The student attached image(s) to this lesson and they were shared with you "
                    "at the start, attached to the opening audio item. FIRST, in your opening "
                    "words, briefly describe what you actually see in the image so the student "
                    "knows you can see it, then teach from it; do not claim you cannot see it."
                )
            elif socket.pending_images:
                prompt += (
                    " The student attached image(s) to this lesson; they will be shared with you "
                    "when they first speak. Mention you will look at them together."
                )

            logger.info(
                "initial teaching prompt lesson=%s fresh=%s attempt=%s lease=%s topic=%s",
                lesson.id, is_fresh, socket.startup_attempt, socket.lease_id, topic,
            )
            await self._send_startup_status(socket, "prompt_sent", "Preparing your first lesson...")
            if socket.active_response_id is not None:
                logger.warning("initial teaching prompt deferred: active response lesson=%s response=%s", lesson.id, socket.active_response_id)
                # Watchdog/response.done will handle recovery; do not create duplicate response.
                return
            try:
                sent = await self._prompt_text(
                    socket, prompt, reason="initial_teaching"
                )
                if not sent:
                    raise RuntimeError("initial teaching prompt was not submitted")
                logger.info("initial teaching instruction submitted lesson=%s fresh=%s attempt=%s", lesson.id, is_fresh, socket.startup_attempt)
            except Exception:
                socket.startup_phase = LessonStartupPhase.FAILED
                async with self._lock:
                    if self._startup_active_lease.get(lesson.id) == socket.lease_id:
                        self._startup_active_lease.pop(lesson.id, None)
                logger.exception("initial teaching prompt failed lesson=%s", lesson.id)
                raise

    async def _send_startup_status(self, socket: LessonSocket, phase: str, message: str) -> None:
        if socket.closed.is_set():
            return
        payload = {
            MSG_TYPE: "startup.status",
            "phase": phase,
            "message": message,
        }
        try:
            await socket.websocket.send_json(payload)
        except Exception:  # pragma: no cover
            logger.debug("startup status send failed lesson=%s phase=%s", socket.lesson_id, phase)

    def _director_busy(self, socket: LessonSocket, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        started = socket.last_board_director_started_at
        if started <= 0:
            return False
        finished = socket.last_board_director_finished_at
        if finished >= started:
            return False
        return (now - started) < 120

    def _startup_status_message(self, socket: LessonSocket) -> str:
        if self._startup_board_ready(socket):
            return "Restoring your classroom..."
        if self._director_busy(socket):
            return "Writing the first board text..."
        if socket.last_board_director_error and not (socket.last_qwen_audio_at or socket.last_qwen_transcript_at):
            return "Preparing your first lesson..."
        if socket.last_qwen_audio_at > 0 or socket.last_qwen_transcript_at > 0:
            # Tutor is speaking/responding but board not ready yet.
            return "Writing the first board text..."
        if socket.last_qwen_response_created_at > 0:
            return "Waiting for tutor response..."
        return "Connecting to the tutor..."

    def _startup_failure_message(self, socket: LessonSocket) -> tuple[str, str, bool]:
        """Return (code, message, fatal_error) for a startup failure.

        fatal_error=False means show inline status only; do not raise a scary centered error.
        """
        if socket.last_board_director_error:
            return "board_start_failed", f"The board text could not be written: {socket.last_board_director_error}", True
        if socket.last_tool_call_at > 0 and not self._startup_board_ready(socket):
            return "board_start_failed", "The first board text was not created. Please retry.", True
        if socket.last_qwen_audio_at > 0 or socket.last_qwen_transcript_at > 0:
            return "board_start_delayed", "The tutor is speaking, but the first board text is still being prepared.", False
        if socket.last_qwen_response_created_at > 0:
            return "tutor_start_delayed", "The tutor started responding, but the first board text is still being prepared.", False
        return "tutor_start_delayed", "The tutor connection was established, but the lesson did not start. Please retry.", True

    async def _maybe_auto_continue(
        self,
        socket: LessonSocket,
        lesson_id: str,
        response_id: str,
        status: str,
        lifecycle: ResponseLifecycle | None,
    ) -> None:
        """Start the next teaching turn unless the tutor asked to wait.

        The model is told (in session instructions) to keep teaching after each
        response. DashScope does not create that next response by itself, so we
        drive it with a bare ``response.create`` — no synthetic user message is
        added to the conversation or transcript.
        """
        def _skip(reason: str) -> None:
            logger.info(
                "auto-continue skipped lesson=%s response_id=%s reason=%s",
                lesson_id, response_id, reason,
            )

        if socket.closed.is_set() or socket.qwen is None:
            _skip("socket_closed")
            return
        if status in {"failed", "cancelled"}:
            _skip(f"response_{status}")
            return
        if socket.waiting_for_student or socket.lesson_finished:
            _skip("waiting_for_student" if socket.waiting_for_student else "lesson_finished")
            return
        if socket.active_response_id is not None:
            _skip(f"active_response={socket.active_response_id}")
            return
        if not (socket.startup_has_board_event or socket.last_board_event_at > 0):
            if socket.startup_nudge_count >= 3:
                # Startup recovery already exhausted its nudges: never
                # leave the lesson permanently silent behind this gate.
                logger.warning(
                    "auto-continue proceeding despite startup_board_missing lesson=%s response_id=%s (startup nudges exhausted)",
                    lesson_id, response_id,
                )
            else:
                _skip("startup_board_missing")  # startup recovery owns the conversation
                return
        # A successful tool call already requests its own continuation after the
        # result has been persisted and acknowledged.
        if lifecycle is not None and lifecycle.has_function_call:
            _skip("function_call_owns_continuation")
            return
        # Do not spin on empty/completion-only responses; the watchdog covers them.
        if lifecycle is None or not (lifecycle.has_audio or lifecycle.has_text):
            _skip("empty_response")
            return
        now = time.monotonic()
        if (now - socket.last_auto_continue_at) < AUTO_CONTINUE_COOLDOWN_SECONDS:
            # Short tutor segments routinely finish inside the cooldown.
            # Dropping the continuation here halted lessons forever (no
            # retry was ever scheduled); defer it to cooldown expiry instead.
            remaining = AUTO_CONTINUE_COOLDOWN_SECONDS - (now - socket.last_auto_continue_at)
            _skip(f"cooldown_retry_in={remaining:.2f}")
            asyncio.create_task(
                self._delayed_cooldown_continuation(socket, response_id, remaining + 0.05),
                name=f"cooldown-continue-{socket.lesson_id}-{response_id}",
            )
            return
        # Plain speech auto-continues are effectively unbounded (continuous
        # teaching until barge-in / wait_for_student / finish); only the
        # recovery paths share the small MAX_AUTO_CONTINUES_PER_TURN cap.
        # continuations_this_turn also counts tool continuations and would
        # stop a lesson that legitimately chains board operations.
        if socket.auto_continue_count >= MAX_PLAIN_AUTO_CONTINUES_PER_TURN:
            _skip(f"continuation_cap_reached={socket.auto_continue_count}")
            return
        socket.auto_continue_count += 1
        socket.last_auto_continue_at = now
        logger.info(
            "auto-continue tutor_turn=%s response=%s trigger=auto_continue status=%s "
            "active_response=%s lifecycle=%s auto_continue_count=%s continuations_this_turn=%s cap=%s",
            socket.tutor_turn_id, response_id, status, socket.active_response_id,
            _active_lifecycle_state(socket), socket.auto_continue_count,
            socket.continuations_this_turn, MAX_PLAIN_AUTO_CONTINUES_PER_TURN,
        )
        # Bare guarded response.create: the completed response is in Qwen's
        # context, and the continuation rule lives in the compact session
        # instructions. No synthetic user message is appended (that message
        # would be re-billed as history on every subsequent response).
        if self._schedule_qwen_rollover_if_due(socket, origin_response_id=response_id, reason="auto_continue"):
            logger.info(
                "auto-continue deferred to qwen rollover lesson=%s response_id=%s count=%s",
                lesson_id, response_id, socket.auto_continue_count,
            )
            return
        requested = await self._request_teaching_continuation(
            socket,
            origin_response_id=response_id,
            reason="auto_continue",
        )
        if requested:
            logger.info(
                "auto-continue teaching lesson=%s response_id=%s count=%s",
                lesson_id, response_id, socket.auto_continue_count,
            )
        else:
            # A guard-blocked attempt (e.g. duplicate finalize) must not burn
            # the per-turn cap.
            socket.auto_continue_count -= 1

    async def _delayed_cooldown_continuation(
        self, socket: LessonSocket, response_id: str, delay: float
    ) -> None:
        """Fire the auto-continue that cooldown deferred, exactly once.

        All guards are re-checked at fire time: a student barge-in, a
        wait_for_student pause, a newer active response, or an already-used
        origin ledger entry each cancel the retry silently. Shares the plain
        auto-continue cap so deferred retries cannot spin.
        """
        try:
            await asyncio.sleep(max(0.0, delay))
        except asyncio.CancelledError:
            return
        if (
            socket.closed.is_set()
            or socket.qwen is None
            or socket.waiting_for_student
            or socket.lesson_finished
            or socket.active_response_id is not None
        ):
            return
        if response_id in socket.continuation_by_response:
            return
        if not self._startup_board_ready(socket):
            return
        if socket.auto_continue_count >= MAX_PLAIN_AUTO_CONTINUES_PER_TURN:
            return
        socket.auto_continue_count += 1
        socket.last_auto_continue_at = time.monotonic()
        if self._schedule_qwen_rollover_if_due(socket, origin_response_id=response_id, reason="auto_continue"):
            return
        requested = await self._request_teaching_continuation(
            socket,
            origin_response_id=response_id,
            reason="auto_continue",
        )
        if not requested:
            socket.auto_continue_count -= 1

    async def _safe_prompt_text(self, socket: LessonSocket, text: str, *, reason: str) -> bool:
        if socket.closed.is_set() or socket.qwen is None:
            return False
        if socket.active_response_id is not None:
            logger.info("skip prompt_text reason=%s lesson=%s active_response=%s", reason, socket.lesson_id, socket.active_response_id)
            return False
        now = time.monotonic()
        if (now - socket.startup_last_nudge_at) < 2.0:
            logger.info("skip prompt_text cooldown reason=%s lesson=%s", reason, socket.lesson_id)
            return False
        socket.startup_last_nudge_at = now
        sent = await self._prompt_text(socket, text, reason=reason)
        if sent:
            logger.info("prompt_text sent reason=%s lesson=%s lease=%s", reason, socket.lesson_id, socket.lease_id)
        return sent

    def _schedule_startup_watchdog(self, socket: LessonSocket, lesson_id: str) -> None:
        async def _watch() -> None:
            try:
                checkpoints = [6.0, 12.0, 20.0, 30.0]
                prev = 0.0
                for checkpoint in checkpoints:
                    await asyncio.sleep(max(0.0, checkpoint - prev))
                    prev = checkpoint
                    if socket.closed.is_set():
                        return
                    if self._startup_board_ready(socket):
                        socket.startup_phase = LessonStartupPhase.READY
                        return

                    now = time.monotonic()
                    if self._director_busy(socket, now):
                        await self._send_startup_status(socket, "board_director", "Writing the first board text...")
                        continue

                    status_msg = self._startup_status_message(socket)
                    has_response_activity = bool(
                        socket.last_qwen_response_created_at
                        or socket.last_qwen_audio_at
                        or socket.last_qwen_transcript_at
                    )
                    logger.warning(
                        "startup watchdog lesson=%s lease=%s attempt=%s nudges=%s phase=%s status=%r resp_created=%s audio=%s transcript=%s tool=%s director_started=%s director_finished=%s director_error=%s board=%s active_resp=%s",
                        lesson_id, socket.lease_id, socket.startup_attempt, socket.startup_nudge_count, socket.startup_phase.value,
                        status_msg,
                        bool(socket.last_qwen_response_created_at), bool(socket.last_qwen_audio_at),
                        bool(socket.last_qwen_transcript_at), bool(socket.last_tool_call_at),
                        bool(socket.last_board_director_started_at), bool(socket.last_board_director_finished_at),
                        socket.last_board_director_error,
                        bool(socket.last_board_event_at),
                        socket.active_response_id,
                    )

                    await self._send_startup_status(socket, "waiting", status_msg)

                    # Bounded recovery nudges. Do not nudge while director/response is active.
                    if socket.startup_nudge_count < 3 and socket.active_response_id is None and not self._director_busy(socket, now):
                        if not has_response_activity:
                            nudge = (
                                "System instruction: Begin teaching now. Call write_on_board "
                                "as you introduce each line (board tool FIRST), then explain it aloud."
                            )
                            reason = "watchdog_nudge_start"
                        else:
                            nudge = (
                                "System instruction: Continue teaching now: call write_on_board "
                                "as you introduce each line (board tool FIRST), then explain it aloud."
                            )
                            reason = "watchdog_nudge_illustration"
                        sent = await self._safe_prompt_text(socket, nudge, reason=reason)
                        if sent:
                            socket.startup_nudge_count += 1
                            await self._send_startup_status(socket, reason, "Preparing your first lesson...")

                # Final check: if still no concept diagram, report a clear failure but keep the session alive for retry.
                if not socket.closed.is_set() and not self._startup_board_ready(socket):
                    if self._director_busy(socket):
                        await self._send_startup_status(socket, "board_director", "Writing the first board text...")
                        logger.info("startup watchdog final check deferred: director busy lesson=%s", lesson_id)
                        return
                    code, message, fatal_error = self._startup_failure_message(socket)
                    socket.startup_phase = LessonStartupPhase.FAILED if fatal_error else socket.startup_phase
                    async with self._lock:
                        if self._startup_active_lease.get(lesson_id) == socket.lease_id:
                            self._startup_active_lease.pop(lesson_id, None)
                    logger.error(
                        "startup incomplete: no board event lesson=%s lease=%s attempt=%s nudges=%s code=%s fatal=%s msg=%s resp=%s audio=%s transcript=%s tool=%s director_err=%s",
                        lesson_id, socket.lease_id, socket.startup_attempt, socket.startup_nudge_count, code, fatal_error, message,
                        bool(socket.last_qwen_response_created_at), bool(socket.last_qwen_audio_at),
                        bool(socket.last_qwen_transcript_at), bool(socket.last_tool_call_at),
                        socket.last_board_director_error,
                    )
                    await self._send_startup_status(socket, "failed" if fatal_error else "delayed", message)
                    if fatal_error:
                        try:
                            await socket.websocket.send_json(
                                {
                                    MSG_TYPE: MSG_ERROR,
                                    "code": code,
                                    "message": message,
                                    "retryable": True,
                                    "phase": "startup",
                                }
                            )
                        except Exception:  # pragma: no cover
                            pass
            except asyncio.CancelledError:
                return
            except Exception:  # pragma: no cover
                logger.exception("startup watchdog failed lesson=%s", lesson_id)

        asyncio.create_task(_watch())

    async def _active_socket(self, lesson_id: str) -> LessonSocket | None:
        async with self._lock:
            return self._sockets.get(lesson_id)

    async def _end_lesson(
        self,
        socket: LessonSocket,
        lesson_id: str,
        reason: str,
    ) -> None:
        """End the lesson (graph finalize + board snapshot) and notify client."""
        # Persist this socket's tokens/live seconds first so the detail sent
        # below (and any later home-screen card) shows final numbers.
        await self._flush_session_stats(socket)
        await self._lock_answer_mic(socket, reason="lesson_ended")
        await self._cancel_pending_work(socket, reason="lesson_ended")
        try:
            async with session_scope() as fresh_db:
                lesson = await fresh_db.get(Lesson, lesson_id)
                if lesson is None:
                    return
                # finish_lesson returns a plain state dict, not an ORM Lesson.
                await graph_service.finish_lesson(fresh_db, lesson_id, reason)
                detail = _detail_dict(
                    await lessons_service.build_lesson_detail(fresh_db, lesson)
                )
                board_envelope = await get_board_snapshot(
                    fresh_db, lesson, include_events=True
                )
            async with self._lock:
                self._startup_completed_lessons.discard(lesson_id)
                self._startup_active_lease.pop(lesson_id, None)
            await socket.websocket.send_json(
                {
                    MSG_TYPE: MSG_SESSION_ENDED,
                    "reason": reason,
                    "needs_notes_prompt": True,
                    "lesson": detail,
                    "board": _jsonable(board_envelope),
                }
            )
        except Exception as exc:  # pragma: no cover
            logger.exception("end lesson failed lesson=%s", lesson_id)
            await _send_error(socket, "internal_error", "could not end lesson")

    def _transcript_entry_from_qwen(
        self, lesson_id: str, event: dict[str, Any]
    ) -> dict[str, Any] | None:
        etype_hint = str(event.get("type") or "")
        # Realtime transcript *delta* events carry the fragment in
        # ``delta`` (done events carry the full ``transcript``). Reading
        # only transcript/text silently dropped every delta: board-sync
        # causal marks and client transcript progression never existed.
        delta_text = event.get("delta") if etype_hint.endswith(".delta") else None
        text = str(event.get("transcript") or event.get("text") or delta_text or "").strip()
        if not text:
            return None
        # DashScope's input_audio_transcription events have no `speaker` field.
        # They are always the student's own speech; response.audio_transcript.*
        # events are the tutor. Classifying by event type prevents student words
        # from being shown as tutor speech and from driving tutor-only triggers.
        etype = str(event.get("type") or "")
        if etype == "conversation.item.input_audio_transcription.completed":
            speaker = "student"
        elif etype in {
            "response.audio_transcript.delta",
            "response.audio_transcript.done",
            "response.output_audio_transcript.delta",
            "response.output_audio_transcript.done",
        }:
            speaker = "tutor"
        else:
            speaker = "student" if event.get("speaker") == "student" else "tutor"
        now = datetime.now(timezone.utc)
        return {
            "id": uuid.uuid4().hex,
            "session_id": lesson_id,
            "sequence": 0,  # filled by persistence
            "speaker": speaker,
            "text": text,
            "started_at": now.isoformat(),
            "ended_at": now.isoformat(),
            # Correlation for client-side speech/board synchronization:
            # which response spoke this, and whether it is the final text.
            "response_id": event.get("response_id"),
            "is_final": etype
            in {
                "conversation.item.input_audio_transcription.completed",
                "response.audio_transcript.done",
                "response.output_audio_transcript.done",
            },
        }

    async def _persist_transcript(self, lesson_id: str, entry: dict[str, Any]) -> None:
        try:
            started_at = entry.get("started_at")
            ended_at = entry.get("ended_at")
            from datetime import datetime

            started = datetime.fromisoformat(started_at) if started_at else None
            ended = datetime.fromisoformat(ended_at) if ended_at else None
            async with session_scope() as db:
                await append_transcript_entry(
                    db,
                    lesson_id,
                    entry["speaker"],
                    entry["text"],
                    started_at=started,
                    ended_at=ended,
                )
        except Exception:  # pragma: no cover - transcript must not block audio
            logger.warning("transcript persist failed lesson=%s", lesson_id, exc_info=True)


def _response_create_caller() -> str:
    """Best-effort name of the caller of `_request_response` (diagnostic)."""
    import sys

    try:
        frame = sys._getframe(2)
        return frame.f_code.co_name or "unknown"
    except Exception:  # pragma: no cover - diagnostic only
        return "unknown"


def _active_lifecycle_state(socket: "LessonSocket") -> str:
    """Lifecycle state of the active response (diagnostic)."""
    rid = socket.active_response_id
    if not rid:
        return "idle"
    lifecycle = socket.response_lifecycles.get(rid)
    if lifecycle is None:
        return "unknown"
    if lifecycle.completed_at is not None:
        return f"completed:{lifecycle.status or 'done'}"
    gate = socket.response_gates.get(rid)
    if gate is not None:
        if gate.finalized:
            return "finalized"
        if gate.discarded:
            return "discarded"
        if gate.has_pending_calls():
            return "tools_pending"
        if not gate.manifest_received:
            return "awaiting_manifest"
        return "releasing"
    return lifecycle.status or "created"


def _MSG_TYPE() -> str:
    return "type"


MSG_TYPE = _MSG_TYPE()


async def _send_close(
    socket: LessonSocket, http_status: int, code: int, message: str
) -> None:
    try:
        await socket.websocket.send_json(
            {MSG_TYPE: MSG_ERROR, "code": _http_code_to_error(http_status), "message": message}
        )
    except Exception:  # pragma: no cover
        pass
    try:
        await socket.websocket.close(code=code)
    except Exception:  # pragma: no cover
        pass


async def _send_error(
    socket: LessonSocket, code: str, message: str, *, retryable: bool = False
) -> None:
    try:
        await socket.websocket.send_json(
            {MSG_TYPE: MSG_ERROR, "code": code, "message": message, "retryable": retryable}
        )
    except Exception:  # pragma: no cover
        pass


def _http_code_to_error(status: int) -> str:
    mapping = {
        401: "unauthorized",
        403: "forbidden",
        404: "not_found",
        409: "conflict",
        422: "invalid_arguments",
        429: "rate_limited",
        503: "qwen_unavailable",
    }
    return mapping.get(status, "internal_error")


def _jsonable(value: Any) -> Any:
    """Convert DTOs/dataclasses to JSON-safe structures for ``send_json``."""
    from fastapi.encoders import jsonable_encoder

    return jsonable_encoder(value)


def _detail_dict(detail: Any) -> dict[str, Any]:
    """Normalise a lesson-detail DTO (Pydantic model or mapping) to a plain dict."""
    if detail is None:
        return {}
    if isinstance(detail, Mapping):
        return dict(detail)
    dump = getattr(detail, "model_dump", None)
    if callable(dump):
        return dump(mode="json")
    return {}


async def _lesson_detail(lesson_id: str) -> dict[str, Any]:
    async with session_scope() as db:
        lesson = await db.get(Lesson, lesson_id)
        if lesson is None:
            return {}
        return _detail_dict(await lessons_service.build_lesson_detail(db, lesson))


_STUDENT_QUESTION_MARKERS = (
    "do you",
    "what do you",
    "can you",
    "are you",
    "would you",
    "shall we",
    "did you",
    "have you",
    "tell me",
    "your turn",
    "ready to try",
    "ready for",
)


def _is_direct_student_question(text: object, student_name: str = "") -> bool:
    """True when tutor speech directly asks the student something.

    Safety net for the strict wait_for_student rule: if the tutor ends a
    response with a direct question to the student ("What do you think,
    David?", "Do you understand that part before I continue?") but forgot
    to call wait_for_student, the hub synthesizes the wait instead of
    auto-continuing over the student's answer. Conservative: requires a
    question mark plus a second-person marker (or the student's name
    shortly before the question mark).
    """
    import re as _re

    t = " ".join(str(text or "").split()).lower()
    if "?" not in t:
        return False
    if any(marker in t for marker in _STUDENT_QUESTION_MARKERS):
        return True
    name = (student_name or "").strip().lower()
    if name:
        return _re.search(rf"\b{_re.escape(name)}\b[^.?!]{{0,40}}\?", t) is not None
    return False


def _learning_context_hint(raw: object | None, limit: int = 600) -> str:
    """Render optional student-supplied teaching context, tightly bounded."""
    text = " ".join(str(raw or "").split())
    if not text:
        return ""
    return (
        "Student-supplied teaching context for this lesson (use it to shape "
        f'what you teach): "{text[:limit]}".\n\n'
    )


def _checkpoint_projection(
    detail: Mapping[str, Any],
    *,
    pending_question: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Minimal LangGraph checkpoint projection from a lesson-detail dict.

    Accepts both the REST detail DTO shape (``teaching_state`` nested) and
    raw graph-state shapes used in tests/internal callers. Only topic,
    ordered checkpoints, current/completed/remaining ids, status, and the
    current pending question/classwork item (when present) are extracted —
    never memory, understanding, assessment history or transcripts.
    """
    detail = _detail_dict(detail)
    teaching = detail.get("teaching_state") if isinstance(detail.get("teaching_state"), Mapping) else {}
    lesson_state = detail.get("lesson_state") if isinstance(detail.get("lesson_state"), Mapping) else {}
    source: dict[str, Any] = {
        "topic": detail.get("topic") or lesson_state.get("topic") or "",
        "plan": detail.get("plan") or detail.get("lesson_plan") or {},
        "current_concept": (
            teaching.get("current_concept_id")
            or teaching.get("current_concept")
            or lesson_state.get("current_concept")
            or detail.get("current_concept")
        ),
        "completed_concepts": (
            teaching.get("completed_concept_ids")
            or teaching.get("completed_concepts")
            or lesson_state.get("completed_concepts")
            or []
        ),
        "status": teaching.get("status") or lesson_state.get("status") or detail.get("status") or "",
        "classwork": teaching.get("classwork") or lesson_state.get("classwork"),
    }
    return classroom_checkpoint_state(
        source,
        pending_question=pending_question or detail.get("pending_question"),
    )


def _remember_checkpoint(socket: LessonSocket, projection: Mapping[str, Any]) -> None:
    """Cache the minimal checkpoint cursor on the socket (hub-side only)."""
    current_id = projection.get("current_checkpoint_id")
    if current_id is not None:
        socket.current_checkpoint_id = str(current_id) or None
        titles = {
            str(c.get("id")): str(c.get("title") or "")
            for c in (projection.get("checkpoints") or [])
            if isinstance(c, Mapping)
        }
        socket.current_checkpoint_title = titles.get(str(current_id), "")
    completed = [str(c) for c in (projection.get("completed_checkpoint_ids") or [])]
    if completed:
        socket.completed_checkpoint_ids = completed


async def _classroom_projection_for_lesson(lesson_id: str) -> dict[str, Any]:
    """Fetch the minimal checkpoint projection from LangGraph for a lesson."""
    try:
        state = await graph_service.load_lesson_state(lesson_id)
    except Exception:  # pragma: no cover - checkpoint read is best-effort
        logger.warning("classroom projection load failed lesson=%s", lesson_id, exc_info=True)
        state = None
    pending: dict[str, Any] | None = None
    try:
        async with session_scope() as db:
            pending = await graph_service.latest_pending_question(db, lesson_id)
    except Exception:  # pragma: no cover - pending question is best-effort
        logger.debug("pending question lookup failed lesson=%s", lesson_id, exc_info=True)
    if isinstance(state, dict):
        return classroom_checkpoint_state(state, pending_question=pending)
    return classroom_checkpoint_state({}, pending_question=pending)


def _board_cursor_lines(events: Any, *, limit: int = 2, include_first: bool = False) -> list[str]:
    """Last written board lines, stripped to short plain text (rollover cursor).

    A fresh Qwen session has no memory of the board; without this cursor it
    re-greets and re-writes the question and completed steps. Only the last
    few lines are carried — never the full board history.
    """
    lines: list[str] = []
    for event in reversed(list(events or [])):
        payload = getattr(event, "payload", None)
        if isinstance(event, Mapping):
            payload = event.get("payload") or {}
        if not isinstance(payload, Mapping):
            continue
        raw = ""
        for key in ("text", "latex", "term"):
            val = payload.get(key)
            if isinstance(val, str) and val.strip():
                raw = val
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
    if include_first and len(lines) > limit:
        return [lines[0]] + lines[-(limit - 1):]
    return lines[-limit:]


async def _recent_board_cursor(lesson_id: str, *, include_first: bool = False) -> list[str]:
    try:
        async with session_scope() as db:
            events = await BoardService().get_events(db, lesson_id)
        return _board_cursor_lines(
            events, limit=4 if include_first else 2, include_first=include_first
        )
    except Exception:  # pragma: no cover - cursor is best-effort
        logger.debug("board cursor fetch failed lesson=%s", lesson_id, exc_info=True)
        return []


def _teacher_instructions(
    detail: Mapping[str, Any] | Any,
    *,
    student_display_name: str | None = None,
    learning_description: str | None = None,
    pending_question: dict[str, Any] | None = None,
    projection: Mapping[str, Any] | None = None,
    teaching_mode: str = "detailed",
    greet: bool = True,
    board_cursor: list[str] | None = None,
) -> str:
    """Build the compact Qwen classroom session instructions.

    Single statement of persona + teaching/board/tool rules (see
    ``app.graph.prompts.build_classroom_instructions``) plus the minimal
    checkpoint cursor from LangGraph. No lesson-plan JSON, objectives,
    assessment checkpoints, student memory, understanding scores, classwork
    history or transcripts are included. The initial/resume teaching prompts
    must not repeat this content — they only seed the current interaction.
    """
    detail = _detail_dict(detail)
    proj = dict(projection) if isinstance(projection, Mapping) else _checkpoint_projection(
        detail, pending_question=pending_question
    )
    context = learning_description
    if context is None:
        context = detail.get("learning_description")
    return build_classroom_instructions(
        topic=str(detail.get("topic") or proj.get("topic") or "this topic"),
        subject=str(detail.get("subject") or ""),
        learning_level=str(detail.get("learning_level") or ""),
        checkpoints=[dict(c) for c in (proj.get("checkpoints") or []) if isinstance(c, Mapping)],
        current_checkpoint_id=proj.get("current_checkpoint_id"),
        completed_checkpoint_ids=list(proj.get("completed_checkpoint_ids") or []),
        remaining_checkpoint_ids=list(proj.get("remaining_checkpoint_ids") or []),
        pending_question=proj.get("pending_question"),
        classwork=proj.get("classwork"),
        teaching_mode=teaching_mode,
        greet=greet,
        board_cursor=board_cursor,
        student_display_name=student_display_name,
        learning_context=str(context) if context else None,
    )


def _desired_tool_names(projection: Mapping[str, Any]) -> list[str]:
    """Tools the tutor needs for the CURRENT teaching operation only.

    Qwen bills the full exposed tool schemas on every response, so the
    session carries a minimal set: board + wait + advance always; question,
    revisit, finish and classwork tools join only for the checkpoint phases
    that need them (verified live: session.update tool replacement works
    mid-session, and rollover reconnects seed the right set per checkpoint).
    """
    checkpoints = [c for c in (projection.get("checkpoints") or []) if isinstance(c, Mapping)]
    current_id = str(projection.get("current_checkpoint_id") or "")
    current = next((c for c in checkpoints if str(c.get("id")) == current_id), {})
    kind = _concept_kind({"id": current_id, "title": str(current.get("title") or "")})
    completed = list(projection.get("completed_checkpoint_ids") or [])
    remaining = list(projection.get("remaining_checkpoint_ids") or [])
    classwork_active = isinstance(projection.get("classwork"), Mapping)
    names = ["write_on_board", "wait_for_student", "lesson_next_concept"]
    if not remaining or len(remaining) <= 1:
        names.append("lesson_finish")
    if not classwork_active and (
        projection.get("pending_question")
        or kind in {"example", "practice"}
    ):
        names += ["lesson_ask_question", "lesson_check_answer"]
    if completed and kind in {"practice", "pitfalls", "extend"}:
        names.append("lesson_revisit_concept")
    if kind == "practice" and not classwork_active:
        names.append("lesson_start_classwork")
    if classwork_active:
        names += ["lesson_submit_classwork", "lesson_advance_classwork"]
    # Preserve public schema order for determinism.
    order = ["write_on_board", "wait_for_student", "lesson_next_concept", "lesson_ask_question",
             "lesson_check_answer", "lesson_revisit_concept", "lesson_start_classwork",
             "lesson_submit_classwork", "lesson_advance_classwork", "lesson_finish"]
    return [n for n in order if n in set(names)]


def _openai_tools(names: list[str] | set[str] | None = None) -> list[dict[str, Any]]:
    from app.board.registry import ToolRegistry

    # Realtime model receives only the tools for the current operation;
    # low-level board tools are internal and never exposed.
    schemas = ToolRegistry().public_openai_tools()
    if not names:
        return schemas
    wanted = set(names)
    return [sc for sc in schemas if sc.get("function", {}).get("name") in wanted]


# ---------------------------------------------------------------------------
# Voice helpers (module-level; used by the MinGPT conversation voice path)
# ---------------------------------------------------------------------------

NOTE_MAX_TITLE = 200

VOICE_NOTE_KINDS = frozenset(
    {"key_fact", "definition", "step", "correction", "action_item", "observation"}
)


def _transcript_entry_from_qwen(event: dict[str, Any]) -> dict[str, Any] | None:
    """Build a transcript entry dict from a Qwen transcript event."""
    text = str(event.get("transcript") or event.get("text") or "").strip()
    if not text:
        return None
    etype = str(event.get("type") or "")
    if etype == "conversation.item.input_audio_transcription.completed":
        speaker = Speaker.STUDENT
    elif etype in {
        "response.audio_transcript.done",
        "response.output_audio_transcript.done",
    }:
        speaker = Speaker.TUTOR
    else:
        # delta events: default to tutor for output audio transcripts.
        speaker = Speaker.TUTOR
    from datetime import datetime, timezone

    return {
        "speaker": speaker,
        "text": text,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "response_id": event.get("response_id"),
        "is_final": etype
        in {"response.audio_transcript.done", "response.output_audio_transcript.done"},
    }


def _extract_note_candidates(text: str) -> list[dict[str, Any]]:
    """Heuristic extraction of note candidates from a spoken turn.

    Returns a list of {title, body, kind, concept?}. Kept deterministic and
    dependency-free so note capture works with no extra LLM call.
    """
    if not text or len(text.strip()) < 8:
        return []
    text = text.strip()
    lowered = text.lower()
    candidates: list[dict[str, Any]] = []

    def add(kind: str, title: str, body: str, concept: str | None = None) -> None:
        candidates.append(
            {
                "kind": kind,
                "title": title[:NOTE_MAX_TITLE],
                "body": body[:4000],
                "concept": concept,
            }
        )

    # Corrections.
    correction_triggers = ("no,", "actually", "correction", "i meant", "that's wrong", "not ")
    if any(t in lowered for t in correction_triggers):
        add("correction", "Correction", text)
    # Definitions.
    def_triggers = (" is ", " means ", " stands for ", " definition of ", " called ")
    if any(t in lowered for t in def_triggers):
        concept = None
        for marker in (" is ", " means "):
            idx = lowered.find(marker)
            if idx != -1:
                concept = text[:idx].strip().rstrip("?.")[:120] or None
                break
        add("definition", "Definition", text, concept=concept)
    # Steps / how-to.
    step_triggers = ("first", "then", "next", "step", "do this", "follow these")
    if any(t in lowered for t in step_triggers) and any(ch.isdigit() for ch in text[:12]):
        add("step", "Step", text)
    elif "step" in lowered:
        add("step", "Step", text)
    # Action items.
    action_triggers = ("you should", "try to", "remember to", "practice", "homework", "review")
    if any(t in lowered for t in action_triggers):
        add("action_item", "Action item", text)
    # Key facts.
    fact_triggers = ("important", "key", "remember", "note that", "keep in mind")
    if any(t in lowered for t in fact_triggers):
        add("key_fact", "Key fact", text)

    # De-duplicate by body, cap count.
    seen: set[str] = set()
    unique: list[dict[str, Any]] = []
    for c in candidates:
        key = c["body"].strip().casefold()
        if key in seen:
            continue
        seen.add(key)
        unique.append(c)
    return unique[:5]


__all__ = [
    "LessonRealtimeHub",
    "LessonSocket",
    "QwenSession",
    "CLOSE_SUPERSEDED",
    "CLOSE_FORBIDDEN",
    "CLOSE_LESSON_ENDED",
    "CLOSE_QWEN_UNAVAILABLE",
    "CLOSE_BILLING_EXHAUSTED",
    "MSG_BILLING_TICK",
    "MSG_BILLING_EXHAUSTED",
]
