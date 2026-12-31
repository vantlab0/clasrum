"""Database models — logical schema per docs/CONTRACTS.md §8.

Ownership rules:
* `lessons.student_id` is the ownership root: every child row is scoped through it.
* Board events + snapshots are append-only (no updates to event rows).
* LangGraph checkpoints (managed by the library) stay authoritative for teaching
  state; `lesson_checkpoints` here is only a resume index.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, IdMixin, TimestampMixin, new_id, utcnow


class User(IdMixin, TimestampMixin, Base):
    __tablename__ = "users"

    email: Mapped[str] = mapped_column(String(320), unique=True, index=True, nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), default="Student", nullable=False)
    default_level: Mapped[str] = mapped_column(String(32), default="high_school", nullable=False)
    default_duration_minutes: Mapped[int] = mapped_column(Integer, default=20, nullable=False)
    preferences: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Date of birth for the 18+ registration gate (US launch). Nullable for
    # pre-existing and social-provider accounts created before the gate.
    birth_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    profile: Mapped["StudentLearningProfile | None"] = relationship(
        back_populates="student", uselist=False, cascade="all, delete-orphan"
    )
    lessons: Mapped[list["Lesson"]] = relationship(
        back_populates="student", cascade="all, delete-orphan"
    )


class StudentLearningProfile(IdMixin, TimestampMixin, Base):
    __tablename__ = "student_learning_profiles"

    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    level: Mapped[str] = mapped_column(String(32), default="high_school", nullable=False)
    subjects_studied: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    preferred_duration_minutes: Mapped[int] = mapped_column(Integer, default=20, nullable=False)
    strengths: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    weaknesses: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)

    student: Mapped[User] = relationship(back_populates="profile")


class StudentConceptMastery(IdMixin, TimestampMixin, Base):
    __tablename__ = "student_concept_mastery"
    __table_args__ = (
        UniqueConstraint("student_id", "subject", "concept", name="uq_mastery_student_subject_concept"),
        Index("ix_mastery_student_subject", "student_id", "subject"),
    )

    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    subject: Mapped[str] = mapped_column(String(120), nullable=False)
    concept: Mapped[str] = mapped_column(String(240), nullable=False)
    mastery_level: Mapped[int] = mapped_column(Integer, default=0, nullable=False)  # 0..5
    status: Mapped[str] = mapped_column(String(32), default="not_started", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    correct_answers: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    misconceptions: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    last_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class StudentLearningObservation(IdMixin, Base):
    __tablename__ = "student_learning_observations"
    __table_args__ = (Index("ix_observation_student", "student_id", "created_at"),)

    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    lesson_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="CASCADE"), nullable=True
    )
    subject: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    concept: Mapped[str] = mapped_column(String(240), default="", nullable=False)
    kind: Mapped[str] = mapped_column(String(48), default="observation", nullable=False)
    observation: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class Lesson(IdMixin, TimestampMixin, Base):
    __tablename__ = "lessons"
    __table_args__ = (Index("ix_lesson_student_status", "student_id", "status"),)

    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    topic: Mapped[str] = mapped_column(String(500), nullable=False)
    subject: Mapped[str | None] = mapped_column(String(120), nullable=True)
    learning_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    learning_level: Mapped[str] = mapped_column(String(32), default="high_school", nullable=False)
    duration_minutes: Mapped[int] = mapped_column(Integer, default=20, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="created", nullable=False)
    current_concept: Mapped[str | None] = mapped_column(String(240), nullable=True)
    progress: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    board_revision: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_board_sequence: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    elapsed_seconds: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Structured lessons default to topic_learning; MiniGPT conversations set
    # their conversation mode explicitly. (The former general_chat default
    # mislabelled every live lesson, hiding them from Recent Sessions.)
    mode: Mapped[str] = mapped_column(String(32), default="topic_learning", nullable=False)
    # MiniGPT topic-learning context (server-authoritative; nullable for general chat).
    course_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    course_title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    topic_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    topic_title: Mapped[str | None] = mapped_column(String(500), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_activity_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Actual Qwen realtime usage reported in response.done events, accumulated
    # by the realtime hub (input/output split; total is derived). Zero for
    # lessons taught before usage capture existed.
    input_tokens: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    input_text_tokens: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    input_audio_tokens: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    output_text_tokens: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    output_audio_tokens: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    total_tokens: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    # Accumulated connected (live) seconds across all sockets of this lesson.
    # Unlike ended_at-started_at this excludes time the lesson sat paused or
    # was reopened days later, so it is the correct "time spent" measure.
    live_seconds: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # Content tokens actually introduced by this session: each response's
    # output plus the growth of its history-inclusive input (the system
    # prompt/tool schemas are counted once, when first seen — NOT re-counted
    # on every response the way Alibaba bills them). This is the user-facing
    # "tokens used in this session"; input/output_tokens above remain the
    # billed sums. Zero for lessons taught before content tracking existed.
    content_tokens: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    notes_prompted: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    session_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)

    student: Mapped[User] = relationship(back_populates="lessons")
    plan: Mapped["LessonPlan | None"] = relationship(
        back_populates="lesson", uselist=False, cascade="all, delete-orphan"
    )
    transcript: Mapped["LessonTranscript | None"] = relationship(
        back_populates="lesson", uselist=False, cascade="all, delete-orphan"
    )
    notes: Mapped[list["LessonNote"]] = relationship(
        back_populates="lesson", cascade="all, delete-orphan"
    )
    flashcard_sets: Mapped[list["LessonFlashcardSet"]] = relationship(
        back_populates="lesson", cascade="all, delete-orphan"
    )
    watch_history: Mapped[list["VideoWatchHistory"]] = relationship(
        back_populates="lesson", cascade="all, delete-orphan"
    )


class LessonPlan(IdMixin, TimestampMixin, Base):
    __tablename__ = "lesson_plans"

    lesson_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    objectives: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    concepts: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    is_final: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Full structured lesson plan (prerequisites, stages, examples, checks,
    # exercises, final assessment, completion criteria). objectives/concepts
    # remain mirrored for backwards compatibility.
    plan: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)

    lesson: Mapped[Lesson] = relationship(back_populates="plan")


class LessonCheckpoint(IdMixin, TimestampMixin, Base):
    __tablename__ = "lesson_checkpoints"

    lesson_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    langgraph_thread_id: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class LessonTranscript(IdMixin, TimestampMixin, Base):
    __tablename__ = "lesson_transcripts"

    lesson_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    entry_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_sequence: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    lesson: Mapped[Lesson] = relationship(back_populates="transcript")
    entries: Mapped[list["LessonTranscriptEntry"]] = relationship(
        back_populates="transcript", cascade="all, delete-orphan", order_by="LessonTranscriptEntry.sequence"
    )


class LessonTranscriptEntry(IdMixin, Base):
    __tablename__ = "lesson_transcript_entries"
    __table_args__ = (UniqueConstraint("lesson_id", "sequence", name="uq_transcript_lesson_seq"),)

    lesson_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False
    )
    room_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    transcript_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lesson_transcripts.id", ondelete="CASCADE"), nullable=False
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    speaker: Mapped[str] = mapped_column(String(16), nullable=False)  # tutor|student|system
    text: Mapped[str] = mapped_column(Text, nullable=False)
    attachments: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column("metadata", JSON, nullable=True)

    transcript: Mapped[LessonTranscript] = relationship(back_populates="entries")


class LessonBoardEvent(IdMixin, Base):
    __tablename__ = "lesson_board_events"
    __table_args__ = (
        UniqueConstraint("lesson_id", "sequence", name="uq_board_event_lesson_seq"),
        UniqueConstraint("event_id", name="uq_board_event_event_id"),
        Index("ix_board_event_lesson_seq", "lesson_id", "sequence"),
    )

    lesson_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False
    )
    room_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    type: Mapped[str] = mapped_column(String(48), nullable=False)
    element_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    board_revision: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    depends_on: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    source: Mapped[str] = mapped_column(String(24), default="qwen_tool", nullable=False)
    animate: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class LessonBoardSnapshot(IdMixin, Base):
    __tablename__ = "lesson_board_snapshots"
    __table_args__ = (
        UniqueConstraint("lesson_id", "revision", name="uq_board_snapshot_lesson_rev"),
    )

    lesson_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False
    )
    room_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    last_sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    document: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class LessonAssessment(IdMixin, Base):
    __tablename__ = "lesson_assessments"
    __table_args__ = (Index("ix_assessment_lesson", "lesson_id"),)

    lesson_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False
    )
    concept: Mapped[str] = mapped_column(String(240), default="", nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    expected_answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    student_answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    correct: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    feedback: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)


class LessonNote(IdMixin, TimestampMixin, Base):
    __tablename__ = "lesson_notes"
    __table_args__ = (Index("ix_note_lesson", "lesson_id"),)

    #: Nullable: notes can be authored standalone or generated from a session.
    lesson_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="CASCADE"), nullable=True
    )
    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    subject: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="pending", nullable=False)
    content_markdown: Mapped[str | None] = mapped_column(Text, nullable=True)
    sections: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    source_transcript_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    board_reference: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    generated_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    lesson: Mapped[Lesson | None] = relationship(back_populates="notes")


class LessonFlashcardSet(IdMixin, TimestampMixin, Base):
    __tablename__ = "lesson_flashcard_sets"
    __table_args__ = (Index("ix_flashcard_set_lesson", "lesson_id"),)

    lesson_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False
    )
    #: Optional note this set was generated from (Notes integration).
    note_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("lesson_notes.id", ondelete="SET NULL"), nullable=True
    )
    topic: Mapped[str] = mapped_column(String(500), nullable=False)
    subject: Mapped[str | None] = mapped_column(String(120), nullable=True)
    class_level: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="pending", nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    generated_by: Mapped[str | None] = mapped_column(String(120), nullable=True)

    lesson: Mapped["Lesson"] = relationship(back_populates="flashcard_sets")
    flashcards: Mapped[list["LessonFlashcard"]] = relationship(
        back_populates="flashcard_set", cascade="all, delete-orphan"
    )


class LessonFlashcard(IdMixin, TimestampMixin, Base):
    __tablename__ = "lesson_flashcards"
    __table_args__ = (Index("ix_flashcard_set", "flashcard_set_id"),)

    flashcard_set_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lesson_flashcard_sets.id", ondelete="CASCADE"), nullable=False
    )
    question: Mapped[str] = mapped_column(String(500), nullable=False)
    answer: Mapped[str] = mapped_column(String(1000), nullable=False)
    explanation: Mapped[str | None] = mapped_column(Text, nullable=True)
    order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    flashcard_set: Mapped["LessonFlashcardSet"] = relationship(
        back_populates="flashcards"
    )


class QuizAttempt(IdMixin, TimestampMixin, Base):
    """A generated quiz, its answers and the student's submitted result.

    Persisted so Notes can reopen previous tests and review explanations; the
    lesson and note are both optional references (deleting one keeps history).
    """

    __tablename__ = "quiz_attempts"
    __table_args__ = (
        Index("ix_quiz_attempt_student_created", "student_id", "created_at"),
        Index("ix_quiz_attempt_lesson", "lesson_id"),
        Index("ix_quiz_attempt_note", "note_id"),
    )

    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    lesson_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="SET NULL"), nullable=True
    )
    note_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("lesson_notes.id", ondelete="SET NULL"), nullable=True
    )
    topic: Mapped[str] = mapped_column(String(500), nullable=False)
    subject: Mapped[str | None] = mapped_column(String(120), nullable=True)
    class_level: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # ready | submitted
    status: Mapped[str] = mapped_column(String(16), default="ready", nullable=False)
    questions: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    answers: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list, nullable=False)
    total_questions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    correct_answers: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    percentage: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    time_taken_seconds: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class VideoWatchHistory(IdMixin, TimestampMixin, Base):
    __tablename__ = "video_watch_history"
    __table_args__ = (
        Index("ix_watch_history_lesson_video", "lesson_id", "video_id"),
        Index("ix_watch_history_watched_at", "watched_at"),
    )

    lesson_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False
    )
    video_id: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    thumbnail_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    channel_title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    search_query: Mapped[str] = mapped_column(String(500), nullable=False)
    watched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

    lesson: Mapped["Lesson"] = relationship(back_populates="watch_history")


class VideoSearchCache(IdMixin, TimestampMixin, Base):
    __tablename__ = "video_search_cache"
    __table_args__ = (
        Index("ix_search_cache_key", "cache_key", unique=True),
        Index("ix_search_cache_cached_at", "cached_at"),
    )

    cache_key: Mapped[str] = mapped_column(String(255), nullable=False)
    cached_data: Mapped[str] = mapped_column(Text, nullable=False)
    cached_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)

class Room(IdMixin, TimestampMixin, Base):
    __tablename__ = "rooms"
    __table_args__ = (
        Index("ix_room_host_status", "host_student_id", "status"),
        Index("ix_room_host_created", "host_student_id", "created_at"),
        UniqueConstraint("room_code", name="uq_room_room_code"),
        UniqueConstraint("lesson_id", name="uq_room_lesson_id"),
    )

    host_student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    lesson_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="SET NULL"), nullable=True
    )
    topic: Mapped[str] = mapped_column(String(500), nullable=False)
    subject_category: Mapped[str | None] = mapped_column(String(64), nullable=True)
    learning_level: Mapped[str] = mapped_column(String(32), default="high_school", nullable=False)
    teaching_methodology: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lesson_objective: Mapped[str | None] = mapped_column(String(32), nullable=True)
    objective_mode: Mapped[str | None] = mapped_column(String(32), nullable=True)
    teaching_mode: Mapped[str] = mapped_column(String(32), default="detailed", nullable=False)
    learning_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    member_capacity: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False)
    scheduled_start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    access_mode: Mapped[str] = mapped_column(String(32), default="invite_only", nullable=False)
    room_code: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="scheduled", nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    host: Mapped[User] = relationship("User")
    lesson: Mapped["Lesson | None"] = relationship("Lesson")
    members: Mapped[list["RoomMember"]] = relationship(
        back_populates="room", cascade="all, delete-orphan"
    )


class RoomMember(IdMixin, TimestampMixin, Base):
    __tablename__ = "room_members"
    __table_args__ = (
        UniqueConstraint("room_id", "student_id", name="uq_room_member_room_student"),
        Index("ix_room_member_room", "room_id"),
        Index("ix_room_member_student", "student_id"),
    )

    room_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False
    )
    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    left_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    room: Mapped[Room] = relationship(back_populates="members")
    student: Mapped[User] = relationship("User")



class RoomSpeakingLease(Base):
    __tablename__ = "room_speaking_leases"

    room_id: Mapped[str] = mapped_column(String(36), ForeignKey("rooms.id", ondelete="CASCADE"), primary_key=True)
    participant_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    display_name: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    connection_id: Mapped[str] = mapped_column(String(64), nullable=False)
    turn_id: Mapped[str] = mapped_column(String(64), nullable=False)
    lease_id: Mapped[str] = mapped_column(String(64), nullable=False)
    acquired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)


class RoomDocument(IdMixin, TimestampMixin, Base):
    """Room-owned classroom document (separate from 1:1 lessons)."""
    __tablename__ = "room_documents"

    room_id: Mapped[str] = mapped_column(String(36), ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False, unique=True)
    host_student_id: Mapped[str] = mapped_column(String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    topic: Mapped[str] = mapped_column(String(500), default="Room lesson", nullable=False)
    subject: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)
    last_board_sequence: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    board_revision: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    session_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)

class Course(IdMixin, TimestampMixin, Base):
    """A student's learning course (topic library root). Owned by one student."""

    __tablename__ = "courses"
    __table_args__ = (Index("ix_course_student", "student_id"),)

    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    subject: Mapped[str | None] = mapped_column(String(120), nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    artwork_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    order_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    topics: Mapped[list["CourseTopic"]] = relationship(
        back_populates="course", cascade="all, delete-orphan",
        order_by="CourseTopic.order_index",
    )


class CourseTopic(IdMixin, TimestampMixin, Base):
    """One topic inside a course. Ordering preserved by order_index."""

    __tablename__ = "course_topics"
    __table_args__ = (Index("ix_course_topic_course", "course_id"),)

    course_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("courses.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    order_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    course: Mapped[Course] = relationship(back_populates="topics")


class Upload(IdMixin, TimestampMixin, Base):
    """A student-uploaded file (MiniGPT attachments, course artwork, …)."""

    __tablename__ = "uploads"
    __table_args__ = (Index("ix_upload_student", "student_id"),)

    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    filename: Mapped[str] = mapped_column(String(500), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(200), default="application/octet-stream", nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    storage_path: Mapped[str] = mapped_column(String(1000), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), default="file", nullable=False)  # image|document|file


# ---------------------------------------------------------------------------
# Wallet (Bachs bank-transfer checkout top-ups -> internal balance)
#
# Money is stored as integer kobo (NGN minor units) internally; decimal
# strings ("200.00") are only used at the Bachs API boundary. Balances are
# derived from the append-only WalletTransaction ledger AND mirrored on
# Wallet.balance_kobo for atomic conditional debits.
# ---------------------------------------------------------------------------


class Wallet(IdMixin, TimestampMixin, Base):
    __tablename__ = "wallets"

    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    currency: Mapped[str] = mapped_column(String(3), default="NGN", nullable=False)
    balance_kobo: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    # Parallel USD pool (minor units/cents) for US-market top-ups via Bachs
    # USD_CARD checkout. Live billing prefers this pool when it covers a
    # minute; NGN pool remains the fallback (see payments.live_billing).
    balance_usd_cents: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)


class WalletTransaction(IdMixin, TimestampMixin, Base):
    """Append-only wallet ledger entry (credits positive, debits negative)."""

    __tablename__ = "wallet_transactions"
    __table_args__ = (
        UniqueConstraint("reference", name="uq_wallet_txn_reference"),
        UniqueConstraint("bachs_charge_id", name="uq_wallet_txn_charge"),
        Index("ix_wallet_txn_student_created", "student_id", "created_at"),
    )

    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # topup_credit | lesson_debit | lesson_refund | adjustment
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    amount_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    balance_after_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Idempotency/business key, e.g. "topup:<topup_id>" / "lesson:<lesson_id>".
    reference: Mapped[str] = mapped_column(String(128), nullable=False)
    bachs_charge_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    bachs_checkout_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    lesson_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="SET NULL"), nullable=True
    )
    topup_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("wallet_topups.id", ondelete="SET NULL"), nullable=True
    )
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class WalletTopup(IdMixin, TimestampMixin, Base):
    """One Bachs bank-transfer checkout created to fund a wallet."""

    __tablename__ = "wallet_topups"
    __table_args__ = (
        UniqueConstraint("reference", name="uq_wallet_topup_reference"),
        UniqueConstraint("bachs_charge_id", name="uq_wallet_topup_charge"),
        Index("ix_wallet_topup_student_created", "student_id", "created_at"),
    )

    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Our reference sent to Bachs and echoed back on the webhook
    # (unique per Bachs account, max 128 chars).
    reference: Mapped[str] = mapped_column(String(128), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="NGN", nullable=False)
    # Gross amount the user asked to pay, in kobo.
    amount_kobo: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Amount actually credited to the wallet (settlement_amount) once paid.
    credited_kobo: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    processing_fee_kobo: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # pending | credited | failed | expired
    status: Mapped[str] = mapped_column(String(24), default="pending", nullable=False)
    bachs_checkout_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    bachs_charge_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    checkout_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class BachsWebhookEvent(IdMixin, TimestampMixin, Base):
    """Every verified Bachs webhook delivery, kept for dedupe + reconciliation."""

    __tablename__ = "bachs_webhook_events"
    __table_args__ = (UniqueConstraint("event_id", name="uq_bachs_event_id"),)

    event_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    bachs_charge_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    bachs_checkout_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    reference: Mapped[str | None] = mapped_column(String(128), nullable=True)
    processed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    # Raw event envelope as delivered (already signature-verified).
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


# ---------------------------------------------------------------------------
# Bachs subscriptions (MingBai Unlimited) — replaces the wallet top-up model.
# One current subscription row per student, upserted whole from Bachs
# `customer.subscription.*` webhooks. The legacy wallet tables above stay
# in the database untouched as historical ledger records; no new wallet
# rows are written anymore.
# ---------------------------------------------------------------------------


class Subscription(IdMixin, TimestampMixin, Base):
    """A student's Bachs subscription, mirrored from webhook state."""

    __tablename__ = "subscriptions"

    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    bachs_subscription_id: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, index=True
    )
    bachs_customer_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    bachs_product_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # trialing | active | past_due | unpaid | canceled | paused
    status: Mapped[str] = mapped_column(String(24), default="none", nullable=False)
    amount_usd_cents: Mapped[int] = mapped_column(BigInteger, default=2900, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="USD", nullable=False)
    current_period_start: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    current_period_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    next_billed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    trial_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    cancel_at_period_end: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    canceled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # Last webhook summary (status-change diagnostics; not money-critical).
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class SubscriptionDailyUsage(IdMixin, TimestampMixin, Base):
    """Seconds of live tutoring consumed per student per UTC day."""

    __tablename__ = "subscription_daily_usage"
    __table_args__ = (
        UniqueConstraint("student_id", "usage_date", name="uq_sub_usage_student_date"),
    )

    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    usage_date: Mapped[date] = mapped_column(Date, nullable=False)
    seconds_used: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)


class KvConfig(IdMixin, TimestampMixin, Base):
    """Tiny key/value store for deploy-time configuration (e.g. the Bachs
    subscription product id, lazily created once and persisted here)."""

    __tablename__ = "kv_configs"

    key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    value: Mapped[str] = mapped_column(String(255), default="", nullable=False)


# ---------------------------------------------------------------------------
# Historical segment-engine tables (retained for production data; the
# Grok Live Voice architecture no longer writes them)
#
# Every row is lesson-scoped; the lesson's student_id remains the ownership
# root.  JSON columns hold validated contract objects (never raw model text),
# and board operation rows reference the authoritative board event.
# ---------------------------------------------------------------------------


class LessonRoadmapRow(IdMixin, TimestampMixin, Base):
    __tablename__ = "lesson_roadmaps"
    __table_args__ = (
        UniqueConstraint("lesson_id", "version", name="uq_roadmap_lesson_version"),
        Index("ix_roadmap_lesson", "lesson_id"),
    )

    lesson_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    topic: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="ready", nullable=False)
    roadmap: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class LessonSegmentRow(IdMixin, TimestampMixin, Base):
    __tablename__ = "lesson_segments"
    __table_args__ = (
        Index("ix_segment_lesson_sequence", "lesson_id", "sequence"),
        Index("ix_segment_lesson_status", "lesson_id", "status"),
    )

    lesson_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False
    )
    roadmap_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("lesson_roadmaps.id", ondelete="SET NULL"), nullable=True
    )
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="generated", nullable=False)
    speculative: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    context_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    segment: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    generation_status: Mapped[str] = mapped_column(String(24), default="ready", nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class LessonSegmentOperationRow(IdMixin, TimestampMixin, Base):
    __tablename__ = "lesson_segment_operations"
    __table_args__ = (
        UniqueConstraint("operation_id", name="uq_segment_operation_id"),
        Index("ix_segment_op_segment", "segment_id"),
    )

    lesson_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False
    )
    segment_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lesson_segments.id", ondelete="CASCADE"), nullable=False
    )
    operation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    tool: Mapped[str] = mapped_column(String(16), nullable=False)  # write | draw
    status: Mapped[str] = mapped_column(String(24), default="pending", nullable=False)
    board_event_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    board_sequence: Mapped[int | None] = mapped_column(Integer, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class LessonSpeechUtteranceRow(IdMixin, TimestampMixin, Base):
    __tablename__ = "lesson_speech_utterances"
    __table_args__ = (
        UniqueConstraint("utterance_id", name="uq_speech_utterance_id"),
        Index("ix_speech_lesson_segment", "lesson_id", "segment_id"),
    )

    lesson_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False
    )
    segment_id: Mapped[str] = mapped_column(String(36), nullable=False)
    utterance_id: Mapped[str] = mapped_column(String(64), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), default="grok_tts", nullable=False)
    voice: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="pending", nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    audio_seconds: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class LessonInterruptionFrameRow(IdMixin, TimestampMixin, Base):
    __tablename__ = "lesson_interruption_frames"
    __table_args__ = (Index("ix_interruption_lesson_status", "lesson_id", "status"),)

    lesson_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False
    )
    frame_id: Mapped[str] = mapped_column(String(64), nullable=False)
    depth: Mapped[int] = mapped_column(Integer, nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    answer_segment_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cursor: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="open", nullable=False)


class LessonTeachingSessionRow(IdMixin, TimestampMixin, Base):
    """Resumable orchestrator state (lesson cursor + interruption stack)."""

    __tablename__ = "lesson_teaching_sessions"
    __table_args__ = (UniqueConstraint("lesson_id", name="uq_teaching_session_lesson"),)

    lesson_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="CASCADE"), nullable=False
    )
    phase: Mapped[str] = mapped_column(String(24), default="PLANNING", nullable=False)
    cursor: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    last_event_sequence: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(24), default="active", nullable=False)


class ProviderUsageRecord(IdMixin, TimestampMixin, Base):
    """Per-call provider usage for cost tracking and future wallet enforcement."""

    __tablename__ = "provider_usage_records"
    __table_args__ = (
        Index("ix_usage_lesson_provider", "lesson_id", "provider"),
        Index("ix_usage_student_created", "student_id", "created_at"),
    )

    student_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    lesson_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="SET NULL"), nullable=True
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    purpose: Mapped[str] = mapped_column(String(32), default="teaching", nullable=False)
    input_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    input_text_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    input_audio_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    output_text_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    output_audio_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    cached_tokens: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    audio_seconds: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    requests: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    #: Cost accounting: integer minor units, never floats. ``cost_kind`` says
    #: whether the number is an estimate or an invoiced/actual provider cost.
    cost_minor: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    cost_currency: Mapped[str] = mapped_column(String(3), default="USD", nullable=False)
    cost_kind: Mapped[str] = mapped_column(String(16), default="estimated", nullable=False)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    billing_session_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


# Register the tutoring-billing tables on the same metadata. Imported last so
# the module above can reference the lesson/user tables by name.
from app.db.billing_models import (  # noqa: E402,F401
    BillingAuditLog,
    BillingConfig,
    BillingCredit,
    BillingLedgerEntry,
    BillingPayment,
    BillingPrice,
    BillingProduct,
    BillingSession,
    BillingSubscription,
    BillingWallet,
    BillingWebhookEvent,
)

from app.db.benchmark_models import (  # noqa: E402,F401
    BenchmarkSession,
    BenchmarkTurn,
)

