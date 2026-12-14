"""Bachs REST client payloads for the subscription flow (faked httpx).

Locks in the card corridor on subscription checkouts: Bachs refuses a
recurring checkout that cannot save a card with
CHECKOUT_CANNOT_SAVE_PAYMENT_METHOD, so ``payment_method_types`` must
explicitly offer ``USD_CARD``.
"""
from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from app.config import get_settings
from app.payments.bachs_client import BachsClient


class RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self, response_body: dict[str, Any]) -> None:
        self.requests: list[dict[str, Any]] = []
        self._response_body = response_body

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(
            {
                "method": request.method,
                "url": str(request.url),
                "headers": dict(request.headers),
                "json": json.loads(request.content) if request.content else None,
            }
        )
        return httpx.Response(200, json=self._response_body)


async def test_subscription_checkout_offers_usd_card_corridor() -> None:
    transport = RecordingTransport(
        {"checkout_id": "chk_1", "checkout_url": "https://checkout.bachs.io/c/x"}
    )
    async with httpx.AsyncClient(transport=transport) as http:
        client = BachsClient(get_settings(), http_client=http)
        result = await client.create_subscription_checkout(
            product_id="prod_123",
            reference="clasrum-sub-test",
            customer_email="student@example.com",
            customer_name="Student",
            student_id="stu_1",
            idempotency_key="clasrum-sub-test",
        )
    assert result["checkout_url"] == "https://checkout.bachs.io/c/x"
    sent = transport.requests[0]
    assert sent["method"] == "POST"
    assert sent["url"].endswith("/v1/checkout-sessions")
    assert sent["json"]["product_cart"] == [{"product_id": "prod_123", "quantity": 1}]
    assert sent["json"]["payment_method_types"] == ["USD_CARD"]
    assert sent["json"]["billing_currency"] == "USD"
    assert sent["json"]["metadata"]["student_id"] == "stu_1"
    # Customer identity is required for recurring products.
    assert sent["json"]["customer"]["email"] == "student@example.com"
    assert sent["headers"]["idempotency-key"] == "clasrum-sub-test"


async def test_cancel_subscription_uses_period_end_delete() -> None:
    transport = RecordingTransport({"status": "active", "cancel_at_period_end": True})
    async with httpx.AsyncClient(transport=transport) as http:
        client = BachsClient(get_settings(), http_client=http)
        await client.cancel_subscription(subscription_id="sub_1")
    sent = transport.requests[0]
    assert sent["method"] == "DELETE"
    assert sent["url"].endswith("/v1/subscriptions/sub_1")
    assert sent["json"]["cancel_at_period_end"] is True


async def test_closed_checkout_raises_bachs_error() -> None:
    class FailingTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                400,
                json={
                    "error_code": "CHECKOUT_CANNOT_SAVE_PAYMENT_METHOD",
                    "message": "Saving a payment method requires a card.",
                },
            )

    async with httpx.AsyncClient(transport=FailingTransport()) as http:
        client = BachsClient(get_settings(), http_client=http)
        with pytest.raises(Exception) as excinfo:
            await client.create_subscription_checkout(
                product_id="prod_123",
                reference="ref",
                customer_email="s@example.com",
                customer_name=None,
                student_id="stu_1",
            )
    assert getattr(excinfo.value, "code", None) == "CHECKOUT_CANNOT_SAVE_PAYMENT_METHOD"
