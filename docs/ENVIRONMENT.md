# Environment & Deployment

Everything MingBai needs at runtime: provider configuration, local setup,
testing, and production deployment.

## 1. Runtime requirements

* Python 3.11+ (developed on 3.12)
* Node-free Flutter 3.24+ toolchain for the app
* SQLite for development/tests, PostgreSQL 16 for production
* Network access to the xAI realtime API and the DashScope compatible endpoint

No whisper.cpp binary, TTS service or local ASR model is required any more.

## 2. Environment variables

Copy `.env.example` to `.env` (repo root or `backend/.env`). The backend reads
both, with real environment variables taking precedence.

### Core

| variable | default | meaning |
|---|---|---|
| `APP_NAME` | `míngbai` | display name |
| `ENVIRONMENT` | `development` | `development`, `test`, `production` |
| `DEBUG` | `true` | debug logging |
| `API_PREFIX` | `/api/v1` | REST prefix |
| `DATABASE_URL` | `sqlite+aiosqlite:///./dev.db` | SQLAlchemy async URL |
| `DB_ECHO` | `false` | SQL logging |
| `JWT_SECRET` | dev default | **must** be a strong ≥32-char secret in production |
| `JWT_EXPIRES_MINUTES` | `20160` | access-token lifetime |
| `CORS_ORIGINS` | `["*"]` | allowed origins |
| `REGISTRATION_DISABLED` | `false` | refuse new accounts when true |
| `MEDIA_ROOT` | `data/uploads` | attachment storage |
| `BOARD_SNAPSHOT_INTERVAL_EVENTS` | `40` | snapshot cadence |
| `BOARD_SNAPSHOT_KEEP` | `5` | snapshots retained per lesson |

### Grok Live Voice (tutor)

| variable | default | meaning |
|---|---|---|
| `GROK_LIVE_API_KEY` | — | **required for live lessons**; server-side only |
| `GROK_LIVE_BASE_URL` | `wss://api.x.ai/v1/realtime` | provider endpoint |
| `GROK_LIVE_MODEL` | `grok-voice-latest` | pin a versioned model in production if desired |
| `GROK_LIVE_VOICE` | `Zagan` | provider voice id |
| `GROK_LIVE_REASONING_EFFORT` | `high` | `high` or `none` |
| `GROK_LIVE_CONNECT_TIMEOUT_SECONDS` | `25` | socket open timeout |
| `GROK_LIVE_HANDSHAKE_TIMEOUT_SECONDS` | `20` | `session.updated` timeout |
| `GROK_LIVE_INPUT_SAMPLE_RATE` | `16000` | mic PCM16 rate |
| `GROK_LIVE_OUTPUT_SAMPLE_RATE` | `24000` | speech output rate |
| `GROK_LIVE_VAD_SILENCE_MS` | `800` | silence before a turn ends |
| `GROK_LIVE_VAD_THRESHOLD` | `0.5` | VAD activation threshold |
| `GROK_LIVE_MAX_RECONNECT_ATTEMPTS` | `3` | bounded provider reconnects |
| `GROK_LIVE_RESUMPTION` | `true` | reuse the provider conversation id |

The key is never compiled into Flutter and never sent to the client.

### Qwen 3.7 Flash (DRAW + notes)

| variable | default | meaning |
|---|---|---|
| `QWEN_API_KEY` | — | shared DashScope key (legacy name) |
| `QWEN_FLASH_API_KEY` | falls back to `QWEN_API_KEY` | preferred key name |
| `QWEN_FLASH_MODEL` | `qwen3.7-flash` | text model |
| `QWEN_FLASH_BASE_URL` | DashScope compatible endpoint | OpenAI-compatible base URL |
| `QWEN_FLASH_TIMEOUT_SECONDS` | `120` | per request |
| `QWEN_FLASH_MAX_RETRIES` | `2` | bounded retries |
| `QWEN_FLASH_MAX_CONCURRENCY` | `4` | concurrent requests |
| `DRAWING_MAX_CONCURRENCY` | `2` | independent DRAW requests |
| `DRAWING_TIMEOUT_SECONDS` | `120` | DRAW request timeout |
| `DRAWING_MAX_CORRECTION_ATTEMPTS` | `1` | exactly one controlled correction |
| `DRAWING_CACHE_SIZE` | `64` | illustration cache entries |
| `NOTES_MODEL` / `NOTES_BASE_URL` / `NOTES_API_KEY` | Qwen Flash | structured notes |

### Tutoring-time billing

| variable | default | meaning |
|---|---|---|
| `BILLING_ENFORCEMENT_ENABLED` | `false` | charge for live seconds even without a provider key |
| `BILLING_TICK_SECONDS` | `5` | server debit cadence |
| `BILLING_WARNING_THRESHOLDS_SECONDS` | `[600,300,60]` | remaining-time warnings |
| `BILLING_MIN_START_SECONDS` | `30` | minimum balance to start a session |
| `BILLING_TOPUP_EXPIRY_DAYS` | `90` | top-up validity |
| `BILLING_DEFAULT_REGION` / `BILLING_DEFAULT_CURRENCY` | `US` / `USD` | pricing fallback |
| `BILLING_ZERO_BALANCE_GRACE_SECONDS` | `10` | wind-down window |
| `BILLING_ORPHAN_TIMEOUT_SECONDS` | `120` | restart reconciliation |
| `ADMIN_EMAILS` | `[]` | JSON list allowed to use the admin billing API |
| `GROK_ESTIMATED_COST_PER_MINUTE_USD_CENTS` | `8` | fallback estimate only |
| `GROK_INPUT/OUTPUT_USD_CENTS_PER_MILLION_TOKENS` | `0` | token cost rates (0 = unavailable) |
| `QWEN_INPUT/OUTPUT_USD_CENTS_PER_MILLION_TOKENS` | `0` | token cost rates |
| `BILLING_INFRASTRUCTURE_COST_USD_CENTS` | `0` | monthly allocation for the contribution report |

### Paddle

`PADDLE_API_KEY`, `PADDLE_WEBHOOK_SECRET`, `PADDLE_ENVIRONMENT`
(`sandbox`/`production`), `PADDLE_CLIENT_TOKEN`. Map each price to its Paddle
price id in `billing_prices.provider_price_id` (provider `paddle`) through the
admin API. Webhook URL: `/api/v1/webhooks/paddle`.

### Google Play Billing

`GOOGLE_PLAY_PACKAGE_NAME` (default `com.clasrum.app`),
`GOOGLE_PLAY_SERVICE_ACCOUNT_JSON` (full JSON or a path; server-side only) and
`GOOGLE_PLAY_RTDN_SECRET`. Map Play product ids in
`billing_prices.provider_price_id` (provider `google_play`). RTDN push URL:
`/api/v1/webhooks/google-play?secret=<secret>`.

Full model, prices and migration notes: `docs/BILLING.md`.

### Supabase, Bachs, media

`SUPABASE_URL`, `SUPABASE_JWT_SECRET`, `SUPABASE_JWT_AUDIENCE`,
`SUPABASE_JWKS_URL`, `SUPABASE_SECRET_KEY` (server only); `BACHS_API_KEY`,
`BACHS_WEBHOOK_SECRET`, `BACHS_API_BASE_URL`, `SUBSCRIPTIONS_ENABLED`,
`SUBSCRIPTION_PRICE_USD_CENTS`, `SUBSCRIPTION_PERIOD_MINUTES`,
`BACHS_SUBSCRIPTION_PRODUCT_ID`; `YOUTUBE_API_KEY`, `UNSPLASH_ACCESS_KEY`,
`PEXELS_API_KEY`.

## 3. Local development

```bash
cd backend
python -m venv .venv
.venv/bin/pip install -r requirements.txt
cp ../.env.example ../.env     # fill JWT_SECRET, GROK_LIVE_API_KEY, QWEN_FLASH_API_KEY
.venv/bin/python -m uvicorn app.main:app --reload --port 8000
```

Tables are created automatically in development/test; Alembic owns production
schema.

```bash
cd app
flutter pub get
flutter run --dart-define=API_BASE_URL=http://10.0.2.2:8000
```

## 4. Testing

```bash
# Backend: SQLite, fake providers, no network
cd backend && .venv/bin/python -m pytest -q

# Flutter: static analysis + widget/unit tests
cd app && flutter analyze && flutter test
```

Useful focused suites:

```bash
cd backend && .venv/bin/python -m pytest -q tests/test_world_layout.py tests/test_board_tools.py tests/test_grok_adapter.py
cd app && flutter test test/board_world_continuous_test.dart test/board_viewport_controller_test.dart test/contract_parity_test.dart
```

Real provider validation (only with credentials):

```bash
cd backend && .venv/bin/python scripts/live_validation.py
```

The unit suites never call xAI or DashScope; they use fake WebSocket/HTTP
transports. A passing suite does **not** prove the live provider works.

## 5. Deployment

### Docker Compose

```bash
export POSTGRES_PASSWORD=... JWT_SECRET=... GROK_LIVE_API_KEY=... QWEN_FLASH_API_KEY=...
docker compose up --build -d
```

The `migrate` service runs `alembic upgrade head` before the backend starts.
The backend is exposed on `:8000`; put nginx/TLS in front of it.

### systemd + nginx (single VPS)

1. Install PostgreSQL and create the database/user.
2. Copy the repo to `/opt/clasrum` (or your path), create the venv and install
   `backend/requirements.txt`.
3. Write `/opt/clasrum/backend/.env` from `production.env.template` and
   `chmod 600` it. Set a strong `JWT_SECRET`, `GROK_LIVE_API_KEY`,
   `QWEN_FLASH_API_KEY` and `DATABASE_URL`.
4. Install `production.systemd.service` as `/etc/systemd/system/clasrum.service`,
   then `systemctl daemon-reload && systemctl enable --now clasrum`.
5. Install `production.nginx.conf`, adjust the domain and web root, reload nginx.
6. Build and upload the Flutter web bundle (below).

The backend must bind behind a reverse proxy; never expose the provider keys in
client builds.

### Flutter web (`/clasrum/`)

```bash
cd app
flutter build web --release --base-href /clasrum/ \
  --dart-define=API_BASE_URL=https://your-domain \
  --dart-define=SUPABASE_URL=... \
  --dart-define=SUPABASE_ANON_KEY=...
```

Upload `build/web/*` to the web root (`/var/www/clasrum-classroom/`) and reload
nginx. `scripts/build_web.sh` wraps this; `scripts/deploy.py` automates the
whole VPS flow (SSH, upload, Alembic, web build, systemd).

### Android APK

Android APKs are built **only by GitHub Actions** (`.github/workflows/android-release.yml`)
on GitHub-hosted runners. Do not build release APKs on the VPS or a local
development server. Download the signed artifact from the workflow run; see
`docs/CI_ANDROID.md` for signing secrets, artifact names and monitoring.

## 6. Database migrations

Alembic lives in `backend/alembic`. Apply with:

```bash
cd backend && .venv/bin/python -m alembic upgrade head
```

Historical migrations are never removed, including the segment-engine tables
from `0011`. The active Grok engine does not write those tables; they are kept
so existing production data is not deleted. Board documents are JSON, so the
world-coordinate change needs no schema migration: old documents are projected
at read time.

## 7. CI

`.github/workflows/backend.yml` runs ruff (E9), compileall, `alembic upgrade
head`, and pytest. `.github/workflows/flutter.yml` runs `flutter analyze lib`,
`flutter test` and builds the web bundle. Android APK releases are owned by
`.github/workflows/android-release.yml` (signed, GitHub-hosted runners only);
`.github/workflows/android-repair.yml` diagnoses and repairs failed Android
builds with a real coding agent. See `docs/CI_ANDROID.md` for secrets,
artifacts, monitoring and repair setup. `secret-scanning.yml` runs gitleaks on
every push/PR.
