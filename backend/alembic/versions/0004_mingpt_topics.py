"""MiniGPT conversations, topic library, structured plans, attachments, uploads.

Repairs migration drift and adds new schema:

* ``lessons.mode`` — declared in the ORM (``conversation_mode``) but never
  created by ``0001_initial``; added here with a safe server default.
* ``lessons.course_id / course_title / topic_id / topic_title`` — persisted
  MiniGPT topic-learning conversation metadata.
* ``lesson_plans.plan`` — full structured lesson plan (objectives,
  prerequisites, teaching_stages, concepts, examples, understanding_checks,
  exercises, final_assessment, completion_criteria, …). objectives/concepts
  remain mirrored for backwards compatibility.
* ``lesson_transcript_entries.attachments`` — persisted message attachments.
* ``courses`` / ``course_topics`` — per-student topic library (no hardcoded
  data); ordering preserved via ``order_index``; ownership via ``student_id``.
* ``uploads`` — stored file metadata for MiniGPT attachments; ownership scoped.

Revision ID: 0004_mingpt_topics
Revises: 0003_lesson_learning_description
Create Date: 2026-12-02
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0004_mingpt_topics"
down_revision: Union[str, None] = "0003_lesson_learning_description"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    lesson_cols = {c["name"] for c in insp.get_columns("lessons")}

    # --- conversation mode (repair drift: model has it, migration didn't) ---
    if "mode" not in lesson_cols:
        op.add_column(
            "lessons",
            sa.Column(
                "mode",
                sa.String(length=32),
                nullable=False,
                server_default="general_chat",
            ),
        )

    for name, length in (
        ("course_id", 36),
        ("course_title", 500),
        ("topic_id", 36),
        ("topic_title", 500),
    ):
        if name not in lesson_cols:
            op.add_column("lessons", sa.Column(name, sa.String(length=length), nullable=True))

    # --- full structured lesson plan --------------------------------------
    plan_cols = {c["name"] for c in insp.get_columns("lesson_plans")}
    if "plan" not in plan_cols:
        op.add_column(
            "lesson_plans",
            sa.Column("plan", sa.JSON(), nullable=False, server_default="{}"),
        )

    # --- message attachments ----------------------------------------------
    entry_cols = {c["name"] for c in insp.get_columns("lesson_transcript_entries")}
    if "attachments" not in entry_cols:
        op.add_column(
            "lesson_transcript_entries",
            sa.Column("attachments", sa.JSON(), nullable=False, server_default="[]"),
        )

    # --- topic library -----------------------------------------------------
    if not insp.has_table("courses"):
        op.create_table(
            "courses",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("student_id", sa.String(length=36), nullable=False),
            sa.Column("title", sa.String(length=500), nullable=False),
            sa.Column("subject", sa.String(length=120), nullable=True),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("artwork_url", sa.String(length=1000), nullable=True),
            sa.Column("order_index", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["student_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_course_student", "courses", ["student_id"])

    if not insp.has_table("course_topics"):
        op.create_table(
            "course_topics",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("course_id", sa.String(length=36), nullable=False),
            sa.Column("title", sa.String(length=500), nullable=False),
            sa.Column("description", sa.Text(), nullable=True),
            sa.Column("order_index", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["course_id"], ["courses.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_course_topic_course", "course_topics", ["course_id"])

    # --- uploads -----------------------------------------------------------
    if not insp.has_table("uploads"):
        op.create_table(
            "uploads",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("student_id", sa.String(length=36), nullable=False),
            sa.Column("filename", sa.String(length=500), nullable=False),
            sa.Column("mime_type", sa.String(length=200), nullable=False, server_default="application/octet-stream"),
            sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("storage_path", sa.String(length=1000), nullable=False),
            sa.Column("kind", sa.String(length=32), nullable=False, server_default="file"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["student_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index("ix_upload_student", "uploads", ["student_id"])


def downgrade() -> None:
    op.drop_table("uploads")
    op.drop_table("course_topics")
    op.drop_table("courses")
    op.drop_column("lesson_transcript_entries", "attachments")
    op.drop_column("lesson_plans", "plan")
    op.drop_column("lessons", "topic_title")
    op.drop_column("lessons", "topic_id")
    op.drop_column("lessons", "course_title")
    op.drop_column("lessons", "course_id")
    op.drop_column("lessons", "mode")
