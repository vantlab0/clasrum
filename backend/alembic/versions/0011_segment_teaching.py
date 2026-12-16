"""Segment-based teaching engine persistence.

Creates the lesson-scoped tables owned by the new teaching architecture:

* ``lesson_roadmaps``            versioned teaching roadmaps
* ``lesson_segments``           generated LessonSegments + status/version
* ``lesson_segment_operations`` DRAW/WRITE associations to board events
* ``lesson_speech_utterances``  Grok TTS utterances (ids, chunks, status)
* ``lesson_interruption_frames`` persisted interruption stack
* ``lesson_teaching_sessions``  resumable cursor/orchestrator snapshot
* ``provider_usage_records``    per-provider cost tracking

Revision ID: 0011_segment_teaching
Revises: 0010_subscription
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0011_segment_teaching"
down_revision: Union[str, None] = "0010_subscription"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    ]


def upgrade() -> None:
    existing = _tables()

    if "lesson_roadmaps" not in existing:
        op.create_table(
            "lesson_roadmaps",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("lesson_id", sa.String(36), nullable=False),
            sa.Column("version", sa.Integer, nullable=False, server_default="1"),
            sa.Column("topic", sa.String(500), nullable=False, server_default=""),
            sa.Column("status", sa.String(24), nullable=False, server_default="ready"),
            sa.Column("roadmap", sa.JSON, nullable=False, server_default="{}"),
            *_timestamps(),
            sa.ForeignKeyConstraint(["lesson_id"], ["lessons.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("lesson_id", "version", name="uq_roadmap_lesson_version"),
        )
        op.create_index("ix_roadmap_lesson", "lesson_roadmaps", ["lesson_id"])

    if "lesson_segments" not in existing:
        op.create_table(
            "lesson_segments",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("lesson_id", sa.String(36), nullable=False),
            sa.Column("roadmap_id", sa.String(36), nullable=True),
            sa.Column("sequence", sa.Integer, nullable=False),
            sa.Column("version", sa.Integer, nullable=False, server_default="1"),
            sa.Column("status", sa.String(24), nullable=False, server_default="generated"),
            sa.Column("speculative", sa.Boolean, nullable=False, server_default=sa.false()),
            sa.Column("context_hash", sa.String(64), nullable=True),
            sa.Column("segment", sa.JSON, nullable=False, server_default="{}"),
            sa.Column("generation_status", sa.String(24), nullable=False, server_default="ready"),
            sa.Column("error", sa.Text, nullable=True),
            *_timestamps(),
            sa.ForeignKeyConstraint(["lesson_id"], ["lessons.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["roadmap_id"], ["lesson_roadmaps.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_segment_lesson_sequence", "lesson_segments", ["lesson_id", "sequence"])
        op.create_index("ix_segment_lesson_status", "lesson_segments", ["lesson_id", "status"])

    if "lesson_segment_operations" not in existing:
        op.create_table(
            "lesson_segment_operations",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("lesson_id", sa.String(36), nullable=False),
            sa.Column("segment_id", sa.String(36), nullable=False),
            sa.Column("operation_id", sa.String(64), nullable=False),
            sa.Column("tool", sa.String(16), nullable=False),
            sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
            sa.Column("board_event_id", sa.String(64), nullable=True),
            sa.Column("board_sequence", sa.Integer, nullable=True),
            sa.Column("error", sa.Text, nullable=True),
            *_timestamps(),
            sa.ForeignKeyConstraint(["lesson_id"], ["lessons.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["segment_id"], ["lesson_segments.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("operation_id", name="uq_segment_operation_id"),
        )
        op.create_index("ix_segment_op_segment", "lesson_segment_operations", ["segment_id"])

    if "lesson_speech_utterances" not in existing:
        op.create_table(
            "lesson_speech_utterances",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("lesson_id", sa.String(36), nullable=False),
            sa.Column("segment_id", sa.String(36), nullable=False),
            sa.Column("utterance_id", sa.String(64), nullable=False),
            sa.Column("provider", sa.String(32), nullable=False, server_default="grok_tts"),
            sa.Column("voice", sa.String(64), nullable=True),
            sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
            sa.Column("text", sa.Text, nullable=False),
            sa.Column("chunk_count", sa.Integer, nullable=False, server_default="0"),
            sa.Column("audio_seconds", sa.Float, nullable=False, server_default="0"),
            sa.Column("error", sa.Text, nullable=True),
            *_timestamps(),
            sa.ForeignKeyConstraint(["lesson_id"], ["lessons.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("utterance_id", name="uq_speech_utterance_id"),
        )
        op.create_index("ix_speech_lesson_segment", "lesson_speech_utterances", ["lesson_id", "segment_id"])

    if "lesson_interruption_frames" not in existing:
        op.create_table(
            "lesson_interruption_frames",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("lesson_id", sa.String(36), nullable=False),
            sa.Column("frame_id", sa.String(64), nullable=False),
            sa.Column("depth", sa.Integer, nullable=False),
            sa.Column("question", sa.Text, nullable=False),
            sa.Column("answer_segment_id", sa.String(64), nullable=True),
            sa.Column("cursor", sa.JSON, nullable=False, server_default="{}"),
            sa.Column("status", sa.String(24), nullable=False, server_default="open"),
            *_timestamps(),
            sa.ForeignKeyConstraint(["lesson_id"], ["lessons.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_interruption_lesson_status", "lesson_interruption_frames", ["lesson_id", "status"])

    if "lesson_teaching_sessions" not in existing:
        op.create_table(
            "lesson_teaching_sessions",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("lesson_id", sa.String(36), nullable=False),
            sa.Column("phase", sa.String(24), nullable=False, server_default="PLANNING"),
            sa.Column("cursor", sa.JSON, nullable=False, server_default="{}"),
            sa.Column("snapshot", sa.JSON, nullable=False, server_default="{}"),
            sa.Column("last_event_sequence", sa.Integer, nullable=False, server_default="0"),
            sa.Column("status", sa.String(24), nullable=False, server_default="active"),
            *_timestamps(),
            sa.ForeignKeyConstraint(["lesson_id"], ["lessons.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("lesson_id", name="uq_teaching_session_lesson"),
        )

    if "provider_usage_records" not in existing:
        op.create_table(
            "provider_usage_records",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("student_id", sa.String(36), nullable=True),
            sa.Column("lesson_id", sa.String(36), nullable=True),
            sa.Column("provider", sa.String(32), nullable=False),
            sa.Column("model", sa.String(120), nullable=True),
            sa.Column("purpose", sa.String(32), nullable=False, server_default="teaching"),
            sa.Column("input_tokens", sa.BigInteger, nullable=False, server_default="0"),
            sa.Column("output_tokens", sa.BigInteger, nullable=False, server_default="0"),
            sa.Column("audio_seconds", sa.Float, nullable=False, server_default="0"),
            sa.Column("requests", sa.Integer, nullable=False, server_default="1"),
            sa.Column("failures", sa.Integer, nullable=False, server_default="0"),
            sa.Column("detail", sa.JSON, nullable=False, server_default="{}"),
            *_timestamps(),
            sa.ForeignKeyConstraint(["student_id"], ["users.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["lesson_id"], ["lessons.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_usage_lesson_provider", "provider_usage_records", ["lesson_id", "provider"])
        op.create_index("ix_usage_student_created", "provider_usage_records", ["student_id", "created_at"])


def downgrade() -> None:
    for table in (
        "provider_usage_records",
        "lesson_teaching_sessions",
        "lesson_interruption_frames",
        "lesson_speech_utterances",
        "lesson_segment_operations",
        "lesson_segments",
        "lesson_roadmaps",
    ):
        if table in _tables():
            op.drop_table(table)
