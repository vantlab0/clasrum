"""Classroom rooms (Phase One).

Revision ID: 0016_rooms
Revises: 0015_paystack_billing
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0016_rooms"
down_revision: Union[str, None] = "0015_paystack_billing"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if "rooms" in _tables():
        return
    op.create_table(
        "rooms",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("host_student_id", sa.String(length=36), nullable=False),
        sa.Column("topic", sa.String(length=500), nullable=False),
        sa.Column("subject_category", sa.String(length=64), nullable=True),
        sa.Column("learning_level", sa.String(length=32), nullable=False),
        sa.Column("teaching_methodology", sa.String(length=64), nullable=True),
        sa.Column("lesson_objective", sa.String(length=32), nullable=True),
        sa.Column("objective_mode", sa.String(length=32), nullable=True),
        sa.Column("teaching_mode", sa.String(length=32), nullable=False),
        sa.Column("learning_description", sa.Text(), nullable=True),
        sa.Column("member_capacity", sa.Integer(), nullable=False),
        sa.Column("duration_minutes", sa.Integer(), nullable=False),
        sa.Column("scheduled_start_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("access_mode", sa.String(length=32), nullable=False),
        sa.Column("room_code", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.ForeignKeyConstraint(["host_student_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("room_code", name="uq_room_room_code"),
    )
    op.create_index("ix_room_host_status", "rooms", ["host_student_id", "status"])
    op.create_index("ix_room_host_created", "rooms", ["host_student_id", "created_at"])


def downgrade() -> None:
    if "rooms" not in _tables():
        return
    op.drop_index("ix_room_host_created", table_name="rooms")
    op.drop_index("ix_room_host_status", table_name="rooms")
    op.drop_table("rooms")
