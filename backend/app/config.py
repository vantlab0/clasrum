from __future__ import annotations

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
    app_name: str = "míngbai"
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

    # --- Bachs wallet top-ups (Option C: bank-transfer checkout) ----------
    # Payments stay off until both flags/keys are set on the server; with
    # wallet_payments_enabled=False lessons remain free exactly as before.
    wallet_payments_enabled: bool = False
    # Per-minute price charged to the wallet while a live tutorial session
    # runs (steady-lesson cost ~NGN 12.82/min at the Dec 2026 CBN rate;
    # NGN 35/min holds ~60% gross margin). Decimal string in NGN (Bachs
    # money convention), configurable per deployment. Lesson creation
    # itself is free; billing starts when the live session starts.
    live_tutorial_price_per_minute_ngn: str = "35.00"
    # US-market parallel price: USD cents per live minute, billed from the
    # wallet's USD pool (Bachs USD_CARD top-ups). $0.25/min default.
    live_tutorial_price_per_minute_usd_cents: int = 25
    # Deprecated alias kept for older deployments' env files; superseded by
    # live_tutorial_price_per_minute_ngn above.
    live_lesson_price_ngn: str = ""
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

    # --- Supabase (optional compatibility auth) ---------------------------
    # When configured, backend can accept Supabase-issued access tokens and
    # map them to local users for existing ownership/data flows.
    supabase_url: str = ""
    supabase_publishable_key: str = ""
    supabase_anon_key: str = ""
    supabase_secret_key: str = ""  # server-side only; never expose to clients
    supabase_jwt_secret: str = ""  # Project JWT secret (legacy HS256 verification)
    supabase_jwks_url: str = ""  # Preferred for asymmetric JWT verification
    supabase_jwt_audience: str = "authenticated"
    supabase_db_password: str = ""  # for admin/migration tooling; server-side only

    # --- Qwen Realtime ----------------------------------------------------
    qwen_api_key: str = ""
    qwen_realtime_url: str = "wss://ws-o3v6mh0i8y9tqdfx.ap-southeast-1.maas.aliyuncs.com/api-ws/v1/realtime"
    qwen_model: str = "qwen3.8-omni-flash-realtime"
    # Male tutor voice by default: "Andre" = magnetic, natural, steady male
    # voice in Alibaba's official Qwen3.8-Omni voice list (Aiden/Arda are
    # the other A-named male options; override via QWEN_VOICE env).
    qwen_voice: str = "Andre"
    qwen_input_sample_rate: int = 16000
    qwen_output_sample_rate: int = 24000
    # Semantic VAD EC is the default turn detection (Alibaba documents
    # semantic_vad_ec for the Qwen3.8-Omni-Flash-Realtime series: it detects
    # user speech more readily to interrupt the model than semantic_vad
    # while still filtering meaningless sounds): Qwen detects natural
    # student speech end and commits/responds itself, so a student can
    # barge in at any moment hands-free. The hub still owns the microphone
    # gate (mic.unlock / barge-in) and manual commit on release, so
    # push-to-talk remains the reliable fallback; set this to "manual" to
    # return to pure manual turn detection (turn_detection null). Keep this
    # default in sync with .env.example and the deploy templates.
    qwen_turn_detection: str = "semantic_vad_ec"
    # Silence before semantic VAD ends a turn. Alibaba documents
    # silence_duration_ms in [200, 6000] (default 800); 900ms preserves
    # natural mid-sentence pauses while keeping turn-taking responsive.
    # The adapter clamps the rendered value to the documented range.
    qwen_vad_silence_ms: int = 900
    # Backend-side timeout wrapping the full Qwen connect + session readiness.
    qwen_connect_timeout_seconds: float = 25.0
    # Qwen adapter handshake/session.updated readiness timeout.
    qwen_handshake_timeout_seconds: float = 20.0

    # --- Structured notes generation -------------------------------------
    notes_model: str = "qwen3.7-flash"
    notes_base_url: str = "https://ws-o3v6mh0i8y9tqdfx.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"
    notes_api_key: str = ""  # falls back to qwen_api_key
    notes_timeout_seconds: float = 120.0
    notes_max_transcript_chars: int = 60000

    # --- Board Director (intent -> structured board plan) ------------------
    board_director_model: str = "qwen3.7-flash"  # Flash-tier director for drawing plans
    board_director_base_url: str = "https://ws-o3v6mh0i8y9tqdfx.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"
    board_director_api_key: str = ""  # falls back to effective_notes_api_key / qwen_api_key
    board_director_timeout_seconds: float = 90.0

    # --- YouTube Data API (video discovery) -------------------------------
    # Optional. Without a key the endpoint returns an honest empty result
    # instead of raising AttributeError.
    youtube_api_key: str = ""

    # --- image retrieval (optional; Wikimedia Commons needs no key) -------
    unsplash_access_key: str = ""
    pexels_api_key: str = ""

    # --- file storage (MiniGPT attachments, uploads) ----------------------
    media_root: str = "data/uploads"

    # --- board / lesson behaviour -----------------------------------------
    board_snapshot_interval_events: int = 40
    board_snapshot_keep: int = 5
    transcript_batch_size: int = 20
    max_triggers_per_lesson: int = 50

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def effective_notes_api_key(self) -> str:
        return self.notes_api_key or self.qwen_api_key

    @property
    def effective_board_director_api_key(self) -> str:
        return self.board_director_api_key or self.effective_notes_api_key

    @property
    def qwen_configured(self) -> bool:
        return bool(self.qwen_api_key)

    @property
    def bachs_configured(self) -> bool:
        """True when both the API key and webhook secret are present."""
        return bool(self.bachs_api_key.strip() and self.bachs_webhook_secret.strip())

    @property
    def payments_ready(self) -> bool:
        """Wallet charging is live only when explicitly enabled AND configured."""
        return bool(self.wallet_payments_enabled and self.bachs_configured)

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
