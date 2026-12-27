"""Classroom rooms Phase Two: lifecycle + membership."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.db.billing_models import BillingSession
from app.db.models import Lesson, Room, RoomMember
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
        "member_capacity": 2,
        "duration_minutes": 45,
        "scheduled_start_at": None,
        "access_mode": "invite_only",
    }
    payload.update(overrides)
    return payload


def _future_iso(minutes: int = 60) -> str:
    value = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    return value.isoformat().replace("+00:00", "Z")


async def test_start_room_creates_single_lesson_and_is_idempotent(client, seeded_student, auth_headers):
    created = await client.post("/api/v1/rooms", json=_room_payload(), headers=auth_headers(seeded_student))
    assert created.status_code == 200
    room_id = created.json()["id"]

    started = await client.post(f"/api/v1/rooms/{room_id}/start", headers=auth_headers(seeded_student))
    assert started.status_code == 200, started.text
    data = started.json()
    assert data["room"]["status"] == "live"
    assert data["room"]["lesson_id"]
    assert data["lesson_id"] == data["room"]["lesson_id"]
    assert data["lesson"]["id"] == data["lesson_id"]

    started2 = await client.post(f"/api/v1/rooms/{room_id}/start", headers=auth_headers(seeded_student))
    assert started2.status_code == 200
    data2 = started2.json()
    assert data2["lesson_id"] == data["lesson_id"]

    async with session_scope() as db:
        lessons = (await db.execute(select(Lesson).where(Lesson.id == data["lesson_id"]))).scalars().all()
        rooms = (await db.execute(select(Room).where(Room.id == room_id))).scalars().all()
        assert len(lessons) == 1
        assert len(rooms) == 1
        assert rooms[0].lesson_id == lessons[0].id


async def test_join_room_by_code_and_membership(client, seeded_student, other_student, auth_headers):
    created = await client.post("/api/v1/rooms", json=_room_payload(member_capacity=5), headers=auth_headers(seeded_student))
    code = created.json()["room_code"]
    room_id = created.json()["id"]

    joined = await client.post("/api/v1/rooms/join", json={"room_code": code}, headers=auth_headers(other_student))
    assert joined.status_code == 200, joined.text
    body = joined.json()
    assert body["room"]["id"] == room_id
    assert body["role"] == "participant"
    assert body["lesson_id"] is None

    members = await client.get(f"/api/v1/rooms/{room_id}/members", headers=auth_headers(seeded_student))
    assert members.status_code == 200
    payload = members.json()
    roles = {(m["student_id"], m["role"]) for m in payload["members"]}
    assert (seeded_student["id"], "host") in roles
    assert (other_student["id"], "participant") in roles


async def test_join_invalid_code_rejected(client, seeded_student, auth_headers):
    res = await client.post("/api/v1/rooms/join", json={"room_code": "NOPE123"}, headers=auth_headers(seeded_student))
    assert res.status_code == 404


async def test_join_cancelled_or_completed_room_rejected(client, seeded_student, other_student, auth_headers):
    created = await client.post("/api/v1/rooms", json=_room_payload(member_capacity=5), headers=auth_headers(seeded_student))
    room_id = created.json()["id"]
    code = created.json()["room_code"]
    cancelled = await client.post(f"/api/v1/rooms/{room_id}/cancel", headers=auth_headers(seeded_student))
    assert cancelled.status_code == 200

    res = await client.post("/api/v1/rooms/join", json={"room_code": code}, headers=auth_headers(other_student))
    assert res.status_code == 422


async def test_capacity_enforced_and_duplicate_join_safe(client, seeded_student, auth_headers):
    # capacity 2 includes host; only one participant can join
    created = await client.post("/api/v1/rooms", json=_room_payload(member_capacity=2), headers=auth_headers(seeded_student))
    code = created.json()["room_code"]

    # Create two more students via register
    async def mk(email: str):
        r = await client.post('/api/v1/auth/register', json={'email': email, 'password': 'pass12345', 'display_name': 'U', 'birth_date': '1990-01-01'})
        assert r.status_code == 200
        return r.json()

    p1 = await mk('p1@example.com')
    p2 = await mk('p2@example.com')

    j1 = await client.post('/api/v1/rooms/join', json={'room_code': code}, headers={'Authorization': f"Bearer {p1['access_token']}"})
    assert j1.status_code == 200
    # duplicate join/reconnect should be safe
    j1b = await client.post('/api/v1/rooms/join', json={'room_code': code}, headers={'Authorization': f"Bearer {p1['access_token']}"})
    assert j1b.status_code == 200

    j2 = await client.post('/api/v1/rooms/join', json={'room_code': code}, headers={'Authorization': f"Bearer {p2['access_token']}"})
    assert j2.status_code == 422


async def test_non_host_cannot_start_or_end_and_non_member_cannot_access(client, seeded_student, other_student, auth_headers):
    created = await client.post("/api/v1/rooms", json=_room_payload(), headers=auth_headers(seeded_student))
    room_id = created.json()["id"]

    s = await client.post(f"/api/v1/rooms/{room_id}/start", headers=auth_headers(other_student))
    assert s.status_code == 403
    e = await client.post(f"/api/v1/rooms/{room_id}/end", headers=auth_headers(other_student))
    assert e.status_code == 403
    g = await client.get(f"/api/v1/rooms/{room_id}", headers=auth_headers(other_student))
    assert g.status_code == 403


async def test_leave_does_not_end_room_and_host_cannot_leave(client, seeded_student, other_student, auth_headers):
    created = await client.post("/api/v1/rooms", json=_room_payload(member_capacity=5), headers=auth_headers(seeded_student))
    room_id = created.json()["id"]
    code = created.json()["room_code"]
    await client.post('/api/v1/rooms/join', json={'room_code': code}, headers=auth_headers(other_student))

    host_leave = await client.post(f"/api/v1/rooms/{room_id}/leave", headers=auth_headers(seeded_student))
    assert host_leave.status_code == 422

    left = await client.post(f"/api/v1/rooms/{room_id}/leave", headers=auth_headers(other_student))
    assert left.status_code == 200

    room = await client.get(f"/api/v1/rooms/{room_id}", headers=auth_headers(seeded_student))
    assert room.status_code == 200
    assert room.json()["status"] in {"waiting", "scheduled"}


async def test_participant_join_does_not_create_billing_session(client, seeded_student, other_student, auth_headers):
    created = await client.post("/api/v1/rooms", json=_room_payload(member_capacity=5), headers=auth_headers(seeded_student))
    room_id = created.json()["id"]
    code = created.json()["room_code"]
    started = await client.post(f"/api/v1/rooms/{room_id}/start", headers=auth_headers(seeded_student))
    assert started.status_code == 200

    async with session_scope() as db:
        before = int((await db.execute(select(func.count(BillingSession.id)))).scalar_one())

    joined = await client.post('/api/v1/rooms/join', json={'room_code': code}, headers=auth_headers(other_student))
    assert joined.status_code == 200

    async with session_scope() as db:
        after = int((await db.execute(select(func.count(BillingSession.id)))).scalar_one())

    assert after == before
