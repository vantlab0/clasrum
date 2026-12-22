"""Study workflow integration: standalone notes, note-linked decks, quiz attempts.

Forward-only and data-preserving:
* ``lesson_notes.lesson_id`` becomes nullable (notes can be authored directly),
* ``lesson_flashcard_sets.note_id`` links a deck to the note it came from,
* ``quiz_attempts`` persists generated tests, answers, scores and review data.

Revision ID: 0013_study_integration
Revises: 0012_tutoring_billing
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0013_study_integration"
down_revision: Union[str, None] = "0012_tutoring_billing"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    existing = _tables()

    if "lesson_notes" in existing:
        column = next(
            c for c in sa.inspect(op.get_bind()).get_columns("lesson_notes")
            if c["name"] == "lesson_id"
        )
        if not column["nullable"]:
            with op.batch_alter_table("lesson_notes") as batch:
                batch.alter_column(
                    "lesson_id", existing_type=sa.String(36), nullable=True
                )

    if "lesson_flashcard_sets" in existing and "note_id" not in _columns(
        "lesson_flashcard_sets"
    ):
        with op.batch_alter_table("lesson_flashcard_sets") as batch:
            batch.add_column(sa.Column("note_id", sa.String(36), nullable=True))
            batch.create_foreign_key(
                "fk_flashcard_set_note",
                "lesson_notes",
                ["note_id"],
                ["id"],
                ondelete="SET NULL",
            )

    if "quiz_attempts" not in existing:
        op.create_table(
            "quiz_attempts",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("student_id", sa.String(36), nullable=False),
            sa.Column("lesson_id", sa.String(36), nullable=True),
            sa.Column("note_id", sa.String(36), nullable=True),
            sa.Column("topic", sa.String(500), nullable=False),
            sa.Column("subject", sa.String(120), nullable=True),
            sa.Column("class_level", sa.String(32), nullable=True),
            sa.Column("status", sa.String(16), nullable=False),
            sa.Column("questions", sa.JSON, nullable=False),
            sa.Column("answers", sa.JSON, nullable=False),
            sa.Column("total_questions", sa.Integer, nullable=False),
            sa.Column("correct_answers", sa.Integer, nullable=False),
            sa.Column("percentage", sa.Integer, nullable=False),
            sa.Column("time_taken_seconds", sa.Integer, nullable=False),
            sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["student_id"], ["users.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["lesson_id"], ["lessons.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(
                ["note_id"], ["lesson_notes.id"], ondelete="SET NULL"
            ),
        )
        op.create_index(
            "ix_quiz_attempt_student_created",
            "quiz_attempts",
            ["student_id", "created_at"],
        )
        op.create_index("ix_quiz_attempt_lesson", "quiz_attempts", ["lesson_id"])
        op.create_index("ix_quiz_attempt_note", "quiz_attempts", ["note_id"])


def downgrade() -> None:
    # Local/test only. Nullable lesson_id and note links are left in place
    # because reverting them could orphan user-authored notes.
    if "quiz_attempts" in _tables():
        op.drop_table("quiz_attempts")
