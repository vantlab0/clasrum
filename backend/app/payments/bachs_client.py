"""Minimal async Bachs REST client for subscription checkout.

Subscriptions in Bachs start from a checkout for a *recurring product*
(docs: "There is no direct create-subscription endpoint"): create the
$29/month USD product once, then create a product_cart checkout session
per subscriber. Access is granted/revoked from
``customer.subscription.*`` webhooks, never from the redirect. This goes
through httpx directly (``Authorization: Bearer sk_...``,
Idempotency-Key on writes); keys and response bodies are never logged.
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)


class BachsError(Exception):
    """A Bachs API/network failure carrying enough detail to log safely."""

    def __init__(self, message: str, *, status_code: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class BachsClient:
    def __init__(self, settings: Settings, http_client: httpx.AsyncClient | None = None):
        self._settings = settings
        self._http = http_client

    async def _request(
        self,
        method: str,
        path: str,
        *,
        payload: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
        _ok_statuses: tuple[int, ...] = (200, 201),
    ) -> dict[str, Any]:
        settings = self._settings
        headers = {
            "Authorization": f"Bearer {settings.bachs_api_key.strip()}",
            "Content-Type": "application/json",
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        url = f"{settings.effective_bachs_base_url}{path}"
        try:
            if self._http is not None:
                response = await self._http.request(
                    method, url, json=payload, headers=headers
                )
            else:
                async with httpx.AsyncClient(timeout=30.0) as client:
                    response = await client.request(
                        method, url, json=payload, headers=headers
                    )
        except httpx.HTTPError as exc:
            logger.warning("Bachs request failed in transport: %s", type(exc).__name__)
            raise BachsError("Could not reach Bachs") from exc

        if response.status_code not in _ok_statuses:
            code = None
            detail = "Bachs refused the request"
            try:
                body = response.json()
                if isinstance(body, dict):
                    code = body.get("error_code") or body.get("code")
                    raw_detail = body.get("detail") or body.get("message")
                    if isinstance(raw_detail, str) and raw_detail:
                        detail = raw_detail[:240]
            except ValueError:
                pass
            logger.warning(
                "Bachs request refused method=%s status=%s code=%s",
                method, response.status_code, code,
            )
            raise BachsError(detail, status_code=response.status_code, code=code)

        if not response.content:
            return {}
        try:
            body = response.json()
        except ValueError as exc:
            raise BachsError("Bachs returned an unreadable response") from exc
        if not isinstance(body, dict):
            raise BachsError("Bachs returned an unexpected response")
        return body

    async def create_subscription_product(
        self,
        *,
        name: str,
        amount_decimal: str,
        currency: str = "USD",
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Create the recurring product once ($29/month USD plan).

        The billing_cycle (month x1) is fixed at creation; subscriptions
        bill USD cards only today (Bachs docs).
        """
        return await self._request(
            "POST",
            "/v1/products",
            payload={
                "name": name,
                "price": {
                    "price_type": "fixed",
                    "amount": amount_decimal,
                    "currency": currency,
                },
                "billing_cycle": {"interval": "month", "frequency": 1},
            },
            idempotency_key=idempotency_key,
        )

    async def create_subscription_checkout(
        self,
        *,
        product_id: str,
        reference: str,
        customer_email: str,
        customer_name: str | None,
        student_id: str,
        plan_code: str | None = None,
        success_url: str | None = None,
        cancel_url: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Hosted checkout for the recurring product (starts the subscription
        when paid; ``customer.subscription.created`` webhook grants access)."""
        payload: dict[str, Any] = {
            "product_cart": [{"product_id": product_id, "quantity": 1}],
            "customer": {
                "email": customer_email,
                **({"name": customer_name} if customer_name else {}),
            },
            "billing_currency": "USD",
            # A subscription checkout must save a card for renewals, so it
            # has to offer the card corridor explicitly (Bachs docs: only
            # cards can back a recurring charge; USD_CARD for USD).
            # Omitting this fails with CHECKOUT_CANNOT_SAVE_PAYMENT_METHOD.
            "payment_method_types": ["USD_CARD"],
            "reference": reference,
            "metadata": {
                "source": "clasrum_subscription",
                "student_id": student_id,
                **({"plan_code": plan_code} if plan_code else {}),
            },
        }
        if success_url:
            payload["success_url"] = success_url
        if cancel_url:
            payload["cancel_url"] = cancel_url
        body = await self._request(
            "POST",
            "/v1/checkout-sessions",
            payload=payload,
            idempotency_key=idempotency_key,
        )
        if not body.get("checkout_url"):
            raise BachsError("Bachs response is missing the checkout URL")
        return body

    async def cancel_subscription(
        self,
        *,
        subscription_id: str,
        reason: str = "Customer requested",
    ) -> dict[str, Any]:
        """Cancel at period end (access continues until current_period_end;
        Bachs emits customer.subscription.updated now and .deleted later)."""
        return await self._request(
            "DELETE",
            f"/v1/subscriptions/{subscription_id}",
            payload={"cancel_at_period_end": True, "reason": reason},
        )
