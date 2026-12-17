"""Session Orchestrator: the single authority over lesson progression.

It owns the lesson cursor, the segment queue (with cancellable speculation),
the speech and board pipelines, the interruption stack and the session phase
machine.  Speech and board work run as *independent* asyncio tasks:

* a slow DRAW never delays speech playback;
* a long spoken segment never delays an already-validated illustration;
* interruption cancels speech and stale speculation immediately, while
  completed board objects are never touched.

Phases: PLANNING, SPEAKING, LISTENING, INTERRUPTING, ANSWERING, RESUMING,
PAUSED, COMPLETED, RECOVERING.
"""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Awaitable, Callable

from app.teaching.contracts import (
    BoardAcknowledgement,
    BoardContext,
    DrawOperation,
    DrawingRequest,
    InterruptionFrame,
    LessonCursor,
    LessonRoadmap,
    LessonSegment,
    SegmentBatch,
    SpeechSpec,
    WriteOperation,
)
from app.teaching.drawing import SvgDrawingService, allocate_region, region_size_for_complexity
from app.teaching.errors import (
    DrawingGenerationError,
    SessionStateError,
    SpeechCancelled,
    SpeechProviderError,
    TeachingError,
    WriteValidationError,
)
from app.teaching.events import (
    BOARD_OPERATION_COMPLETED,
    BOARD_OPERATION_FAILED,
    BOARD_OPERATION_PENDING,
    BOARD_SVG_READY,
    BOARD_WRITE,
    LESSON_COMPLETED,
    LESSON_PAUSED,
    LESSON_PLAN_READY,
    LESSON_RESUMED,
    LESSON_SEGMENT_READY,
    LESSON_SEGMENT_STARTED,
    SESSION_RECOVERING,
    SESSION_RESTORED,
    SPEECH_AUDIO_DELTA,
    SPEECH_CANCELLED,
    SPEECH_COMPLETED,
    SPEECH_STARTED,
    STUDENT_TRANSCRIPT,
    TUTOR_ANSWER_STARTED,
    TUTOR_INTERRUPTED,
    TUTOR_RESUMED,
    EventFactory,
    TeachingEventPublisher,
)
from app.teaching.planner import LessonPlanner, RoadmapRequest
from app.teaching.prompts import summarize_segment_for_context
from app.teaching.segments import LessonSegmentGenerator, SegmentContext
from app.teaching.session_board import BoardExecutor
from app.teaching.speech import (
    SpeechChunk,
    SpeechCoordinator,
    SpeechSynthesisRequest,
)
from app.teaching.text_alignment import (
    anchor_phrases_for_operation,
    find_phrase_span,
    phrase_at_fraction,
    tokenize,
)

logger = logging.getLogger(__name__)


class Phase(str, Enum):
    PLANNING = "PLANNING"
    SPEAKING = "SPEAKING"
    LISTENING = "LISTENING"
    INTERRUPTING = "INTERRUPTING"
    ANSWERING = "ANSWERING"
    RESUMING = "RESUMING"
    PAUSED = "PAUSED"
    COMPLETED = "COMPLETED"
    RECOVERING = "RECOVERING"


_ACTIVE_PHASES = {Phase.PLANNING, Phase.SPEAKING, Phase.RESUMING}


@dataclass(frozen=True)
class LessonSetup:
    topic: str
    learning_level: str = "high_school"
    duration_minutes: int = 20
    learning_description: str | None = None
    memory_summary: str | None = None


@dataclass
class OrchestratorConfig:
    speculative_segments: int = 0
    auto_advance: bool = True
    ack_timeout_seconds: float = 15.0
    segments_per_section: int = 2
    max_interruption_depth: int = 8


@dataclass
class OrchestratorDeps:
    planner: LessonPlanner
    segment_generator: LessonSegmentGenerator
    drawing: SvgDrawingService
    speech: SpeechCoordinator
    board: BoardExecutor
    publisher: TeachingEventPublisher
    events: EventFactory
    #: Local student-speech transcriber (Whisper.cpp); never an external ASR API.
    transcriber: Any | None = None
    config: OrchestratorConfig = field(default_factory=OrchestratorConfig)
    #: Optional sink for synthesized chunks (the WS bridge sends audio.delta).
    audio_sink: Callable[[SpeechChunk], Awaitable[None]] | None = None
    #: Optional sink for provider-timestamp reveal manifests (board.sync).
    sync_sink: Callable[[dict[str, Any]], Awaitable[None]] | None = None
    #: Optional hook to flush client playback on interruption.
    interrupt_sink: Callable[[str], Awaitable[None]] | None = None


@dataclass
class SegmentRuntime:
    segment: LessonSegment
    utterance_id: str
    is_answer: bool = False
    speech_task: asyncio.Task | None = None
    monitor: asyncio.Task | None = None
    op_tasks: dict[str, asyncio.Task] = field(default_factory=dict)
    completed_ops: set[str] = field(default_factory=set)
    failed_ops: set[str] = field(default_factory=set)
    board_refs: dict[str, Any] = field(default_factory=dict)
    revealed_ops: set[str] = field(default_factory=set)
    anchor_search_from: dict[str, int] = field(default_factory=dict)
    sample_rate: int = 24000
    speech_duration_seconds: float = 0.0
    speech_finished: bool = False
    cancelled: bool = False
    speech_event: asyncio.Event = field(default_factory=asyncio.Event)
    settled_event: asyncio.Event = field(default_factory=asyncio.Event)

    def required_op_ids(self) -> list[str]:
        return [
            op.operation_id
            for op in self.segment.board_operations
            if op.required and op.operation_id in self.op_tasks
        ]


class SessionOrchestrator:
    """Owns one lesson's segment-based teaching lifecycle."""

    SNAPSHOT_VERSION = 1

    def __init__(
        self,
        lesson_id: str,
        setup: LessonSetup,
        deps: OrchestratorDeps,
    ) -> None:
        self.lesson_id = lesson_id
        self.setup = setup
        self.deps = deps
        self.config = deps.config
        self.phase = Phase.PLANNING
        self.roadmap: LessonRoadmap | None = None
        self.cursor = LessonCursor(roadmap_section_index=0, segment_sequence=1, phase="PLANNING")
        self.interruption_stack: list[InterruptionFrame] = []
        self.last_event_sequence = 0
        self._queue: list[LessonSegment] = []
        self._current: SegmentRuntime | None = None
        self._answer_runtime: SegmentRuntime | None = None
        self._recent: list[dict[str, Any]] = []
        self._segments_in_section = 0
        self._loop_task: asyncio.Task | None = None
        self._answer_task: asyncio.Task | None = None
        self._background_tasks: set[asyncio.Task] = set()
        self._ack_waiters: dict[str, asyncio.Future[BoardAcknowledgement]] = {}
        self._lock = asyncio.Lock()
        self._closed = False
        self._interruption_generation = 0
        self._consecutive_generation_failures = 0
        self._speculation_task: asyncio.Task | None = None
        self._speculation_attempts = 0
        self._speculation_generated = 0
        self._speculation_hits = 0
        self._speculation_invalidations = 0
        self._speculation_discards = 0
        self._speculation_latency_ms = 0.0
        self._generation_latency_ms = 0.0
        self._speculation_input_tokens = 0
        self._speculation_output_tokens = 0
        self._first_audio_latency_ms = 0.0
        self._speech_latency_ms = 0.0
        self._draw_latency_ms = 0.0
        self._fast_answer_latency_ms = 0.0
        self._board_followups = 0
        self._completed_operation_ids: set[str] = set()
        self._pending_operation_ids: set[str] = set()

    # -- public state -----------------------------------------------------
    @property
    def current_segment(self) -> LessonSegment | None:
        return self._current.segment if self._current else None

    @property
    def queued_segments(self) -> list[LessonSegment]:
        return list(self._queue)

    @property
    def completed_operation_ids(self) -> set[str]:
        return set(self._completed_operation_ids)

    @property
    def pending_operation_ids(self) -> set[str]:
        return set(self._pending_operation_ids)

    @property
    def awaiting_ack_operation_ids(self) -> list[str]:
        return [key for key, future in self._ack_waiters.items() if not future.done()]

    def _track(self, task: asyncio.Task) -> asyncio.Task:
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return task

    # -- events -----------------------------------------------------------
    async def _emit(
        self,
        event_type: str,
        *,
        segment_id: str | None = None,
        operation_id: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        event = await self.deps.events.make(
            event_type=event_type,
            lesson_id=self.lesson_id,
            segment_id=segment_id,
            operation_id=operation_id,
            payload=payload,
        )
        data = event.to_dict()
        self.last_event_sequence = int(data["sequence"])
        try:
            await self.deps.publisher.publish_teaching_event(self.lesson_id, data)
        except Exception:  # pragma: no cover - dead socket must not stop teaching
            logger.warning(
                "teaching event publish failed lesson=%s type=%s",
                self.lesson_id,
                event_type,
                exc_info=True,
            )
        return data

    # -- lifecycle --------------------------------------------------------
    async def start(self, *, roadmap: LessonRoadmap | None = None) -> LessonRoadmap:
        if self._closed:
            raise SessionStateError("orchestrator is closed")
        if self._loop_task and not self._loop_task.done():
            raise SessionStateError("lesson is already running")
        self.phase = Phase.PLANNING
        self.cursor = self.cursor.model_copy(update={"phase": "PLANNING"})
        if roadmap is not None:
            self.roadmap = roadmap
        elif self.roadmap is None:
            self.roadmap = await self.deps.planner.generate(
                RoadmapRequest(
                    lesson_id=self.lesson_id,
                    topic=self.setup.topic,
                    learning_level=self.setup.learning_level,
                    duration_minutes=self.setup.duration_minutes,
                    learning_description=self.setup.learning_description,
                    memory_summary=self.setup.memory_summary,
                )
            )
        await self._emit(
            LESSON_PLAN_READY,
            payload={
                "roadmap_id": self.roadmap.id,
                "topic": self.roadmap.topic,
                "sections": [
                    {"id": section.id, "title": section.title} for section in self.roadmap.sections
                ],
            },
        )
        self.phase = Phase.SPEAKING
        self.cursor = self.cursor.model_copy(update={"phase": "SPEAKING"})
        self._start_loop()
        return self.roadmap

    def _start_loop(self) -> None:
        if self._closed:
            return
        if self._loop_task and not self._loop_task.done():
            return
        self._loop_task = self._track(asyncio.create_task(self._teaching_loop()))

    async def _teaching_loop(self) -> None:
        try:
            while not self._closed and self.phase in _ACTIVE_PHASES:
                if self.roadmap is None:
                    return
                if self._section_finished():
                    # Roadmap complete: speculative work past the end is
                    # cancelled rather than taught.
                    self._queue.clear()
                    await self._complete_lesson()
                    return
                try:
                    segment = await self._next_segment()
                except (TeachingError, asyncio.CancelledError) as exc:
                    if isinstance(exc, asyncio.CancelledError):
                        raise
                    self._consecutive_generation_failures += 1
                    logger.warning("lesson.segment_generation_failed lesson=%s error=%s", self.lesson_id, exc)
                    await self._emit(
                        BOARD_OPERATION_FAILED,
                        payload={"stage": "segment_generation", "error": exc.message, "retryable": True},
                    )
                    if self._consecutive_generation_failures >= 3:
                        # Never spin forever on a dead provider: pause with an
                        # explicit, resumable state instead.
                        await self.pause(reason="segment_generation_failed")
                        return
                    await asyncio.sleep(0.05)
                    continue
                if segment is None:
                    await self._complete_lesson()
                    return
                if self._closed or self.phase not in _ACTIVE_PHASES:
                    # An interruption landed while the segment was generating:
                    # never start teaching over the student's answer. The
                    # segment is regenerated from the cursor on resume.
                    return
                runtime = await self._start_segment(segment)
                self._consecutive_generation_failures = 0
                self._current = runtime
                await runtime.settled_event.wait()
                if self._closed or runtime.cancelled:
                    return
                if self.phase is not Phase.SPEAKING:
                    return
                await self._finish_segment(runtime)
        finally:
            logger.debug("teaching loop exited lesson=%s phase=%s", self.lesson_id, self.phase.value)

    def _section_finished(self) -> bool:
        if self.roadmap is None:
            return True
        return (
            self.cursor.roadmap_section_index >= len(self.roadmap.sections) - 1
            and self._segments_in_section >= max(1, self.config.segments_per_section)
        )

    async def _finish_segment(self, runtime: SegmentRuntime) -> None:
        segment = runtime.segment
        self._recent.append(summarize_segment_for_context(segment))
        self._recent = self._recent[-6:]
        self._segments_in_section += 1
        if self.roadmap is not None:
            if (
                self._segments_in_section >= max(1, self.config.segments_per_section)
                and self.cursor.roadmap_section_index < len(self.roadmap.sections) - 1
            ):
                self.cursor = self.cursor.model_copy(
                    update={
                        "roadmap_section_index": self.cursor.roadmap_section_index + 1,
                        "segment_sequence": segment.sequence + 1,
                        "phase": "SPEAKING",
                    }
                )
                self._segments_in_section = 0
            else:
                self.cursor = self.cursor.model_copy(
                    update={"segment_sequence": segment.sequence + 1, "phase": "SPEAKING"}
                )
        self._current = None

    async def _complete_lesson(self) -> None:
        if self.phase is Phase.COMPLETED:
            return
        self.phase = Phase.COMPLETED
        self.cursor = self.cursor.model_copy(update={"phase": "COMPLETED"})
        self._queue.clear()
        if self._speculation_task is not None and not self._speculation_task.done():
            self._speculation_task.cancel()
            self._speculation_invalidations += 1
        await self._emit(
            LESSON_COMPLETED,
            payload={
                "cursor": self.cursor.model_dump(),
                "sections_completed": self.cursor.roadmap_section_index + 1,
            },
        )

    # -- segment acquisition ----------------------------------------------
    async def _segment_context(
        self,
        *,
        student_question: str | None = None,
        speculative_count: int | None = None,
        next_sequence: int | None = None,
    ) -> SegmentContext:
        if self.roadmap is None:
            raise SessionStateError("roadmap is not ready")
        board_summary: list[dict[str, Any]] = []
        try:
            board_summary = await self.deps.board.board_summary()
        except Exception:  # pragma: no cover - board summary is best effort
            logger.debug("board summary failed", exc_info=True)
        return SegmentContext(
            lesson_id=self.lesson_id,
            roadmap=self.roadmap,
            cursor=self.cursor,
            next_sequence=max(1, next_sequence if next_sequence is not None else self.cursor.segment_sequence),
            recent_segments=list(self._recent),
            board_summary=board_summary,
            student_question=student_question,
            speculative_count=(
                self.config.speculative_segments
                if speculative_count is None
                else speculative_count
            ),
        )

    async def _next_segment(self) -> LessonSegment | None:
        async with self._lock:
            while self._queue:
                candidate = self._queue.pop(0)
                context_hash = (
                    await self._segment_context(
                        speculative_count=0, next_sequence=candidate.sequence
                    )
                ).context_hash()
                if self.deps.segment_generator.is_speculation_valid(candidate, context_hash):
                    self._speculation_hits += 1
                    self.cursor = self.cursor.model_copy(
                        update={"segment_sequence": candidate.sequence}
                    )
                    return candidate
                self._speculation_discards += 1
                logger.info(
                    "segment.speculation_invalidated lesson=%s seq=%s",
                    self.lesson_id,
                    candidate.sequence,
                )
            if self._section_finished():
                return None
            if self._speculation_task is not None and not self._speculation_task.done():
                # A segment is needed now; never run two generations for the
                # same slot. Cancel the speculation instead of waiting for it.
                self._speculation_task.cancel()
                self._speculation_invalidations += 1
            context = await self._segment_context()
            started = time.monotonic()
            batch: SegmentBatch = await self.deps.segment_generator.generate(context)
            self._generation_latency_ms += (time.monotonic() - started) * 1000.0
            self._queue.extend(batch.speculative_segments)
            self.cursor = self.cursor.model_copy(
                update={"segment_sequence": batch.segment.sequence}
            )
            return batch.segment

    # -- running one segment ----------------------------------------------
    async def _start_segment(
        self,
        segment: LessonSegment,
        *,
        is_answer: bool = False,
        requires_board_action: bool | None = None,
    ) -> SegmentRuntime:
        runtime = SegmentRuntime(
            segment=segment,
            utterance_id=f"utt_{segment.id}",
            is_answer=is_answer,
        )
        if is_answer:
            await self._emit(
                TUTOR_ANSWER_STARTED,
                segment_id=segment.id,
                payload={
                    "question": self.interruption_stack[-1].question
                    if self.interruption_stack
                    else "",
                    "depth": len(self.interruption_stack),
                    "requires_board_action": requires_board_action,
                    "fast_answer": requires_board_action is not None
                    and not segment.board_operations,
                },
            )
        else:
            await self._emit(
                LESSON_SEGMENT_READY,
                segment_id=segment.id,
                payload={"segment": segment.model_dump(mode="json")},
            )
            await self._emit(
                LESSON_SEGMENT_STARTED,
                segment_id=segment.id,
                payload={
                    "sequence": segment.sequence,
                    "section_index": self.cursor.roadmap_section_index,
                    "operations": [op.operation_id for op in segment.board_operations],
                },
            )
        runtime.speech_task = self._track(asyncio.create_task(self._speak(runtime)))
        for operation in segment.board_operations:
            runtime.op_tasks[operation.operation_id] = self._track(
                asyncio.create_task(self._execute_operation(runtime, operation))
            )
            self._pending_operation_ids.add(operation.operation_id)
        runtime.monitor = self._track(asyncio.create_task(self._monitor(runtime)))
        return runtime

    async def _speak(self, runtime: SegmentRuntime) -> None:
        segment = runtime.segment
        request = SpeechSynthesisRequest(
            text=segment.speech.text,
            lesson_id=self.lesson_id,
            segment_id=segment.id,
            utterance_id=runtime.utterance_id,
            language=segment.speech.language,
            delivery_hints=dict(segment.speech.delivery_hints),
        )
        chunks = 0
        audio_seconds = 0.0
        last_sample_rate = request.sample_rate
        speech_started = time.monotonic()
        logger.info(
            "speech.started lesson=%s segment=%s utterance=%s chars=%d",
            self.lesson_id,
            segment.id,
            runtime.utterance_id,
            len(segment.speech.text),
        )
        try:
            await self._emit(
                SPEECH_STARTED,
                segment_id=segment.id,
                payload={
                    "utterance_id": runtime.utterance_id,
                    "text": segment.speech.text,
                    "language": segment.speech.language,
                },
            )
            async for chunk in self.deps.speech.stream(request):
                if runtime.cancelled or self._closed:
                    break
                chunks += 1
                if chunks == 1:
                    self._first_audio_latency_ms += (time.monotonic() - speech_started) * 1000.0
                last_sample_rate = chunk.sample_rate
                runtime.sample_rate = chunk.sample_rate
                audio_seconds += len(chunk.audio) / 2 / max(1, chunk.sample_rate)
                await self._emit(
                    SPEECH_AUDIO_DELTA,
                    segment_id=segment.id,
                    payload=chunk.to_audio_delta(),
                )
                if self.deps.audio_sink is not None:
                    await self.deps.audio_sink(chunk)
                await self._maybe_emit_reveals(runtime)
            runtime.speech_duration_seconds = audio_seconds
            runtime.speech_finished = True
            await self._maybe_emit_reveals(runtime)
            if not runtime.cancelled:
                await self._emit_fallback_reveals(runtime, audio_seconds)
            if not runtime.cancelled:
                await self._emit(
                    SPEECH_COMPLETED,
                    segment_id=segment.id,
                    payload={
                        "utterance_id": runtime.utterance_id,
                        "chunks": chunks,
                        "sample_rate": last_sample_rate,
                        "audio_seconds": round(audio_seconds, 3),
                    },
                )
        except asyncio.CancelledError:
            if not runtime.cancelled:
                runtime.cancelled = True
            raise
        except SpeechCancelled as exc:
            logger.info(
                "speech.cancelled lesson=%s utterance=%s chunks=%d audio_s=%.2f",
                self.lesson_id,
                runtime.utterance_id,
                chunks,
                audio_seconds,
            )
            await self._emit(
                SPEECH_CANCELLED,
                segment_id=segment.id,
                payload={
                    "utterance_id": runtime.utterance_id,
                    "reason": "cancelled",
                    "message": str(exc),
                    "chunks": chunks,
                    "audio_seconds": round(audio_seconds, 3),
                },
            )
        except SpeechProviderError as exc:
            logger.warning(
                "speech.failed lesson=%s utterance=%s chunks=%d error=%s",
                self.lesson_id,
                runtime.utterance_id,
                chunks,
                exc.message[:300],
            )
            await self._emit(
                SPEECH_CANCELLED,
                segment_id=segment.id,
                payload={
                    "utterance_id": runtime.utterance_id,
                    "reason": "provider_error",
                    "message": exc.message,
                    "retryable": exc.retryable,
                    "chunks": chunks,
                    "audio_seconds": round(audio_seconds, 3),
                },
            )
        finally:
            logger.info(
                "speech.finished lesson=%s utterance=%s chunks=%d audio_s=%.2f "
                "cancelled=%s elapsed_ms=%.0f",
                self.lesson_id,
                runtime.utterance_id,
                chunks,
                audio_seconds,
                runtime.cancelled,
                (time.monotonic() - speech_started) * 1000.0,
            )
            self._speech_latency_ms += (time.monotonic() - speech_started) * 1000.0
            runtime.speech_event.set()

    async def _execute_operation(self, runtime: SegmentRuntime, operation: Any) -> None:
        segment = runtime.segment
        op_id = operation.operation_id
        ref: Any = None
        try:
            if isinstance(operation, DrawOperation):
                region = await self._indicator_region(operation)
                await self._emit(
                    BOARD_OPERATION_PENDING,
                    segment_id=segment.id,
                    operation_id=op_id,
                    payload={
                        "tool": "draw",
                        "concept": operation.concept,
                        "complexity": operation.complexity,
                        "region": region,
                        "message": "Drawing the illustration…",
                    },
                )
                context = await self._board_context()
                if region is not None:
                    try:
                        region = allocate_region(
                            existing_objects=context.existing_objects,
                            available_region=context.available_region,
                            preferred=operation.preferred_region,
                            width=region_size_for_complexity(operation.complexity)[0],
                            height=region_size_for_complexity(operation.complexity)[1],
                        )
                    except DrawingGenerationError:
                        region = None
                request = DrawingRequest(
                    drawing_id=op_id,
                    lesson_id=self.lesson_id,
                    segment_id=segment.id,
                    concept=operation.concept,
                    drawing_instruction=operation.drawing_instruction,
                    visual_style=operation.visual_style,
                    complexity=operation.complexity,
                    labels=list(operation.labels),
                    board_context=context,
                )
                draw_started = time.monotonic()
                result = await self.deps.drawing.generate(request)
                self._draw_latency_ms += (time.monotonic() - draw_started) * 1000.0
                ack_future = self._register_ack(op_id)
                ref = await self.deps.board.draw(result, operation, segment, region)
                self._pending_operation_ids.discard(op_id)
                await self._emit(
                    BOARD_SVG_READY,
                    segment_id=segment.id,
                    operation_id=op_id,
                    payload={
                        **ref.to_dict(),
                        "drawing_id": result.drawing_id,
                        "view_box": result.view_box,
                        "element_count": result.element_count,
                        "content_hash": result.content_hash,
                        "cached": result.cached,
                        "delivery": "board.event",
                    },
                )
            elif isinstance(operation, WriteOperation):
                await self._emit(
                    BOARD_OPERATION_PENDING,
                    segment_id=segment.id,
                    operation_id=op_id,
                    payload={
                        "tool": "write",
                        "content_type": operation.content_type,
                        "anchor_id": operation.trigger.anchor_id,
                    },
                )
                ack_future = self._register_ack(op_id)
                phrase = self._reveal_phrase(segment, operation)
                sync_meta = (
                    {
                        "response_id": runtime.utterance_id,
                        "anchor_phrase": phrase,
                        "synchronization_mode": "provider_timestamps",
                    }
                    if phrase
                    else None
                )
                ref = await self.deps.board.write(operation, segment, sync_meta)
                runtime.board_refs[op_id] = ref
                self._pending_operation_ids.discard(op_id)
                await self._emit(
                    BOARD_WRITE,
                    segment_id=segment.id,
                    operation_id=op_id,
                    payload={
                        **ref.to_dict(),
                        "content_type": operation.content_type,
                    },
                )
                await self._maybe_emit_reveals(runtime)
                if runtime.speech_finished and not runtime.cancelled:
                    await self._emit_fallback_reveals(
                        runtime, runtime.speech_duration_seconds
                    )
            else:  # pragma: no cover - discriminated union guarantees this
                raise WriteValidationError("unsupported board operation")

            acknowledged = await self._wait_for_ack(op_id, ack_future)
            runtime.completed_ops.add(op_id)
            self._completed_operation_ids.add(op_id)
            await self._emit(
                BOARD_OPERATION_COMPLETED,
                segment_id=segment.id,
                operation_id=op_id,
                payload={
                    "acknowledged": acknowledged is not None,
                    "event_id": (
                        acknowledged.event_id if acknowledged is not None else ref.event_id
                    ),
                    "sequence": (
                        acknowledged.sequence if acknowledged is not None else ref.sequence
                    ),
                },
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            runtime.failed_ops.add(op_id)
            self._pending_operation_ids.discard(op_id)
            message = exc.message if isinstance(exc, TeachingError) else str(exc)
            retryable = exc.retryable if isinstance(exc, TeachingError) else True
            code = exc.code if isinstance(exc, TeachingError) else "board_operation_failed"
            logger.warning(
                "board operation failed lesson=%s segment=%s op=%s code=%s error=%s",
                self.lesson_id,
                segment.id,
                op_id,
                code,
                message,
            )
            await self._emit(
                BOARD_OPERATION_FAILED,
                segment_id=segment.id,
                operation_id=op_id,
                payload={"code": code, "error": message, "retryable": retryable},
            )
        finally:
            waiter = self._ack_waiters.pop(op_id, None)
            if waiter is not None and not waiter.done():
                waiter.cancel()

    async def _indicator_region(self, operation: DrawOperation) -> dict[str, float] | None:
        try:
            context = await self._board_context()
            width, height = region_size_for_complexity(operation.complexity)
            return allocate_region(
                existing_objects=context.existing_objects,
                available_region=context.available_region,
                preferred=operation.preferred_region,
                width=width,
                height=height,
            )
        except Exception:
            return None

    async def _board_context(self) -> BoardContext:
        try:
            return await self.deps.board.board_context()
        except Exception:  # pragma: no cover - board context is best effort
            logger.debug("board context unavailable", exc_info=True)
            return BoardContext()

    async def _maybe_emit_reveals(self, runtime: SegmentRuntime) -> None:
        """Emit provider-timestamp reveal manifests for committed WRITE ops.

        Called when a WRITE object commits and whenever speech timing metadata
        arrives.  Only real Grok timings are used; with no timeline, no anchor
        match or an interrupted runtime nothing is emitted and the client keeps
        its deterministic fallback.
        """
        if runtime.cancelled or self._closed or self.deps.sync_sink is None:
            return
        timeline = self.deps.speech.timeline(runtime.utterance_id)
        if timeline is None or not timeline.times:
            return
        for operation in runtime.segment.board_operations:
            if not isinstance(operation, WriteOperation):
                continue
            if operation.operation_id in runtime.revealed_ops:
                continue
            ref = runtime.board_refs.get(operation.operation_id)
            if ref is None:
                continue
            phrase = self._reveal_phrase(runtime.segment, operation)
            if phrase:
                search_from = runtime.anchor_search_from.get(runtime.utterance_id, 0)
                alignment = find_phrase_span(
                    phrase,
                    runtime.segment.speech.text,
                    search_from_char=search_from,
                )
                if alignment is None:
                    continue
                timing = timeline.time_for_span(alignment.char_start, alignment.char_end)
                if timing is None:
                    # The characters are not covered by provider timings yet;
                    # wait for a later update instead of inventing a time.
                    continue
                runtime.anchor_search_from[runtime.utterance_id] = alignment.char_end
                start, end = timing
                rate = max(1, int(runtime.sample_rate))
                duration = timeline.duration or max(
                    (item[1] for item in timeline.times), default=end
                )
                manifest = {
                    "response_id": runtime.utterance_id,
                    "total_words": len(tokenize(runtime.segment.speech.text)),
                    "total_samples": int(round(duration * rate)),
                    "alignment_source": "grok_tts_timestamps",
                    "events": [
                        {
                            "event_id": ref.event_id,
                            "sequence": ref.sequence,
                            "anchor_phrase": phrase,
                            "anchor_type": "phrase",
                            "anchor_word_index": alignment.word_index,
                            "reveal_sample": int(round(start * rate)),
                            "segment_start_sample": int(round(start * rate)),
                            "segment_end_sample": int(round(end * rate)),
                            "synchronization_mode": "provider_timestamps",
                            "confidence": alignment.confidence,
                        }
                    ],
                }
                try:
                    await self.deps.sync_sink(manifest)
                except Exception:  # pragma: no cover - transport teardown
                    logger.warning(
                        "board reveal manifest publish failed lesson=%s op=%s",
                        self.lesson_id,
                        operation.operation_id,
                        exc_info=True,
                    )
                    return
                runtime.revealed_ops.add(operation.operation_id)

    def _reveal_phrase(self, segment: LessonSegment, operation: WriteOperation) -> str | None:
        """Anchor for a WRITE: model anchor first, else a phrase from speech.

        The fallback is taken verbatim from the spoken text so it can always be
        timed against the utterance; it never invents words the tutor won't say.
        """
        phrases = anchor_phrases_for_operation(segment, operation.operation_id)
        if phrases:
            return phrases[0]
        writes = [
            op for op in segment.board_operations if isinstance(op, WriteOperation)
        ]
        try:
            index = next(
                i for i, op in enumerate(writes) if op.operation_id == operation.operation_id
            )
        except StopIteration:
            index = 0
        return phrase_at_fraction(
            segment.speech.text, (index + 0.5) / max(1, len(writes))
        )

    async def _emit_fallback_reveals(
        self, runtime: SegmentRuntime, duration_seconds: float
    ) -> None:
        """Deterministic reveal for writes that provider timings did not cover.

        Uses the real utterance duration and the word position of the phrase in
        the spoken text. Clearly labelled ``sequential_fallback`` / low
        confidence -- never presented as provider timing.
        """
        if (
            runtime.cancelled
            or self._closed
            or self.deps.sync_sink is None
            or duration_seconds <= 0
        ):
            return
        text = runtime.segment.speech.text
        words = tokenize(text)
        if not words:
            return
        rate = max(1, int(runtime.sample_rate))
        total_samples = int(round(duration_seconds * rate))
        for operation in runtime.segment.board_operations:
            if not isinstance(operation, WriteOperation):
                continue
            if operation.operation_id in runtime.revealed_ops:
                continue
            ref = runtime.board_refs.get(operation.operation_id)
            if ref is None:
                continue
            phrase = self._reveal_phrase(runtime.segment, operation)
            if not phrase:
                continue
            alignment = find_phrase_span(phrase, text)
            if alignment is None:
                continue
            sample = int(round(total_samples * alignment.word_index / len(words)))
            manifest = {
                "response_id": runtime.utterance_id,
                "total_words": len(words),
                "total_samples": total_samples,
                "alignment_source": "deterministic_fallback",
                "events": [
                    {
                        "event_id": ref.event_id,
                        "sequence": ref.sequence,
                        "anchor_phrase": phrase,
                        "anchor_type": "phrase",
                        "anchor_word_index": alignment.word_index,
                        "reveal_sample": sample,
                        "segment_start_sample": sample,
                        "segment_end_sample": min(total_samples, sample),
                        "synchronization_mode": "sequential_fallback",
                        "confidence": "low",
                    }
                ],
            }
            try:
                await self.deps.sync_sink(manifest)
            except Exception:  # pragma: no cover - transport teardown
                logger.warning(
                    "fallback reveal publish failed lesson=%s op=%s",
                    self.lesson_id,
                    operation.operation_id,
                    exc_info=True,
                )
                return
            runtime.revealed_ops.add(operation.operation_id)

    async def _monitor(self, runtime: SegmentRuntime) -> None:
        policy = runtime.segment.completion_policy
        try:
            if policy in {"speech_and_required_board_ops", "speech_only"}:
                await runtime.speech_event.wait()
                self._schedule_speculation(runtime)
            if policy in {"speech_and_required_board_ops", "board_ops_only"}:
                required = [
                    runtime.op_tasks[op_id]
                    for op_id in runtime.required_op_ids()
                    if op_id in runtime.op_tasks
                ]
                if required:
                    await asyncio.gather(*required, return_exceptions=True)
        finally:
            runtime.settled_event.set()

    def _schedule_speculation(self, runtime: SegmentRuntime) -> None:
        """Speculate one future segment only while board ops are still busy.

        Speech is already done, so this can never delay the current teaching
        utterance; if the board work finished first there is no idle window and
        speculation is skipped entirely.
        """
        if self._closed or self.config.speculative_segments <= 0 or self._queue:
            return
        if self._speculation_task is not None and not self._speculation_task.done():
            return
        pending = [
            op_id for op_id in runtime.required_op_ids() if not runtime.op_tasks[op_id].done()
        ]
        if not pending:
            return
        self._speculation_task = self._track(
            asyncio.create_task(self._maybe_speculate(runtime))
        )

    async def _maybe_speculate(self, runtime: SegmentRuntime) -> None:
        target_sequence = runtime.segment.sequence + 1
        generation = self._interruption_generation
        started = time.monotonic()
        self._speculation_attempts += 1
        provider = getattr(self.deps.segment_generator, "provider", None)
        usage = getattr(provider, "usage", None)
        before_input = int(getattr(usage, "input_tokens", 0) or 0)
        before_output = int(getattr(usage, "output_tokens", 0) or 0)
        try:
            context = await self._segment_context(
                speculative_count=0, next_sequence=target_sequence
            )
            batch = await self.deps.segment_generator.generate(context)
        except (TeachingError, asyncio.CancelledError) as exc:
            self._speculation_latency_ms += (time.monotonic() - started) * 1000.0
            if isinstance(exc, asyncio.CancelledError):
                raise
            return
        finally:
            if usage is not None:
                self._speculation_input_tokens += max(
                    0, int(usage.input_tokens) - before_input
                )
                self._speculation_output_tokens += max(
                    0, int(usage.output_tokens) - before_output
                )
        self._speculation_latency_ms += (time.monotonic() - started) * 1000.0
        candidate = batch.segment.model_copy(update={"speculative": True})
        current_hash = (
            await self._segment_context(speculative_count=0, next_sequence=target_sequence)
        ).context_hash()
        stale = (
            self._closed
            or generation != self._interruption_generation
            or self.phase is not Phase.SPEAKING
            or candidate.context_hash != current_hash
            or bool(self._queue)
            or self.cursor.segment_sequence >= target_sequence
        )
        if stale:
            self._speculation_discards += 1
            logger.info(
                "segment.speculation_discarded lesson=%s seq=%s",
                self.lesson_id,
                target_sequence,
            )
            return
        self._queue.append(candidate)
        self._speculation_generated += 1
        logger.info(
            "segment.speculation_ready lesson=%s seq=%s latency_ms=%.0f",
            self.lesson_id,
            target_sequence,
            (time.monotonic() - started) * 1000.0,
        )

    # -- acknowledgements -------------------------------------------------
    def _register_ack(self, operation_id: str) -> asyncio.Future[BoardAcknowledgement]:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[BoardAcknowledgement] = loop.create_future()
        self._ack_waiters[operation_id] = future
        return future

    async def _wait_for_ack(
        self,
        operation_id: str,
        future: asyncio.Future[BoardAcknowledgement],
        *,
        timeout: float | None = None,
    ) -> BoardAcknowledgement | None:
        limit = float(timeout if timeout is not None else self.config.ack_timeout_seconds)
        if limit <= 0:
            return None
        try:
            return await asyncio.wait_for(asyncio.shield(future), timeout=limit)
        except asyncio.TimeoutError:
            logger.info(
                "board ack timeout lesson=%s op=%s (rendering is still assumed delivered)",
                self.lesson_id,
                operation_id,
            )
            return None
        except asyncio.CancelledError:
            raise
        finally:
            self._ack_waiters.pop(operation_id, None)

    def handle_board_ack(self, ack: BoardAcknowledgement) -> bool:
        """Resolve a waiting operation; late/duplicate acks are harmless."""
        future = self._ack_waiters.get(ack.operation_id)
        if future is None or future.done():
            logger.info(
                "board ack without waiter lesson=%s op=%s seq=%s",
                self.lesson_id,
                ack.operation_id,
                ack.sequence,
            )
            return False
        future.set_result(ack)
        return True

    # -- interruption -----------------------------------------------------
    async def _cancel_active(self, reason: str) -> str:
        """Cancel the active utterance (answer first, else lesson segment)."""
        active = (
            self._answer_runtime
            if self._answer_runtime is not None
            and not self._answer_runtime.settled_event.is_set()
            else self._current
        )
        utterance_id = active.utterance_id if active else ""
        if active is not None:
            active.cancelled = True
            self.deps.speech.cancel(utterance_id)
            await self._emit(
                SPEECH_CANCELLED,
                segment_id=active.segment.id,
                payload={"utterance_id": utterance_id, "reason": reason},
            )
            if active.speech_task and not active.speech_task.done():
                active.speech_task.cancel()
            if active.monitor and not active.monitor.done():
                active.monitor.cancel()
            active.settled_event.set()
        return utterance_id

    async def cancel_active_speech(self, reason: str = "barge_in") -> str | None:
        """Immediate barge-in stop: silence the tutor but keep the stack intact.

        Called as soon as the student starts speaking; the question itself is
        submitted later (after local transcription) through :meth:`interrupt`.
        """
        utterance_id = await self._cancel_active(reason)
        self._queue.clear()
        self.phase = Phase.LISTENING
        self.cursor = self.cursor.model_copy(update={"phase": "LISTENING"})
        return utterance_id or None

    async def interrupt(
        self,
        *,
        question: str | None = None,
        audio: bytes | None = None,
        sample_rate: int = 16000,
    ) -> InterruptionFrame:
        """Stop the tutor immediately and start answering the student.

        Nested interruptions are supported: the previous question and lesson
        cursor stay on the persisted stack until explicitly resumed.
        """
        depth = len(self.interruption_stack) + 1
        if depth > self.config.max_interruption_depth:
            raise SessionStateError("interruption stack limit reached")
        frame_cursor = self.cursor.model_copy(update={"phase": "INTERRUPTING"})
        self._interruption_generation += 1
        self.phase = Phase.INTERRUPTING

        utterance_id = await self._cancel_active("interrupted")
        if self.deps.interrupt_sink is not None and utterance_id:
            try:
                await self.deps.interrupt_sink(utterance_id)
            except Exception:  # pragma: no cover - transport teardown
                logger.debug("interrupt sink failed", exc_info=True)

        # Speculative and queued work is stale now; completed board objects
        # and already-running DRAW tasks are deliberately preserved.
        self._queue.clear()
        if self._speculation_task is not None and not self._speculation_task.done():
            self._speculation_task.cancel()
            self._speculation_invalidations += 1

        resolved_question = (question or "").strip()
        if audio and self.deps.transcriber is not None:
            from app.teaching.transcription import TranscriptionRequest

            try:
                transcript = await self.deps.transcriber.transcribe(
                    TranscriptionRequest(
                        audio=audio,
                        sample_rate=sample_rate,
                        lesson_id=self.lesson_id,
                        prompt="A student interrupting a live lesson with a question.",
                    )
                )
                resolved_question = transcript.text.strip() or resolved_question
                await self._emit(
                    STUDENT_TRANSCRIPT,
                    payload={
                        "text": transcript.text,
                        "turn_id": transcript.turn_id,
                        "provider": transcript.provider,
                        "is_final": True,
                    },
                )
            except TeachingError as exc:
                logger.warning(
                    "student transcription failed lesson=%s error=%s",
                    self.lesson_id,
                    exc.message,
                )
        if not resolved_question:
            resolved_question = "(student interrupted without a transcript)"

        frame = InterruptionFrame(
            id=f"int_{uuid.uuid4().hex[:24]}",
            lesson_id=self.lesson_id,
            depth=depth,
            question=resolved_question[:2000],
            cursor=frame_cursor,
            resumed=False,
        )
        self.interruption_stack.append(frame)
        await self._emit(
            TUTOR_INTERRUPTED,
            payload={
                "depth": depth,
                "question": frame.question,
                "cursor": frame_cursor.model_dump(),
                "utterance_id": utterance_id,
            },
        )
        self._answer_task = self._track(asyncio.create_task(self._answer(frame)))
        return frame

    async def _answer(self, frame: InterruptionFrame) -> None:
        """Fast spoken reply first, then optional board follow-up.

        The audio answer is generated by a small speech-only model call and
        streamed to TTS immediately. Board work (WRITE/DRAW) is requested only
        when the answer is tagged ``requires_board_action``, and it runs as a
        separate segment afterwards so it can never delay the voice.
        """
        generation = self._interruption_generation
        runtime: SegmentRuntime | None = None
        try:
            self.phase = Phase.ANSWERING
            context = await self._segment_context(
                student_question=frame.question,
                speculative_count=0,
                next_sequence=max(1, self.cursor.segment_sequence),
            )
            started = time.monotonic()
            spoken = await self.deps.segment_generator.generate_spoken_answer(context)
            self._fast_answer_latency_ms += (time.monotonic() - started) * 1000.0
            fast_segment = self._fast_answer_segment(spoken)
            runtime = await self._start_segment(
                fast_segment,
                is_answer=True,
                requires_board_action=spoken.requires_board_action,
            )
            self._answer_runtime = runtime
            await runtime.settled_event.wait()
            if self._closed:
                return
            if generation != self._interruption_generation:
                # A nested interruption superseded this answer; the newer
                # answer owns the resume path.  The question stays on the stack.
                return
            if spoken.requires_board_action:
                self._board_followups += 1
                board_context = await self._segment_context(
                    student_question=(
                        f"{frame.question}\n\nBoard request: {spoken.board_request or ''}"
                    ).strip(),
                    speculative_count=0,
                    next_sequence=max(1, self.cursor.segment_sequence),
                )
                batch = await self.deps.segment_generator.generate(board_context)
                runtime = await self._start_segment(
                    batch.segment, is_answer=True, requires_board_action=True
                )
                self._answer_runtime = runtime
                await runtime.settled_event.wait()
                if self._closed or generation != self._interruption_generation:
                    return
            await self.resume()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # answer failure must resume, never wedge
            logger.warning("student answer failed lesson=%s error=%s", self.lesson_id, exc)
            await self._emit(
                TUTOR_RESUMED,
                payload={
                    "depth": frame.depth,
                    "cursor": self.cursor.model_dump(),
                    "error": str(exc)[:300],
                },
            )
            if self.interruption_stack:
                await self.resume()
        finally:
            if runtime is not None and self._answer_runtime is runtime:
                self._answer_runtime = None

    def _fast_answer_segment(self, spoken: Any) -> LessonSegment:
        """Speech-only synthetic segment: no board ops, no completion wait."""
        return LessonSegment(
            id=f"seg_fast_{uuid.uuid4().hex[:20]}",
            lesson_id=self.lesson_id,
            sequence=max(1, self.cursor.segment_sequence),
            teaching_goal=str(spoken.answer)[:120],
            speech=SpeechSpec(text=str(spoken.answer), language="en"),
            board_operations=[],
            anchors=[],
            completion_policy="speech_only",
            speculative=False,
        )

    async def resume(self) -> None:
        """Pop one interruption frame and resume the outer question or lesson."""
        if not self.interruption_stack:
            self.phase = Phase.SPEAKING
            self.cursor = self.cursor.model_copy(update={"phase": "SPEAKING"})
            self._start_loop()
            return
        frame = self.interruption_stack.pop()
        self.cursor = frame.cursor
        await self._emit(
            TUTOR_RESUMED,
            payload={
                "depth": frame.depth,
                "question": frame.question,
                "cursor": frame.cursor.model_dump(),
                "remaining_depth": len(self.interruption_stack),
            },
        )
        if self.interruption_stack:
            # Continue the outer question with the nested answer in context.
            parent = self.interruption_stack[-1]
            self._answer_task = self._track(asyncio.create_task(self._answer(parent)))
            return
        self.phase = Phase.SPEAKING
        self.cursor = self.cursor.model_copy(update={"phase": "SPEAKING"})
        # The interrupted segment is regenerated from the saved cursor; its
        # completed board objects remain untouched.
        loop_task = self._loop_task
        if loop_task is not None and not loop_task.done():
            try:
                await asyncio.wait_for(asyncio.shield(loop_task), timeout=2.0)
            except asyncio.TimeoutError:
                loop_task.cancel()
                await asyncio.gather(loop_task, return_exceptions=True)
                self._loop_task = None
            except asyncio.CancelledError:
                self._loop_task = None
        self._start_loop()

    # -- pause / close ----------------------------------------------------
    async def pause(self, reason: str = "student") -> None:
        if self.phase in {Phase.COMPLETED, Phase.PAUSED}:
            return
        self.phase = Phase.PAUSED
        self.cursor = self.cursor.model_copy(update={"phase": "PAUSED"})
        await self._cancel_active("paused")
        await self._emit(LESSON_PAUSED, payload={"reason": reason, "cursor": self.cursor.model_dump()})

    async def resume_lesson(self) -> None:
        if self.phase is not Phase.PAUSED:
            raise SessionStateError("lesson is not paused")
        self.phase = Phase.SPEAKING
        self.cursor = self.cursor.model_copy(update={"phase": "SPEAKING"})
        await self._emit(LESSON_RESUMED, payload={"cursor": self.cursor.model_dump()})
        self._start_loop()

    async def close(self) -> None:
        self._closed = True
        tasks: list[asyncio.Task] = []
        for task in (self._loop_task, self._answer_task):
            if task and not task.done():
                tasks.append(task)
        for runtime in (self._current, self._answer_runtime):
            if runtime is None:
                continue
            for task in [runtime.speech_task, runtime.monitor, *runtime.op_tasks.values()]:
                if task and not task.done():
                    tasks.append(task)
        tasks.extend(task for task in self._background_tasks if not task.done())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._background_tasks.clear()

    async def run_until_idle(self, timeout: float | None = 30.0) -> None:
        """Await all in-flight work (tests / graceful shutdown)."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout if timeout is not None else None
        while True:
            tasks: list[asyncio.Task] = []
            for task in (self._loop_task, self._answer_task):
                if task and not task.done():
                    tasks.append(task)
            tasks.extend(task for task in list(self._background_tasks) if not task.done())
            if not tasks:
                return
            remaining = None if deadline is None else max(0.0, deadline - loop.time())
            if remaining == 0.0:
                raise asyncio.TimeoutError
            await asyncio.wait_for(
                asyncio.gather(
                    *[asyncio.shield(task) for task in tasks], return_exceptions=True
                ),
                timeout=remaining,
            )

    # -- snapshots / recovery --------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        return {
            "version": self.SNAPSHOT_VERSION,
            "lesson_id": self.lesson_id,
            "phase": self.phase.value,
            "cursor": self.cursor.model_dump(),
            "roadmap": self.roadmap.model_dump() if self.roadmap else None,
            "queue": [segment.model_dump() for segment in self._queue],
            "interruption_stack": [frame.model_dump() for frame in self.interruption_stack],
            "recent_segments": list(self._recent),
            "segments_in_section": self._segments_in_section,
            "completed_operations": sorted(self._completed_operation_ids),
            "pending_operations": sorted(self._pending_operation_ids),
            "generation_metrics": self.generation_metrics(),
            "last_event_sequence": self.last_event_sequence,
        }

    def generation_metrics(self) -> dict[str, int | float]:
        """Cost instrumentation: generation + speculation efficiency."""
        metrics: dict[str, int | float] = dict(
            self.deps.segment_generator.metrics.to_dict()
        )
        metrics.update(
            {
                "speculation_attempts": self._speculation_attempts,
                "speculation_generated": self._speculation_generated,
                "speculation_hits": self._speculation_hits,
                "speculation_invalidations": self._speculation_invalidations,
                "speculation_discards": self._speculation_discards,
                "speculation_latency_ms": round(self._speculation_latency_ms, 1),
                "generation_latency_ms": round(self._generation_latency_ms, 1),
                "speculation_input_tokens": self._speculation_input_tokens,
                "speculation_output_tokens": self._speculation_output_tokens,
                "first_audio_latency_ms": round(self._first_audio_latency_ms, 1),
                "speech_latency_ms": round(self._speech_latency_ms, 1),
                "draw_latency_ms": round(self._draw_latency_ms, 1),
                "fast_answer_latency_ms": round(self._fast_answer_latency_ms, 1),
                "board_followups": self._board_followups,
                # Backwards-compatible names used by earlier reports.
                "speculative_used": self._speculation_hits,
                "speculative_discarded": self._speculation_discards,
            }
        )
        return metrics

    @classmethod
    def from_snapshot(
        cls,
        snapshot: dict[str, Any],
        setup: LessonSetup,
        deps: OrchestratorDeps,
    ) -> "SessionOrchestrator":
        if int(snapshot.get("version") or 0) != cls.SNAPSHOT_VERSION:
            raise SessionStateError("unsupported orchestrator snapshot version")
        lesson_id = str(snapshot.get("lesson_id") or "")
        if not lesson_id:
            raise SessionStateError("snapshot is missing lesson_id")
        instance = cls(lesson_id, setup, deps)
        roadmap = snapshot.get("roadmap")
        instance.roadmap = LessonRoadmap.model_validate(roadmap) if roadmap else None
        instance.cursor = LessonCursor.model_validate(snapshot.get("cursor") or {})
        instance._queue = [
            LessonSegment.model_validate(item) for item in snapshot.get("queue") or []
        ]
        instance.interruption_stack = [
            InterruptionFrame.model_validate(item)
            for item in snapshot.get("interruption_stack") or []
        ]
        instance._recent = list(snapshot.get("recent_segments") or [])[-6:]
        instance._segments_in_section = int(snapshot.get("segments_in_section") or 0)
        instance._completed_operation_ids = set(snapshot.get("completed_operations") or [])
        instance._pending_operation_ids = set(snapshot.get("pending_operations") or [])
        generation = snapshot.get("generation_metrics") or {}
        instance._speculation_hits = int(generation.get("speculative_used") or 0)
        instance._speculation_discards = int(generation.get("speculative_discarded") or 0)
        instance._speculation_attempts = int(generation.get("speculation_attempts") or 0)
        instance._speculation_generated = int(generation.get("speculation_generated") or 0)
        instance._speculation_invalidations = int(
            generation.get("speculation_invalidations") or 0
        )
        instance._speculation_latency_ms = float(
            generation.get("speculation_latency_ms") or 0.0
        )
        instance._generation_latency_ms = float(
            generation.get("generation_latency_ms") or 0.0
        )
        instance._speculation_input_tokens = int(
            generation.get("speculation_input_tokens") or 0
        )
        instance._speculation_output_tokens = int(
            generation.get("speculation_output_tokens") or 0
        )
        instance._first_audio_latency_ms = float(
            generation.get("first_audio_latency_ms") or 0.0
        )
        instance._speech_latency_ms = float(generation.get("speech_latency_ms") or 0.0)
        instance._draw_latency_ms = float(generation.get("draw_latency_ms") or 0.0)
        instance._fast_answer_latency_ms = float(
            generation.get("fast_answer_latency_ms") or 0.0
        )
        instance._board_followups = int(generation.get("board_followups") or 0)
        instance.last_event_sequence = int(snapshot.get("last_event_sequence") or 0)
        instance.deps.events.sequencer.observe(lesson_id, instance.last_event_sequence)
        raw_phase = str(snapshot.get("phase") or "PAUSED")
        instance.phase = Phase(raw_phase) if raw_phase in Phase._value2member_map_ else Phase.PAUSED
        return instance

    async def recover(self) -> None:
        """Emit recovery events and continue from the persisted cursor."""
        self.phase = Phase.RECOVERING
        await self._emit(
            SESSION_RECOVERING,
            payload={
                "cursor": self.cursor.model_dump(),
                "queue_length": len(self._queue),
                "interruption_depth": len(self.interruption_stack),
                "last_event_sequence": self.last_event_sequence,
            },
        )
        self.phase = Phase.SPEAKING
        self.cursor = self.cursor.model_copy(update={"phase": "SPEAKING"})
        await self._emit(
            SESSION_RESTORED,
            payload={
                "cursor": self.cursor.model_dump(),
                "roadmap_id": self.roadmap.id if self.roadmap else None,
                "queue_length": len(self._queue),
            },
        )
        if self.interruption_stack:
            # An interruption was open when the process stopped: continue
            # answering the most recent question instead of silently dropping it.
            self.phase = Phase.ANSWERING
            parent = self.interruption_stack[-1]
            self._answer_task = self._track(asyncio.create_task(self._answer(parent)))
            return
        self._start_loop()


__all__ = [
    "LessonSetup",
    "OrchestratorConfig",
    "OrchestratorDeps",
    "Phase",
    "SegmentRuntime",
    "SessionOrchestrator",
]
