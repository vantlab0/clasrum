"""Room creation and management service (Phase One + Phase Two).

Phase Two adds: host start -> single lesson creation, room membership,
join/leave/end lifecycle, and participant-safe room access.
No Grok connection or billing is started here; the host's LessonVoiceSession
remains the only live/billable tutor session.
"""
from __future__ import annotations

import secrets
import string
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.contracts import dtos
from app.contracts.mappers import ensure_utc
from app.core import errors
from app.db.base import utcnow
from app.db.constants import RoomAccessMode, RoomMemberRole, RoomMemberStatus, RoomStatus
from app.db.models import Lesson, Room, RoomDocument, RoomMember, User
from app.lessons import service as lessons_service

_ROOM_CODE_ALPHABET = string.ascii_uppercase + string.digits
_ROOM_CODE_LENGTH = 10
_MAX_CODE_ATTEMPTS = 12

_SCHEDULED_STATUSES = {RoomStatus.SCHEDULED, RoomStatus.WAITING}
_RECENT_STATUSES = {RoomStatus.COMPLETED, RoomStatus.CANCELLED, RoomStatus.LIVE}
_JOINABLE_STATUSES = {RoomStatus.SCHEDULED, RoomStatus.WAITING, RoomStatus.LIVE}
_ACTIVE_MEMBER_STATUSES = {RoomMemberStatus.JOINED, RoomMemberStatus.ONLINE, RoomMemberStatus.OFFLINE}


def _room_code() -> str:
    return "".join(secrets.choice(_ROOM_CODE_ALPHABET) for _ in range(_ROOM_CODE_LENGTH))


async def _allocate_room_code(db: AsyncSession) -> str:
    for _ in range(_MAX_CODE_ATTEMPTS):
        code = _room_code()
        existing = await db.execute(select(Room.id).where(Room.room_code == code))
        if existing.scalar_one_or_none() is None:
            return code
    raise errors.internal_error("Could not allocate a unique room code")


async def _active_member_count(db: AsyncSession, room_id: str) -> int:
    result = await db.execute(
        select(func.count(RoomMember.id)).where(
            RoomMember.room_id == room_id,
            RoomMember.status.in_(_ACTIVE_MEMBER_STATUSES),
        )
    )
    return int(result.scalar_one() or 0)


async def _get_member(
    db: AsyncSession, room_id: str, student_id: str
) -> RoomMember | None:
    result = await db.execute(
        select(RoomMember).where(
            RoomMember.room_id == room_id,
            RoomMember.student_id == student_id,
        )
    )
    return result.scalar_one_or_none()


async def _ensure_host_membership(db: AsyncSession, room: Room) -> RoomMember:
    member = await _get_member(db, room.id, room.host_student_id)
    now = utcnow()
    if member is None:
        member = RoomMember(
            room_id=room.id,
            student_id=room.host_student_id,
            role=RoomMemberRole.HOST,
            status=RoomMemberStatus.JOINED,
            joined_at=now,
            last_seen_at=now,
        )
        db.add(member)
        await db.flush()
        return member
    if member.role != RoomMemberRole.HOST:
        # Never allow role escalation/demotion via stale data.
        member.role = RoomMemberRole.HOST
    if member.status == RoomMemberStatus.LEFT:
        member.status = RoomMemberStatus.JOINED
        member.left_at = None
        member.joined_at = now
    if member.last_seen_at is None:
        member.last_seen_at = now
    db.add(member)
    await db.flush()
    return member


def _room_summary(room: Room, *, participant_count: int = 0, role: str | None = None) -> dtos.RoomSummary:
    return dtos.RoomSummary(
        id=room.id,
        host_student_id=room.host_student_id,
        role=role,
        topic=room.topic,
        subject_category=room.subject_category,
        learning_level=room.learning_level,
        teaching_methodology=room.teaching_methodology,
        lesson_objective=room.lesson_objective,
        objective_mode=room.objective_mode,
        teaching_mode=room.teaching_mode,
        learning_description=_unpack_lesson_config(room.learning_description)[0],
        member_capacity=room.member_capacity,
        duration_minutes=room.duration_minutes,
        scheduled_start_at=ensure_utc(room.scheduled_start_at),
        access_mode=room.access_mode,
        room_code=room.room_code,
        status=room.status,
        lesson_id=room.lesson_id,
        started_at=ensure_utc(room.started_at),
        ended_at=ensure_utc(room.ended_at),
        participant_count=participant_count,
        created_at=ensure_utc(room.created_at) or utcnow(),
        updated_at=ensure_utc(room.updated_at) or utcnow(),
    )


async def room_to_summary(db: AsyncSession, room: Room, *, viewer_id: str | None = None) -> dtos.RoomSummary:
    role = None
    if viewer_id:
        if viewer_id == room.host_student_id:
            role = "host"
        else:
            member = await _get_member(db, room.id, viewer_id)
            role = member.role if member and member.status in _ACTIVE_MEMBER_STATUSES else None
    return _room_summary(room, participant_count=await _active_member_count(db, room.id), role=role)


async def room_to_detail(db: AsyncSession, room: Room) -> dtos.RoomDetail:
    summary = await room_to_summary(db, room)
    return dtos.RoomDetail(**summary.model_dump())


async def create_room(
    db: AsyncSession, student: User, request: dtos.CreateRoomRequest
) -> Room:
    scheduled_start_at = request.scheduled_start_at
    if scheduled_start_at is not None:
        if scheduled_start_at.tzinfo is None:
            scheduled_start_at = scheduled_start_at.replace(tzinfo=timezone.utc)
        scheduled_start_at = scheduled_start_at.astimezone(timezone.utc)
        if scheduled_start_at <= datetime.now(timezone.utc):
            raise errors.invalid_arguments(
                "Scheduled time must be in the future",
                details={"field": "scheduled_start_at"},
            )
        status = RoomStatus.SCHEDULED
    else:
        status = RoomStatus.WAITING

    room = Room(
        host_student_id=student.id,
        topic=request.topic,
        subject_category=request.subject_category,
        learning_level=request.learning_level,
        teaching_methodology=request.teaching_methodology,
        lesson_objective=request.lesson_objective,
        objective_mode=request.objective_mode,
        teaching_mode=request.teaching_mode,
        learning_description=_pack_lesson_config(request.learning_description, request.lesson_config),
        member_capacity=request.member_capacity,
        duration_minutes=request.duration_minutes,
        scheduled_start_at=scheduled_start_at,
        access_mode=request.access_mode,
        room_code=await _allocate_room_code(db),
        status=status,
    )
    db.add(room)
    await db.flush()
    await _ensure_host_membership(db, room)
    return room


async def list_rooms(db: AsyncSession, student: User) -> dtos.RoomListResponse:
    """List rooms the user hosts or has joined (not left)."""
    result = await db.execute(
        select(Room)
        .outerjoin(
            RoomMember,
            (RoomMember.room_id == Room.id) & (RoomMember.student_id == student.id),
        )
        .where(
            (Room.host_student_id == student.id)
            | (RoomMember.status.in_(_ACTIVE_MEMBER_STATUSES))
        )
        .order_by(Room.created_at.desc())
        .distinct()
    )
    rooms = list(result.scalars().all())

    scheduled: list[dtos.RoomSummary] = []
    recent: list[dtos.RoomSummary] = []
    for room in rooms:
        summary = await room_to_summary(db, room, viewer_id=student.id)
        if room.status in _SCHEDULED_STATUSES:
            scheduled.append(summary)
        else:
            recent.append(summary)

    scheduled.sort(
        key=lambda r: (
            r.scheduled_start_at is None,
            r.scheduled_start_at or r.created_at,
        )
    )
    return dtos.RoomListResponse(scheduled=scheduled, recent=recent)


async def get_room_for_user(db: AsyncSession, student: User, room_id: str) -> Room:
    room = await db.get(Room, room_id)
    if room is None:
        raise errors.not_found("Room not found")
    if room.host_student_id == student.id:
        await _ensure_host_membership(db, room)
        return room
    member = await _get_member(db, room_id, student.id)
    if member is None or member.status not in _ACTIVE_MEMBER_STATUSES:
        raise errors.forbidden("You do not have access to this room")
    return room


async def get_room_for_host(db: AsyncSession, student: User, room_id: str) -> Room:
    room = await db.get(Room, room_id)
    if room is None:
        raise errors.not_found("Room not found")
    if room.host_student_id != student.id:
        raise errors.forbidden("Only the host can perform this action")
    await _ensure_host_membership(db, room)
    return room


async def cancel_room(db: AsyncSession, student: User, room_id: str) -> Room:
    room = await get_room_for_host(db, student, room_id)
    if room.status == RoomStatus.CANCELLED:
        return room
    if room.status in {RoomStatus.COMPLETED, RoomStatus.LIVE}:
        raise errors.invalid_arguments(
            "Only scheduled or waiting rooms can be cancelled",
            details={"status": room.status},
        )
    room.status = RoomStatus.CANCELLED
    room.updated_at = utcnow()
    db.add(room)
    await db.flush()
    return room


_AI_CONFIG_MARKER = "\n\n[AI_LESSON_CONFIG]\n"


def _pack_lesson_config(description: str | None, lesson_config: dict | None) -> str | None:
    desc = (description or "").strip() or None
    if not isinstance(lesson_config, dict) or not lesson_config:
        return desc
    try:
        import json as _json
        payload = _json.dumps(lesson_config, ensure_ascii=False, separators=(",", ":"))
    except Exception:
        return desc
    # Keep it bounded.
    if len(payload) > 4000:
        payload = payload[:4000]
    base = desc or ""
    combined = (base + _AI_CONFIG_MARKER + payload).strip()
    return combined[:8000]


def _unpack_lesson_config(description: str | None) -> tuple[str | None, dict | None]:
    if not description:
        return None, None
    marker = _AI_CONFIG_MARKER
    if marker not in description:
        return description, None
    base, _, raw = description.partition(marker)
    base = base.strip() or None
    try:
        import json as _json
        cfg = _json.loads(raw.strip())
        if isinstance(cfg, dict):
            return base, cfg
    except Exception:
        pass
    return base, None


async def _build_lesson_request(room: Room) -> dtos.CreateLessonRequest:
    description, lesson_config = _unpack_lesson_config(room.learning_description)
    return dtos.CreateLessonRequest(
        topic=room.topic,
        learning_level=room.learning_level,
        duration_minutes=room.duration_minutes,
        subject=room.subject_category,
        teaching_mode=room.teaching_mode or "detailed",
        subject_category=room.subject_category,
        teaching_methodology=room.teaching_methodology,
        lesson_objective=room.lesson_objective,
        objective_mode=room.objective_mode,
        student_question=room.topic if room.lesson_objective == "solve_question" else None,
        description=description,
        lesson_config=lesson_config,
    )


async def start_room(db: AsyncSession, student: User, room_id: str) -> tuple[Room, Lesson, dtos.LessonDetail]:
    """Start a room and create its single host lesson (idempotent)."""
    room = await get_room_for_host(db, student, room_id)
    if room.status == RoomStatus.CANCELLED:
        raise errors.invalid_arguments("Cancelled rooms cannot be started")
    if room.status == RoomStatus.COMPLETED:
        raise errors.invalid_arguments("Completed rooms cannot be started")
    if room.status == RoomStatus.LIVE and room.lesson_id:
        lesson = await db.get(Lesson, room.lesson_id)
        if lesson is not None:
            detail = await lessons_service.build_lesson_detail(db, lesson)
            return room, lesson, detail
        # Stale live room without lesson: fall through to recover by creating one.

    if room.status not in {RoomStatus.SCHEDULED, RoomStatus.WAITING, RoomStatus.LIVE}:
        raise errors.invalid_arguments(
            "Room cannot be started in its current state",
            details={"status": room.status},
        )

    # Serialize start for this room row.
    query = select(Room).where(Room.id == room.id)
    bind = db.get_bind()
    if bind is None or bind.dialect.name != "sqlite":
        query = query.with_for_update()
    locked = (await db.execute(query)).scalar_one_or_none()
    if locked is None:
        raise errors.not_found("Room not found")
    room = locked
    if room.host_student_id != student.id:
        raise errors.forbidden("Only the host can perform this action")
    await _ensure_host_membership(db, room)

    if room.status == RoomStatus.LIVE and room.lesson_id:
        lesson = await db.get(Lesson, room.lesson_id)
        if lesson is not None:
            detail = await lessons_service.build_lesson_detail(db, lesson)
            return room, lesson, detail

    if room.status in {RoomStatus.CANCELLED, RoomStatus.COMPLETED}:
        raise errors.invalid_arguments("Room cannot be started in its current state")

    # Create room-owned classroom document in separate room_documents table.
    room_doc = (await db.execute(select(RoomDocument).where(RoomDocument.room_id == room.id))).scalar_one_or_none()
    if room_doc is None:
        room_doc = RoomDocument(
            room_id=room.id,
            host_student_id=student.id,
            topic=room.topic,
            subject=room.subject_category,
            status="active",
            session_metadata={"classroom_mode": "room", "room_id": room.id, "shared_board": True},
        )
        db.add(room_doc)
        await db.flush()

    # Compat backing lesson document for existing board/transcript engine (legacy path).
    lesson_request = await _build_lesson_request(room)
    lesson = await lessons_service.create_lesson(db, student, lesson_request)
    meta = dict(getattr(lesson, "session_metadata", None) or {})
    meta.update({
        "classroom_mode": "room",
        "room_id": room.id,
        "room_document_id": room_doc.id,
        "room_owned": True,
        "shared_board": True,
    })
    lesson.session_metadata = meta
    db.add(lesson)
    detail = await lessons_service.build_lesson_detail(db, lesson)

    now = utcnow()
    room.lesson_id = lesson.id
    room.status = RoomStatus.LIVE
    room.started_at = room.started_at or now
    room.ended_at = None
    room.updated_at = now
    db.add(room)
    await db.flush()
    return room, lesson, detail


async def join_room(db: AsyncSession, student: User, room_code: str) -> tuple[Room, RoomMember]:
    normalized = (room_code or "").strip().upper()
    if not normalized:
        raise errors.invalid_arguments("room_code is required")

    # Lock room row to enforce capacity atomically.
    query = select(Room).where(Room.room_code == normalized)
    bind = db.get_bind()
    if bind is None or bind.dialect.name != "sqlite":
        query = query.with_for_update()
    room = (await db.execute(query)).scalar_one_or_none()
    if room is None:
        raise errors.not_found("Room not found")
    await _ensure_host_membership(db, room)

    if room.status in {RoomStatus.CANCELLED, RoomStatus.COMPLETED}:
        raise errors.invalid_arguments("This room is no longer joinable")
    if room.status not in _JOINABLE_STATUSES:
        raise errors.invalid_arguments("Room is not joinable in its current state")

    existing = await _get_member(db, room.id, student.id)
    now = utcnow()
    if existing is not None:
        if existing.role == RoomMemberRole.HOST:
            # Host is always allowed to re-enter.
            if existing.status == RoomMemberStatus.LEFT:
                existing.status = RoomMemberStatus.JOINED
                existing.left_at = None
            existing.last_seen_at = now
            db.add(existing)
            await db.flush()
            return room, existing
        if existing.status in _ACTIVE_MEMBER_STATUSES:
            existing.last_seen_at = now
            db.add(existing)
            await db.flush()
            return room, existing
        # Reconnect a previously-left participant if capacity allows.
        active_count = await _active_member_count(db, room.id)
        if active_count >= room.member_capacity:
            raise errors.invalid_arguments("This room is full")
        existing.status = RoomMemberStatus.JOINED
        existing.left_at = None
        existing.last_seen_at = now
        existing.joined_at = existing.joined_at or now
        db.add(existing)
        await db.flush()
        return room, existing

    # New participant.
    active_count = await _active_member_count(db, room.id)
    if active_count >= room.member_capacity:
        raise errors.invalid_arguments("This room is full")

    # Access mode: invite_only still allows join by valid code (code is the invite).
    # "link" also allows code join. The code itself is the access token.
    if room.access_mode not in RoomAccessMode.ALL:
        raise errors.invalid_arguments("Room access mode is invalid")

    member = RoomMember(
        room_id=room.id,
        student_id=student.id,
        role=RoomMemberRole.PARTICIPANT,
        status=RoomMemberStatus.JOINED,
        joined_at=now,
        last_seen_at=now,
    )
    db.add(member)
    try:
        async with db.begin_nested():
            await db.flush()
    except IntegrityError:
        # Unique (room_id, student_id) race: fetch and treat as reconnect.
        room = (await db.execute(select(Room).where(Room.room_code == normalized))).scalar_one()
        member = await _get_member(db, room.id, student.id)
        if member is None:
            raise
        if member.status == RoomMemberStatus.LEFT:
            active_count = await _active_member_count(db, room.id)
            if active_count >= room.member_capacity:
                raise errors.invalid_arguments("This room is full")
            member.status = RoomMemberStatus.JOINED
            member.left_at = None
        member.last_seen_at = utcnow()
        db.add(member)
        await db.flush()
    return room, member


async def leave_room(db: AsyncSession, student: User, room_id: str) -> Room:
    room = await db.get(Room, room_id)
    if room is None:
        raise errors.not_found("Room not found")
    member = await _get_member(db, room_id, student.id)
    if member is None:
        raise errors.forbidden("You are not a member of this room")
    if member.role == RoomMemberRole.HOST:
        raise errors.invalid_arguments("Host cannot leave the room; end it instead")
    if member.status != RoomMemberStatus.LEFT:
        member.status = RoomMemberStatus.LEFT
        member.left_at = utcnow()
        member.last_seen_at = utcnow()
        db.add(member)
        await db.flush()
    return room


async def end_room(db: AsyncSession, student: User, room_id: str) -> tuple[Room, Lesson | None]:
    room = await get_room_for_host(db, student, room_id)
    # Lock for idempotent end.
    query = select(Room).where(Room.id == room.id)
    bind = db.get_bind()
    if bind is None or bind.dialect.name != "sqlite":
        query = query.with_for_update()
    locked = (await db.execute(query)).scalar_one_or_none()
    if locked is None:
        raise errors.not_found("Room not found")
    room = locked
    if room.host_student_id != student.id:
        raise errors.forbidden("Only the host can perform this action")

    if room.status == RoomStatus.COMPLETED:
        lesson = await db.get(Lesson, room.lesson_id) if room.lesson_id else None
        return room, lesson
    if room.status == RoomStatus.CANCELLED:
        raise errors.invalid_arguments("Cancelled rooms cannot be ended")

    lesson: Lesson | None = None
    if room.lesson_id:
        lesson = await db.get(Lesson, room.lesson_id)
        # Force final board snapshot for rewatch/rejoin history (Phase 4).
        if lesson is not None:
            try:
                from app.board.service import board_service
                await board_service.create_snapshot(db, lesson.id, force=True)
            except Exception:
                pass
        if lesson is not None and lesson.status not in {"completed", "abandoned"}:
            lesson = await lessons_service.end_lesson(db, lesson, "room_ended")

    # Mark room document ended too.
    room_doc = (await db.execute(select(RoomDocument).where(RoomDocument.room_id == room.id))).scalar_one_or_none()
    if room_doc is not None:
        room_doc.status = "completed"
        room_doc.updated_at = utcnow()
        db.add(room_doc)

    now = utcnow()
    room.status = RoomStatus.COMPLETED
    room.ended_at = room.ended_at or now
    room.updated_at = now
    db.add(room)
    await db.flush()
    return room, lesson


async def list_members(db: AsyncSession, student: User, room_id: str) -> dtos.RoomMembersResponse:
    room = await get_room_for_user(db, student, room_id)
    result = await db.execute(
        select(RoomMember, User.display_name)
        .join(User, User.id == RoomMember.student_id)
        .where(RoomMember.room_id == room.id)
        .order_by(RoomMember.joined_at.asc())
    )
    members: list[dtos.RoomMemberSummary] = []
    active_count = 0
    for member, display_name in result.all():
        if member.status in _ACTIVE_MEMBER_STATUSES:
            active_count += 1
        members.append(
            dtos.RoomMemberSummary(
                student_id=member.student_id,
                role=member.role,
                status=member.status,
                display_name=display_name,
                joined_at=ensure_utc(member.joined_at) or utcnow(),
                last_seen_at=ensure_utc(member.last_seen_at),
                left_at=ensure_utc(member.left_at),
            )
        )
    return dtos.RoomMembersResponse(room_id=room.id, members=members, participant_count=active_count)


async def get_room_by_code(db: AsyncSession, room_code: str) -> Room | None:
    normalized = (room_code or "").strip().upper()
    if not normalized:
        return None
    result = await db.execute(select(Room).where(Room.room_code == normalized))
    return result.scalar_one_or_none()


async def get_room_for_participant_ws(
    db: AsyncSession, *, room_id: str, student_id: str
) -> tuple[Room, RoomMember]:
    room = await db.get(Room, room_id)
    if room is None:
        raise errors.not_found("Room not found")
    member = await _get_member(db, room_id, student_id)
    if member is None or member.status not in _ACTIVE_MEMBER_STATUSES:
        raise errors.forbidden("You are not a member of this room")
    if room.status not in {RoomStatus.LIVE, RoomStatus.WAITING, RoomStatus.SCHEDULED}:
        raise errors.invalid_arguments("Room is not active")
    return room, member
