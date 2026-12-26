"""Paystack hosted-checkout integration (server-side only).

This module talks to Paystack's Transaction API. The Flutter client never
receives the secret key and never sends card data. All money movement is
confirmed only via verified webhooks / verified transaction lookups.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
from typing import Any

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

PAYSTACK_BASE_URL = "https://api.paystack.co"


class PaystackError(RuntimeError):
    pass


def _headers(settings: Settings) -> dict[str, str]:
    secret = (settings.paystack_secret_key or "").strip()
    if not secret:
        raise PaystackError("Paystack is not configured.")
    return {
        "Authorization": f"Bearer {secret}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }


def _amount_minor(amount_minor: int) -> int:
    # Paystack expects integer minor units (cents/kobo). USD uses cents.
    amount = int(amount_minor)
    if amount <= 0:
        raise PaystackError("Amount must be greater than zero.")
    return amount


async def initialize_transaction(
    *,
    settings: Settings,
    email: str,
    amount_minor: int,
    currency: str,
    reference: str,
    callback_url: str | None = None,
    metadata: dict[str, Any] | None = None,
    plan: str | None = None,
) -> dict[str, Any]:
    """Create a hosted Paystack checkout and return the authorization URL.

    The returned URL is the only place the user enters payment details.
    """
    payload: dict[str, Any] = {
        "email": email,
        "amount": _amount_minor(amount_minor),
        "currency": (currency or settings.paystack_currency_default or "USD").upper(),
        "reference": reference,
        "metadata": metadata or {},
    }
    # For subscription-style recurring charges, a Paystack plan code can be
    # attached. Wallet top-ups must NOT attach a plan.
    if plan:
        payload["plan"] = plan
    cb = (callback_url or settings.paystack_callback_url or "").strip()
    if cb:
        payload["callback_url"] = cb

    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.post(
            f"{PAYSTACK_BASE_URL}/transaction/initialize",
            headers=_headers(settings),
            json=payload,
        )
    try:
        body = response.json()
    except Exception as exc:  # pragma: no cover - defensive
        raise PaystackError("Paystack returned an invalid response.") from exc
    if response.status_code >= 400 or not body.get("status"):
        message = str(body.get("message") or "Paystack could not initialize checkout.")
        raise PaystackError(message)
    data = body.get("data") or {}
    auth_url = str(data.get("authorization_url") or "").strip()
    access_code = str(data.get("access_code") or "").strip()
    if not auth_url:
        raise PaystackError("Paystack did not return a hosted checkout URL.")
    return {
        "authorization_url": auth_url,
        "access_code": access_code,
        "reference": str(data.get("reference") or reference),
        "raw": data,
    }


async def verify_transaction(*, settings: Settings, reference: str) -> dict[str, Any]:
    """Verify a transaction by reference (server-side truth)."""
    ref = (reference or "").strip()
    if not ref:
        raise PaystackError("Missing Paystack transaction reference.")
    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.get(
            f"{PAYSTACK_BASE_URL}/transaction/verify/{ref}",
            headers=_headers(settings),
        )
    try:
        body = response.json()
    except Exception as exc:  # pragma: no cover - defensive
        raise PaystackError("Paystack returned an invalid verification response.") from exc
    if response.status_code >= 400 or not body.get("status"):
        message = str(body.get("message") or "Paystack could not verify the transaction.")
        raise PaystackError(message)
    data = body.get("data") or {}
    if not isinstance(data, dict):
        raise PaystackError("Paystack verification payload was malformed.")
    return data


def verify_webhook_signature(
    *,
    payload: bytes,
    signature: str | None,
    settings: Settings,
) -> bool:
    """Validate `x-paystack-signature` (HMAC SHA512 of the raw body)."""
    provided = (signature or "").strip().lower()
    secret = (settings.effective_paystack_webhook_secret or "").strip()
    if not provided or not secret:
        return False
    digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha512).hexdigest()
    return hmac.compare_digest(digest, provided)


def extract_reference(event: dict[str, Any]) -> str:
    data = event.get("data") or {}
    if isinstance(data, dict):
        ref = data.get("reference") or data.get("tx_ref")
        if ref:
            return str(ref)
        # Some subscription/invoice events carry a transaction reference nested.
        tx = data.get("transaction")
        if isinstance(tx, dict) and tx.get("reference"):
            return str(tx["reference"])
    return ""


def extract_status(event: dict[str, Any]) -> str:
    data = event.get("data") or {}
    if isinstance(data, dict):
        return str(data.get("status") or "").lower()
    return ""


def event_id(event: dict[str, Any]) -> str:
    """Stable id for webhook dedupe."""
    # Paystack sends `id` on some events; fall back to a composite.
    explicit = event.get("id")
    if explicit is not None and str(explicit).strip():
        return str(explicit).strip()
    data = event.get("data") or {}
    if isinstance(data, dict):
        for key in ("id", "reference", "domain"):
            value = data.get(key)
            if value is not None and str(value).strip():
                # include event type to avoid collisions across types
                etype = str(event.get("event") or "event")
                return f"{etype}:{value}"
    etype = str(event.get("event") or "event")
    return etype


def amount_minor_from_data(data: dict[str, Any]) -> int:
    try:
        return int(data.get("amount") or 0)
    except Exception:
        return 0


def currency_from_data(data: dict[str, Any], default: str = "USD") -> str:
    return str(data.get("currency") or default).upper()


def customer_email_from_data(data: dict[str, Any]) -> str:
    customer = data.get("customer") or {}
    if isinstance(customer, dict):
        return str(customer.get("email") or "").strip()
    return ""


def metadata_from_data(data: dict[str, Any]) -> dict[str, Any]:
    meta = data.get("metadata") or {}
    return meta if isinstance(meta, dict) else {}


__all__ = [
    "PAYSTACK_BASE_URL",
    "PaystackError",
    "amount_minor_from_data",
    "currency_from_data",
    "customer_email_from_data",
    "event_id",
    "extract_reference",
    "extract_status",
    "initialize_transaction",
    "metadata_from_data",
    "verify_transaction",
    "verify_webhook_signature",
]
