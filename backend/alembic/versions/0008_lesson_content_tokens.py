"""Per-lesson content tokens (new tokens introduced, prompt counted once).

Adds ``lessons.content_tokens``: output tokens plus per-response input
growth, as accumulated by the realtime hub. Distinct from the billed
input/output sums, which re-count the full history on every response.

Revision ID: 0008_lesson_content_tokens
Revises: 0007_lesson_usage
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0008_lesson_content_tokens"
down_revision: Union[str, None] = "0007_lesson_usage"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing = {c["name"] for c in insp.get_columns("lessons")}
    if "content_tokens" not in existing:
        op.add_column(
            "lessons",
            sa.Column("content_tokens", sa.BigInteger, nullable=False, server_default="0"),
        )


def downgrade() -> None:
    op.drop_column("lessons", "content_tokens")
