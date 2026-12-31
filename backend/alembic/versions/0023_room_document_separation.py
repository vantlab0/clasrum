"""room-owned classroom document separation

Revision ID: 0023_room_document_separation
Revises: 0022_room_native_board
Create Date: 2026-12-31
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0023_room_document_separation"
down_revision = "0022_room_native_board"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "room_documents",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("room_id", sa.String(length=36), sa.ForeignKey("rooms.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("host_student_id", sa.String(length=36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("topic", sa.String(length=500), nullable=False, server_default="Room lesson"),
        sa.Column("subject", sa.String(length=120), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="active"),
        sa.Column("session_metadata", sa.JSON(), nullable=False, server_default=sa.text("'{}'")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )

    # Make lesson_id nullable for room-owned board/transcript rows.
    with op.batch_alter_table("lesson_board_events") as batch:
        batch.alter_column("lesson_id", existing_type=sa.String(length=36), nullable=True)
    with op.batch_alter_table("lesson_board_snapshots") as batch:
        batch.alter_column("lesson_id", existing_type=sa.String(length=36), nullable=True)
    with op.batch_alter_table("lesson_transcript_entries") as batch:
        batch.alter_column("lesson_id", existing_type=sa.String(length=36), nullable=True)
        batch.alter_column("transcript_id", existing_type=sa.String(length=36), nullable=True)


def downgrade() -> None:
    with op.batch_alter_table("lesson_transcript_entries") as batch:
        batch.alter_column("transcript_id", existing_type=sa.String(length=36), nullable=False)
        batch.alter_column("lesson_id", existing_type=sa.String(length=36), nullable=False)
    with op.batch_alter_table("lesson_board_snapshots") as batch:
        batch.alter_column("lesson_id", existing_type=sa.String(length=36), nullable=False)
    with op.batch_alter_table("lesson_board_events") as batch:
        batch.alter_column("lesson_id", existing_type=sa.String(length=36), nullable=False)
    op.drop_table("room_documents")
