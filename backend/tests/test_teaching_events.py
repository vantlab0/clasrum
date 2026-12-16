"""Teaching event envelope: trusted ids, monotonic sequences, bounded payloads."""
from __future__ import annotations

import pytest

from app.teaching.events import (
    EventFactory,
    EventSequencer,
    InMemoryEventPublisher,
    LESSON_SEGMENT_STARTED,
    MAX_PAYLOAD_BYTES,
    TeachingEvent,
)


@pytest.mark.asyncio
async def test_sequences_are_monotonic_per_lesson():
    factory = EventFactory()
    a = await factory.make(event_type=LESSON_SEGMENT_STARTED, lesson_id="lesson_1")
    b = await factory.make(event_type=LESSON_SEGMENT_STARTED, lesson_id="lesson_1")
    c = await factory.make(event_type=LESSON_SEGMENT_STARTED, lesson_id="lesson_2")
    assert (a.sequence, b.sequence) == (1, 2)
    assert c.sequence == 1
    assert a.event_id.startswith("tev_")
    assert a.event_id != b.event_id


@pytest.mark.asyncio
async def test_recovery_never_moves_sequence_backwards():
    factory = EventFactory()
    await factory.make(event_type=LESSON_SEGMENT_STARTED, lesson_id="lesson_1")
    factory.sequencer.observe("lesson_1", 41)
    event = await factory.make(event_type=LESSON_SEGMENT_STARTED, lesson_id="lesson_1")
    assert event.sequence == 42


@pytest.mark.asyncio
async def test_envelope_shape_is_exact():
    factory = EventFactory()
    event = await factory.make(
        event_type=LESSON_SEGMENT_STARTED,
        lesson_id="lesson_1",
        segment_id="seg_1",
        operation_id="op_1",
        payload={"sequence": 1},
    )
    wire = event.to_dict()
    assert set(wire) == {
        "event_id",
        "schema_version",
        "event_type",
        "lesson_id",
        "segment_id",
        "operation_id",
        "sequence",
        "timestamp",
        "payload",
    }
    assert wire["schema_version"] == "1.0"
    assert wire["timestamp"].endswith("Z")


@pytest.mark.asyncio
async def test_unknown_event_type_rejected():
    factory = EventFactory()
    with pytest.raises(ValueError):
        await factory.make(event_type="board.execute_javascript", lesson_id="lesson_1")


@pytest.mark.asyncio
async def test_oversized_payload_rejected():
    factory = EventFactory()
    with pytest.raises(ValueError, match="too large"):
        await factory.make(
            event_type=LESSON_SEGMENT_STARTED,
            lesson_id="lesson_1",
            payload={"blob": "x" * (MAX_PAYLOAD_BYTES + 10)},
        )


@pytest.mark.asyncio
async def test_publisher_records_in_order():
    factory = EventFactory()
    publisher = InMemoryEventPublisher()
    first = await factory.make(event_type=LESSON_SEGMENT_STARTED, lesson_id="lesson_1")
    second = await factory.make(event_type=LESSON_SEGMENT_STARTED, lesson_id="lesson_1")
    await publisher.publish_teaching_event("lesson_1", first.to_dict())
    await publisher.publish_teaching_event("lesson_1", second.to_dict())
    assert [e["sequence"] for e in publisher.events] == [1, 2]


def test_sequencer_snapshot_roundtrip():
    sequencer = EventSequencer()
    sequencer.observe("lesson_1", 7)
    restored = EventSequencer()
    restored.restore(sequencer.snapshot())
    assert restored.last("lesson_1") == 7


def test_event_is_immutable_value():
    event = TeachingEvent(
        event_id="tev_1",
        schema_version="1.0",
        event_type=LESSON_SEGMENT_STARTED,
        lesson_id="lesson_1",
        segment_id=None,
        operation_id=None,
        sequence=1,
        timestamp="2026-01-01T00:00:00.000Z",
    )
    with pytest.raises(Exception):
        event.sequence = 2  # type: ignore[misc]
