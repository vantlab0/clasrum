"""make realtime usage fields nullable and add cached_tokens

Revision ID: 0021_realtime_usage_nullable_cached
Revises: 0020_realtime_usage_breakdown
Create Date: 2026-03-29
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0021_realtime_usage_nullable_cached"
down_revision = "0020_realtime_usage_breakdown"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("provider_usage_records") as batch:
        batch.add_column(sa.Column("cached_tokens", sa.BigInteger(), nullable=True))
        batch.alter_column("input_tokens", existing_type=sa.BigInteger(), nullable=True)
        batch.alter_column("output_tokens", existing_type=sa.BigInteger(), nullable=True)
        batch.alter_column("total_tokens", existing_type=sa.BigInteger(), nullable=True)
        batch.alter_column("input_text_tokens", existing_type=sa.BigInteger(), nullable=True)
        batch.alter_column("input_audio_tokens", existing_type=sa.BigInteger(), nullable=True)
        batch.alter_column("output_text_tokens", existing_type=sa.BigInteger(), nullable=True)
        batch.alter_column("output_audio_tokens", existing_type=sa.BigInteger(), nullable=True)
        # Existing rows stored unknown modality as 0; keep values as-is (we cannot
        # distinguish historical unknown-vs-zero), but new rows use NULL for unknown.


def downgrade() -> None:
    with op.batch_alter_table("provider_usage_records") as batch:
        batch.alter_column("output_audio_tokens", existing_type=sa.BigInteger(), nullable=False, server_default="0")
        batch.alter_column("output_text_tokens", existing_type=sa.BigInteger(), nullable=False, server_default="0")
        batch.alter_column("input_audio_tokens", existing_type=sa.BigInteger(), nullable=False, server_default="0")
        batch.alter_column("input_text_tokens", existing_type=sa.BigInteger(), nullable=False, server_default="0")
        batch.alter_column("total_tokens", existing_type=sa.BigInteger(), nullable=False, server_default="0")
        batch.alter_column("output_tokens", existing_type=sa.BigInteger(), nullable=False, server_default="0")
        batch.alter_column("input_tokens", existing_type=sa.BigInteger(), nullable=False, server_default="0")
        batch.drop_column("cached_tokens")
