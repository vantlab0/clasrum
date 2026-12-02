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
from app.core.deps import CurrentStudent, DbSession, require_lesson_owner
from app.db.models import Lesson
from app.db.constants import LessonStatus
from app.lessons.service import list_transcript
from app.graph.service import load_lesson_plan, load_lesson_state
from app.conversations import service as conversations_service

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
    # Fields are additive; no system prompt is ever exposed.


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
