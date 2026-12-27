"""Classroom room management (Phase One)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.db.models import Lesson, Room
from app.db.session import session_scope


def _room_payload(**overrides):
    payload = {
        "topic": "Algebra foundations",
        "subject_category": "mathematics",
        "learning_level": "high_school",
        "teaching_methodology": "socratic",
        "lesson_objective": "learn_topic",
        "objective_mode": None,
        "teaching_mode": "detailed",
        "learning_description": "Focus on intuition first.",
        "member_capacity": 10,
        "duration_minutes": 45,
        "scheduled_start_at": None,
        "access_mode": "invite_only",
    }
    payload.update(overrides)
    return payload


def _future_iso(minutes: int = 60) -> str:
    value = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    return value.isoformat().replace("+00:00", "Z")


async def test_create_room_waiting_now(client, seeded_student, auth_headers):
    response = await client.post(
        "/api/v1/rooms",
        json=_room_payload(),
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200, response.text
    room = response.json()
    assert room["topic"] == "Algebra foundations"
    assert room["subject_category"] == "mathematics"
    assert room["learning_level"] == "high_school"
    assert room["teaching_methodology"] == "socratic"
    assert room["lesson_objective"] == "learn_topic"
    assert room["teaching_mode"] == "detailed"
    assert room["learning_description"] == "Focus on intuition first."
    assert room["member_capacity"] == 10
    assert room["duration_minutes"] == 45
    assert room["scheduled_start_at"] is None
    assert room["access_mode"] == "invite_only"
    assert room["status"] == "waiting"
    assert len(room["room_code"]) >= 8
    assert room["id"]
    assert room["created_at"]
    assert room["updated_at"]


async def test_create_room_scheduled(client, seeded_student, auth_headers):
    scheduled = _future_iso(120)
    response = await client.post(
        "/api/v1/rooms",
        json=_room_payload(scheduled_start_at=scheduled),
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200, response.text
    room = response.json()
    assert room["status"] == "scheduled"
    assert room["scheduled_start_at"] is not None
    # Returned timestamp is UTC.
    returned = datetime.fromisoformat(room["scheduled_start_at"].replace("Z", "+00:00"))
    assert returned.tzinfo is not None
    assert returned > datetime.now(timezone.utc)


async def test_scheduled_room_does_not_create_lesson_or_ai_state(
    client, seeded_student, auth_headers
):
    async with session_scope() as db:
        before_lessons = int((await db.execute(select(func.count(Lesson.id)))).scalar_one())
        before_rooms = int((await db.execute(select(func.count(Room.id)))).scalar_one())

    response = await client.post(
        "/api/v1/rooms",
        json=_room_payload(scheduled_start_at=_future_iso(90)),
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200, response.text
    room = response.json()
    assert room["status"] == "scheduled"

    async with session_scope() as db:
        after_lessons = int((await db.execute(select(func.count(Lesson.id)))).scalar_one())
        after_rooms = int((await db.execute(select(func.count(Room.id)))).scalar_one())
        db_room = await db.get(Room, room["id"])
        assert db_room is not None

    assert after_lessons == before_lessons
    assert after_rooms == before_rooms + 1
    # No lesson/checkpoint/graph side effects: room is just a DB record.
    assert db_room.room_code == room["room_code"]


@pytest.mark.parametrize(
    "overrides,field",
    [
        ({"topic": "a"}, "topic"),
        ({"member_capacity": 3}, "member_capacity"),
        ({"duration_minutes": 17}, "duration_minutes"),
        ({"access_mode": "public"}, "access_mode"),
        ({"teaching_mode": "weird"}, "teaching_mode"),
        ({"subject_category": ""}, "subject_category"),
        ({"teaching_methodology": ""}, "teaching_methodology"),
        ({"lesson_objective": ""}, "lesson_objective"),
        ({"lesson_objective": "solve_question", "objective_mode": None}, "objective_mode"),
    ],
)
async def test_create_room_invalid_configuration(
    client, seeded_student, auth_headers, overrides, field
):
    response = await client.post(
        "/api/v1/rooms",
        json=_room_payload(**overrides),
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 422, (field, response.text)


async def test_create_room_rejects_past_schedule(client, seeded_student, auth_headers):
    past = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat().replace(
        "+00:00", "Z"
    )
    response = await client.post(
        "/api/v1/rooms",
        json=_room_payload(scheduled_start_at=past),
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "invalid_arguments"


async def test_room_codes_are_unique(client, seeded_student, auth_headers):
    codes: set[str] = set()
    for index in range(6):
        response = await client.post(
            "/api/v1/rooms",
            json=_room_payload(topic=f"Room {index}"),
            headers=auth_headers(seeded_student),
        )
        assert response.status_code == 200, response.text
        codes.add(response.json()["room_code"])
    assert len(codes) == 6

    async with session_scope() as db:
        rows = (await db.execute(select(Room.room_code))).scalars().all()
        assert len(rows) == len(set(rows))


async def test_list_rooms_separates_scheduled_and_recent(
    client, seeded_student, auth_headers
):
    scheduled = await client.post(
        "/api/v1/rooms",
        json=_room_payload(topic="Scheduled class", scheduled_start_at=_future_iso(60)),
        headers=auth_headers(seeded_student),
    )
    waiting = await client.post(
        "/api/v1/rooms",
        json=_room_payload(topic="Start now class", scheduled_start_at=None),
        headers=auth_headers(seeded_student),
    )
    assert scheduled.status_code == 200
    assert waiting.status_code == 200

    waiting_id = waiting.json()["id"]
    cancel = await client.post(
        f"/api/v1/rooms/{waiting_id}/cancel",
        headers=auth_headers(seeded_student),
    )
    assert cancel.status_code == 200
    assert cancel.json()["status"] == "cancelled"

    response = await client.get("/api/v1/rooms", headers=auth_headers(seeded_student))
    assert response.status_code == 200, response.text
    data = response.json()
    assert set(data.keys()) == {"scheduled", "recent"}
    scheduled_topics = [item["topic"] for item in data["scheduled"]]
    recent_topics = [item["topic"] for item in data["recent"]]
    assert "Scheduled class" in scheduled_topics
    assert "Start now class" in recent_topics
    assert "Start now class" not in scheduled_topics


async def test_get_room(client, seeded_student, auth_headers):
    created = await client.post(
        "/api/v1/rooms",
        json=_room_payload(),
        headers=auth_headers(seeded_student),
    )
    room_id = created.json()["id"]

    response = await client.get(
        f"/api/v1/rooms/{room_id}", headers=auth_headers(seeded_student)
    )
    assert response.status_code == 200
    room = response.json()
    assert room["id"] == room_id
    assert room["topic"] == "Algebra foundations"
    assert room["room_code"] == created.json()["room_code"]


async def test_room_ownership_enforced(
    client, seeded_student, other_student, auth_headers
):
    created = await client.post(
        "/api/v1/rooms",
        json=_room_payload(),
        headers=auth_headers(seeded_student),
    )
    assert created.status_code == 200
    room_id = created.json()["id"]

    for method, path in [
        ("GET", f"/api/v1/rooms/{room_id}"),
        ("POST", f"/api/v1/rooms/{room_id}/cancel"),
    ]:
        response = await client.request(method, path, headers=auth_headers(other_student))
        assert response.status_code == 403, (method, path, response.text)

    listing = await client.get("/api/v1/rooms", headers=auth_headers(other_student))
    assert listing.status_code == 200
    assert listing.json()["scheduled"] == []
    assert listing.json()["recent"] == []


async def test_cancel_room(client, seeded_student, auth_headers):
    created = await client.post(
        "/api/v1/rooms",
        json=_room_payload(scheduled_start_at=_future_iso(45)),
        headers=auth_headers(seeded_student),
    )
    room_id = created.json()["id"]

    response = await client.post(
        f"/api/v1/rooms/{room_id}/cancel",
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200
    room = response.json()
    assert room["id"] == room_id
    assert room["status"] == "cancelled"

    # Idempotent/cancelled state remains cancelled.
    again = await client.post(
        f"/api/v1/rooms/{room_id}/cancel",
        headers=auth_headers(seeded_student),
    )
    assert again.status_code == 200
    assert again.json()["status"] == "cancelled"


async def test_create_room_requires_auth(client):
    response = await client.post("/api/v1/rooms", json=_room_payload())
    assert response.status_code == 401
