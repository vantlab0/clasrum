"""Room live lifecycle and membership (Phase Two).

Revision ID: 0017_room_live
Revises: 0016_rooms
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0017_room_live"
down_revision: Union[str, None] = "0016_rooms"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if table not in set(inspector.get_table_names()):
        return set()
    return {col["name"] for col in inspector.get_columns(table)}


def _indexes(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if table not in set(inspector.get_table_names()):
        return set()
    return {idx["name"] for idx in inspector.get_indexes(table)}


def _uniques(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if table not in set(inspector.get_table_names()):
        return set()
    return {uc["name"] for uc in inspector.get_unique_constraints(table) if uc.get("name")}


def upgrade() -> None:
    if "rooms" in _tables():
        cols = _columns("rooms")
        if "lesson_id" not in cols:
            op.add_column("rooms", sa.Column("lesson_id", sa.String(length=36), nullable=True))
        if "started_at" not in cols:
            op.add_column("rooms", sa.Column("started_at", sa.DateTime(timezone=True), nullable=True))
        if "ended_at" not in cols:
            op.add_column("rooms", sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True))

        # FK/unique for lesson_id. Use batch mode for SQLite safety.
        uniques = _uniques("rooms")
        indexes = _indexes("rooms")
        with op.batch_alter_table("rooms") as batch:
            # SQLite can't add FK after the fact outside batch mode; batch is safe on both.
            if "uq_room_lesson_id" not in uniques:
                batch.create_unique_constraint("uq_room_lesson_id", ["lesson_id"])
            # Add FK when supported; batch recreate handles SQLite.
            try:
                batch.create_foreign_key(
                    "fk_rooms_lesson_id_lessons",
                    "lessons",
                    ["lesson_id"],
                    ["id"],
                    ondelete="SET NULL",
                )
            except Exception:
                # FK may already exist or be recreated by batch mode; safe to ignore.
                pass
            if "ix_room_lesson_id" not in indexes:
                batch.create_index("ix_room_lesson_id", ["lesson_id"])

    if "room_members" not in _tables():
        op.create_table(
            "room_members",
            sa.Column("id", sa.String(length=36), nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("room_id", sa.String(length=36), nullable=False),
            sa.Column("student_id", sa.String(length=36), nullable=False),
            sa.Column("role", sa.String(length=16), nullable=False),
            sa.Column("status", sa.String(length=16), nullable=False),
            sa.Column("joined_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("left_at", sa.DateTime(timezone=True), nullable=True),
            sa.ForeignKeyConstraint(["room_id"], ["rooms.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["student_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("room_id", "student_id", name="uq_room_member_room_student"),
        )
        op.create_index("ix_room_member_room", "room_members", ["room_id"])
        op.create_index("ix_room_member_student", "room_members", ["student_id"])


def downgrade() -> None:
    if "room_members" in _tables():
        op.drop_index("ix_room_member_student", table_name="room_members")
        op.drop_index("ix_room_member_room", table_name="room_members")
        op.drop_table("room_members")
    if "rooms" in _tables():
        cols = _columns("rooms")
        with op.batch_alter_table("rooms") as batch:
            for name in ("ix_room_lesson_id",):
                if name in _indexes("rooms"):
                    batch.drop_index(name)
            for name in ("uq_room_lesson_id",):
                if name in _uniques("rooms"):
                    batch.drop_constraint(name, type_="unique")
            try:
                batch.drop_constraint("fk_rooms_lesson_id_lessons", type_="foreignkey")
            except Exception:
                pass
            if "ended_at" in cols:
                batch.drop_column("ended_at")
            if "started_at" in cols:
                batch.drop_column("started_at")
            if "lesson_id" in cols:
                batch.drop_column("lesson_id")
