"""Tutoring-time billing models: catalog, wallet, ledger, sessions, payments.

Design
------
* **Time is the product.** Balances are stored in *seconds* of tutoring.
* **Two wallets per student** materialised on one row for atomic conditional
  updates: subscription allowance and prepaid purchased credits. Credit *lots*
  keep the source, grant date, expiry and payment reference of every grant.
* **Append-only ledger** is the accounting truth. Every grant, debit, expiry,
  refund and adjustment carries a unique transaction id and idempotency key.
* **Money is never a float**: prices and payment amounts are integer minor
  units (cents/pence) plus an ISO currency.
* **Sessions** are server-authoritative: elapsed time is measured by the
  backend clock, never by the client, and a student can have only one active
  billable session.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, IdMixin, TimestampMixin, utcnow


class BillingProduct(IdMixin, TimestampMixin, Base):
    """One purchasable tutoring-time product (credit pack, plan or top-up)."""

    __tablename__ = "billing_products"

    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    # credit_pack | subscription | topup
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    allowance_seconds: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    # None = credits never expire; top-ups default to 90 days.
    validity_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # month | year | null (one-off packs/topups)
    billing_interval: Mapped[str | None] = mapped_column(String(16), nullable=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    #: Free-form catalog metadata (plan tier, feature flags, tax category…).
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class BillingPrice(IdMixin, TimestampMixin, Base):
    """Localized price for a product (never a converted display symbol).

    A row is keyed by (product, provider, currency, region). The payment
    provider charges exactly ``price_minor`` in ``currency``; when no row
    exists for a customer's region the catalog falls back to USD and the UI
    shows USD, so the displayed currency always matches the charged one.
    """

    __tablename__ = "billing_prices"
    __table_args__ = (
        UniqueConstraint(
            "product_id", "provider", "currency", "region",
            name="uq_billing_price_product_provider_currency_region",
        ),
        Index("ix_billing_price_product", "product_id"),
    )

    product_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("billing_products.id", ondelete="CASCADE"), nullable=False
    )
    # default | paddle | google_play | bachs
    provider: Mapped[str] = mapped_column(String(24), default="default", nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    #: ISO-3166 alpha-2 ("US", "GB", "DE") or a regional bucket ("EU").
    region: Mapped[str] = mapped_column(String(8), default="US", nullable=False)
    price_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    #: Provider's own price id (Paddle price_…, Google Play product id).
    provider_price_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    #: True when the provider price already includes tax.
    tax_inclusive: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class BillingConfig(IdMixin, TimestampMixin, Base):
    """Admin-editable runtime billing configuration (JSON values)."""

    __tablename__ = "billing_configs"

    key: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    value: Mapped[Any] = mapped_column(JSON, default=dict, nullable=False)
    updated_by: Mapped[str | None] = mapped_column(String(36), nullable=True)


class BillingWallet(IdMixin, TimestampMixin, Base):
    """One row per student: materialised balances for atomic debits.

    ``subscription_seconds`` + ``prepaid_seconds`` are the spendable total.
    ``active_session_id`` makes double-spending impossible: only one billable
    session may hold the wallet at a time.
    """

    __tablename__ = "billing_wallets"

    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=False
    )
    subscription_seconds: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    prepaid_seconds: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    #: Legacy Bachs wallet money preserved by the migration (never deleted).
    legacy_usd_cents: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    legacy_ngn_kobo: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    active_session_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    #: Optimistic-lock counter; every mutation increments it.
    version: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    @property
    def total_seconds(self) -> int:
        return max(0, int(self.subscription_seconds)) + max(0, int(self.prepaid_seconds))


class BillingCredit(IdMixin, TimestampMixin, Base):
    """One granted time lot (subscription allowance, pack, top-up, promo…)."""

    __tablename__ = "billing_credits"
    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_billing_credit_idempotency"),
        Index("ix_billing_credit_student_status", "student_id", "status", "expires_at"),
    )

    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # subscription | prepaid | topup | promo | migration | adjustment
    source: Mapped[str] = mapped_column(String(24), nullable=False)
    seconds_granted: Mapped[int] = mapped_column(BigInteger, nullable=False)
    seconds_remaining: Mapped[int] = mapped_column(BigInteger, nullable=False)
    granted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # active | exhausted | expired | refunded | disputed
    status: Mapped[str] = mapped_column(String(24), default="active", nullable=False)
    payment_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    billing_subscription_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    billing_period_start: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    billing_period_end: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class BillingLedgerEntry(IdMixin, Base):
    """Append-only accounting entry (positive grant, negative consumption)."""

    __tablename__ = "billing_ledger"
    __table_args__ = (
        UniqueConstraint("transaction_id", name="uq_billing_ledger_transaction"),
        UniqueConstraint("idempotency_key", name="uq_billing_ledger_idempotency"),
        Index("ix_billing_ledger_student_created", "student_id", "created_at"),
        Index("ix_billing_ledger_lesson", "lesson_id"),
        Index("ix_billing_ledger_session", "billing_session_id"),
    )

    transaction_id: Mapped[str] = mapped_column(String(48), nullable=False)
    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    lesson_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="SET NULL"), nullable=True
    )
    billing_session_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    credit_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # grant | debit | refund | expire | adjustment | migration
    type: Mapped[str] = mapped_column(String(24), nullable=False)
    #: Signed seconds: positive credits the student, negative consumes.
    amount_seconds: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # subscription | prepaid | topup | promo | migration | mixed
    source_wallet: Mapped[str] = mapped_column(String(24), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    payment_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    billing_period_start: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Per-lot allocation detail for mixed debits and reconciliation.
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class BillingSession(IdMixin, TimestampMixin, Base):
    """One billable live-tutoring session (a Grok voice session on a lesson)."""

    __tablename__ = "billing_sessions"
    __table_args__ = (
        UniqueConstraint("lease_id", name="uq_billing_session_lease"),
        Index("ix_billing_session_student_status", "student_id", "status"),
        Index("ix_billing_session_lesson", "lesson_id"),
    )

    lesson_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("lessons.id", ondelete="SET NULL"), nullable=True
    )
    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    lease_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # active | paused | ended | orphaned
    status: Mapped[str] = mapped_column(String(16), default="active", nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    last_tick_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    seconds_billed: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    #: Highest warning threshold already delivered (600/300/60).
    last_warning_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    grok_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    cost_estimate_minor: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    cost_actual_minor: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    cost_currency: Mapped[str] = mapped_column(String(3), default="USD", nullable=False)
    end_reason: Mapped[str | None] = mapped_column(String(48), nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class BillingPayment(IdMixin, TimestampMixin, Base):
    """Provider-independent purchase record (Paddle, Google Play, Bachs)."""

    __tablename__ = "billing_payments"
    __table_args__ = (
        UniqueConstraint("provider", "provider_payment_id", name="uq_billing_payment_provider_id"),
        UniqueConstraint("idempotency_key", name="uq_billing_payment_idempotency"),
        Index("ix_billing_payment_student_created", "student_id", "created_at"),
    )

    provider: Mapped[str] = mapped_column(String(24), nullable=False)
    provider_payment_id: Mapped[str] = mapped_column(String(160), nullable=False)
    provider_subscription_id: Mapped[str | None] = mapped_column(String(160), nullable=True)
    student_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )
    product_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("billing_products.id", ondelete="SET NULL"), nullable=True
    )
    plan_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # subscription | credit_pack | topup
    kind: Mapped[str] = mapped_column(String(24), default="credit_pack", nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    tax_minor: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="USD", nullable=False)
    # pending | paid | failed | refunded | disputed | canceled
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    checkout_reference: Mapped[str | None] = mapped_column(String(160), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(160), nullable=False)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class BillingSubscription(IdMixin, TimestampMixin, Base):
    """Provider-independent recurring membership with a periodic allowance."""

    __tablename__ = "billing_subscriptions"
    __table_args__ = (
        UniqueConstraint("provider", "provider_subscription_id", name="uq_billing_subscription_provider_id"),
        Index("ix_billing_subscription_student", "student_id", "status"),
    )

    student_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(24), nullable=False)
    provider_subscription_id: Mapped[str] = mapped_column(String(160), nullable=False)
    plan_code: Mapped[str] = mapped_column(String(64), nullable=False)
    # active | trialing | past_due | canceled | paused | expired | incomplete
    status: Mapped[str] = mapped_column(String(24), default="active", nullable=False)
    current_period_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    allowance_seconds: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    #: Exactly-once guard for allowance grants (period start is the key).
    last_granted_period_start: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    price_minor: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), default="USD", nullable=False)
    #: Legacy Bachs ``subscriptions.id`` this row was migrated from.
    legacy_subscription_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class BillingWebhookEvent(IdMixin, TimestampMixin, Base):
    """Verified provider webhook deliveries, kept for dedupe and reconciliation."""

    __tablename__ = "billing_webhook_events"
    __table_args__ = (
        UniqueConstraint("provider", "event_id", name="uq_billing_webhook_provider_event"),
    )

    provider: Mapped[str] = mapped_column(String(24), nullable=False)
    event_id: Mapped[str] = mapped_column(String(160), nullable=False)
    event_type: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    processed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)


class BillingAuditLog(IdMixin, Base):
    """Administrative and security-relevant billing actions."""

    __tablename__ = "billing_audit_log"
    __table_args__ = (Index("ix_billing_audit_entity", "entity", "entity_id"),)

    actor_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    entity: Mapped[str] = mapped_column(String(48), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    before: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    after: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


__all__ = [
    "BillingAuditLog",
    "BillingConfig",
    "BillingCredit",
    "BillingLedgerEntry",
    "BillingPayment",
    "BillingPrice",
    "BillingProduct",
    "BillingSession",
    "BillingSubscription",
    "BillingWallet",
    "BillingWebhookEvent",
]
