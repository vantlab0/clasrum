"""add realtime token usage breakdown columns

Revision ID: 0020_realtime_usage_breakdown
Revises: 0019_room_speaking_leases
Create Date: 2026-03-29
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0020_realtime_usage_breakdown"
down_revision = "0019_room_speaking_leases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("provider_usage_records") as batch:
        batch.add_column(sa.Column("total_tokens", sa.BigInteger(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("input_text_tokens", sa.BigInteger(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("input_audio_tokens", sa.BigInteger(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("output_text_tokens", sa.BigInteger(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("output_audio_tokens", sa.BigInteger(), nullable=False, server_default="0"))

    with op.batch_alter_table("lessons") as batch:
        batch.add_column(sa.Column("input_text_tokens", sa.BigInteger(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("input_audio_tokens", sa.BigInteger(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("output_text_tokens", sa.BigInteger(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("output_audio_tokens", sa.BigInteger(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("total_tokens", sa.BigInteger(), nullable=False, server_default="0"))


def downgrade() -> None:
    with op.batch_alter_table("lessons") as batch:
        batch.drop_column("total_tokens")
        batch.drop_column("output_audio_tokens")
        batch.drop_column("output_text_tokens")
        batch.drop_column("input_audio_tokens")
        batch.drop_column("input_text_tokens")

    with op.batch_alter_table("provider_usage_records") as batch:
        batch.drop_column("output_audio_tokens")
        batch.drop_column("output_text_tokens")
        batch.drop_column("input_audio_tokens")
        batch.drop_column("input_text_tokens")
        batch.drop_column("total_tokens")
