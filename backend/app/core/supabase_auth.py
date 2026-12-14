"""Optional Supabase JWT verification and identity mapping.

This keeps the existing backend auth model (local `users` + ownership checks)
while allowing Supabase-issued access tokens to authenticate requests when the
project is configured with Supabase credentials.

Supports:
- JWKS verification via `SUPABASE_JWKS_URL` (recommended for asymmetric keys)
- HS256 verification via `SUPABASE_JWT_SECRET` (legacy project JWT secret)
"""

from __future__ import annotations

import secrets
import threading

from sqlalchemy.exc import IntegrityError
from typing import Any

import jwt
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.security import hash_password
from app.db import repositories
from app.db.models import StudentLearningProfile, User

_jwks_client: jwt.PyJWKClient | None = None
_jwks_client_url: str | None = None
_jwks_lock = threading.Lock()


def _get_jwks_client(url: str) -> jwt.PyJWKClient | None:
    global _jwks_client, _jwks_client_url
    url = (url or "").strip()
    if not url:
        return None
    with _jwks_lock:
        if _jwks_client is None or _jwks_client_url != url:
            # cache_jwk_set reduces repeated fetches; lifespan is handled by PyJWT client.
            _jwks_client = jwt.PyJWKClient(url, cache_jwk_set=True, lifespan=300)
            _jwks_client_url = url
        return _jwks_client


def _jwks_url(settings) -> str:
    """Explicit SUPABASE_JWKS_URL, else derive from the Supabase project URL.

    Supabase publishes its (asymmetric ES256/RS256) verification keys at
    `<project>/auth/v1/.well-known/jwks.json`. Falling back to this when
    `SUPABASE_JWKS_URL` is unset avoids spurious 401s on otherwise-configured
    projects. Returns "" when Supabase is not configured at all.
    """
    explicit = (getattr(settings, "supabase_jwks_url", "") or "").strip()
    if explicit:
        return explicit
    base = (getattr(settings, "supabase_url", "") or "").strip().rstrip("/")
    if base:
        return f"{base}/auth/v1/.well-known/jwks.json"
    return ""


def _decode_with_jwks(token: str) -> dict[str, Any] | None:
    settings = get_settings()
    url = _jwks_url(settings)
    client = _get_jwks_client(url)
    if client is None:
        return None
    try:
        signing_key = client.get_signing_key_from_jwt(token)
        payload = jwt.decode(
            token,
            signing_key.key,
            algorithms=["RS256", "ES256", "HS256"],
            audience=getattr(settings, "supabase_jwt_audience", "authenticated")
            or "authenticated",
            options={"require": ["exp", "sub"]},
        )
    except Exception as exc:
        import logging

        logging.getLogger("app.auth").warning("supabase JWKS decode failed: %s", exc)
        return None
    return _validate_supabase_payload(payload)


def _decode_with_hs256_secret(token: str) -> dict[str, Any] | None:
    settings = get_settings()
    secret = (settings.supabase_jwt_secret or "").strip()
    if not secret:
        return None
    try:
        payload = jwt.decode(
            token,
            secret,
            algorithms=["HS256"],
            audience=settings.supabase_jwt_audience or "authenticated",
            options={"require": ["exp", "sub"]},
        )
    except jwt.PyJWTError:
        return None
    return _validate_supabase_payload(payload)


def _validate_supabase_payload(payload: Any) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        return None
    # Supabase access tokens typically include role/aud; keep checks permissive
    # but require authenticated user context.
    role = payload.get("role")
    if role is not None and role != "authenticated":
        return None
    return payload


def decode_supabase_access_token(token: str) -> dict[str, Any] | None:
    """Decode a Supabase access token if Supabase verification is configured.

    Tries JWKS first (when configured), then HS256 project JWT secret.
    Returns the verified payload or None when unconfigured/invalid.
    Never raises.
    """
    if not token or not isinstance(token, str):
        return None
    payload = _decode_with_jwks(token)
    if payload is not None:
        return payload
    return _decode_with_hs256_secret(token)


async def get_or_create_user_for_supabase_payload(
    db: AsyncSession, payload: dict[str, Any]
) -> User | None:
    """Resolve or provision a local user for a verified Supabase identity.

    We prefer using Supabase `sub` as the local user id (both UUID strings) to
    preserve stable ownership mapping. Never trusts client-supplied user ids;
    identity comes only from the verified token payload.
    """
    sub = payload.get("sub")
    if not isinstance(sub, str) or not sub.strip():
        return None
    user = await repositories.get_user(db, sub)
    if user is not None:
        return user if user.is_active else None

    email = payload.get("email")
    if not isinstance(email, str) or not email.strip():
        # Email may be absent depending on provider/token; use a stable synthetic
        # address for local uniqueness/compatibility.
        email = f"{sub}@supabase.local"
    email = email.strip().lower()

    existing_by_email = await repositories.get_user_by_email(db, email)
    if existing_by_email is not None:
        # If a local user already exists for this email, prefer reusing it to
        # avoid unique-email conflicts (e.g. pre-existing accounts or inactive
        # records). Do not create a duplicate row.
        return existing_by_email if existing_by_email.is_active else None

    # Registration lock: when disabled, first-login provisioning of NEW
    # local accounts is refused (existing accounts above still resolve).
    from app.config import get_settings

    if get_settings().registration_disabled:
        return None

    meta = payload.get("user_metadata")
    display_name = "Student"
    birth_date = None
    if isinstance(meta, dict):
        candidate = (
            meta.get("display_name") or meta.get("full_name") or meta.get("name")
        )
        if isinstance(candidate, str) and candidate.strip():
            display_name = candidate.strip()[:120]
        # 18+ gate for new accounts: email/password signup sends birth_date
        # in user_metadata (validated client-side too). Social logins carry
        # no DOB (grandfathered as null, matching pre-gate accounts);
        # under-18 DOBs are refused account creation here.
        raw_dob = meta.get("birth_date")
        if isinstance(raw_dob, str) and raw_dob.strip():
            try:
                from datetime import date as _date

                parsed_dob = _date.fromisoformat(raw_dob.strip()[:10])
            except ValueError:
                parsed_dob = None
            if parsed_dob is not None:
                today = _date.today()
                age = today.year - parsed_dob.year - (
                    (today.month, today.day) < (parsed_dob.month, parsed_dob.day)
                )
                if age < 18:
                    logger.warning("supabase signup refused: under-18 birth_date")
                    return None
                birth_date = parsed_dob

    # Local schema requires a password hash; generate an unusable random one.
    unusable_password = secrets.token_urlsafe(48)
    user = User(
        id=sub,
        email=email,
        password_hash=hash_password(unusable_password),
        display_name=display_name,
        default_level="high_school",
        default_duration_minutes=20,
        preferences={},
        is_active=True,
        birth_date=birth_date,
    )
    db.add(user)
    try:
        await db.flush()
    except IntegrityError:
        # Lost a concurrent create race (parallel requests for a brand-new
        # Supabase identity). Fall back to the winning row.
        await db.rollback()
        user = await repositories.get_user(db, sub)
        if user is not None:
            return user if user.is_active else None
        user = await repositories.get_user_by_email(db, email)
        return user if (user is not None and user.is_active) else None
    # Ensure companion learning profile exists, consistent with local registration.
    db.add(
        StudentLearningProfile(
            student_id=user.id,
            level="high_school",
            preferred_duration_minutes=20,
            subjects_studied=[],
            strengths=[],
            weaknesses=[],
        )
    )
    await db.flush()
    return user
