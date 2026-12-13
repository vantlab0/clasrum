"""Per-lesson Qwen token usage + live-seconds capture and display fields.

Covers: the tolerant ``response.done`` usage parser, exactly-once counting
per response id with incremental DB flush, the list DTO fields (per-lesson
and root totals), and actual (not planned) elapsed time at lesson end.
"""
from __future__ import annotations

import time
import types
from datetime import timedelta

from sqlalchemy import select

from app.db.base import utcnow
from app.db.models import Lesson
from app.db.session import session_scope
from app.realtime.hub import LessonRealtimeHub, _usage_from_response_done


def _done(response_id: str, input_tokens: int, output_tokens: int) -> dict:
    return {
        "type": "response.done",
        "response": {
            "id": response_id,
            "status": "completed",
            "usage": {
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "total_tokens": input_tokens + output_tokens,
                "input_tokens_details": {"text_tokens": input_tokens // 2, "audio_tokens": input_tokens // 2},
                "output_tokens_details": {"text_tokens": 10, "audio_tokens": output_tokens - 10},
            },
        },
    }


# ---------------------------------------------------------------------------
# parser
# ---------------------------------------------------------------------------


def test_usage_parser_standard_shape():
    assert _usage_from_response_done(_done("r1", 524, 43)) == (524, 43)


def test_usage_parser_tolerates_missing_and_top_level():
    assert _usage_from_response_done({"type": "response.done", "response": {"id": "x"}}) == (0, 0)
    assert _usage_from_response_done({"usage": {"input_tokens": 7, "output_tokens": 3}}) == (7, 3)
    assert _usage_from_response_done({"response": {"usage": {"total_tokens": 99}}}) == (99, 0)
    assert _usage_from_response_done({"response": {"usage": {"input_tokens": 40, "total_tokens": 55}}}) == (40, 15)
    assert _usage_from_response_done("not-a-dict") == (0, 0)
    assert _usage_from_response_done({"response": {"usage": {"input_tokens": True, "output_tokens": -5}}}) == (0, 0)


# ---------------------------------------------------------------------------
# hub counting + flush
# ---------------------------------------------------------------------------


async def _set_lesson_stats(lesson_id: str, **values) -> None:
    async with session_scope() as db:
        lesson = await db.get(Lesson, lesson_id)
        for key, value in values.items():
            setattr(lesson, key, value)
        await db.flush()


async def _read_lesson(lesson_id: str) -> Lesson:
    async with session_scope() as db:
        return (await db.execute(select(Lesson).where(Lesson.id == lesson_id))).scalar_one()


async def test_hub_counts_usage_once_and_flushes(make_lesson, seeded_student):
    lesson = await make_lesson(seeded_student)
    hub = LessonRealtimeHub()
    socket = types.SimpleNamespace(
        voice_mode=False,
        lesson_id=lesson["id"],
        usage_input_tokens=0,
        usage_output_tokens=0,
        prev_usage_input_tokens=0,
        usage_content_tokens=0,
        usage_response_ids=set(),
        stats_last_flush_at=time.monotonic() - 5,
    )
    await hub._count_response_usage(socket, _done("resp-1", 1000, 200), "resp-1")
    # Replay of the same response.done must not double-count.
    await hub._count_response_usage(socket, _done("resp-1", 1000, 200), "resp-1")
    await hub._count_response_usage(socket, _done("resp-2", 1500, 100), "resp-2")
    await hub._flush_session_stats(socket)

    row = await _read_lesson(lesson["id"])
    assert row.input_tokens == 2500
    assert row.output_tokens == 300
    # Content: first input counted once (1000) + growth (500) + outputs (300).
    assert row.content_tokens == 1800
    assert row.live_seconds >= 5
    assert socket.usage_input_tokens == 0
    assert socket.usage_output_tokens == 0
    assert socket.usage_content_tokens == 0


# ---------------------------------------------------------------------------
# DTO fields + totals + end elapsed
# ---------------------------------------------------------------------------


async def test_list_exposes_usage_fields_and_totals(client, auth_headers, make_lesson, seeded_student):
    first = await make_lesson(seeded_student)
    second = await make_lesson(seeded_student)
    await _set_lesson_stats(first["id"], input_tokens=1200, output_tokens=300, live_seconds=600, content_tokens=1400)
    await _set_lesson_stats(second["id"], input_tokens=800, output_tokens=200, live_seconds=300, content_tokens=900)

    response = await client.get("/api/v1/lessons", headers=auth_headers(seeded_student))
    assert response.status_code == 200, response.text
    data = response.json()
    by_id = {item["id"]: item for item in data["items"]}
    assert by_id[first["id"]]["time_spent_seconds"] == 600
    # Display total is content tokens; billed stays the Alibaba sum.
    assert by_id[first["id"]]["total_tokens"] == 1400
    assert by_id[first["id"]]["billed_tokens"] == 1500
    assert by_id[second["id"]]["total_tokens"] == 900
    assert by_id[second["id"]]["billed_tokens"] == 1000
    assert data["total_time_spent_seconds"] == 900
    assert data["total_input_tokens"] == 2000
    assert data["total_output_tokens"] == 500
    assert data["total_tokens"] == 2300
    assert data["total_billed_tokens"] == 2500


async def test_time_spent_is_actual_not_planned(client, auth_headers, make_lesson, seeded_student):
    lesson = await make_lesson(seeded_student)
    started = utcnow() - timedelta(minutes=10)
    await _set_lesson_stats(lesson["id"], started_at=started, live_seconds=0)

    response = await client.post(
        f"/api/v1/lessons/{lesson['id']}/end",
        headers=auth_headers(seeded_student),
        json={"reason": "student_finished"},
    )
    assert response.status_code == 200, response.text

    # Planned duration is 20 min (1200s); actual span is ~600s. The display
    # field must report the actual span even though elapsed_seconds keeps
    # its teaching meaning (full duration at finish -> remaining 0).
    listing = await client.get("/api/v1/lessons", headers=auth_headers(seeded_student))
    item = {row["id"]: row for row in listing.json()["items"]}[lesson["id"]]
    assert 590 <= item["time_spent_seconds"] < 1200
