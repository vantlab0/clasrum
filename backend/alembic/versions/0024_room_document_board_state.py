"""add board sequence state to room_documents

Revision ID: 0024_room_document_board_state
Revises: 0023_room_document_separation
Create Date: 2026-12-31
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0024_room_document_board_state"
down_revision = "0023_room_document_separation"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("room_documents") as batch:
        batch.add_column(sa.Column("last_board_sequence", sa.Integer(), nullable=False, server_default="0"))
        batch.add_column(sa.Column("board_revision", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    with op.batch_alter_table("room_documents") as batch:
        batch.drop_column("board_revision")
        batch.drop_column("last_board_sequence")
