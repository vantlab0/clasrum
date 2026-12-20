"""Tutoring-time billing: catalog, wallet, ledger, sessions, payments.

Forward-only. Nothing is dropped and no historical row is deleted.

* creates the new billing tables,
* adds cost-accounting columns to ``provider_usage_records``,
* copies legacy Bachs wallet money into ``billing_wallets`` (preserved, never
  converted silently),
* copies existing ``subscriptions`` rows into ``billing_subscriptions`` as
  ``legacy_unlimited`` so current paying customers keep access. The actual
  remaining allowance is computed idempotently at startup by
  ``app.billing.migration.backfill_legacy_entitlements`` because it depends on
  runtime settings and per-day usage rows.

Revision ID: 0012_tutoring_billing
Revises: 0011_segment_teaching
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0012_tutoring_billing"
down_revision: Union[str, None] = "0011_segment_teaching"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _tables() -> set[str]:
    return set(sa.inspect(op.get_bind()).get_table_names())


def _columns(table: str) -> set[str]:
    return {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    ]


def upgrade() -> None:
    existing = _tables()

    if "billing_products" not in existing:
        op.create_table(
            "billing_products",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("code", sa.String(64), nullable=False),
            sa.Column("kind", sa.String(24), nullable=False),
            sa.Column("name", sa.String(160), nullable=False),
            sa.Column("description", sa.Text, nullable=False),
            sa.Column("allowance_seconds", sa.BigInteger, nullable=False),
            sa.Column("validity_days", sa.Integer, nullable=True),
            sa.Column("active", sa.Boolean, nullable=False),
            sa.Column("sort_order", sa.Integer, nullable=False),
            sa.Column("detail", sa.JSON, nullable=False),
            *_timestamps(),
            sa.UniqueConstraint("code", name="uq_billing_product_code"),
        )
        op.create_index("ix_billing_products_code", "billing_products", ["code"])

    if "billing_prices" not in existing:
        op.create_table(
            "billing_prices",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("product_id", sa.String(36), nullable=False),
            sa.Column("provider", sa.String(24), nullable=False),
            sa.Column("currency", sa.String(3), nullable=False),
            sa.Column("region", sa.String(8), nullable=False),
            sa.Column("price_minor", sa.BigInteger, nullable=False),
            sa.Column("provider_price_id", sa.String(128), nullable=True),
            sa.Column("tax_inclusive", sa.Boolean, nullable=False),
            sa.Column("active", sa.Boolean, nullable=False),
            *_timestamps(),
            sa.ForeignKeyConstraint(["product_id"], ["billing_products.id"], ondelete="CASCADE"),
            sa.UniqueConstraint(
                "product_id", "provider", "currency", "region",
                name="uq_billing_price_product_provider_currency_region",
            ),
        )
        op.create_index("ix_billing_price_product", "billing_prices", ["product_id"])

    if "billing_configs" not in existing:
        op.create_table(
            "billing_configs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("key", sa.String(128), nullable=False),
            sa.Column("value", sa.JSON, nullable=False),
            sa.Column("updated_by", sa.String(36), nullable=True),
            *_timestamps(),
            sa.UniqueConstraint("key", name="uq_billing_config_key"),
        )

    if "billing_wallets" not in existing:
        op.create_table(
            "billing_wallets",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("student_id", sa.String(36), nullable=False),
            sa.Column("subscription_seconds", sa.BigInteger, nullable=False),
            sa.Column("prepaid_seconds", sa.BigInteger, nullable=False),
            sa.Column("legacy_usd_cents", sa.BigInteger, nullable=False),
            sa.Column("legacy_ngn_kobo", sa.BigInteger, nullable=False),
            sa.Column("active_session_id", sa.String(36), nullable=True),
            sa.Column("version", sa.Integer, nullable=False),
            *_timestamps(),
            sa.ForeignKeyConstraint(["student_id"], ["users.id"], ondelete="CASCADE"),
            sa.UniqueConstraint("student_id", name="uq_billing_wallet_student"),
        )

    if "billing_credits" not in existing:
        op.create_table(
            "billing_credits",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("student_id", sa.String(36), nullable=False),
            sa.Column("source", sa.String(24), nullable=False),
            sa.Column("seconds_granted", sa.BigInteger, nullable=False),
            sa.Column("seconds_remaining", sa.BigInteger, nullable=False),
            sa.Column("granted_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("status", sa.String(24), nullable=False),
            sa.Column("payment_id", sa.String(36), nullable=True),
            sa.Column("billing_subscription_id", sa.String(36), nullable=True),
            sa.Column("billing_period_start", sa.DateTime(timezone=True), nullable=True),
            sa.Column("billing_period_end", sa.DateTime(timezone=True), nullable=True),
            sa.Column("idempotency_key", sa.String(160), nullable=False),
            sa.Column("detail", sa.JSON, nullable=False),
            *_timestamps(),
            sa.ForeignKeyConstraint(["student_id"], ["users.id"], ondelete="CASCADE"),
            sa.UniqueConstraint("idempotency_key", name="uq_billing_credit_idempotency"),
        )
        op.create_index(
            "ix_billing_credit_student_status",
            "billing_credits",
            ["student_id", "status", "expires_at"],
        )
        op.create_index("ix_billing_credits_student_id", "billing_credits", ["student_id"])

    if "billing_ledger" not in existing:
        op.create_table(
            "billing_ledger",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("transaction_id", sa.String(48), nullable=False),
            sa.Column("student_id", sa.String(36), nullable=False),
            sa.Column("lesson_id", sa.String(36), nullable=True),
            sa.Column("billing_session_id", sa.String(36), nullable=True),
            sa.Column("credit_id", sa.String(36), nullable=True),
            sa.Column("type", sa.String(24), nullable=False),
            sa.Column("amount_seconds", sa.BigInteger, nullable=False),
            sa.Column("source_wallet", sa.String(24), nullable=False),
            sa.Column("idempotency_key", sa.String(160), nullable=False),
            sa.Column("payment_id", sa.String(36), nullable=True),
            sa.Column("billing_period_start", sa.DateTime(timezone=True), nullable=True),
            sa.Column("detail", sa.JSON, nullable=False),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
            sa.ForeignKeyConstraint(["student_id"], ["users.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["lesson_id"], ["lessons.id"], ondelete="SET NULL"),
            sa.UniqueConstraint("transaction_id", name="uq_billing_ledger_transaction"),
            sa.UniqueConstraint("idempotency_key", name="uq_billing_ledger_idempotency"),
        )
        op.create_index("ix_billing_ledger_student_created", "billing_ledger", ["student_id", "created_at"])
        op.create_index("ix_billing_ledger_lesson", "billing_ledger", ["lesson_id"])
        op.create_index("ix_billing_ledger_session", "billing_ledger", ["billing_session_id"])

    if "billing_sessions" not in existing:
        op.create_table(
            "billing_sessions",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("lesson_id", sa.String(36), nullable=True),
            sa.Column("student_id", sa.String(36), nullable=False),
            sa.Column("lease_id", sa.String(64), nullable=False),
            sa.Column("status", sa.String(16), nullable=False),
            sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("last_tick_at", sa.DateTime(timezone=True), nullable=False),
            sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("seconds_billed", sa.BigInteger, nullable=False),
            sa.Column("last_warning_seconds", sa.Integer, nullable=True),
            sa.Column("grok_model", sa.String(120), nullable=True),
            sa.Column("cost_estimate_minor", sa.BigInteger, nullable=False),
            sa.Column("cost_actual_minor", sa.BigInteger, nullable=False),
            sa.Column("cost_currency", sa.String(3), nullable=False),
            sa.Column("end_reason", sa.String(48), nullable=True),
            sa.Column("detail", sa.JSON, nullable=False),
            *_timestamps(),
            sa.ForeignKeyConstraint(["lesson_id"], ["lessons.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["student_id"], ["users.id"], ondelete="CASCADE"),
            sa.UniqueConstraint("lease_id", name="uq_billing_session_lease"),
        )
        op.create_index("ix_billing_session_student_status", "billing_sessions", ["student_id", "status"])
        op.create_index("ix_billing_session_lesson", "billing_sessions", ["lesson_id"])

    if "billing_payments" not in existing:
        op.create_table(
            "billing_payments",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("provider", sa.String(24), nullable=False),
            sa.Column("provider_payment_id", sa.String(160), nullable=False),
            sa.Column("provider_subscription_id", sa.String(160), nullable=True),
            sa.Column("student_id", sa.String(36), nullable=True),
            sa.Column("product_id", sa.String(36), nullable=True),
            sa.Column("plan_code", sa.String(64), nullable=True),
            sa.Column("kind", sa.String(24), nullable=False),
            sa.Column("amount_minor", sa.BigInteger, nullable=False),
            sa.Column("tax_minor", sa.BigInteger, nullable=False),
            sa.Column("currency", sa.String(3), nullable=False),
            sa.Column("status", sa.String(16), nullable=False),
            sa.Column("checkout_reference", sa.String(160), nullable=True),
            sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("refunded_at", sa.DateTime(timezone=True), nullable=True),
            sa.Column("idempotency_key", sa.String(160), nullable=False),
            sa.Column("detail", sa.JSON, nullable=False),
            *_timestamps(),
            sa.ForeignKeyConstraint(["student_id"], ["users.id"], ondelete="SET NULL"),
            sa.ForeignKeyConstraint(["product_id"], ["billing_products.id"], ondelete="SET NULL"),
            sa.UniqueConstraint("provider", "provider_payment_id", name="uq_billing_payment_provider_id"),
            sa.UniqueConstraint("idempotency_key", name="uq_billing_payment_idempotency"),
        )
        op.create_index("ix_billing_payment_student_created", "billing_payments", ["student_id", "created_at"])

    if "billing_subscriptions" not in existing:
        op.create_table(
            "billing_subscriptions",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("student_id", sa.String(36), nullable=False),
            sa.Column("provider", sa.String(24), nullable=False),
            sa.Column("provider_subscription_id", sa.String(160), nullable=False),
            sa.Column("plan_code", sa.String(64), nullable=False),
            sa.Column("status", sa.String(24), nullable=False),
            sa.Column("current_period_start", sa.DateTime(timezone=True), nullable=True),
            sa.Column("current_period_end", sa.DateTime(timezone=True), nullable=True),
            sa.Column("cancel_at_period_end", sa.Boolean, nullable=False),
            sa.Column("allowance_seconds", sa.BigInteger, nullable=False),
            sa.Column("last_granted_period_start", sa.DateTime(timezone=True), nullable=True),
            sa.Column("price_minor", sa.BigInteger, nullable=False),
            sa.Column("currency", sa.String(3), nullable=False),
            sa.Column("legacy_subscription_id", sa.String(36), nullable=True),
            sa.Column("detail", sa.JSON, nullable=False),
            *_timestamps(),
            sa.ForeignKeyConstraint(["student_id"], ["users.id"], ondelete="CASCADE"),
            sa.UniqueConstraint(
                "provider", "provider_subscription_id",
                name="uq_billing_subscription_provider_id",
            ),
        )
        op.create_index("ix_billing_subscription_student", "billing_subscriptions", ["student_id", "status"])

    if "billing_webhook_events" not in existing:
        op.create_table(
            "billing_webhook_events",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("provider", sa.String(24), nullable=False),
            sa.Column("event_id", sa.String(160), nullable=False),
            sa.Column("event_type", sa.String(80), nullable=False),
            sa.Column("processed", sa.Boolean, nullable=False),
            sa.Column("error", sa.Text, nullable=True),
            sa.Column("payload", sa.JSON, nullable=False),
            *_timestamps(),
            sa.UniqueConstraint("provider", "event_id", name="uq_billing_webhook_provider_event"),
        )

    if "billing_audit_log" not in existing:
        op.create_table(
            "billing_audit_log",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("actor_id", sa.String(36), nullable=True),
            sa.Column("action", sa.String(64), nullable=False),
            sa.Column("entity", sa.String(48), nullable=False),
            sa.Column("entity_id", sa.String(64), nullable=True),
            sa.Column("before", sa.JSON, nullable=False),
            sa.Column("after", sa.JSON, nullable=False),
            sa.Column("ip_address", sa.String(64), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        )
        op.create_index("ix_billing_audit_entity", "billing_audit_log", ["entity", "entity_id"])

    # --- provider usage cost columns -------------------------------------
    if "provider_usage_records" in existing:
        cols = _columns("provider_usage_records")
        additions = [
            ("cost_minor", sa.Column("cost_minor", sa.BigInteger, nullable=False, server_default="0")),
            ("cost_currency", sa.Column("cost_currency", sa.String(3), nullable=False, server_default="USD")),
            ("cost_kind", sa.Column("cost_kind", sa.String(16), nullable=False, server_default="estimated")),
            ("request_id", sa.Column("request_id", sa.String(64), nullable=True)),
            ("billing_session_id", sa.Column("billing_session_id", sa.String(36), nullable=True)),
        ]
        for name, column in additions:
            if name not in cols:
                op.add_column("provider_usage_records", column)

    # --- preserve legacy balances --------------------------------------
    if "wallets" in existing and "billing_wallets" in _tables():
        op.execute(
            sa.text(
                """
                INSERT INTO billing_wallets
                    (id, student_id, subscription_seconds, prepaid_seconds,
                     legacy_usd_cents, legacy_ngn_kobo, active_session_id,
                     version, created_at, updated_at)
                SELECT lower(hex(randomblob(16))), w.student_id, 0, 0,
                       w.balance_usd_cents, w.balance_kobo, NULL, 0,
                       CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                FROM wallets w
                WHERE NOT EXISTS (
                    SELECT 1 FROM billing_wallets bw WHERE bw.student_id = w.student_id
                )
                """
            )
            if op.get_bind().dialect.name == "sqlite"
            else sa.text(
                """
                INSERT INTO billing_wallets
                    (id, student_id, subscription_seconds, prepaid_seconds,
                     legacy_usd_cents, legacy_ngn_kobo, active_session_id,
                     version, created_at, updated_at)
                SELECT md5(random()::text || clock_timestamp()::text), w.student_id, 0, 0,
                       w.balance_usd_cents, w.balance_kobo, NULL, 0,
                       now(), now()
                FROM wallets w
                WHERE NOT EXISTS (
                    SELECT 1 FROM billing_wallets bw WHERE bw.student_id = w.student_id
                )
                """
            )
        )

    if "subscriptions" in existing and "billing_subscriptions" in _tables():
        op.execute(
            sa.text(
                """
                INSERT INTO billing_subscriptions
                    (id, student_id, provider, provider_subscription_id, plan_code,
                     status, current_period_start, current_period_end,
                     cancel_at_period_end, allowance_seconds,
                     last_granted_period_start, price_minor, currency,
                     legacy_subscription_id, detail, created_at, updated_at)
                SELECT s.id, s.student_id, 'bachs', s.bachs_subscription_id,
                       'legacy_unlimited', s.status,
                       s.current_period_start, s.current_period_end,
                       s.cancel_at_period_end, 0, NULL,
                       s.amount_usd_cents, s.currency, s.id, '{}',
                       CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                FROM subscriptions s
                WHERE NOT EXISTS (
                    SELECT 1 FROM billing_subscriptions bs
                    WHERE bs.provider = 'bachs'
                      AND bs.provider_subscription_id = s.bachs_subscription_id
                )
                """
            )
            if op.get_bind().dialect.name == "sqlite"
            else sa.text(
                """
                INSERT INTO billing_subscriptions
                    (id, student_id, provider, provider_subscription_id, plan_code,
                     status, current_period_start, current_period_end,
                     cancel_at_period_end, allowance_seconds,
                     last_granted_period_start, price_minor, currency,
                     legacy_subscription_id, detail, created_at, updated_at)
                SELECT s.id, s.student_id, 'bachs', s.bachs_subscription_id,
                       'legacy_unlimited', s.status,
                       s.current_period_start, s.current_period_end,
                       s.cancel_at_period_end, 0, NULL,
                       s.amount_usd_cents, s.currency, s.id, '{}',
                       now(), now()
                FROM subscriptions s
                WHERE NOT EXISTS (
                    SELECT 1 FROM billing_subscriptions bs
                    WHERE bs.provider = 'bachs'
                      AND bs.provider_subscription_id = s.bachs_subscription_id
                )
                """
            )
        )


def downgrade() -> None:
    # Forward-only in production; the downgrade exists for local tests only and
    # never touches the legacy tables or their historical rows.
    existing = _tables()
    for table in (
        "billing_audit_log",
        "billing_webhook_events",
        "billing_subscriptions",
        "billing_payments",
        "billing_sessions",
        "billing_ledger",
        "billing_credits",
        "billing_wallets",
        "billing_configs",
        "billing_prices",
        "billing_products",
    ):
        if table in existing:
            op.drop_table(table)
