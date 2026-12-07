"""Fix lesson mode mislabelling that hid live lessons from Recent Sessions.

Live-tutorial lessons were created with the ORM default ``general_chat``,
the same mode MiniGPT general chats use. The Home Recent Sessions list
excludes ``general_chat`` rows, so every live lesson was hidden despite
being saved and returned by the API.

Backfill: rows still labelled ``general_chat`` that are NOT MiniGPT
conversations (``session_metadata.conversation_kind != "mini_gpt"``)
become ``topic_learning``. MiniGPT rows are identified by the metadata
stamped by the conversations service and are left untouched.

Revision ID: 0005_fix_lesson_mode
Revises: 0004_mingpt_topics
Create Date: 2026-12-07
"""
from __future__ import annotations

import json
from typing import Any, Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0005_fix_lesson_mode"
down_revision: Union[str, None] = "0004_mingpt_topics"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _is_mini_gpt(session_metadata: Any) -> bool:
    """True for MiniGPT conversations (either dialect's metadata shape)."""
    meta = session_metadata
    if isinstance(meta, str):
        try:
            meta = json.loads(meta)
        except (TypeError, ValueError):
            return False
    if not isinstance(meta, dict):
        return False
    return meta.get("conversation_kind") == "mini_gpt"


def _backfill(connection) -> int:
    """Relabel mislabelled live lessons; returns rows updated."""
    lessons = connection.execute(
        sa.text(
            "SELECT id, mode, session_metadata FROM lessons "
            "WHERE mode = 'general_chat'"
        )
    ).fetchall()
    updated = 0
    for lesson_id, _mode, metadata in lessons:
        if _is_mini_gpt(metadata):
            continue
        connection.execute(
            sa.text("UPDATE lessons SET mode = 'topic_learning' WHERE id = :id"),
            {"id": lesson_id},
        )
        updated += 1
    return updated


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    if "lessons" not in insp.get_table_names():
        return
    columns = {c["name"] for c in insp.get_columns("lessons")}
    if "mode" not in columns:
        return
    _backfill(bind)


def downgrade() -> None:
    # Irreversible data fix: relabelled rows cannot be distinguished from
    # genuine topic_learning MiniGPT conversations after the fact.
    pass
