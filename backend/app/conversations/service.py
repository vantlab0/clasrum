"""MiniGPT conversation service.

A *conversation* is a ``lessons`` row (existing durable identity) with
server-authoritative ``mode`` + course/topic metadata. Mode is read from the
persisted row, NEVER from the client, NEVER inferred from message content, and
one mode can never overwrite the other. LangGraph (existing infrastructure,
``thread_id == conversation id``) owns lesson progression + memory; nothing
here starts a second graph engine.
"""
from __future__ import annotations

import asyncio

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.core import errors
from app.db.constants import LessonStatus, Speaker
from app.db.models import Course, CourseTopic, Lesson, LessonTranscript, User
from app.db.repositories import create_lesson as create_lesson_row
from app.graph import service as graph_service
from app.graph.memory import record_observation, update_mastery
from app.graph.prompts import mini_gpt_system_prompt
from app.graph.state import (
    CONVERSATION_MODE_GENERAL_CHAT,
    CONVERSATION_MODE_TOPIC_LEARNING,
    normalize_conversation_mode,
    teaching_state,
    normalize_state,
)
from app.lessons.transcripts import append_transcript_entry, fetch_entries

from app.conversations.llm import (
    ASSESSMENT_OPEN,
    generate_reply,
    resolve_image_attachments,
    stream_reply,
    strip_assessment_block,
)

logger = logging.getLogger(__name__)

CONVERSATION_MODES = frozenset({CONVERSATION_MODE_GENERAL_CHAT, CONVERSATION_MODE_TOPIC_LEARNING})

# A general chat is never silently reused for topic learning, and vice versa.
def _mode_of(lesson: Lesson) -> str:
    return normalize_conversation_mode(getattr(lesson, "mode", None))


async def _validate_topic_context(
    db: AsyncSession, student: User, *, course_id: str, topic_id: str
) -> tuple[Course, CourseTopic]:
    """Validate course + topic exist, are owned by the student, and match."""
    course = await db.get(Course, course_id)
    if course is None:
        raise errors.not_found("Course not found", details={"course_id": course_id})
    if course.student_id != student.id:
        raise errors.forbidden("Course belongs to another student")
    topic = await db.get(CourseTopic, topic_id)
    if topic is None:
        raise errors.not_found("Topic not found", details={"topic_id": topic_id})
    if topic.course_id != course.id:
        raise errors.invalid_arguments(
            "Topic does not belong to the selected course",
            details={"course_id": course.id, "topic_id": topic.id},
        )
    return course, topic


async def create_conversation(
    db: AsyncSession,
    student: User,
    *,
    conversation_mode: str = CONVERSATION_MODE_GENERAL_CHAT,
    course_id: str | None = None,
    topic_id: str | None = None,
    learning_level: str | None = None,
    duration_minutes: int | None = None,
) -> Lesson:
    """Create a brand-new conversation. The backend owns identity + metadata.

    topic_learning REQUIRES a validated course + topic (owned by the student),
    initializes the LangGraph lesson session, and persists the structured
    lesson plan BEFORE any teaching message. Never reuses a prior conversation.
    A client-provided system prompt is not accepted anywhere in this flow.
    """
    mode = normalize_conversation_mode(conversation_mode)
    if conversation_mode not in CONVERSATION_MODES:
        raise errors.invalid_arguments(
            "conversation_mode must be 'general_chat' or 'topic_learning'",
            details={"conversation_mode": conversation_mode},
        )

    course_title = topic_title = None
    resolved_course_id = resolved_topic_id = None
    subject = None

    if mode == CONVERSATION_MODE_TOPIC_LEARNING:
        if not course_id or not topic_id:
            raise errors.invalid_arguments(
                "topic_learning requires a validated course_id and topic_id",
                details={"course_id": course_id, "topic_id": topic_id},
            )
        course, topic = await _validate_topic_context(db, student, course_id=course_id, topic_id=topic_id)
        resolved_course_id = course.id
        course_title = course.title
        subject = course.subject
        resolved_topic_id = topic.id
        topic_title = topic.title

    topic_text = topic_title or ("General chat" if mode == CONVERSATION_MODE_GENERAL_CHAT else "Topic learning")

    session_metadata: dict[str, Any] = {
        "conversation_kind": "mini_gpt",
        "conversation_mode": mode,
        "course_id": resolved_course_id,
        "course_title": course_title,
        "topic_id": resolved_topic_id,
        "topic_title": topic_title,
    }

    lesson = await create_lesson_row(
        db,
        student_id=student.id,
        topic=topic_text[:500],
        subject=(subject or course_title or None),
        learning_level=(learning_level or student.default_level or "high_school"),
        duration_minutes=int(duration_minutes or student.default_duration_minutes or 20),
        status=LessonStatus.CREATED,
        session_metadata=session_metadata,
    )
    lesson.mode = mode
    lesson.course_id = resolved_course_id
    lesson.course_title = course_title
    lesson.topic_id = resolved_topic_id
    lesson.topic_title = topic_title
    await db.flush()

    if mode == CONVERSATION_MODE_TOPIC_LEARNING:
        # Initialize LangGraph session + persist structured lesson plan first.
        # start_lesson is idempotent; no duplicate lesson initialization.
        try:
            result = await graph_service.start_lesson(db, lesson)
        except Exception as exc:  # noqa: BLE001
            logger.exception("failed to initialise topic-learning graph for %s", lesson.id)
            raise errors.internal_error("Could not initialise the lesson") from exc
        plan = (result or {}).get("plan") or {}
        if not plan.get("concepts"):
            raise errors.internal_error("Lesson plan initialisation produced no concepts")
        lesson.session_metadata = {
            **session_metadata,
            "lesson_plan_persisted": True,
            "langgraph_thread_id": lesson.id,
        }
        await db.flush()

    await db.flush()
    return lesson


def conversation_mode(lesson: Lesson) -> str:
    return _mode_of(lesson)


async def list_conversations(
    db: AsyncSession,
    student: User,
    *,
    mode: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> tuple[list[Lesson], int]:
    conditions = [Lesson.student_id == student.id]
    if mode in CONVERSATION_MODES:
        conditions.append(Lesson.mode == mode)
    rows = (
        await db.execute(
            select(Lesson)
            .where(*conditions)
            .order_by(Lesson.last_activity_at.desc().nulls_last(), Lesson.created_at.desc())
        )
    ).scalars().all()
    # MiniGPT conversation listing only shows MiniGPT-owned conversations;
    # live-tutor lessons (separate architecture) are not mixed in.
    mini = [l for l in rows if (l.session_metadata or {}).get("conversation_kind") == "mini_gpt"]
    # Empty general chats are drafts, not conversations: opening MiniGPT must
    # never clutter history with a chat the user never typed in. (Topic
    # learning conversations carry a persisted plan and stay listed.)
    general_ids = [l.id for l in mini if _mode_of(l) == CONVERSATION_MODE_GENERAL_CHAT]
    if general_ids:
        counts = dict(
            (
                await db.execute(
                    select(LessonTranscript.lesson_id, LessonTranscript.entry_count).where(
                        LessonTranscript.lesson_id.in_(general_ids)
                    )
                )
            ).all()
        )
        mini = [
            l for l in mini
            if _mode_of(l) != CONVERSATION_MODE_GENERAL_CHAT or counts.get(l.id, 0) > 0
        ]
    # pinned chats first, then by recent activity
    mini.sort(key=lambda l: bool((l.session_metadata or {}).get("pinned", False)), reverse=True)
    total = len(mini)
    return mini[offset:offset + limit], total


async def get_messages(db: AsyncSession, lesson_id: str) -> list[dict[str, Any]]:
    entries = await fetch_entries(db, lesson_id)
    out: list[dict[str, Any]] = []
    for e in entries:
        out.append({
            "id": e.id,
            "sequence": int(e.sequence),
            "role": "user" if e.speaker == Speaker.STUDENT else ("assistant" if e.speaker == Speaker.TUTOR else "system"),
            "speaker": e.speaker,
            "content": e.text,
            "attachments": list(getattr(e, "attachments", None) or []),
            "created_at": e.started_at.isoformat() if e.started_at else None,
        })
    return out


async def _history_for_model(db: AsyncSession, lesson_id: str, *, limit: int = 40) -> list[dict[str, Any]]:
    messages = await get_messages(db, lesson_id)
    history: list[dict[str, Any]] = []
    for m in messages:
        if m["role"] in {"user", "assistant"} and m["content"].strip():
            history.append({"role": m["role"], "content": m["content"]})
    return history[-limit:]


async def _system_prompt_for(db: AsyncSession, lesson: Lesson, student: User) -> str:
    mode = _mode_of(lesson)
    if mode != CONVERSATION_MODE_TOPIC_LEARNING:
        return mini_gpt_system_prompt(
            conversation_mode=CONVERSATION_MODE_GENERAL_CHAT,
            student_name=(student.display_name or None),
        )
    # pull persisted graph state for plan + current concept + memory + progress
    current_concept = None
    progress = 0.0
    plan: dict[str, Any] = {}
    memory: dict[str, Any] = {}
    try:
        state_raw = await graph_service.load_lesson_state(lesson.id)
        if state_raw:
            state = normalize_state(state_raw)
            plan = dict(state.get("plan") or {})
            ts = teaching_state(state)
            current = ts.get("current_concept_title")
            current_concept = current or None
            progress = float(ts.get("progress") or 0.0)
            memory = dict(state.get("student_memory") or {})
    except Exception:  # noqa: BLE001 - memory/state must never break chat
        logger.debug("could not load graph state for prompt", exc_info=True)
    # fall back to persisted plan row
    if not plan:
        try:
            stored = await graph_service.load_lesson_plan(lesson.id)
            plan = stored or {}
        except Exception:  # noqa: BLE001
            plan = {}
    return mini_gpt_system_prompt(
        conversation_mode=CONVERSATION_MODE_TOPIC_LEARNING,
        course_title=lesson.course_title,
        topic_title=lesson.topic_title or lesson.topic,
        learning_level=lesson.learning_level,
        current_concept=current_concept,
        progress=progress,
        lesson_plan=plan,
        student_memory=memory,
        student_name=(student.display_name or None),
    )


async def _apply_assessment(db: AsyncSession, lesson: Lesson, assessment: dict[str, Any] | None, *, student_answer: str = "") -> None:
    """Feed the tutor's assessment back into LangGraph (progression + memory)."""
    if not assessment or _mode_of(lesson) != CONVERSATION_MODE_TOPIC_LEARNING:
        return
    correct = assessment.get("correct")
    concept = str(assessment.get("concept") or "").strip() or None
    note = str(assessment.get("note") or "").strip()
    misconception = str(assessment.get("misconception") or "").strip()
    try:
        if isinstance(correct, bool):
            await graph_service.record_answer(
                db, lesson.id,
                student_answer=student_answer or note or (misconception or ""),
                correct=correct,
                concept=concept,
                feedback=misconception or note or None,
            )
        elif note or misconception:
            await graph_service.update_progress(
                db, lesson.id,
                concept_id=concept, note=note or misconception,
            )
        # Persist misconception memory (per-student, per-lesson isolated).
        if misconception:
            subject = lesson.subject or lesson.course_title or "General Studies"
            obs = await record_observation(
                db, student_id=lesson.student_id, lesson_id=lesson.id,
                subject=subject, concept=concept or "",
                observation=f"Misconception: {misconception}", kind="difficulty",
            )
            # record_answer already updates mastery when grading; only record
            # misconception evidence here when no boolean grade was given.
            if obs is not None and concept and not isinstance(correct, bool):
                await update_mastery(
                    db, student_id=lesson.student_id, subject=subject,
                    concept=concept, correct=None, misconception=misconception,
                )
        if assessment.get("ready_to_advance") is True and not isinstance(correct, bool):
            await graph_service.advance_concept(db, lesson.id, concept_id=None, reason="student ready")
    except Exception:  # noqa: BLE001 - never let memory writes break the reply
        logger.warning("failed to apply assessment to graph", exc_info=True)




_DEFAULT_TITLES = {"", "General chat", "Topic learning", "Conversation", "New chat"}

#: Strong references to background title tasks. A bare ``asyncio.create_task``
#: whose result is discarded can be garbage-collected the moment it suspends
#: on IO — which silently killed auto-titling in production (no error, no
#: title). Retained here until completion; exceptions are logged, not lost.
_background_tasks: set[asyncio.Task[None]] = set()


def _spawn_title_task(coro: Any) -> asyncio.Task[None]:
    task = asyncio.create_task(coro)
    _background_tasks.add(task)

    def _done(done_task: asyncio.Task[None]) -> None:
        _background_tasks.discard(done_task)
        if done_task.cancelled():
            return
        exc = done_task.exception()
        if exc is not None:
            logger.warning("auto title generation failed", exc_info=exc)

    task.add_done_callback(_done)
    return task


def _auto_title(content: str, max_len: int = 60) -> str:
    text = " ".join((content or "").split())
    if len(text) <= max_len:
        return text
    return text[:max_len].rsplit(" ", 1)[0].rstrip() + "…"


async def _maybe_auto_title_bg(
    lesson_id: str, content: str, reply: str, settings: Settings, tutor_turn: int = 1
) -> None:
    """AI-generate (then periodically rename) a chat title in the background.

    Policy: a default title gets one on the first exchange and retries on
    every later turn until it succeeds; an AI-generated title is *renamed*
    from the recent conversation every 5 tutor turns so it tracks the chat;
    a user-set title (``title_auto`` False) is never overwritten. The turn
    number is snapshotted by the caller at reply time, so slow background
    execution can never miss its window the way a history recount could.
    """
    try:
        from app.db.session import session_scope

        async with session_scope() as db:
            lesson = await db.get(Lesson, lesson_id)
            if lesson is None:
                return
            meta = dict(lesson.session_metadata or {})
            current = (lesson.topic_title or lesson.topic or "").strip()
            is_default = current in _DEFAULT_TITLES
            is_auto = bool(meta.get("title_auto"))
            if not is_default and not is_auto:
                return  # real curriculum topic title or a user's own rename
            if is_auto and not is_default and tutor_turn > 1 and tutor_turn % 5 != 0:
                return  # rename cadence: every 5th tutor turn
            history = await _history_for_model(db, lesson.id)
            recent = "\n".join(
                f"{m['role']}: {m['content'][:300]}" for m in history[-6:]
            ) or f"User: {content}\nAssistant: {reply}"
            title = await _generate_ai_title(settings, content, reply, recent)
            if not title or title == current:
                return
            lesson.topic_title = title
            # Keep topic in sync for UIs that read topic instead of topic_title.
            if (lesson.topic or "").strip() in _DEFAULT_TITLES:
                lesson.topic = title
            meta["title_auto"] = True
            meta["title_turn"] = tutor_turn
            lesson.session_metadata = meta
            await db.flush()
    except Exception:  # noqa: BLE001 - title generation must never break chat
        logger.warning("auto title generation failed lesson_id=%s", lesson_id, exc_info=True)


async def _generate_ai_title(
    settings: Settings, content: str, reply: str, recent_transcript: str = ""
) -> str:
    """Ask the model for a concise title; fall back to a truncated snippet."""
    snippet = _auto_title(content or reply)
    try:
        raw = await generate_reply(
            settings=settings,
            system_prompt=(
                "Generate a very short, specific chat title (3-6 words) for this "
                "conversation. Use the main topic/intent of the exchange. "
                "No quotes, no emojis, no trailing punctuation. "
                "Output ONLY the title."
            ),
            history=[],
            user_message=(
                recent_transcript.strip()[:2000]
                or (("User: " + (content or "").strip() + "\nAssistant: " + (reply or "").strip())[:2000])
                or snippet
            ),
            attachments=None,
        )
        title = " ".join((raw or "").split()).strip().strip('"\'').rstrip(".!?:;")
        # Guard against model returning a whole sentence.
        if len(title) > 60:
            title = _auto_title(title, max_len=60)
        if title:
            return title
    except Exception:  # noqa: BLE001 - title is best-effort
        logger.debug("AI title generation failed; using snippet fallback", exc_info=True)
    return snippet


async def send_message(
    db: AsyncSession,
    student: User,
    lesson: Lesson,
    *,
    content: str,
    attachments: list[dict[str, Any]] | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Persist user turn, generate reply, persist it, update LangGraph."""
    settings = settings or get_settings()
    content = content.strip()
    if not content and not attachments:
        raise errors.invalid_arguments("message content or attachments are required")

    mode = _mode_of(lesson)
    history = await _history_for_model(db, lesson.id)
    system_prompt = await _system_prompt_for(db, lesson, student)

    await append_transcript_entry(
        db, lesson.id, Speaker.STUDENT, content or "(attachment)", attachments=attachments or [],
    )

    # Model-only image resolution (owned uploads -> JPEG data URLs). The
    # persisted transcript above keeps the lightweight wire attachment.
    model_attachments = await resolve_image_attachments(
        db, student.id, attachments or [], settings=settings
    )
    raw_reply = await generate_reply(
        settings=settings, system_prompt=system_prompt,
        history=history, user_message=content, attachments=model_attachments,
    )
    clean_reply, assessment = strip_assessment_block(raw_reply)

    await append_transcript_entry(db, lesson.id, Speaker.TUTOR, clean_reply)
    await _apply_assessment(db, lesson, assessment, student_answer=content)
    # Background auto-title / rename (strong-referenced task; see _spawn_title_task).
    tutor_turn = sum(1 for m in history if m.get("role") == "assistant") + 1
    _spawn_title_task(_maybe_auto_title_bg(lesson.id, content, clean_reply, settings, tutor_turn))

    lesson.last_activity_at = _utcnow()
    await db.flush()

    state_raw = None
    try:
        state_raw = await graph_service.load_lesson_state(lesson.id)
    except Exception:  # noqa: BLE001
        state_raw = None

    return {
        "conversation_id": lesson.id,
        "conversation_mode": mode,
        "message": {"role": "assistant", "content": clean_reply},
        "teaching_state": (state_raw or {}).get("teaching_state"),
    }


def _safe_visible_prefix(full: str) -> str:
    """Visible text safe to stream: cut hidden <assessment>, hold partial tag."""
    idx = full.find(ASSESSMENT_OPEN)
    if idx != -1:
        return full[:idx]
    for k in range(min(len(ASSESSMENT_OPEN) - 1, len(full)), 0, -1):
        if full.endswith(ASSESSMENT_OPEN[:k]):
            return full[: len(full) - k]
    return full


def _utcnow():
    from app.db.base import utcnow
    return utcnow()


async def stream_message(
    db: AsyncSession,
    student: User,
    lesson: Lesson,
    *,
    content: str,
    attachments: list[dict[str, Any]] | None = None,
    settings: Settings | None = None,
) -> AsyncIterator[dict[str, Any]]:
    """Streaming variant: yields {'delta': str} then a final {'done': ...}."""
    settings = settings or get_settings()
    content = content.strip()
    if not content and not attachments:
        raise errors.invalid_arguments("message content or attachments are required")

    mode = _mode_of(lesson)
    history = await _history_for_model(db, lesson.id)
    system_prompt = await _system_prompt_for(db, lesson, student)

    await append_transcript_entry(
        db, lesson.id, Speaker.STUDENT, content or "(attachment)", attachments=attachments or [],
    )

    model_attachments = await resolve_image_attachments(
        db, student.id, attachments or [], settings=settings
    )
    full = ""
    emitted = ""
    async for delta in stream_reply(
        settings=settings, system_prompt=system_prompt,
        history=history, user_message=content, attachments=model_attachments,
    ):
        full += delta
        safe = _safe_visible_prefix(full)
        if len(safe) > len(emitted):
            chunk = safe[len(emitted):]
            emitted = safe
            yield {"delta": chunk}

    clean_reply, assessment = strip_assessment_block(full)
    await append_transcript_entry(db, lesson.id, Speaker.TUTOR, clean_reply)
    await _apply_assessment(db, lesson, assessment, student_answer=content)
    # Background auto-title / rename (strong-referenced task; see _spawn_title_task).
    tutor_turn = sum(1 for m in history if m.get("role") == "assistant") + 1
    _spawn_title_task(_maybe_auto_title_bg(lesson.id, content, clean_reply, settings, tutor_turn))
    lesson.last_activity_at = _utcnow()
    await db.flush()

    state_raw = None
    try:
        state_raw = await graph_service.load_lesson_state(lesson.id)
    except Exception:  # noqa: BLE001
        state_raw = None

    yield {
        "done": True,
        "conversation_id": lesson.id,
        "conversation_mode": mode,
        "content": clean_reply,
        "teaching_state": (state_raw or {}).get("teaching_state"),
    }
