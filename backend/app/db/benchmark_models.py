"""Isolated benchmark tables (never mixed with student billing/usage)."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, IdMixin, TimestampMixin


class BenchmarkSession(IdMixin, TimestampMixin, Base):
    __tablename__ = "benchmark_sessions"
    __table_args__ = (Index("ix_benchmark_sessions_created", "created_at"),)

    created_by: Mapped[str | None] = mapped_column(String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    kind: Mapped[str] = mapped_column(String(32), default="grok_voice", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="running", nullable=False)  # running|completed|failed|stopped|limit_reached
    model: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    scenario: Mapped[str] = mapped_column(String(64), default="scripted", nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_seconds: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    student_inputs: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ai_responses: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    audio_input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    audio_output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    text_input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    text_output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cached_input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    pricing_source: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    config_snapshot: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class BenchmarkTurn(IdMixin, TimestampMixin, Base):
    __tablename__ = "benchmark_turns"
    __table_args__ = (Index("ix_benchmark_turns_session", "session_id", "turn_index"),)

    session_id: Mapped[str] = mapped_column(String(36), ForeignKey("benchmark_sessions.id", ondelete="CASCADE"), nullable=False)
    turn_index: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), default="response", nullable=False)  # student_input|response|tool_call|note
    label: Mapped[str] = mapped_column(String(200), default="", nullable=False)
    response_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    audio_input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    audio_output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    text_input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    text_output_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    cached_input_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    elapsed_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    context: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    usage_raw: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
