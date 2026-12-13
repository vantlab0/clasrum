"""Wallet tables for Bachs bank-transfer checkout top-ups (Option C).

Creates ``wallets`` (one scrip balance per student, integer kobo),
``wallet_topups`` (one Bachs checkout per funding attempt, referenced by
our unique reference and credited at most once), ``wallet_transactions``
(append-only ledger) and ``bachs_webhook_events`` (verified deliveries,
deduplicated on the Bachs event id).

Revision ID: 0006_wallet_payments
Revises: 0005_fix_lesson_mode
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0006_wallet_payments"
down_revision: Union[str, None] = "0005_fix_lesson_mode"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _timestamps(table: sa.Table) -> None:
    table.append_column(sa.Column("created_at", sa.DateTime(timezone=True), nullable=False))
    table.append_column(sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False))


def upgrade() -> None:
    bind = op.get_bind()
    insp = sa.inspect(bind)
    existing = set(insp.get_table_names())

    if "wallets" not in existing:
        wallets = sa.Table(
            "wallets",
            sa.MetaData(),
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("student_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True),
            sa.Column("currency", sa.String(3), nullable=False, server_default="NGN"),
            sa.Column("balance_kobo", sa.BigInteger, nullable=False, server_default="0"),
        )
        _timestamps(wallets)
        op.create_table(wallets.name, *wallets.columns)

    if "wallet_topups" not in existing:
        topups = sa.Table(
            "wallet_topups",
            sa.MetaData(),
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("student_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("reference", sa.String(128), nullable=False, unique=True),
            sa.Column("currency", sa.String(3), nullable=False, server_default="NGN"),
            sa.Column("amount_kobo", sa.BigInteger, nullable=False),
            sa.Column("credited_kobo", sa.BigInteger, nullable=True),
            sa.Column("processing_fee_kobo", sa.BigInteger, nullable=True),
            sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
            sa.Column("bachs_checkout_id", sa.String(64), nullable=True),
            sa.Column("bachs_charge_id", sa.String(64), nullable=True, unique=True),
            sa.Column("checkout_url", sa.Text, nullable=True),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        )
        _timestamps(topups)
        op.create_table(topups.name, *topups.columns)
        op.create_index("ix_wallet_topup_student_created", "wallet_topups", ["student_id", "created_at"])
        op.create_index("ix_wallet_topup_checkout", "wallet_topups", ["bachs_checkout_id"])

    if "wallet_transactions" not in existing:
        txns = sa.Table(
            "wallet_transactions",
            sa.MetaData(),
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("student_id", sa.String(36), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
            sa.Column("type", sa.String(32), nullable=False),
            sa.Column("amount_kobo", sa.BigInteger, nullable=False),
            sa.Column("balance_after_kobo", sa.BigInteger, nullable=False),
            sa.Column("reference", sa.String(128), nullable=False, unique=True),
            sa.Column("bachs_charge_id", sa.String(64), nullable=True, unique=True),
            sa.Column("bachs_checkout_id", sa.String(64), nullable=True),
            sa.Column("lesson_id", sa.String(36), sa.ForeignKey("lessons.id", ondelete="SET NULL"), nullable=True),
            sa.Column("topup_id", sa.String(36), sa.ForeignKey("wallet_topups.id", ondelete="SET NULL"), nullable=True),
            sa.Column("detail", sa.JSON, nullable=False, server_default="{}"),
        )
        _timestamps(txns)
        op.create_table(txns.name, *txns.columns)
        op.create_index("ix_wallet_txn_student_created", "wallet_transactions", ["student_id", "created_at"])
        op.create_index("ix_wallet_txn_student", "wallet_transactions", ["student_id"])

    if "bachs_webhook_events" not in existing:
        events = sa.Table(
            "bachs_webhook_events",
            sa.MetaData(),
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("event_id", sa.String(64), nullable=False, unique=True),
            sa.Column("event_type", sa.String(64), nullable=False),
            sa.Column("bachs_charge_id", sa.String(64), nullable=True),
            sa.Column("bachs_checkout_id", sa.String(64), nullable=True),
            sa.Column("reference", sa.String(128), nullable=True),
            sa.Column("processed", sa.Boolean, nullable=False, server_default=sa.false()),
            sa.Column("payload", sa.JSON, nullable=False, server_default="{}"),
        )
        _timestamps(events)
        op.create_table(events.name, *events.columns)
        op.create_index("ix_bachs_event_id", "bachs_webhook_events", ["event_id"])


def downgrade() -> None:
    for name in (
        "bachs_webhook_events",
        "wallet_transactions",
        "wallet_topups",
        "wallets",
    ):
        op.drop_table(name)
