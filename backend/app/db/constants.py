"""Stable string enums shared across the backend."""
from __future__ import annotations


class LessonStatus:
    CREATED = "created"
    LIVE = "live"
    PAUSED = "paused"
    COMPLETED = "completed"
    ABANDONED = "abandoned"
    ERROR = "error"

    ALL = {CREATED, LIVE, PAUSED, COMPLETED, ABANDONED, ERROR}


class Speaker:
    TUTOR = "tutor"
    STUDENT = "student"
    SYSTEM = "system"


class NoteStatus:
    PENDING = "pending"
    READY = "ready"
    FAILED = "failed"


class ConceptStatus:
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"


class RoomStatus:
    SCHEDULED = "scheduled"
    WAITING = "waiting"
    LIVE = "live"
    COMPLETED = "completed"
    CANCELLED = "cancelled"

    ALL = {SCHEDULED, WAITING, LIVE, COMPLETED, CANCELLED}
    # Phase-one management lifecycle only.
    CREATABLE = {SCHEDULED, WAITING}


class RoomAccessMode:
    INVITE_ONLY = "invite_only"
    LINK = "link"

    ALL = {INVITE_ONLY, LINK}


class RoomMemberRole:
    HOST = "host"
    PARTICIPANT = "participant"

    ALL = {HOST, PARTICIPANT}


class RoomMemberStatus:
    JOINED = "joined"
    ONLINE = "online"
    OFFLINE = "offline"
    LEFT = "left"

    ALL = {JOINED, ONLINE, OFFLINE, LEFT}


class BoardEventSource:
    GROK_TOOL = "grok_tool"
    SYSTEM = "system"
    STUDENT = "student"
    #: Legacy engines kept only for historical event replay.
    QWEN_TOOL = "qwen_tool"
    SEGMENT_AI = "segment_ai"


CHALK_COLORS: dict[str, str] = {
    "primary": "#F2F0E8",
    "secondary": "#A8A79E",
    "blue": "#9CC9E3",
    "yellow": "#E8D58C",
    "red": "#E39C9C",
    "green": "#A9D3A0",
}
