"""Paystack billing support.

Adds product billing interval (month/year) for subscription catalog entries and
backfills existing subscription products as monthly.

Revision ID: 0015_paystack_billing
Revises: 0014_grok_benchmark
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0015_paystack_billing"
down_revision: Union[str, None] = "0014_grok_benchmark"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(table: str) -> set[str]:
    inspector = sa.inspect(op.get_bind())
    if table not in set(inspector.get_table_names()):
        return set()
    return {col["name"] for col in inspector.get_columns(table)}


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def upgrade() -> None:
    if "billing_products" in _tables():
        cols = _columns("billing_products")
        if "billing_interval" not in cols:
            op.add_column(
                "billing_products",
                sa.Column("billing_interval", sa.String(length=16), nullable=True),
            )
        # Backfill: existing subscription products are monthly.
        op.execute(
            sa.text(
                "UPDATE billing_products SET billing_interval='month' "
                "WHERE kind='subscription' AND (billing_interval IS NULL OR billing_interval='')"
            )
        )


def downgrade() -> None:
    if "billing_products" in _tables() and "billing_interval" in _columns("billing_products"):
        op.drop_column("billing_products", "billing_interval")
