"""add transcript speaker metadata

Revision ID: 0018_transcript_speaker_metadata
Revises: 0017_room_live
Create Date: 2026-03-13
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0018_transcript_speaker_metadata"
down_revision = "0017_room_live"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("lesson_transcript_entries", sa.Column("metadata", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("lesson_transcript_entries", "metadata")
