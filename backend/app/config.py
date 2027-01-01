from __future__ import annotations

import os

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    """Runtime configuration, loaded from environment / backend/.env."""

    model_config = SettingsConfigDict(
        env_file=(str(REPO_DIR / ".env"), str(BACKEND_DIR / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- core -------------------------------------------------------------
    app_name: str = "MingBai"
    version: str = "0.1.0"
    environment: str = "development"  # development | test | production
    debug: bool = True
    api_prefix: str = "/api/v1"

    database_url: str = "sqlite+aiosqlite:///./dev.db"
    db_echo: bool = False

    # When true, NEW account creation is refused (local /auth/register and
    # Supabase first-login provisioning); existing accounts still log in.
    # Set by scripts/registration_lockdown.py via REGISTRATION_DISABLED env.
    registration_disabled: bool = False
    jwt_secret: str = "dev-only-change-me-please-0123456789abcdef"
    jwt_algorithm: str = "HS256"
    jwt_expires_minutes: int = 60 * 24 * 14

    cors_origins: list[str] = ["*"]

    # --- Bachs subscriptions (legacy plan, USD) --------------------------
    # Legacy plan: $29.00/month USD card subscription granting
    # `subscription_period_minutes` of live tutoring per billing period
    # (900 min/month, flexible across days). The monthly pool is enforced
    # server-side and resets on renewal. New memberships are sold through the
    # catalog (/billing) with explicit minute allowances.
    # Live sessions are gated by entitlement + remaining minutes (see
    # payments.live_billing). Subscriptions stay off until both the flag
    # and Bachs keys are set; with subscriptions_enabled=False lessons
    # remain free exactly as in development.
    subscriptions_enabled: bool = False
    subscription_price_usd_cents: int = 2900
    subscription_period_minutes: int = 900
    # Days of access kept after a failed renewal while Bachs retries
    # (retries at +1d/+3d/+5d, so ~9 days covers the recovery window).
    subscription_past_due_grace_days: int = 9
    # Existing Bachs recurring product id for the plan. Empty = lazily
    # create the $29/month USD product once via the API and persist its id
    # in the kv_configs table (idempotency-keyed, so no duplicates).
    bachs_subscription_product_id: str = ""
    # sk_sandbox_... / sk_live_... from the Bachs Developer Portal. The key
    # prefix selects the environment (sandbox-api vs api.bachs.io).
    bachs_api_key: str = ""
    # Webhook endpoint signing secret (Developer Portal -> Webhooks). This is
    # NOT the API key.
    bachs_webhook_secret: str = ""
    # Optional explicit base URL override (e.g. a proxy). Empty = derive
    # from the API-key prefix.
    bachs_api_base_url: str = ""
    # Optional hosted-checkout redirect targets (https URLs). Bachs appends
    # ?checkout_id=... to the success URL. Empty = omit (the app polls the
    # top-up status instead).
    bachs_checkout_success_url: str = ""
    bachs_checkout_cancel_url: str = ""



    # --- Qwen 3.7 Flash (text model; SVG illustration authoring) ----------
    # Qwen Flash is the only text model in the new architecture. Its primary
    # responsibility is DRAW: turning a natural-language illustration brief
    # into one sanitized educational SVG. It never controls board coordinates.
    qwen_flash_model: str = "qwen3.7-flash"
    qwen_flash_base_url: str = "https://ws-o3v6mh0i8y9tqdfx.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"
    qwen_flash_api_key: str = ""  # falls back to qwen_api_key
    # Shared DashScope key (legacy env name, still read as a fallback).
    qwen_api_key: str = ""
    qwen_flash_timeout_seconds: float = 120.0
    qwen_flash_max_retries: int = 2
    qwen_flash_max_concurrency: int = 4

    # --- Qwen Audio 3.1 Realtime (speech-to-speech tutor) -----------------
    # Backend-managed Alibaba Model Studio realtime WebSocket. The API key
    # never reaches Flutter; the app only talks to our own lesson WebSocket.
    qwen_realtime_api_key: str = ""
    qwen_realtime_base_url: str = ""
    qwen_realtime_model: str = "qwen-audio-3.1-realtime-flash"
    qwen_realtime_voice: str = "Eric_v3.1"
    qwen_realtime_connect_timeout_seconds: float = 25.0
    qwen_realtime_handshake_timeout_seconds: float = 20.0
    qwen_realtime_input_sample_rate: int = 16000
    qwen_realtime_output_sample_rate: int = 24000
    #: Turn detection mode: smart_turn_v2 (recommended), smart_turn, server_vad.
    qwen_realtime_turn_detection: str = "smart_turn_v2"
    #: Used when turn detection mode is server_vad.
    qwen_realtime_vad_silence_ms: int = 700
    qwen_realtime_vad_threshold: float = 0.35
    #: Provider reconnects attempted within one lesson before giving up.
    qwen_realtime_max_reconnect_attempts: int = 3

    # --- Legacy/production env aliases (backend/.env compatibility) --------
    # These names exist in deployed env files; keep them as aliases.
    qwen_base_url: str = ""
    qwen_realtime_url: str = ""
    qwen_model: str = ""
    qwen_voice: str = ""
    qwen_input_sample_rate: int = 0
    qwen_output_sample_rate: int = 0
    qwen_turn_detection: str = ""
    qwen_vad_silence_ms: int = 0

    # --- Grok Live Voice (legacy fallback) ---------------------------------
    # Kept for rollback/fallback. Qwen realtime is preferred when configured.
    grok_live_api_key: str = ""
    grok_live_base_url: str = "wss://api.x.ai/v1/realtime"
    grok_live_model: str = "grok-voice-latest"
    grok_live_voice: str = "Zagan"
    #: "high" gives the best teaching quality; "none" minimises latency.
    grok_live_reasoning_effort: str = "none"
    grok_live_connect_timeout_seconds: float = 25.0
    grok_live_handshake_timeout_seconds: float = 20.0
    grok_live_input_sample_rate: int = 16000
    grok_live_output_sample_rate: int = 24000
    #: Server-side VAD silence before Grok ends a student turn.
    grok_live_vad_silence_ms: int = 700
    #: Server-side VAD activation threshold (higher = less noise pickup).
    grok_live_vad_threshold: float = 0.35
    #: Provider reconnects attempted within one lesson before giving up.
    grok_live_max_reconnect_attempts: int = 3
    #: Keep a Grok conversation resumable across short socket drops.
    grok_live_resumption: bool = True


    # --- Structured notes generation -------------------------------------
    notes_model: str = "qwen3.7-flash"
    notes_base_url: str = "https://ws-o3v6mh0i8y9tqdfx.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"
    notes_api_key: str = ""  # falls back to qwen_api_key
    notes_timeout_seconds: float = 120.0
    notes_max_transcript_chars: int = 60000

    # --- DRAW (independent Qwen model request) ----------------------------
    drawing_model: str = "qwen3.7-plus"  # SVG diagram generation model
    # Its own concurrency limit keeps one slow illustration from starving
    # other model requests.
    drawing_max_concurrency: int = 2
    drawing_timeout_seconds: float = 120.0
    drawing_max_correction_attempts: int = 1
    drawing_cache_size: int = 64

    # --- Board vision (student drawing/writing understanding) -------------
    # Called ONLY when the student finishes a draw/write stroke and the client
    # sends a board snapshot. Never called for normal audio/text turns.
    board_vision_model: str = "qwen3-vl-plus"
    board_vision_base_url: str = ""  # falls back to qwen_flash_base_url
    board_vision_api_key: str = ""  # falls back to qwen_api_key
    board_vision_timeout_seconds: float = 45.0
    board_vision_max_tokens: int = 300

    # --- YouTube Data API (video discovery) -------------------------------
    # Optional. Without a key the endpoint returns an honest empty result
    # instead of raising AttributeError.

    # --- image retrieval (optional; Wikimedia Commons needs no key) -------
    unsplash_access_key: str = ""
    pexels_api_key: str = ""

    # --- file storage (MiniGPT attachments, uploads) ----------------------
    media_root: str = "data/uploads"

    # --- board / lesson behaviour -----------------------------------------
    board_snapshot_interval_events: int = 40
    board_snapshot_keep: int = 5

    # --- tutoring-time billing --------------------------------------------
    # Enforced when explicitly enabled or when a payment provider is live.
    # With no provider configured (local development), lessons stay free.
    billing_enforcement_enabled: bool = False
    #: Server tick cadence for seconds-based debits.
    billing_tick_seconds: int = 5
    #: Remaining-time warnings delivered to the client.
    billing_warning_thresholds_seconds: list[int] = [600, 300, 60]
    #: A session may not start with less than this much tutoring time.
    billing_min_start_seconds: int = 30
    #: Top-up credits expire after this many days (unless disputed).
    billing_topup_expiry_days: int = 90
    #: Country used when the client does not report one.
    billing_default_region: str = "US"
    billing_default_currency: str = "USD"
    #: Grace before a zero-balance lesson is wound down.
    billing_zero_balance_grace_seconds: int = 10
    #: Sessions without a tick for this long are reconciled as orphaned.
    billing_orphan_timeout_seconds: int = 120
    #: Estimated Grok cost used only when no provider usage is available.
    grok_estimated_cost_per_minute_usd_cents: int = 8
    #: Token rates for actual cost derivation (integer cents per million).
    grok_input_usd_cents_per_million_tokens: int = 0
    grok_output_usd_cents_per_million_tokens: int = 0
    qwen_input_usd_cents_per_million_tokens: int = 0
    qwen_output_usd_cents_per_million_tokens: int = 0
    #: Monthly infrastructure allocation for the admin contribution report.
    billing_infrastructure_cost_usd_cents: int = 0
    #: Emails allowed to read/write the admin billing surface.
    admin_emails: list[str] = []

    # --- Paystack (hosted checkout, USD international cards) --------------
    # Secret key is server-side only. The public key is only needed by client
    # inline integrations (not used here; hosted checkout only).
    paystack_secret_key: str = ""
    paystack_public_key: str = ""
    #: Optional separate webhook secret; Paystack signs webhooks with the
    #: secret key, so this falls back to paystack_secret_key when empty.
    paystack_webhook_secret: str = ""
    #: Optional callback URL appended to transaction initialization.
    paystack_callback_url: str = ""
    #: Default/expected currency for Paystack checkouts.
    paystack_currency_default: str = "USD"
    #: Minimum wallet top-up amount in whole USD.
    wallet_minimum_topup_usd: int = 13
    #: Trusted server-side top-up pricing (USD cents per hour of tutoring).
    wallet_topup_usd_cents_per_hour: int = 1300

    # --- Paddle (website checkout + recurring billing) --------------------
    paddle_api_key: str = ""
    paddle_webhook_secret: str = ""
    paddle_environment: str = "sandbox"  # sandbox | production
    paddle_client_token: str = ""

    # --- Google Play Billing ----------------------------------------------
    google_play_package_name: str = "com.clasrum.app"
    #: Service-account JSON (full document) or a path to it; server-side only.
    google_play_service_account_json: str = ""
    #: Shared secret expected on the RTDN push endpoint.
    google_play_rtdn_secret: str = ""

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def effective_qwen_flash_api_key(self) -> str:
        return self.qwen_flash_api_key or self.qwen_api_key

    @property
    def effective_notes_api_key(self) -> str:
        return self.notes_api_key or self.effective_qwen_flash_api_key

    @property
    def effective_qwen_realtime_api_key(self) -> str:
        return (self.qwen_realtime_api_key or self.qwen_api_key or "").strip()

    @property
    def effective_qwen_realtime_base_url(self) -> str:
        return (
            self.qwen_realtime_base_url
            or self.qwen_realtime_url
            or self.qwen_base_url
            or os.getenv("QWEN_REALTIME_URL", "")
            or os.getenv("QWEN_REALTIME_BASE_URL", "")
            or os.getenv("QWEN_BASE_URL", "")
        ).strip()

    @property
    def effective_qwen_realtime_model(self) -> str:
        return (
            self.qwen_realtime_model
            or self.qwen_model
            or os.getenv("QWEN_REALTIME_MODEL", "")
            or os.getenv("QWEN_MODEL", "")
            or "qwen-audio-3.1-realtime-flash"
        ).strip()

    @property
    def effective_qwen_realtime_voice(self) -> str:
        return (
            self.qwen_realtime_voice
            or self.qwen_voice
            or os.getenv("QWEN_REALTIME_VOICE", "")
            or os.getenv("QWEN_VOICE", "")
            or "Eric_v3.1"
        ).strip()

    @property
    def effective_qwen_realtime_turn_detection(self) -> str:
        return (
            self.qwen_realtime_turn_detection
            or self.qwen_turn_detection
            or os.getenv("QWEN_REALTIME_TURN_DETECTION", "")
            or os.getenv("QWEN_TURN_DETECTION", "")
            or "smart_turn_v2"
        ).strip()

    @property
    def effective_qwen_realtime_input_sample_rate(self) -> int:
        return int(self.qwen_realtime_input_sample_rate or self.qwen_input_sample_rate or 16000)

    @property
    def effective_qwen_realtime_output_sample_rate(self) -> int:
        return int(self.qwen_realtime_output_sample_rate or self.qwen_output_sample_rate or 24000)

    @property
    def effective_qwen_realtime_vad_silence_ms(self) -> int:
        return int(self.qwen_realtime_vad_silence_ms or self.qwen_vad_silence_ms or 700)

    @property
    def qwen_configured(self) -> bool:
        return bool(self.effective_qwen_flash_api_key)

    @property
    def qwen_realtime_configured(self) -> bool:
        return bool(self.effective_qwen_realtime_api_key and self.effective_qwen_realtime_base_url)

    @property
    def grok_configured(self) -> bool:
        return bool(self.grok_live_api_key.strip())

    @property
    def paddle_configured(self) -> bool:
        return bool(self.paddle_api_key.strip() and self.paddle_webhook_secret.strip())

    @property
    def google_play_configured(self) -> bool:
        return bool(
            self.google_play_package_name.strip()
            and self.google_play_service_account_json.strip()
        )

    @property
    def paystack_configured(self) -> bool:
        return bool(self.paystack_secret_key.strip())

    @property
    def effective_paystack_webhook_secret(self) -> str:
        secret = (self.paystack_webhook_secret or "").strip()
        return secret or (self.paystack_secret_key or "").strip()

    @property
    def billing_enforced(self) -> bool:
        """Whether live tutoring consumes paid time.

        Explicitly enabled, or a provider is live. With no provider (local
        development/tests) lessons stay free, matching the previous behaviour.
        """
        return bool(
            self.billing_enforcement_enabled
            or self.paddle_configured
            or self.google_play_configured
            or self.paystack_configured
            or self.payments_ready
        )

    @property
    def bachs_configured(self) -> bool:
        """True when both the API key and webhook secret are present."""
        return bool(self.bachs_api_key.strip() and self.bachs_webhook_secret.strip())

    @property
    def payments_ready(self) -> bool:
        """Subscriptions are live only when explicitly enabled AND configured."""
        return bool(self.subscriptions_enabled and self.bachs_configured)

    @property
    def effective_bachs_base_url(self) -> str:
        override = (self.bachs_api_base_url or "").strip().rstrip("/")
        if override:
            return override
        key = (self.bachs_api_key or "").strip()
        if key.startswith("sk_live_"):
            return "https://api.bachs.io"
        return "https://sandbox-api.bachs.io"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
