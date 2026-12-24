"""Bachs checkout must work for catalog membership plans (not only legacy_unlimited)."""
from __future__ import annotations

from app.billing import catalog
from app.db.session import session_scope


async def _seed_catalog() -> None:
    async with session_scope() as db:
        await catalog.ensure_catalog(db)


async def test_bachs_checkout_accepts_catalog_subscription(
    client, seeded_student, auth_headers, monkeypatch
) -> None:
    await _seed_catalog()
    settings = (await _settings())
    monkeypatch.setattr(settings, "bachs_api_key", "sk_sandbox_test")
    monkeypatch.setattr(settings, "bachs_webhook_secret", "whsec_test")
    monkeypatch.setattr(settings, "subscriptions_enabled", True)

    from app.api import billing as billing_api

    captured: dict[str, object] = {}

    async def fake_create_checkout(db, student, *, plan_code="legacy_unlimited", amount_cents=None, currency="USD", settings=None, client=None):
        captured["plan_code"] = plan_code
        captured["amount_cents"] = amount_cents
        captured["currency"] = currency
        captured["student_id"] = student.id
        return {"checkout_id": "chk_1", "checkout_url": "https://pay.example/checkout", "reference": "ref_1"}

    monkeypatch.setattr(billing_api.subscriptions, "create_checkout", fake_create_checkout)

    response = await client.post(
        "/api/v1/billing/checkout",
        json={"product_code": "student", "provider": "bachs", "currency": "GBP", "region": "GB"},
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["provider"] == "bachs"
    assert body["checkout_url"] == "https://pay.example/checkout"
    # Bachs bills USD cards only; the catalog plan must still be the one purchased.
    assert captured["plan_code"] == "student"
    assert captured["currency"] == "USD"
    assert captured["amount_cents"] == 1999  # USD price for student


async def test_bachs_checkout_rejects_non_subscription_products(
    client, seeded_student, auth_headers, monkeypatch
) -> None:
    await _seed_catalog()
    settings = (await _settings())
    monkeypatch.setattr(settings, "bachs_api_key", "sk_sandbox_test")
    monkeypatch.setattr(settings, "bachs_webhook_secret", "whsec_test")
    monkeypatch.setattr(settings, "subscriptions_enabled", True)

    response = await client.post(
        "/api/v1/billing/checkout",
        json={"product_code": "hour_single", "provider": "bachs"},
        headers=auth_headers(seeded_student),
    )
    assert response.status_code == 503
    assert "monthly memberships" in response.text.lower()


async def _settings():
    from app.config import get_settings
    return get_settings()
