"""Segment-engine lesson WebSocket session.

Runs the new teaching architecture on the *existing* authenticated lesson
socket (``/api/v1/ws/lessons/{lesson_id}``), selected by
``TEACHING_ENGINE=segment``.  There is no second transport:

* board content still flows as ``board.event`` envelopes through
  ``BoardService``;
* teaching envelopes are sent as ``{"type": <event_type>, "event": <envelope>}``;
* tutor audio is PCM16 in the existing ``audio.delta`` message, so the Flutter
  playback pipeline is reused;
* student turns are PCM16 binary frames, transcribed locally by Whisper.cpp.

The legacy Qwen realtime hub remains untouched behind the default flag.
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any

from fastapi import WebSocket
from starlette.websockets import WebSocketDisconnect

from app.board.service import BoardService
from app.config import Settings, get_settings
from app.core import errors
from app.core.deps import resolve_student
from app.db.base import utcnow
from app.db.models import Lesson
from app.db.session import session_scope
from app.lessons import service as lessons_service
from app.lessons.board_reads import get_board_snapshot, get_transcript_cursor
from app.payments import live_billing
from app.teaching.transcription import build_transcriber
from app.teaching.contracts import BoardAcknowledgement
from app.teaching.drawing import SvgDrawingService
from app.teaching.events import EventFactory, SCHEMA_VERSION
from app.teaching.orchestrator import (
    LessonSetup,
    OrchestratorConfig,
    OrchestratorDeps,
    SessionOrchestrator,
)
from app.teaching.persistence import (
    load_teaching_session,
    record_provider_usage,
    record_speech_utterance,
    save_teaching_session,
)
from app.teaching.planner import LessonPlanner
from app.teaching.providers import QwenFlashProvider, TeachingModelProvider
from app.teaching.segments import LessonSegmentGenerator
from app.teaching.speech import SpeechChunk, SpeechCoordinator, build_speech_provider
from app.teaching.writing import BlackboardWriteService
from app.teaching.session_board import DatabaseBoardExecutor

logger = logging.getLogger(__name__)

CLOSE_SUPERSEDED = 4001
CLOSE_FORBIDDEN = 4003
CLOSE_LESSON_ENDED = 4004
CLOSE_AI_UNAVAILABLE = 4010
CLOSE_BILLING_EXHAUSTED = 4021

MAX_STUDENT_AUDIO_BYTES = 16000 * 2 * 120  # 120 s PCM16 mono
INPUT_SAMPLE_RATE = 16000


def _detail_dict(detail: Any) -> dict[str, Any]:
    if detail is None:
        return {}
    if isinstance(detail, dict):
        return dict(detail)
    dump = getattr(detail, "model_dump", None)
    return dump(mode="json") if callable(dump) else {}


class SegmentLessonSession:
    """One live segment-based lesson socket."""

    def __init__(self, websocket: WebSocket, lesson_id: str, settings: Settings) -> None:
        self.websocket = websocket
        self.lesson_id = lesson_id
        self.settings = settings
        self.student_id = ""
        self.lease_id = uuid.uuid4().hex
        self.board = BoardService(publisher=self)
        self.orchestrator: SessionOrchestrator | None = None
        self._lesson: Lesson | None = None
        self.closed = False
        self._send_lock = asyncio.Lock()
        self._capturing = False
        self._audio = bytearray()
        self._billing_task: asyncio.Task | None = None
        self._persist_task: asyncio.Task | None = None
        self._start_task: asyncio.Task | None = None
        self._providers: list[tuple[str, str, str, TeachingModelProvider]] = []
        self._speech: SpeechCoordinator | None = None
        self._transcriber: Any | None = None
        self._board_executor: Any | None = None
        self._utterances: dict[str, dict[str, Any]] = {}
        self._connected_at: float | None = None

    # -- transport --------------------------------------------------------
    async def _send(self, payload: dict[str, Any]) -> None:
        if self.closed:
            return
        async with self._send_lock:
            try:
                await self.websocket.send_json(payload)
            except Exception:  # pragma: no cover - socket teardown
                self.closed = True

    async def _close(self, code: int, reason: str = "") -> None:
        if self.closed:
            return
        self.closed = True
        try:
            await self.websocket.close(code=code, reason=reason)
        except Exception:  # pragma: no cover
            pass

    async def _error(self, code: str, message: str, *, retryable: bool = False) -> None:
        await self._send(
            {"type": "error", "code": code, "message": message, "retryable": retryable}
        )

    # -- publishers used by BoardService / orchestrator -------------------
    async def publish_board_event(self, lesson_id: str, event: dict[str, Any]) -> None:
        if event.get("transient") is True:
            await self._send({"type": "drawing.lifecycle", "event": event})
            return
        await self._send({"type": "board.event", "event": event})

    async def publish_teaching_event(self, lesson_id: str, event: dict[str, Any]) -> None:
        event_type = str(event.get("event_type") or "")
        await self._send({"type": event_type, "event": event})
        # Track speech lifecycle for durability (written by the persistence loop).
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        utterance_id = str(payload.get("utterance_id") or "") if payload else ""
        if utterance_id:
            item = self._utterances.setdefault(
                utterance_id,
                {
                    "segment_id": str(event.get("segment_id") or ""),
                    "provider": self._speech.provider.name if self._speech else "grok_tts",
                    "voice": self.settings.grok_tts_voice,
                    "text": "",
                    "status": "pending",
                    "chunk_count": 0,
                    "audio_seconds": 0.0,
                    "error": None,
                },
            )
            if event_type == "speech.started":
                item["status"] = "streaming"
                item["text"] = str(payload.get("text") or "")[:4000]
            elif event_type == "speech.completed":
                item.update(
                    status="completed",
                    chunk_count=int(payload.get("chunks") or 0),
                    audio_seconds=float(payload.get("audio_seconds") or 0.0),
                )
            elif event_type == "speech.cancelled":
                item.update(
                    status="cancelled",
                    chunk_count=int(payload.get("chunks") or 0),
                    audio_seconds=float(payload.get("audio_seconds") or 0.0),
                    error=str(payload.get("message") or payload.get("reason") or "")[:300],
                )
        # Mirror speech lifecycle onto the existing playback message types so
        # the current Flutter audio pipeline needs no new drain semantics.
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        utterance_id = str(payload.get("utterance_id") or "") if payload else ""
        if event_type == "speech.started" and utterance_id:
            await self._send(
                {"type": "teacher.state", "speaking": True, "listening": False, "thinking": False}
            )
        elif event_type == "speech.completed" and utterance_id:
            await self._send({"type": "audio.done", "response_id": utterance_id})
            await self._send(
                {"type": "teacher.state", "speaking": False, "listening": False, "thinking": False}
            )
        elif event_type == "speech.cancelled" and utterance_id:
            await self._send(
                {
                    "type": "audio.truncated",
                    "response_id": utterance_id,
                    "reason": str(payload.get("reason") or "cancelled"),
                }
            )

    async def publish_board_snapshot(self, lesson_id: str, envelope: dict[str, Any]) -> None:
        await self._send({"type": "board.snapshot", "board": envelope})

    async def _send_audio_chunk(self, chunk: SpeechChunk) -> None:
        await self._send({"type": "audio.delta", **chunk.to_audio_delta()})

    async def _flush_playback(self, utterance_id: str) -> None:
        await self._send(
            {"type": "audio.truncated", "response_id": utterance_id, "reason": "interrupted"}
        )

    async def _send_sync_manifest(self, manifest: dict[str, Any]) -> None:
        """Deliver a provider-timestamp board reveal manifest to the client."""
        await self._send({"type": "board.sync", **manifest})

    # -- lifecycle --------------------------------------------------------
    async def run(self, token: str | None) -> None:
        await self.websocket.accept()
        self._connected_at = time.monotonic()
        async with session_scope() as db:
            try:
                student = await resolve_student(db, token)
            except errors.ApiError:
                await self._close(CLOSE_FORBIDDEN, "Authentication failed")
                return
            lesson = await db.get(Lesson, self.lesson_id)
            if lesson is None or lesson.student_id != student.id:
                await self._close(CLOSE_FORBIDDEN, "Lesson not found")
                return
            if lesson.status in {"completed", "abandoned"}:
                await self._close(CLOSE_LESSON_ENDED, "This session has ended")
                return
            self.student_id = student.id
            self._lesson = lesson

        lease = _LEASE.get(self.lesson_id)
        if lease is not None and lease is not self:
            await lease.supersede()
        _LEASE[self.lesson_id] = self

        try:
            await self._start()
            await self._client_loop()
        except WebSocketDisconnect:
            logger.info("segment socket disconnected lesson=%s", self.lesson_id)
        except Exception:
            logger.exception("segment session failed lesson=%s", self.lesson_id)
            await self._error("internal_error", "The lesson session failed", retryable=True)
        finally:
            await self._shutdown()

    async def supersede(self) -> None:
        await self._send(
            {"type": "session.interrupted", "reason": "superseded", "at_sequence": 0}
        )
        await self._close(CLOSE_SUPERSEDED, "Superseded by a newer connection")

    async def _start(self) -> None:
        settings = self.settings
        if not settings.effective_teaching_api_key:
            await self._close(CLOSE_AI_UNAVAILABLE, "AI tutor is not configured")
            return

        async with session_scope() as db:
            lesson = await db.get(Lesson, self.lesson_id)
            if lesson is None:
                await self._close(CLOSE_FORBIDDEN, "Lesson not found")
                return
            billing = await live_billing.begin_live_billing(
                db, self.student_id, self.lesson_id, settings
            )
            board = await get_board_snapshot(db, lesson, include_events=False)
            cursor = await get_transcript_cursor(db, self.lesson_id)
            detail = await lessons_service.build_lesson_detail(db, lesson)
            await db.commit()

        if billing.enabled and not billing.allowed:
            await self._send(
                {
                    "type": "billing.exhausted",
                    "lesson_id": self.lesson_id,
                    "reason": billing.reason,
                    "subscription_status": billing.subscription_status,
                }
            )
            await self._close(CLOSE_BILLING_EXHAUSTED, "Subscription limit reached")
            return
        if billing.enabled:
            self._billing_task = asyncio.create_task(self._billing_loop(billing.credit_seconds))

        await self._send(
            {
                "type": "session.ready",
                "lesson_id": self.lesson_id,
                "student_id": self.student_id,
                "lease_id": self.lease_id,
                "board": _detail_dict(board),
                "transcript_cursor": cursor,
                "lesson": _detail_dict(detail),
                "audio": {
                    "input_sample_rate": INPUT_SAMPLE_RATE,
                    "output_sample_rate": self.settings.grok_tts_sample_rate,
                    "format": "pcm16",
                    "channels": 1,
                    "turn_detection": "manual",
                    "mic_locked": False,
                },
                "teaching": {"engine": "segment", "schema_version": SCHEMA_VERSION},
            }
        )
        self._start_task = asyncio.create_task(self._start_teaching())
        self._persist_task = asyncio.create_task(self._persistence_loop())

    # -- orchestrator construction ---------------------------------------
    def _build_deps(self) -> OrchestratorDeps:
        settings = self.settings
        teaching_provider = QwenFlashProvider(settings, purpose="teaching")
        drawing_provider = QwenFlashProvider(settings, purpose="drawing")
        self._providers = [
            ("qwen", teaching_provider.model, "teaching", teaching_provider),
            ("qwen", drawing_provider.model, "drawing", drawing_provider),
        ]
        speech = SpeechCoordinator(build_speech_provider(settings))
        self._speech = speech
        transcriber = build_transcriber(settings)
        self._transcriber = transcriber
        executor = DatabaseBoardExecutor(
            board=self.board,
            writer=BlackboardWriteService(self.board),
            session_factory=session_scope,
        )
        executor.bind_lesson(self.lesson_id)
        self._board_executor = executor
        return OrchestratorDeps(
            planner=LessonPlanner(QwenFlashProvider(settings, purpose="planning")),
            segment_generator=LessonSegmentGenerator(
                teaching_provider,
                speculative_segments=settings.teaching_speculative_segments,
            ),
            drawing=SvgDrawingService(drawing_provider),
            speech=speech,
            board=executor,
            publisher=self,
            events=EventFactory(),
            transcriber=transcriber,
            config=OrchestratorConfig(
                speculative_segments=settings.teaching_speculative_segments,
            ),
            audio_sink=self._send_audio_chunk,
            interrupt_sink=self._flush_playback,
            sync_sink=self._send_sync_manifest,
        )

    async def _start_teaching(self) -> None:
        try:
            deps = self._build_deps()
            lesson = self._lesson
            if lesson is None:
                return
            setup = LessonSetup(
                topic=lesson.topic,
                learning_level=lesson.learning_level,
                duration_minutes=int(lesson.duration_minutes),
                learning_description=lesson.learning_description,
            )
            snapshot: dict[str, Any] | None = None
            async with session_scope() as db:
                snapshot = await load_teaching_session(db, self.lesson_id)
            orchestrator: SessionOrchestrator
            if snapshot:
                orchestrator = SessionOrchestrator.from_snapshot(snapshot, setup, deps)
                self.orchestrator = orchestrator
                await self._send(
                    {"type": "startup.status", "phase": "recovering", "message": "Resuming lesson…"}
                )
                await orchestrator.recover()
            else:
                orchestrator = SessionOrchestrator(self.lesson_id, setup, deps)
                self.orchestrator = orchestrator
                await self._send(
                    {"type": "startup.status", "phase": "planning", "message": "Preparing lesson…"}
                )
                await orchestrator.start()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("segment teaching failed to start lesson=%s", self.lesson_id)
            await self._error(
                "qwen_unavailable", "The AI tutor could not start", retryable=True
            )
            await self._close(CLOSE_AI_UNAVAILABLE, "AI tutor unavailable")

    # -- client loop ------------------------------------------------------
    async def _client_loop(self) -> None:
        while not self.closed:
            message = await self.websocket.receive()
            if message.get("type") == "websocket.disconnect":
                break
            if message.get("bytes") is not None:
                await self._on_audio(message["bytes"])
                continue
            text = message.get("text")
            if text is None:
                continue
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                await self._error("invalid_arguments", "Message must be JSON")
                continue
            if not isinstance(data, dict):
                await self._error("invalid_arguments", "Message must be a JSON object")
                continue
            await self._handle_message(data)

    async def _handle_message(self, data: dict[str, Any]) -> None:
        message_type = str(data.get("type") or "")
        orchestrator = self.orchestrator

        if message_type == "ping":
            await self._send({"type": "pong", "t": data.get("t")})
        elif message_type == "audio.start":
            if str(data.get("reason") or "answer") not in {"answer", "barge_in", "listen"}:
                await self._error("invalid_arguments", "Unknown audio.start reason")
                return
            self._capturing = True
            self._audio.clear()
            # Only an explicit barge-in (or local VAD-detected speech) may stop
            # the tutor. Passive listening and the answer window keep the tutor
            # speaking; otherwise the client's automatic mic open would cancel
            # every first utterance.
            if data.get("reason") == "barge_in" and orchestrator is not None:
                utterance_id = await orchestrator.cancel_active_speech("barge_in")
                if utterance_id:
                    await self._flush_playback(utterance_id)
            await self._send(
                {"type": "teacher.state", "speaking": False, "listening": True, "thinking": False}
            )
        elif message_type == "audio.stop":
            self._capturing = False
            submitted = bool(data.get("submitted"))
            audio = bytes(self._audio)
            self._audio.clear()
            if orchestrator is None:
                return
            if submitted and audio:
                await orchestrator.interrupt(audio=audio, sample_rate=INPUT_SAMPLE_RATE)
            elif not orchestrator.interruption_stack:
                await orchestrator.resume()
        elif message_type == "session.interrupt":
            if orchestrator is not None:
                utterance_id = await orchestrator.cancel_active_speech("client_interrupt")
                if utterance_id:
                    await self._flush_playback(utterance_id)
        elif message_type == "board.operation.ack":
            await self._handle_board_ack(data)
        elif message_type == "board.backfill":
            await self._handle_backfill(int(data.get("after_sequence") or 0))
        elif message_type == "board.request_snapshot":
            async with session_scope() as db:
                lesson = await db.get(Lesson, self.lesson_id)
                if lesson is not None:
                    envelope = await get_board_snapshot(db, lesson, include_events=True)
                    await self._send({"type": "board.snapshot", "board": _detail_dict(envelope)})
        elif message_type == "board.page_transition_ack":
            logger.info(
                "page transition ack lesson=%s transition=%s sequence=%s",
                self.lesson_id,
                data.get("transition_id"),
                data.get("sequence"),
            )
        elif message_type == "board.layout_context":
            rect = data.get("avatar_rect")
            if self._board_executor is not None:
                self._board_executor.set_exclusion_rect(rect if isinstance(rect, dict) else None)
        elif message_type in {"board.viewport_full", "mic.diag"}:
            # Advisory telemetry only: never clears or mutates the board.
            return
        elif message_type == "teaching.pause":
            if orchestrator is not None:
                await orchestrator.pause(reason=str(data.get("reason") or "student"))
        elif message_type == "teaching.resume":
            if orchestrator is not None and orchestrator.phase.value == "PAUSED":
                await orchestrator.resume_lesson()
        elif message_type == "session.end":
            await self._close(1000, "Lesson ended by client")
        else:
            await self._error("invalid_arguments", f"unknown client message type '{message_type}'")

    async def _on_audio(self, payload: bytes) -> None:
        if not self._capturing:
            return
        if len(self._audio) + len(payload) > MAX_STUDENT_AUDIO_BYTES:
            await self._error("invalid_arguments", "Student audio turn is too long")
            self._capturing = False
            return
        self._audio.extend(payload)

    async def _handle_board_ack(self, data: dict[str, Any]) -> None:
        if self.orchestrator is None:
            return
        try:
            ack = BoardAcknowledgement.model_validate(
                {
                    "operation_id": data.get("operation_id"),
                    "event_id": data.get("event_id"),
                    "sequence": int(data.get("sequence") or 0),
                    "status": data.get("status") or "rendered",
                    "error": data.get("error"),
                }
            )
        except Exception:
            await self._error("invalid_arguments", "Invalid board.operation.ack payload")
            return
        self.orchestrator.handle_board_ack(ack)

    async def _handle_backfill(self, after_sequence: int) -> None:
        async with session_scope() as db:
            events = await lessons_service.get_board_events(
                db, self.lesson_id, after_sequence=after_sequence
            )
        await self._send(
            {
                "type": "board.events",
                "events": [_detail_dict(event) for event in events],
                "from_sequence": after_sequence + 1,
                "to_sequence": after_sequence + len(events),
            }
        )

    # -- billing / persistence -------------------------------------------
    async def _billing_loop(self, credit_seconds: float) -> None:
        wait_seconds = 60.0 if credit_seconds <= 0 else min(60.0, credit_seconds)
        try:
            while not self.closed:
                await asyncio.sleep(wait_seconds)
                async with session_scope() as db:
                    decision = await live_billing.charge_next_minute(
                        db, self.student_id, self.lesson_id, self.settings
                    )
                    await db.commit()
                if not decision.enabled:
                    return
                if not decision.allowed:
                    await self._send(
                        {
                            "type": "billing.exhausted",
                            "lesson_id": self.lesson_id,
                            "reason": decision.reason,
                            "subscription_status": decision.subscription_status,
                        }
                    )
                    await self._close(CLOSE_BILLING_EXHAUSTED, "Subscription limit reached")
                    return
                await self._send(
                    {
                        "type": "billing.tick",
                        "lesson_id": self.lesson_id,
                        "minute_index": decision.minute_index,
                        "billed_minutes": decision.billed_minutes,
                        "subscription_status": decision.subscription_status,
                        "period_minutes_remaining": decision.period_seconds_remaining // 60,
                    }
                )
                wait_seconds = 60.0
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - billing failure closes paid access
            logger.exception("billing loop failed lesson=%s", self.lesson_id)
            await self._close(CLOSE_BILLING_EXHAUSTED, "Billing error")

    async def _persistence_loop(self) -> None:
        try:
            while not self.closed:
                await asyncio.sleep(10.0)
                await self._persist()
        except asyncio.CancelledError:
            raise
        except Exception:  # pragma: no cover - persistence is best effort
            logger.warning("teaching persistence loop failed lesson=%s", self.lesson_id, exc_info=True)

    async def _persist(self) -> None:
        orchestrator = self.orchestrator
        if orchestrator is None:
            return
        snapshot = orchestrator.snapshot()
        async with session_scope() as db:
            await save_teaching_session(db, self.lesson_id, snapshot)
            for provider, model, purpose, instance in self._providers:
                usage = instance.usage
                if usage.requests or usage.failures:
                    usage_snapshot = usage.to_dict()
                    usage.requests = 0
                    usage.failures = 0
                    usage.input_tokens = 0
                    usage.output_tokens = 0
                    await record_provider_usage(
                        db,
                        provider=provider,
                        purpose=purpose,
                        usage=usage_snapshot,
                        student_id=self.student_id,
                        lesson_id=self.lesson_id,
                        model=model,
                    )
            speech = self._speech
            if speech is not None and (speech.chunks_sent or speech.audio_seconds):
                await record_provider_usage(
                    db,
                    provider=speech.provider.name,
                    purpose="speech",
                    usage={
                        "requests": max(1, speech.chunks_sent // 2),
                        "audio_seconds": speech.audio_seconds,
                        "failures": int(getattr(speech.provider, "failures", 0) or 0),
                    },
                    student_id=self.student_id,
                    lesson_id=self.lesson_id,
                )
                speech.chunks_sent = 0
                speech.audio_seconds = 0.0
                if hasattr(speech.provider, "failures"):
                    speech.provider.failures = 0  # type: ignore[attr-defined]
            for utterance_id, item in list(self._utterances.items()):
                await record_speech_utterance(
                    db,
                    lesson_id=self.lesson_id,
                    segment_id=str(item["segment_id"]),
                    utterance_id=utterance_id,
                    text=str(item["text"]),
                    provider=str(item["provider"]),
                    voice=item["voice"],
                    status=str(item["status"]),
                    chunk_count=int(item["chunk_count"]),
                    audio_seconds=float(item["audio_seconds"]),
                    error=item["error"],
                )
                if item["status"] in {"completed", "cancelled"}:
                    self._utterances.pop(utterance_id, None)
            transcriber = self._transcriber
            if transcriber is not None and hasattr(transcriber, "metrics"):
                metrics = transcriber.metrics
                if metrics.requests or metrics.failures:
                    usage = metrics.to_usage()
                    detail = metrics.to_detail()
                    metrics.reset()
                    # Local Whisper has no external API cost: only local
                    # request/audio/failure/latency metrics are recorded.
                    await record_provider_usage(
                        db,
                        provider="whisper_cpp",
                        purpose="asr",
                        usage=usage,
                        student_id=self.student_id,
                        lesson_id=self.lesson_id,
                        model="local",
                        detail=detail,
                    )
            await db.commit()

    async def _shutdown(self) -> None:
        self.closed = True
        if _LEASE.get(self.lesson_id) is self:
            _LEASE.pop(self.lesson_id, None)
        for task in (self._billing_task, self._persist_task):
            if task and not task.done():
                task.cancel()
        try:
            await self._persist()
        except Exception:
            logger.debug("final segment persistence failed", exc_info=True)
        if self._connected_at is not None:
            # Total lesson duration is a lesson-level metric (same column the
            # legacy hub maintains), independent of provider usage rows.
            elapsed = max(0, int(time.monotonic() - self._connected_at))
            try:
                async with session_scope() as db:
                    lesson = await db.get(Lesson, self.lesson_id)
                    if lesson is not None:
                        lesson.live_seconds = int(lesson.live_seconds or 0) + elapsed
                        lesson.last_activity_at = utcnow()
                        await db.commit()
            except Exception:  # pragma: no cover - duration is best effort
                logger.warning("segment lesson duration update failed", exc_info=True)
        if self.orchestrator is not None:
            try:
                await self.orchestrator.close()
            except Exception:
                logger.debug("orchestrator close failed", exc_info=True)
        for task in (self._start_task, self._billing_task, self._persist_task):
            if task and not task.done():
                task.cancel()
        logger.info("segment session closed lesson=%s", self.lesson_id)


#: One active segment-mode socket per lesson (newest wins), mirroring the hub
#: lease semantics without sharing its Qwen-specific state.
_LEASE: dict[str, SegmentLessonSession] = {}


async def run_segment_lesson_socket(
    websocket: WebSocket, lesson_id: str, token: str | None
) -> None:
    """Entry point used by the realtime router when the segment engine is on."""
    settings = get_settings()
    session = SegmentLessonSession(websocket, lesson_id, settings)
    await session.run(token)


__all__ = [
    "CLOSE_AI_UNAVAILABLE",
    "CLOSE_BILLING_EXHAUSTED",
    "CLOSE_FORBIDDEN",
    "CLOSE_LESSON_ENDED",
    "CLOSE_SUPERSEDED",
    "SegmentLessonSession",
    "run_segment_lesson_socket",
]
