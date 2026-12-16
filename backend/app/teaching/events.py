"""Backend-owned teaching event envelope, sequencing and publishing.

Every event that reaches a client carries a **trusted, backend-generated**
``event_id`` and a strictly increasing per-lesson ``sequence``.  Clients may
acknowledge events but never allocate ids or sequence numbers.

The envelope is the single teaching transport contract (CONTRACTS §12); it is
delivered over the existing authenticated lesson WebSocket rather than a
second socket.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol, runtime_checkable

SCHEMA_VERSION = "1.0"
MAX_PAYLOAD_BYTES = 256 * 1024

# -- event types ----------------------------------------------------------
LESSON_PLAN_READY = "lesson.plan.ready"
LESSON_SEGMENT_READY = "lesson.segment.ready"
LESSON_SEGMENT_STARTED = "lesson.segment.started"
LESSON_PAUSED = "lesson.paused"
LESSON_RESUMED = "lesson.resumed"
LESSON_COMPLETED = "lesson.completed"

SPEECH_STARTED = "speech.started"
SPEECH_AUDIO_DELTA = "speech.audio.delta"
SPEECH_COMPLETED = "speech.completed"
SPEECH_CANCELLED = "speech.cancelled"

BOARD_OPERATION_PENDING = "board.operation.pending"
BOARD_WRITE = "board.write"
BOARD_SVG_READY = "board.svg.ready"
BOARD_OPERATION_COMPLETED = "board.operation.completed"
BOARD_OPERATION_FAILED = "board.operation.failed"

STUDENT_TRANSCRIPT = "student.transcript"
TUTOR_INTERRUPTED = "tutor.interrupted"
TUTOR_ANSWER_STARTED = "tutor.answer.started"
TUTOR_RESUMED = "tutor.resumed"

SESSION_RECOVERING = "session.recovering"
SESSION_RESTORED = "session.restored"

TEACHING_EVENT_TYPES: frozenset[str] = frozenset(
    {
        LESSON_PLAN_READY,
        LESSON_SEGMENT_READY,
        LESSON_SEGMENT_STARTED,
        LESSON_PAUSED,
        LESSON_RESUMED,
        LESSON_COMPLETED,
        SPEECH_STARTED,
        SPEECH_AUDIO_DELTA,
        SPEECH_COMPLETED,
        SPEECH_CANCELLED,
        BOARD_OPERATION_PENDING,
        BOARD_WRITE,
        BOARD_SVG_READY,
        BOARD_OPERATION_COMPLETED,
        BOARD_OPERATION_FAILED,
        STUDENT_TRANSCRIPT,
        TUTOR_INTERRUPTED,
        TUTOR_ANSWER_STARTED,
        TUTOR_RESUMED,
        SESSION_RECOVERING,
        SESSION_RESTORED,
    }
)


def _rfc3339(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def _validate_payload(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("teaching event payload must be an object")
    try:
        encoded = json.dumps(payload, ensure_ascii=False, default=str)
    except (TypeError, ValueError) as exc:  # pragma: no cover - defensive
        raise ValueError(f"teaching event payload is not JSON serializable: {exc}") from None
    if len(encoded.encode("utf-8")) > MAX_PAYLOAD_BYTES:
        raise ValueError("teaching event payload is too large")
    return payload


@dataclass(frozen=True)
class TeachingEvent:
    """The versioned teaching event envelope (CONTRACTS §12)."""

    event_id: str
    schema_version: str
    event_type: str
    lesson_id: str
    segment_id: str | None
    operation_id: str | None
    sequence: int
    timestamp: str
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "schema_version": self.schema_version,
            "event_type": self.event_type,
            "lesson_id": self.lesson_id,
            "segment_id": self.segment_id,
            "operation_id": self.operation_id,
            "sequence": self.sequence,
            "timestamp": self.timestamp,
            "payload": dict(self.payload),
        }


@dataclass
class EventSequencer:
    """Per-lesson monotonic sequence allocator.

    Process-local by design (the hub is a singleton per backend process, like
    the existing board sequencer which is persisted in ``lessons``).  On
    recovery the orchestrator calls :meth:`observe` with the last persisted
    sequence so numbering never goes backwards within a lesson.
    """

    _sequences: dict[str, int] = field(default_factory=dict)
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    async def next(self, lesson_id: str) -> int:
        async with self._lock:
            value = int(self._sequences.get(lesson_id, 0)) + 1
            self._sequences[lesson_id] = value
            return value

    def observe(self, lesson_id: str, sequence: int) -> None:
        """Raise the high-water mark after replay/recovery."""
        current = int(self._sequences.get(lesson_id, 0))
        if int(sequence) > current:
            self._sequences[lesson_id] = int(sequence)

    def last(self, lesson_id: str) -> int:
        return int(self._sequences.get(lesson_id, 0))

    def snapshot(self) -> dict[str, int]:
        return dict(self._sequences)

    def restore(self, values: dict[str, int] | None) -> None:
        for lesson_id, sequence in (values or {}).items():
            self.observe(str(lesson_id), int(sequence))


@runtime_checkable
class TeachingEventPublisher(Protocol):
    """Sink for teaching events (implemented by the realtime hub)."""

    async def publish_teaching_event(self, lesson_id: str, event: dict[str, Any]) -> None:
        ...


class EventFactory:
    """Builds trusted envelopes: ids and sequences never come from a model."""

    def __init__(self, sequencer: EventSequencer | None = None) -> None:
        self.sequencer = sequencer or EventSequencer()

    async def make(
        self,
        *,
        event_type: str,
        lesson_id: str,
        payload: dict[str, Any] | None = None,
        segment_id: str | None = None,
        operation_id: str | None = None,
        event_id: str | None = None,
    ) -> TeachingEvent:
        if event_type not in TEACHING_EVENT_TYPES:
            raise ValueError(f"unknown teaching event type {event_type!r}")
        sequence = await self.sequencer.next(lesson_id)
        return TeachingEvent(
            event_id=event_id or f"tev_{uuid.uuid4().hex}",
            schema_version=SCHEMA_VERSION,
            event_type=event_type,
            lesson_id=lesson_id,
            segment_id=segment_id,
            operation_id=operation_id,
            sequence=sequence,
            timestamp=_rfc3339(datetime.now(timezone.utc)),
            payload=_validate_payload(dict(payload or {})),
        )


class InMemoryEventPublisher:
    """Test/development publisher that records envelopes in order."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    async def publish_teaching_event(self, lesson_id: str, event: dict[str, Any]) -> None:
        self.events.append(dict(event))

    def of_type(self, event_type: str) -> list[dict[str, Any]]:
        return [event for event in self.events if event.get("event_type") == event_type]


class FanoutEventPublisher:
    """Publishes to several sinks; one failing sink never drops the others."""

    def __init__(self, *publishers: TeachingEventPublisher) -> None:
        self._publishers = list(publishers)

    async def publish_teaching_event(self, lesson_id: str, event: dict[str, Any]) -> None:
        for publisher in self._publishers:
            try:
                await publisher.publish_teaching_event(lesson_id, event)
            except Exception:  # pragma: no cover - transport teardown
                continue


__all__ = [
    "BOARD_OPERATION_COMPLETED",
    "BOARD_OPERATION_FAILED",
    "BOARD_OPERATION_PENDING",
    "BOARD_SVG_READY",
    "BOARD_WRITE",
    "EventFactory",
    "EventSequencer",
    "FanoutEventPublisher",
    "InMemoryEventPublisher",
    "LESSON_COMPLETED",
    "LESSON_PAUSED",
    "LESSON_PLAN_READY",
    "LESSON_RESUMED",
    "LESSON_SEGMENT_READY",
    "LESSON_SEGMENT_STARTED",
    "MAX_PAYLOAD_BYTES",
    "SCHEMA_VERSION",
    "SESSION_RECOVERING",
    "SESSION_RESTORED",
    "SPEECH_AUDIO_DELTA",
    "SPEECH_CANCELLED",
    "SPEECH_COMPLETED",
    "SPEECH_STARTED",
    "STUDENT_TRANSCRIPT",
    "TEACHING_EVENT_TYPES",
    "TUTOR_ANSWER_STARTED",
    "TUTOR_INTERRUPTED",
    "TUTOR_RESUMED",
    "TeachingEvent",
    "TeachingEventPublisher",
]
