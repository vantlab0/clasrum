"""Minimal async Bachs REST client for wallet top-up checkouts.

Only what Option C needs today: creating a raw-pricing checkout session
restricted to Nigerian bank transfer. Virtual accounts / Connect are not
in the official Python SDK yet, so this goes through httpx directly
(``Authorization: Bearer sk_...``, Idempotency-Key on writes).
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import Settings
from app.payments.money import format_kobo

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

    async def _create_checkout(
        self,
        *,
        currency: str,
        amount_decimal: str,
        payment_method_types: list[str],
        reference: str,
        customer_email: str,
        customer_name: str | None,
        success_url: str | None = None,
        cancel_url: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Create a raw-pricing checkout session for one currency corridor.

        ``currency`` is the pricing currency Bachs charges in (``"NGN"`` for
        bank transfer, ``"USD"`` for US cards — see Bachs docs: pricing
        ``{"currency": "USD", "amount": "42.00"}`` with the ``USD_CARD``
        corridor). ``amount_decimal`` is a Bachs-style decimal string.
        Raises BachsError on any non-2xx/transport failure; keys and bodies
        are never logged.
        """
        settings = self._settings
        payload: dict[str, Any] = {
            "pricing": {
                "currency": currency,
                "amount": amount_decimal,
                "price_type": "fixed",
            },
            "payment_method_types": payment_method_types,
            "customer": {
                "email": customer_email,
                **({"name": customer_name} if customer_name else {}),
            },
            "reference": reference,
            # 30 minutes matches the lifetime of the one-time bank-transfer
            # account number Bachs shows for this session.
            "expires_in_minutes": 30,
            "metadata": {"source": "clasrum_wallet_topup"},
        }
        if success_url:
            payload["success_url"] = success_url
        if cancel_url:
            payload["cancel_url"] = cancel_url

        headers = {
            "Authorization": f"Bearer {settings.bachs_api_key.strip()}",
            "Content-Type": "application/json",
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key

        url = f"{settings.effective_bachs_base_url}/v1/checkout-sessions"
        try:
            if self._http is not None:
                response = await self._http.post(url, json=payload, headers=headers)
            else:
                async with httpx.AsyncClient(timeout=30.0) as client:
                    response = await client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            logger.warning("Bachs checkout request failed in transport: %s", type(exc).__name__)
            raise BachsError("Could not reach Bachs") from exc

        if response.status_code not in (200, 201):
            code = None
            detail = "Bachs refused the checkout"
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
                "Bachs checkout refused status=%s code=%s", response.status_code, code
            )
            raise BachsError(detail, status_code=response.status_code, code=code)

        try:
            body = response.json()
        except ValueError as exc:
            raise BachsError("Bachs returned an unreadable response") from exc
        if not isinstance(body, dict) or not body.get("checkout_url"):
            raise BachsError("Bachs response is missing the checkout URL")
        return body

    async def create_bank_transfer_checkout(
        self,
        *,
        amount_kobo: int,
        reference: str,
        customer_email: str,
        customer_name: str | None,
        success_url: str | None = None,
        cancel_url: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """NGN bank-transfer checkout (existing behaviour, unchanged)."""
        return await self._create_checkout(
            currency="NGN",
            amount_decimal=format_kobo(amount_kobo),
            payment_method_types=["NGN_BANK_TRANSFER"],
            reference=reference,
            customer_email=customer_email,
            customer_name=customer_name,
            success_url=success_url,
            cancel_url=cancel_url,
            idempotency_key=idempotency_key,
        )

    async def create_usd_card_checkout(
        self,
        *,
        amount_cents: int,
        reference: str,
        customer_email: str,
        customer_name: str | None,
        success_url: str | None = None,
        cancel_url: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """USD card checkout for US-market wallet top-ups (Bachs docs:
        pricing in USD + the ``USD_CARD`` corridor)."""
        return await self._create_checkout(
            currency="USD",
            amount_decimal=format_kobo(amount_cents),
            payment_method_types=["USD_CARD"],
            reference=reference,
            customer_email=customer_email,
            customer_name=customer_name,
            success_url=success_url,
            cancel_url=cancel_url,
            idempotency_key=idempotency_key,
        )
