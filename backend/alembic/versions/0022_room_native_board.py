"""add room_id to board/transcript tables for room-native classroom ownership

Revision ID: 0022_room_native_board
Revises: 0021_realtime_usage_nullable_cached
Create Date: 2026-12-31
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0022_room_native_board"
down_revision = "0021_realtime_usage_nullable_cached"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("lesson_board_events") as batch:
        batch.add_column(sa.Column("room_id", sa.String(length=36), nullable=True))
        batch.create_index("ix_board_event_room_seq", ["room_id", "sequence"], unique=False)
        batch.create_index("ix_board_event_room_id", ["room_id"], unique=False)

    with op.batch_alter_table("lesson_board_snapshots") as batch:
        batch.add_column(sa.Column("room_id", sa.String(length=36), nullable=True))
        batch.create_index("ix_board_snapshot_room_id", ["room_id"], unique=False)

    with op.batch_alter_table("lesson_transcript_entries") as batch:
        batch.add_column(sa.Column("room_id", sa.String(length=36), nullable=True))
        batch.create_index("ix_transcript_entry_room_seq", ["room_id", "sequence"], unique=False)

    # Best-effort backfill for existing room-linked lessons.
    bind = op.get_bind()
    bind.execute(sa.text(
        """
        UPDATE lesson_board_events
        SET room_id = (SELECT rooms.id FROM rooms WHERE rooms.lesson_id = lesson_board_events.lesson_id)
        WHERE room_id IS NULL
        """
    ))
    bind.execute(sa.text(
        """
        UPDATE lesson_board_snapshots
        SET room_id = (SELECT rooms.id FROM rooms WHERE rooms.lesson_id = lesson_board_snapshots.lesson_id)
        WHERE room_id IS NULL
        """
    ))
    bind.execute(sa.text(
        """
        UPDATE lesson_transcript_entries
        SET room_id = (SELECT rooms.id FROM rooms WHERE rooms.lesson_id = lesson_transcript_entries.lesson_id)
        WHERE room_id IS NULL
        """
    ))


def downgrade() -> None:
    with op.batch_alter_table("lesson_transcript_entries") as batch:
        batch.drop_index("ix_transcript_entry_room_seq")
        batch.drop_column("room_id")

    with op.batch_alter_table("lesson_board_snapshots") as batch:
        batch.drop_index("ix_board_snapshot_room_id")
        batch.drop_column("room_id")

    with op.batch_alter_table("lesson_board_events") as batch:
        batch.drop_index("ix_board_event_room_id")
        batch.drop_index("ix_board_event_room_seq")
        batch.drop_column("room_id")
