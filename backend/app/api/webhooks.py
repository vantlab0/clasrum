"""Bachs webhook endpoint.

Mounted under the API prefix (`POST /api/v1/webhooks/bachs`). Bachs must
be able to reach this URL publicly; the signing secret and the
`customer.subscription.*` / `invoice.paid` event subscriptions are
configured in the Bachs Developer Portal. The signature is verified
against the raw body before parsing; failures inside processing raise so
Bachs retries (non-2xx), while invalid signatures are rejected with 400.
Access follows the subscription events — never the checkout redirect.
"""
from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Request, Response

from app.config import get_settings
from app.core.deps import DbSession
from app.payments import subscriptions as subscription_service
from app.payments.webhooks import verify_bachs_signature

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/bachs")
async def bachs_webhook(request: Request, db: DbSession) -> Response:
    settings = get_settings()
    if not settings.bachs_webhook_secret.strip():
        return Response(status_code=503, content="webhook secret not configured")
    raw_body = await request.body()
    if not verify_bachs_signature(raw_body, request.headers, settings.bachs_webhook_secret):
        return Response(status_code=400, content="invalid signature")
    try:
        event = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return Response(status_code=400, content="invalid JSON")
    if not isinstance(event, dict):
        return Response(status_code=400, content="invalid event")
    outcome = await subscription_service.process_bachs_event(db, event)
    logger.info(
        "Bachs webhook processed type=%s outcome=%s",
        event.get("type"),
        outcome,
    )
    return Response(status_code=200, content="ok")
