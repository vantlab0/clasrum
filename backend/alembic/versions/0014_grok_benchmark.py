"""Isolated Grok benchmark tables.

Stores admin-only benchmark runs and per-response usage records. No student
billing, wallet, or lesson history linkage.

Revision ID: 0014_grok_benchmark
Revises: 0013_study_integration
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0014_grok_benchmark"
down_revision: Union[str, None] = "0013_study_integration"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    tables = _tables()
    if "benchmark_sessions" not in tables:
        op.create_table(
            "benchmark_sessions",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("created_by", sa.String(length=36), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
            sa.Column("kind", sa.String(length=32), nullable=False, server_default="grok_voice"),
            sa.Column("status", sa.String(length=32), nullable=False, server_default="running"),
            sa.Column("model", sa.String(length=120), nullable=False, server_default=""),
            sa.Column("scenario", sa.String(length=64), nullable=False, server_default="scripted"),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("duration_seconds", sa.Float(), nullable=False, server_default="0"),
            sa.Column("student_inputs", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("ai_responses", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("tool_calls", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("total_input_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("total_output_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("total_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("audio_input_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("audio_output_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("text_input_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("text_output_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("cached_input_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("estimated_cost_usd", sa.Float(), nullable=False, server_default="0"),
            sa.Column("pricing_source", sa.String(length=255), nullable=False, server_default=""),
            sa.Column("config_snapshot", sa.JSON(), nullable=False),
            sa.Column("summary", sa.JSON(), nullable=False),
            sa.Column("error", sa.Text(), nullable=True),
        )
        op.create_index("ix_benchmark_sessions_created", "benchmark_sessions", ["created_at"])

    tables = _tables()
    if "benchmark_turns" not in tables:
        op.create_table(
            "benchmark_turns",
            sa.Column("id", sa.String(length=36), primary_key=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("session_id", sa.String(length=36), sa.ForeignKey("benchmark_sessions.id", ondelete="CASCADE"), nullable=False),
            sa.Column("turn_index", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("kind", sa.String(length=32), nullable=False, server_default="response"),
            sa.Column("label", sa.String(length=200), nullable=False, server_default=""),
            sa.Column("response_id", sa.String(length=120), nullable=True),
            sa.Column("input_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("output_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("total_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("audio_input_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("audio_output_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("text_input_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("text_output_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("cached_input_tokens", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("estimated_cost_usd", sa.Float(), nullable=False, server_default="0"),
            sa.Column("elapsed_ms", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("context", sa.JSON(), nullable=False),
            sa.Column("usage_raw", sa.JSON(), nullable=False),
        )
        op.create_index("ix_benchmark_turns_session", "benchmark_turns", ["session_id", "turn_index"])


def downgrade() -> None:
    # forward-only in practice; safe drop for dev
    tables = _tables()
    if "benchmark_turns" in tables:
        op.drop_index("ix_benchmark_turns_session", table_name="benchmark_turns")
        op.drop_table("benchmark_turns")
    tables = _tables()
    if "benchmark_sessions" in tables:
        op.drop_index("ix_benchmark_sessions_created", table_name="benchmark_sessions")
        op.drop_table("benchmark_sessions")
