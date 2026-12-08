"""MiniGPT conversation REST API.

Conversation identity + metadata are owned by the backend. Conversation mode
is read from the persisted conversation, NEVER trusted from the client, and
NEVER inferred from message content. No endpoint accepts a system prompt.
Every route enforces ownership via ``require_lesson_owner``.
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Query
from pydantic import ConfigDict
from fastapi.responses import StreamingResponse
from pydantic import Field

from app.config import Settings, get_settings
from app.contracts.dtos import WireModel
from app.core import errors
from app.core.deps import CurrentStudent, DbSession, require_lesson_owner
from app.db.models import Lesson
from app.db.constants import LessonStatus
from app.lessons.service import list_transcript
from app.graph.service import load_lesson_plan, load_lesson_state
from app.conversations import service as conversations_service
from app.conversations import voice_service as conversation_voice_service

router = APIRouter(prefix="/conversations", tags=["conversations"])

ConversationMode = Literal["general_chat", "topic_learning"]


# ---------------------------------------------------------------------------
# DTOs
# ---------------------------------------------------------------------------


class CreateConversationRequest(WireModel):
    # extra="forbid": a client cannot smuggle a system prompt, mode override,
    # or student id through this payload; mode is validated server-side.
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    conversation_mode: ConversationMode = "general_chat"
    course_id: str | None = Field(default=None, max_length=36)
    topic_id: str | None = Field(default=None, max_length=36)
    learning_level: str | None = Field(default=None, max_length=32)
    duration_minutes: int | None = Field(default=None, ge=1, le=600)


class Attachment(WireModel):
    id: str | None = None
    name: str | None = Field(default=None, max_length=500)
    mime_type: str | None = Field(default=None, max_length=200)
    size_bytes: int | None = None
    url: str | None = Field(default=None, max_length=2000)
    kind: str | None = None


class SendMessageRequest(WireModel):
    # extra="forbid": no conversation_mode/system_prompt override per message.
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    content: str = Field(default="", max_length=20000)
    attachments: list[Attachment] = Field(default_factory=list, max_length=16)


class ConversationSummary(WireModel):
    id: str
    conversation_mode: str
    title: str
    course_id: str | None = None
    course_title: str | None = None
    topic_id: str | None = None
    topic_title: str | None = None
    status: str
    progress: float = 0.0
    created_at: str | None = None
    last_activity_at: str | None = None
    pinned: bool = False
    public: bool = False
    share_token: str | None = None
    # Fields are additive; no system prompt is ever exposed.


class UpdateConversationRequest(WireModel):
    model_config = ConfigDict(populate_by_name=True, extra="forbid")
    title: str | None = Field(default=None, max_length=500)
    pinned: bool | None = None
    public: bool | None = None


class ConversationListResponse(WireModel):
    items: list[ConversationSummary] = Field(default_factory=list)
    total: int = 0
    limit: int = 50
    offset: int = 0


def _summary(lesson: Lesson) -> ConversationSummary:
    return ConversationSummary(
        id=lesson.id,
        conversation_mode=conversations_service.conversation_mode(lesson),
        title=lesson.topic_title or lesson.topic,
        course_id=lesson.course_id,
        course_title=lesson.course_title,
        topic_id=lesson.topic_id,
        topic_title=lesson.topic_title,
        status=lesson.status,
        progress=float(lesson.progress or 0.0),
        created_at=lesson.created_at.isoformat() if lesson.created_at else None,
        last_activity_at=lesson.last_activity_at.isoformat() if lesson.last_activity_at else None,
        pinned=bool((lesson.session_metadata or {}).get("pinned", False)),
        public=bool((lesson.session_metadata or {}).get("shared_public", False)),
        share_token=(lesson.session_metadata or {}).get("share_token"),
    )


# ---------------------------------------------------------------------------
# routes
# ---------------------------------------------------------------------------


@router.post("", response_model=ConversationSummary, status_code=201)
async def create_conversation(
    payload: CreateConversationRequest,
    student: CurrentStudent,
    db: DbSession,
) -> ConversationSummary:
    lesson = await conversations_service.create_conversation(
        db, student,
        conversation_mode=payload.conversation_mode,
        course_id=payload.course_id,
        topic_id=payload.topic_id,
        learning_level=payload.learning_level,
        duration_minutes=payload.duration_minutes,
    )
    await db.commit()
    await db.refresh(lesson)
    return _summary(lesson)


@router.get("", response_model=ConversationListResponse)
async def list_conversations(
    student: CurrentStudent,
    db: DbSession,
    conversation_mode: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> ConversationListResponse:
    items, total = await conversations_service.list_conversations(
        db, student, mode=conversation_mode, limit=limit, offset=offset,
    )
    return ConversationListResponse(
        items=[_summary(l) for l in items], total=total, limit=limit, offset=offset,
    )


@router.get("/shared/{token}")
async def get_shared_conversation(
    token: str,
    db: DbSession,
) -> dict:
    """Public read-only view of a shared chat (no authentication required)."""
    from sqlalchemy import select
    if not token or len(token) > 64:
        raise errors.not_found("shared chat not found")
    rows = (await db.execute(select(Lesson))).scalars().all()
    match = None
    for l in rows:
        meta = l.session_metadata or {}
        if meta.get("shared_public") and meta.get("share_token") == token:
            match = l
            break
    if match is None:
        raise errors.not_found("shared chat not found")
    messages = await conversations_service.get_messages(db, match.id)
    return {
        "conversation": _summary(match).model_dump(),
        "messages": messages,
        "read_only": True,
    }


@router.get("/{conversation_id}", response_model=ConversationSummary)
async def get_conversation(
    conversation_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> ConversationSummary:
    lesson = await require_lesson_owner(conversation_id, student, db)
    return _summary(lesson)


@router.get("/{conversation_id}/messages")
async def get_messages(
    conversation_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dict:
    lesson = await require_lesson_owner(conversation_id, student, db)
    messages = await conversations_service.get_messages(db, lesson.id)
    return {
        "conversation_id": lesson.id,
        "conversation_mode": conversations_service.conversation_mode(lesson),
        "messages": messages,
    }


@router.get("/{conversation_id}/state")
async def get_conversation_state(
    conversation_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dict:
    """Restore correct LangGraph state + persisted plan + topic context."""
    lesson = await require_lesson_owner(conversation_id, student, db)
    state = None
    plan = None
    try:
        state = await load_lesson_state(lesson.id)
        plan = await load_lesson_plan(lesson.id)
    except Exception:  # noqa: BLE001 - state restore must not 500
        pass
    meta = dict(lesson.session_metadata or {})
    return {
        "conversation_id": lesson.id,
        "conversation_mode": conversations_service.conversation_mode(lesson),
        "course_id": lesson.course_id,
        "course_title": lesson.course_title,
        "topic_id": lesson.topic_id,
        "topic_title": lesson.topic_title,
        "lesson_plan": plan,
        "langgraph_state": state,
        "langgraph_thread_id": lesson.id,
        "lesson_plan_persisted": bool(meta.get("lesson_plan_persisted")) or bool(plan),
        "status": lesson.status,
    }


@router.get("/{conversation_id}/transcript")
async def get_transcript(
    conversation_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dict:
    lesson = await require_lesson_owner(conversation_id, student, db)
    return {"entries": await list_transcript(db, lesson.id)}


@router.post("/{conversation_id}/messages")
async def send_message(
    conversation_id: str,
    payload: SendMessageRequest,
    student: CurrentStudent,
    db: DbSession,
) -> dict:
    lesson = await require_lesson_owner(conversation_id, student, db)
    _ensure_active(lesson)
    result = await conversations_service.send_message(
        db, student, lesson,
        content=payload.content,
        attachments=[a.model_dump(exclude_none=True) for a in payload.attachments],
        settings=get_settings(),
    )
    await db.commit()
    return result


@router.post("/{conversation_id}/messages/stream")
async def stream_message(
    conversation_id: str,
    payload: SendMessageRequest,
    student: CurrentStudent,
    db: DbSession,
) -> StreamingResponse:
    """Server-Sent Events stream of token deltas + a final done event."""
    lesson = await require_lesson_owner(conversation_id, student, db)
    _ensure_active(lesson)
    attachments = [a.model_dump(exclude_none=True) for a in payload.attachments]

    async def event_stream():
        import json
        try:
            async for event in conversations_service.stream_message(
                db, student, lesson,
                content=payload.content, attachments=attachments, settings=get_settings(),
            ):
                yield f"data: {json.dumps(event)}\n\n"
            await db.commit()
        except Exception as exc:  # noqa: BLE001
            await db.rollback()
            yield f"data: {json.dumps({'error': str(exc)})}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


def _ensure_active(lesson: Lesson) -> None:
    if lesson.status in {LessonStatus.COMPLETED, LessonStatus.ABANDONED}:
        # A finished conversation can't receive new turns; create a new one.
        from app.core import errors
        raise errors.invalid_arguments(
            "conversation is closed; create a new conversation",
            details={"status": lesson.status},
        )


@router.patch("/{conversation_id}", response_model=ConversationSummary)
async def update_conversation(
    conversation_id: str,
    payload: UpdateConversationRequest,
    student: CurrentStudent,
    db: DbSession,
) -> ConversationSummary:
    """Rename title and/or pin a conversation (owned conversations only)."""
    lesson = await require_lesson_owner(conversation_id, student, db)
    meta = dict(lesson.session_metadata or {})
    if payload.title is not None:
        clean = payload.title.strip()[:500]
        lesson.topic_title = clean or lesson.topic_title or lesson.topic
        # A user's own rename is theirs: AI auto-title/rename must not
        # overwrite it (see conversations.service title policy).
        meta["title_auto"] = False
    if payload.pinned is not None:
        meta["pinned"] = bool(payload.pinned)
    if payload.public is not None:
        meta["shared_public"] = bool(payload.public)
        if payload.public and not meta.get("share_token"):
            import uuid
            meta["share_token"] = uuid.uuid4().hex
    lesson.session_metadata = meta
    await db.flush()
    return _summary(lesson)


@router.delete("/{conversation_id}", status_code=204)
async def delete_conversation(
    conversation_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> None:
    """Delete a conversation (owned conversations only)."""
    lesson = await require_lesson_owner(conversation_id, student, db)
    await db.delete(lesson)
    await db.flush()


@router.post("/{conversation_id}/voice/sessions", status_code=201)
async def create_voice_session(
    conversation_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> dict:
    """Create/return a MinGPT voice session bound to the conversation.

    Returns the voice session id, thread id (== conversation id), mode and the
    WebSocket path the client should open (built relative to the API origin).
    """
    vsession = await conversation_voice_service.create_voice_session(
        db, student.id, conversation_id,
        ws_path=f"/api/v1/ws/conversations/{conversation_id}/voice",
    )
    await db.commit()
    return {
        "session_id": vsession.session_id,
        "conversation_id": vsession.conversation_id,
        "thread_id": vsession.thread_id,
        "conversation_mode": vsession.conversation_mode,
        "course_title": vsession.course_title,
        "topic_title": vsession.topic_title,
        "subject": vsession.subject,
        "ws_path": vsession.ws_path,
    }


@router.post("/{conversation_id}/voice/sessions/end", status_code=200)
async def end_voice_session(
    conversation_id: str,
    student: CurrentStudent,
    db: DbSession,
    reason: str | None = None,
) -> dict:
    """End a MinGPT voice session and flush captured notes."""
    result = await conversation_voice_service.finalize_voice_session(
        db,
        conversation_id=conversation_id,
        student_id=student.id,
        reason=reason,
    )
    await db.commit()
    return result


@router.get("/{conversation_id}/notes", response_model=list[dict])
async def list_conversation_notes(
    conversation_id: str,
    student: CurrentStudent,
    db: DbSession,
) -> list[dict]:
    """List notes captured for a conversation (voice + any other notes)."""
    lesson = await require_lesson_owner(conversation_id, student, db)
    notes = await conversation_voice_service.list_voice_notes(db, conversation_id, student.id)
    return notes
