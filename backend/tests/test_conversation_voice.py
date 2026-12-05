"""MinGPT conversation voice sessions: creation, ownership, memory, notes."""
from __future__ import annotations

import pytest

from app.conversations import voice_service as vs
from app.graph.memory import (
    VOICE_MAX_MASTERY_ROWS,
    VOICE_MAX_OBSERVATION_ROWS,
    retrieve_student_memory,
)


# ---------------------------------------------------------------------------
# REST: voice session creation
# ---------------------------------------------------------------------------


async def test_voice_session_create_returns_session_and_mode(
    client, seeded_student, auth_headers
):
    h = auth_headers(seeded_student)
    r = await client.post(
        "/api/v1/conversations", json={"conversation_mode": "general_chat"}, headers=h
    )
    assert r.status_code == 201, r.text
    cid = r.json()["id"]

    r = await client.post(
        f"/api/v1/conversations/{cid}/voice/sessions", headers=h
    )
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["session_id"]
    assert body["conversation_id"] == cid
    assert body["thread_id"] == cid
    assert body["conversation_mode"] == "general_chat"
    assert body["ws_path"] == f"/api/v1/ws/conversations/{cid}/voice"


async def test_voice_session_requires_ownership(
    client, seeded_student, other_student, auth_headers
):
    h = auth_headers(seeded_student)
    r = await client.post(
        "/api/v1/conversations", json={"conversation_mode": "general_chat"}, headers=h
    )
    cid = r.json()["id"]

    oh = auth_headers(other_student)
    r = await client.post(
        f"/api/v1/conversations/{cid}/voice/sessions", headers=oh
    )
    assert r.status_code == 403, r.text


async def test_voice_session_not_found_for_missing_conversation(
    client, seeded_student, auth_headers
):
    h = auth_headers(seeded_student)
    r = await client.post(
        "/api/v1/conversations/no-such-id/voice/sessions", headers=h
    )
    assert r.status_code == 404, r.text


# ---------------------------------------------------------------------------
# Notes: capture + list
# ---------------------------------------------------------------------------


async def test_voice_note_persisted_and_listed(
    client, seeded_student, auth_headers
):
    h = auth_headers(seeded_student)
    r = await client.post(
        "/api/v1/conversations", json={"conversation_mode": "general_chat"}, headers=h
    )
    cid = r.json()["id"]

    # Capture a note directly through the voice service (as the server-side
    # note-capture pass would during a live session).
    from app.db.session import session_scope

    async with session_scope() as db:
        result = await vs.capture_note(
            db,
            conversation_id=cid,
            student_id=seeded_student["id"],
            title="Pythagoras theorem",
            body="a squared plus b squared equals c squared",
            kind="key_fact",
            concept="Pythagoras",
        )
        assert result["ok"] is True
        assert result["note_id"]
        note_id = result["note_id"]

    r = await client.get(f"/api/v1/conversations/{cid}/notes", headers=h)
    assert r.status_code == 200, r.text
    notes = r.json()
    assert any(n["id"] == note_id for n in notes), notes


async def test_voice_notes_require_ownership(
    client, seeded_student, other_student, auth_headers
):
    h = auth_headers(seeded_student)
    r = await client.post(
        "/api/v1/conversations", json={"conversation_mode": "general_chat"}, headers=h
    )
    cid = r.json()["id"]

    oh = auth_headers(other_student)
    r = await client.get(f"/api/v1/conversations/{cid}/notes", headers=oh)
    assert r.status_code == 403, r.text


# ---------------------------------------------------------------------------
# Memory retrieval (bounded, voice personalization)
# ---------------------------------------------------------------------------


async def test_retrieve_student_memory_bounded(seeded_student):
    from app.db.session import session_scope
    from app.db.models import StudentConceptMastery, StudentLearningObservation
    from app.db.base import utcnow

    student_id = seeded_student["id"]
    async with session_scope() as db:
        for i in range(5):
            db.add(
                StudentConceptMastery(
                    student_id=student_id,
                    subject="Math",
                    concept=f"Concept {i}",
                    mastery_level=i % 6,
                    status="learning",
                )
            )
        db.add(
            StudentLearningObservation(
                student_id=student_id,
                lesson_id=None,
                subject="Math",
                concept="Concept 0",
                kind="observation",
                observation="The student struggled with the sign flip.",
            )
        )
        await db.flush()

    async with session_scope() as db:
        memory = await retrieve_student_memory(db, student_id)
    assert isinstance(memory, dict)
    assert len(memory.get("mastery", [])) <= VOICE_MAX_MASTERY_ROWS
    assert len(memory.get("observations", [])) <= VOICE_MAX_OBSERVATION_ROWS
    assert any(
        str(m.get("concept")) == "Concept 0"
        for m in (memory.get("mastery") or [])
    )

