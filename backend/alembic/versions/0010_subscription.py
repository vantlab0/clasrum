"""Subscription billing (replaces pay-as-you-go wallet top-ups).

Creates ``subscriptions`` (one current Bachs subscription per student,
mirrored from ``customer.subscription.*`` webhooks),
``subscription_daily_usage`` (live-minutes allowance accounting per UTC
day) and ``kv_configs`` (small deploy config store, e.g. the lazily
created Bachs subscription product id).

The legacy wallet tables (``wallets``, ``wallet_transactions``,
``wallet_topups``) are intentionally left untouched as historical
records; no new wallet rows are written after this migration.

Revision ID: 0010_subscription
Revises: 0009_usd_wallet_birthdate
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0010_subscription"
down_revision: Union[str, None] = "0009_usd_wallet_birthdate"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables() -> set[str]:
    insp = sa.inspect(op.get_bind())
    return set(insp.get_table_names())


def upgrade() -> None:
    existing = _tables()
    if "subscriptions" not in existing:
        op.create_table(
            "subscriptions",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("student_id", sa.String(36), nullable=False),
            sa.Column("bachs_subscription_id", sa.String(64), nullable=False),
            sa.Column("bachs_customer_id", sa.String(64), nullable=True),
            sa.Column("bachs_product_id", sa.String(64), nullable=True),
            sa.Column("status", sa.String(24), nullable=False, server_default="none"),
            sa.Column("amount_usd_cents", sa.BigInteger, nullable=False, server_default="2900"),
            sa.Column("currency", sa.String(3), nullable=False, server_default="USD"),
            sa.Column("current_period_start", sa.DateTime(timezone=True), nullable=True),
            sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=True),
            sa.Column("next_billed_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("trial_end", sa.DateTime(timezone=True), nullable=True),
            sa.Column("cancel_at_period_end", sa.Boolean, nullable=False, server_default=sa.false()),
            sa.Column("canceled_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("detail", sa.JSON, nullable=False, server_default="{}"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.ForeignKeyConstraint(["student_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("student_id"),
            sa.UniqueConstraint("bachs_subscription_id"),
        )
        op.create_index(
            "ix_subscriptions_bachs_subscription_id",
            "subscriptions",
            ["bachs_subscription_id"],
        )
    if "subscription_daily_usage" not in existing:
        op.create_table(
            "subscription_daily_usage",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("student_id", sa.String(36), nullable=False),
            sa.Column("usage_date", sa.Date, nullable=False),
            sa.Column("seconds_used", sa.BigInteger, nullable=False, server_default="0"),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.ForeignKeyConstraint(["student_id"], ["users.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("student_id", "usage_date", name="uq_sub_usage_student_date"),
        )
        op.create_index(
            "ix_subscription_daily_usage_student_id",
            "subscription_daily_usage",
            ["student_id"],
        )
    if "kv_configs" not in existing:
        op.create_table(
            "kv_configs",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("key", sa.String(128), nullable=False),
            sa.Column("value", sa.String(255), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("key"),
        )


def downgrade() -> None:
    existing = _tables()
    for table in ("kv_configs", "subscription_daily_usage", "subscriptions"):
        if table in existing:
            op.drop_table(table)
