"""Tutoring-time catalog: products, localized prices and admin overrides.

Prices live in the database (``billing_products`` / ``billing_prices``) and are
admin-editable at runtime. This module owns the *initial* catalog only; seeding
is create-if-missing so a restart never overwrites an administrator's price.
Every price is integer minor units plus an ISO currency -- the displayed
currency is always the charged currency.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.db.billing_models import BillingPrice, BillingProduct
from app.db.base import utcnow

logger = logging.getLogger(__name__)

MINUTE = 60
HOUR = 3600

#: Region buckets used when a customer's country is not individually priced.
REGION_DEFAULT = "DEFAULT"
REGION_US = "US"
REGION_GB = "GB"
REGION_EU = "EU"

#: ISO-3166 alpha-2 -> pricing region.
COUNTRY_REGION: dict[str, str] = {
    "US": REGION_US,
    "GB": REGION_GB,
    "IE": REGION_EU,
    "DE": REGION_EU,
    "FR": REGION_EU,
    "ES": REGION_EU,
    "IT": REGION_EU,
    "NL": REGION_EU,
    "BE": REGION_EU,
    "PT": REGION_EU,
    "AT": REGION_EU,
    "FI": REGION_EU,
}


def region_for_country(country: str | None) -> str:
    return COUNTRY_REGION.get((country or "").upper(), REGION_DEFAULT)


# ---------------------------------------------------------------------------
# Initial catalog (admin-editable after seeding)
# ---------------------------------------------------------------------------

#: Each entry: code, kind, name, description, seconds, validity_days,
#: sort_order and (currency, region, minor units) prices.
DEFAULT_CATALOG: tuple[dict[str, Any], ...] = (
    # --- prepaid tutoring packs -----------------------------------------
    {
        "code": "hour_single",
        "kind": "credit_pack",
        "name": "Single hour",
        "description": "60 minutes of live tutoring.",
        "seconds": HOUR,
        "sort_order": 10,
        "prices": (("USD", REGION_US, 1299), ("GBP", REGION_GB, 999), ("EUR", REGION_EU, 1199), ("NGN", REGION_DEFAULT, 129900)),
    },
    {
        "code": "hours_3",
        "kind": "credit_pack",
        "name": "3-hour package",
        "description": "180 minutes of live tutoring at a lower hourly rate.",
        "seconds": 3 * HOUR,
        "sort_order": 20,
        "prices": (("USD", REGION_US, 3599), ("NGN", REGION_DEFAULT, 359900),),
    },
    {
        "code": "hours_5",
        "kind": "credit_pack",
        "name": "5-hour package",
        "description": "300 minutes of live tutoring.",
        "seconds": 5 * HOUR,
        "sort_order": 30,
        "prices": (("USD", REGION_US, 5499), ("NGN", REGION_DEFAULT, 549900),),
    },
    {
        "code": "hours_10",
        "kind": "credit_pack",
        "name": "10-hour package",
        "description": "600 minutes of live tutoring, best value.",
        "seconds": 10 * HOUR,
        "sort_order": 40,
        "prices": (("USD", REGION_US, 9999), ("NGN", REGION_DEFAULT, 999900),),
    },
    # --- monthly memberships --------------------------------------------
    {
        "code": "student",
        "kind": "subscription",
        "name": "Student",
        "description": "120 tutoring minutes every month.",
        "seconds": 120 * MINUTE,
        "interval": "month",
        "sort_order": 110,
        "prices": (("USD", REGION_US, 1999), ("GBP", REGION_GB, 1599), ("EUR", REGION_EU, 1899), ("NGN", REGION_DEFAULT, 199900)),
    },
    {
        "code": "pro",
        "kind": "subscription",
        "name": "Pro",
        "description": "240 tutoring minutes every month.",
        "seconds": 240 * MINUTE,
        "interval": "month",
        "sort_order": 120,
        "prices": (("USD", REGION_US, 3999), ("GBP", REGION_GB, 2999), ("EUR", REGION_EU, 3499), ("NGN", REGION_DEFAULT, 399900)),
    },
    {
        "code": "premium",
        "kind": "subscription",
        "name": "Premium",
        "description": "540 tutoring minutes every month.",
        "seconds": 540 * MINUTE,
        "interval": "month",
        "sort_order": 130,
        "prices": (("USD", REGION_US, 7999), ("GBP", REGION_GB, 5999), ("EUR", REGION_EU, 6999), ("NGN", REGION_DEFAULT, 799900)),
    },
    # --- yearly memberships (2 months free, billed annually) ------------
    {
        "code": "student_yearly",
        "kind": "subscription",
        "name": "Student",
        "description": "120 tutoring minutes every month, billed yearly.",
        "seconds": 120 * MINUTE * 12,
        "interval": "year",
        "sort_order": 115,
        "prices": (("USD", REGION_US, 19990), ("GBP", REGION_GB, 15990), ("EUR", REGION_EU, 18990), ("NGN", REGION_DEFAULT, 1999000)),
    },
    {
        "code": "pro_yearly",
        "kind": "subscription",
        "name": "Pro",
        "description": "240 tutoring minutes every month, billed yearly.",
        "seconds": 240 * MINUTE * 12,
        "interval": "year",
        "sort_order": 125,
        "prices": (("USD", REGION_US, 39990), ("GBP", REGION_GB, 29990), ("EUR", REGION_EU, 34990), ("NGN", REGION_DEFAULT, 3999000)),
    },
    {
        "code": "premium_yearly",
        "kind": "subscription",
        "name": "Premium",
        "description": "540 tutoring minutes every month, billed yearly.",
        "seconds": 540 * MINUTE * 12,
        "interval": "year",
        "sort_order": 135,
        "prices": (("USD", REGION_US, 79990), ("GBP", REGION_GB, 59990), ("EUR", REGION_EU, 69990), ("NGN", REGION_DEFAULT, 7999000)),
    },
    # --- top-ups (90-day expiry) ---------------------------------------
    {
        "code": "topup_30",
        "kind": "topup",
        "name": "30 minutes",
        "description": "30 extra tutoring minutes, valid for 90 days.",
        "seconds": 30 * MINUTE,
        "validity_days": 90,
        "sort_order": 210,
        "prices": (("USD", REGION_US, 499), ("NGN", REGION_DEFAULT, 49900),),
    },
    {
        "code": "topup_60",
        "kind": "topup",
        "name": "60 minutes",
        "description": "60 extra tutoring minutes, valid for 90 days.",
        "seconds": 60 * MINUTE,
        "validity_days": 90,
        "sort_order": 220,
        "prices": (("USD", REGION_US, 999), ("NGN", REGION_DEFAULT, 99900),),
    },
    {
        "code": "topup_120",
        "kind": "topup",
        "name": "120 minutes",
        "description": "120 extra tutoring minutes, valid for 90 days.",
        "seconds": 120 * MINUTE,
        "validity_days": 90,
        "sort_order": 230,
        "prices": (("USD", REGION_US, 1799), ("NGN", REGION_DEFAULT, 179900),),
    },
)

DEFAULT_TOPUP_EXPIRY_DAYS = 90


async def ensure_catalog(db: AsyncSession, settings: Settings | None = None) -> int:
    """Create missing products/prices. Existing rows are never overwritten."""
    created = 0
    for entry in DEFAULT_CATALOG:
        product = (
            await db.execute(
                select(BillingProduct).where(BillingProduct.code == entry["code"])
            )
        ).scalar_one_or_none()
        if product is None:
            product = BillingProduct(
                code=entry["code"],
                kind=entry["kind"],
                name=entry["name"],
                description=entry.get("description", ""),
                allowance_seconds=int(entry["seconds"]),
                validity_days=entry.get("validity_days"),
                billing_interval=entry.get("interval"),
                active=True,
                sort_order=int(entry.get("sort_order", 0)),
                detail={"seeded": utcnow().isoformat()},
            )
            db.add(product)
            await db.flush()
            created += 1
        else:
            # Backfill interval for existing subscription products only when
            # missing; never overwrite admin-edited catalog fields.
            desired_interval = entry.get("interval")
            if desired_interval and not getattr(product, "billing_interval", None) and product.kind == "subscription":
                product.billing_interval = desired_interval
        for currency, region, amount in entry.get("prices", ()):  # type: ignore[union-attr]
            exists = (
                await db.execute(
                    select(BillingPrice.id).where(
                        BillingPrice.product_id == product.id,
                        BillingPrice.provider == "default",
                        BillingPrice.currency == currency,
                        BillingPrice.region == region,
                    )
                )
            ).scalar_one_or_none()
            if exists is not None:
                continue
            db.add(
                BillingPrice(
                    product_id=product.id,
                    provider="default",
                    currency=currency,
                    region=region,
                    price_minor=int(amount),
                    tax_inclusive=False,
                    active=True,
                )
            )
            created += 1
    if created:
        await db.flush()
        logger.info("billing catalog seeded rows=%s", created)
    return created


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


@dataclass
class CatalogItem:
    """A product with the effective price for one customer context."""

    product_id: str
    code: str
    kind: str
    name: str
    description: str
    allowance_seconds: int
    validity_days: int | None
    active: bool
    sort_order: int
    currency: str
    price_minor: int
    region: str
    provider: str
    provider_price_id: str | None
    tax_inclusive: bool
    billing_interval: str | None
    detail: dict[str, Any]

    @property
    def minutes(self) -> int:
        return self.allowance_seconds // MINUTE


async def _price_for(
    db: AsyncSession,
    product_id: str,
    *,
    currency: str,
    region: str,
    provider: str,
) -> BillingPrice | None:
    rows = (
        await db.execute(
            select(BillingPrice).where(
                BillingPrice.product_id == product_id,
                BillingPrice.active.is_(True),
            )
        )
    ).scalars().all()
    by_key = {(row.provider, row.currency.upper(), row.region.upper()): row for row in rows}

    # Exact provider/localized price first, then same currency in DEFAULT,
    # then the USD US list price as the honest fallback (the UI shows USD).
    for candidate in (
        (provider, currency.upper(), region.upper()),
        (provider, currency.upper(), REGION_DEFAULT),
        ("default", currency.upper(), region.upper()),
        ("default", currency.upper(), REGION_DEFAULT),
        ("default", "USD", REGION_US),
        ("default", "USD", REGION_DEFAULT),
    ):
        row = by_key.get(candidate)
        if row is not None:
            return row
    return rows[0] if rows else None


async def list_catalog(
    db: AsyncSession,
    *,
    currency: str = "USD",
    region: str = REGION_US,
    provider: str = "default",
    kind: str | None = None,
    include_inactive: bool = False,
) -> list[CatalogItem]:
    stmt = select(BillingProduct).order_by(BillingProduct.sort_order, BillingProduct.name)
    if kind is not None:
        stmt = stmt.where(BillingProduct.kind == kind)
    if not include_inactive:
        stmt = stmt.where(BillingProduct.active.is_(True))
    products = (await db.execute(stmt)).scalars().all()
    items: list[CatalogItem] = []
    for product in products:
        price = await _price_for(
            db,
            product.id,
            currency=currency,
            region=region,
            provider=provider,
        )
        if price is None:
            continue
        items.append(
            CatalogItem(
                product_id=product.id,
                code=product.code,
                kind=product.kind,
                name=product.name,
                description=product.description,
                allowance_seconds=int(product.allowance_seconds),
                validity_days=product.validity_days,
                active=bool(product.active),
                sort_order=int(product.sort_order),
                currency=price.currency.upper(),
                price_minor=int(price.price_minor),
                region=price.region.upper(),
                provider=price.provider,
                provider_price_id=price.provider_price_id,
                tax_inclusive=bool(price.tax_inclusive),
                billing_interval=getattr(product, "billing_interval", None),
                detail=dict(product.detail or {}),
            )
        )
    return items


async def get_product_by_code(db: AsyncSession, code: str) -> BillingProduct | None:
    return (
        await db.execute(select(BillingProduct).where(BillingProduct.code == code))
    ).scalar_one_or_none()


async def get_product(db: AsyncSession, product_id: str) -> BillingProduct | None:
    return await db.get(BillingProduct, product_id)


async def effective_price(
    db: AsyncSession,
    product_id: str,
    *,
    currency: str,
    region: str,
    provider: str = "default",
) -> BillingPrice | None:
    return await _price_for(
        db, product_id, currency=currency, region=region, provider=provider
    )


async def all_prices(db: AsyncSession, product_id: str) -> Iterable[BillingPrice]:
    return (
        await db.execute(
            select(BillingPrice)
            .where(BillingPrice.product_id == product_id)
            .order_by(BillingPrice.provider, BillingPrice.currency)
        )
    ).scalars().all()


__all__ = [
    "COUNTRY_REGION",
    "CatalogItem",
    "DEFAULT_CATALOG",
    "DEFAULT_TOPUP_EXPIRY_DAYS",
    "REGION_DEFAULT",
    "REGION_EU",
    "REGION_GB",
    "REGION_US",
    "all_prices",
    "effective_price",
    "ensure_catalog",
    "get_product",
    "get_product_by_code",
    "list_catalog",
    "region_for_country",
]
