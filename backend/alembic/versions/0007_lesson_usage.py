"""Per-lesson Qwen token usage + accumulated live seconds.

Adds ``lessons.input_tokens`` / ``output_tokens`` (actual usage reported by
the realtime model in ``response.done`` and accumulated by the realtime hub)
and ``lessons.live_seconds`` (connected seconds summed across sockets, so
reopened lessons do not count days of pause as time spent).

Revision ID: 0007_lesson_usage
Revises: 0006_wallet_payments
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0007_lesson_usage"
down_revision: Union[str, None] = "0006_wallet_payments"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = (
    ("input_tokens", sa.BigInteger),
    ("output_tokens", sa.BigInteger),
    ("live_seconds", sa.Integer),
)


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing = {c["name"] for c in insp.get_columns("lessons")}
    for name, type_ in _COLUMNS:
        if name not in existing:
            op.add_column(
                "lessons",
                sa.Column(name, type_, nullable=False, server_default="0"),
            )


def downgrade() -> None:
    for name, _type in _COLUMNS:
        op.drop_column("lessons", name)
