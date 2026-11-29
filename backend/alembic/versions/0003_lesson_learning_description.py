"""Add optional lessons.learning_description for tutor teaching context.

Revision ID: 0003_lesson_learning_description
Revises: 0002_flashcards_videos
Create Date: 2026-11-29
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# revision identifiers, used by Alembic.
revision: str = "0003_lesson_learning_description"
down_revision: Union[str, None] = "0002_flashcards_videos"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Nullable, no backfill: existing lessons simply have no extra context.
    op.add_column(
        "lessons",
        sa.Column("learning_description", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("lessons", "learning_description")
