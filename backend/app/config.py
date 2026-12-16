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

    # --- Bachs subscriptions (Clasrum Unlimited) --------------------------
    # The only paid plan: $29.00/month USD card subscription granting
    # `subscription_period_minutes` of live tutoring per billing period
    # (900 min/month, flexible across days; displayed to users simply as
    # "Unlimited" — the monthly pool is enforced server-side and resets
    # on renewal).
    # Pay-as-you-go wallet top-ups/debits were removed; live sessions are
    # gated by subscription entitlement + today's remaining minutes (see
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
    # Speech-detection confidence for semantic_vad_ec, in [-1.0, 1.0]
    # (provider default 0.5; higher = less noise-sensitive). History:
    # 0.5 missed quiet student speech, -0.8 then -0.3 over-triggered on
    # small room noise and kept interrupting the tutor. 0.2 requires a
    # bit more evidence while close-up speech (mic AGC on) is still
    # detected reliably. Raise toward 0.5 for noisier rooms.
    qwen_vad_threshold: float = 0.2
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

    # --- Segment-based teaching engine ------------------------------------
    # "qwen_realtime" keeps the existing realtime tutor; "segment" runs the
    # Session Orchestrator (Qwen 3.7 Flash + Grok TTS + Whisper.cpp) on the same
    # authenticated lesson WebSocket. Default stays legacy until the segment
    # engine is enabled per environment.
    teaching_engine: str = "qwen_realtime"
    # Qwen 3.7 Flash is the primary teaching intelligence: roadmap + segment
    # generation, student-question answering and SVG illustration authoring.
    teaching_model: str = "qwen3.7-flash"
    teaching_base_url: str = "https://ws-o3v6mh0i8y9tqdfx.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"
    teaching_api_key: str = ""  # falls back to notes/qwen key
    teaching_timeout_seconds: float = 90.0
    teaching_max_retries: int = 2
    teaching_max_concurrency: int = 4
    # DRAW runs as an independent request; its own concurrency limit keeps one
    # slow illustration from starving teaching requests.
    drawing_max_concurrency: int = 2
    drawing_timeout_seconds: float = 120.0
    drawing_max_correction_attempts: int = 1
    drawing_cache_size: int = 64
    # Speculative segment generation (current + up to N future segments).
    teaching_speculative_segments: int = 0
    teaching_context_recent_segments: int = 4

    # --- Tutor speech (Grok TTS) ------------------------------------------
    speech_provider: str = "grok"
    grok_tts_api_key: str = ""
    grok_tts_base_url: str = "https://api.x.ai/v1"
    grok_tts_voice: str = "helios"
    grok_tts_timeout_seconds: float = 60.0
    grok_tts_sample_rate: int = 24000
    #: Prefer the provider-side streaming TTS WebSocket; falls back to REST.
    grok_tts_streaming: bool = True

    # --- Student speech transcription (self-hosted Whisper.cpp) ----------
    # Student audio is transcribed locally by a whisper.cpp process; it is
    # never sent to an external ASR provider. Requires the whisper.cpp
    # binary and a ggml model on the backend host (see docs/ENVIRONMENT.md).
    whisper_binary: str = "whisper-cli"
    whisper_model_path: str = "models/ggml-base.en.bin"
    whisper_language: str = "en"
    whisper_threads: int = 4
    whisper_timeout_seconds: float = 120.0
    whisper_max_concurrency: int = 1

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
    def effective_teaching_api_key(self) -> str:
        return self.teaching_api_key or self.effective_notes_api_key

    @property
    def qwen_configured(self) -> bool:
        return bool(self.qwen_api_key)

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
