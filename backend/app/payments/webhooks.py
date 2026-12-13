"""Bachs webhook signature verification.

Every delivery carries ``X-Bachs-Signature-V2: t={ts},v1={hmac}`` (repeat
``v1=`` per valid secret during rotation) and/or the legacy
``X-Bachs-Signature`` + ``X-Bachs-Timestamp`` pair. The HMAC-SHA256 hex
digest is computed over ``"{timestamp}." + raw_body`` with the endpoint's
signing secret. Verify against the RAW body before any JSON parsing, and
reject timestamps outside the tolerance window (replay protection).
"""
from __future__ import annotations

import hashlib
import hmac
import time
from collections.abc import Mapping

DEFAULT_TOLERANCE_SECONDS = 300


def _expected(secret: str, timestamp: int, raw_body: bytes) -> str:
    message = f"{timestamp}.".encode() + raw_body
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def verify_bachs_signature(
    raw_body: bytes,
    headers: Mapping[str, str],
    secret: str,
    *,
    tolerance: int = DEFAULT_TOLERANCE_SECONDS,
    now: int | None = None,
) -> bool:
    """Return True iff any presented signature matches a fresh-enough delivery."""
    if not secret:
        return False
    lowered = {str(k).lower(): str(v) for k, v in headers.items()}
    now = int(time.time()) if now is None else int(now)

    candidates: list[tuple[int, str]] = []

    v2 = lowered.get("x-bachs-signature-v2", "")
    if v2:
        timestamp: int | None = None
        signatures: list[str] = []
        for part in v2.split(","):
            part = part.strip()
            if part.startswith("t=") and timestamp is None:
                try:
                    timestamp = int(part[2:])
                except ValueError:
                    timestamp = None
            elif part.startswith("v1="):
                signatures.append(part[3:].strip())
        if timestamp is not None:
            candidates.extend((timestamp, sig) for sig in signatures)

    if not candidates:
        legacy_sig = lowered.get("x-bachs-signature", "").strip()
        legacy_ts = lowered.get("x-bachs-timestamp", "").strip()
        if legacy_sig and legacy_ts:
            try:
                candidates.append((int(legacy_ts), legacy_sig))
            except ValueError:
                return False

    for timestamp, signature in candidates:
        if abs(now - timestamp) > tolerance:
            continue
        if hmac.compare_digest(_expected(secret, timestamp, raw_body), signature):
            return True
    return False
