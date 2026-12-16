"""REST surface for persisted segment-teaching state (ownership enforced)."""
from __future__ import annotations

import pytest

from app.db.session import session_scope
from app.teaching.contracts import LessonCursor, LessonRoadmap, LessonSegment
from app.teaching.persistence import (
    record_provider_usage,
    save_roadmap,
    save_segment,
    save_teaching_session,
)


def _roadmap() -> LessonRoadmap:
    return LessonRoadmap.model_validate(
        {
            "id": "roadmap_1",
            "lesson_id": "ignored",
            "topic": "Newton's laws",
            "sections": [{"id": "s1", "title": "Inertia"}],
        }
    )


def _segment() -> LessonSegment:
    return LessonSegment.model_validate(
        {
            "id": "seg_1",
            "lesson_id": "ignored",
            "sequence": 1,
            "teaching_goal": "Introduce inertia",
            "speech": {"text": "An object keeps its motion."},
            "board_operations": [],
            "anchors": [],
        }
    )


@pytest.mark.asyncio
async def test_teaching_state_endpoints(client, seeded_student, auth_headers, make_lesson):
    lesson = await make_lesson(seeded_student)
    lesson_id = lesson["id"]
    async with session_scope() as db:
        roadmap_row = await save_roadmap(db, lesson_id, _roadmap())
        await save_segment(db, lesson_id, _segment(), roadmap_id=roadmap_row.id)
        await save_teaching_session(
            db,
            lesson_id,
            {
                "version": 1,
                "phase": "SPEAKING",
                "cursor": LessonCursor(segment_sequence=2).model_dump(),
                "queue": [],
                "interruption_stack": [],
                "completed_operations": ["op_1"],
                "pending_operations": ["op_2"],
                "last_event_sequence": 9,
            },
        )
        await record_provider_usage(
            db,
            provider="qwen",
            purpose="teaching",
            usage={"input_tokens": 100, "output_tokens": 50, "requests": 1},
            lesson_id=lesson_id,
            student_id=seeded_student["id"],
            model="qwen3.7-flash",
        )
        await db.commit()

    headers = auth_headers(seeded_student)
    state = await client.get(f"/api/v1/lessons/{lesson_id}/teaching/state", headers=headers)
    assert state.status_code == 200, state.text
    body = state.json()
    assert body["engine"] == "segment"
    assert body["phase"] == "SPEAKING"
    assert body["cursor"]["segment_sequence"] == 2
    assert body["roadmap"]["sections"][0]["title"] == "Inertia"
    assert body["pending_operations"] == ["op_2"]

    segments = await client.get(f"/api/v1/lessons/{lesson_id}/teaching/segments", headers=headers)
    assert segments.status_code == 200
    assert segments.json()["segments"][0]["segment"]["id"] == "seg_1"

    session = await client.get(f"/api/v1/lessons/{lesson_id}/teaching/session", headers=headers)
    assert session.status_code == 200
    assert session.json()["session"]["queue_length"] == 0

    usage = await client.get(f"/api/v1/lessons/{lesson_id}/teaching/usage", headers=headers)
    assert usage.status_code == 200
    assert usage.json()["providers"]["qwen"]["input_tokens"] == 100


@pytest.mark.asyncio
async def test_teaching_state_is_owner_scoped(
    client, seeded_student, other_student, auth_headers, make_lesson
):
    lesson = await make_lesson(seeded_student)
    response = await client.get(
        f"/api/v1/lessons/{lesson['id']}/teaching/state",
        headers=auth_headers(other_student),
    )
    assert response.status_code in {403, 404}
