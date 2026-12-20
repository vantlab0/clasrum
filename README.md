# Clasrum

A native AI classroom: the student speaks with a tutor that **teaches out loud
while writing on an infinite horizontal blackboard**.

* **Grok Live Voice** is the speech-to-speech tutor.
* **Qwen 3.7 Flash** authors educational SVG illustrations for DRAW.
* **Flutter** owns the native board, gestures, camera, microphone and playback.
* **FastAPI** is the gateway, tool executor and layout/persistence authority.
* **PostgreSQL** stores lessons, board events, snapshots, transcripts and notes.

There is one teaching architecture and one board model: a continuous horizontal
world with a fixed vertical height. No Excalidraw, no embedded WebView
whiteboard, no separately hosted board, no page navigation and no vertical board
scrolling.

## Repository layout

| path | contents |
|---|---|
| `backend/` | FastAPI service, Grok Live Voice gateway, Qwen Flash drawing service, world layout engine, Alembic, pytest |
| `app/` | Flutter application: 3-tab shell, live classroom, native blackboard engine |
| `docs/CONTRACTS.md` | **authoritative** wire contracts (board events, tools, REST, WS, DB ownership) |
| `docs/ARCHITECTURE.md` | component/data-flow design, world model, voice lifecycle, reliability |
| `docs/ENVIRONMENT.md` | provider configuration, deployment and testing |
| `docs/BILLING.md` | tutoring-time wallet, ledger, engine, packages, providers and admin reporting |
| `docs/contracts/event_types.json` | machine-readable contract fixture used by both test suites |
| `docker-compose.yml` | PostgreSQL + backend container |

## Quickstart — backend

Python 3.11+ (developed on 3.12).

```bash
cd backend
python -m venv .venv
.venv/bin/pip install -r requirements.txt
cp ../.env.example ../.env    # set JWT_SECRET, GROK_LIVE_API_KEY, QWEN_API_KEY
.venv/bin/python -m uvicorn app.main:app --reload --port 8000
```

* `http://127.0.0.1:8000/healthz` → `{ "status": "ok", ... }`
* Interactive docs: `http://127.0.0.1:8000/docs`
* Development defaults to SQLite (`./dev.db`); no Postgres needed.
* A live lesson needs `GROK_LIVE_API_KEY`; DRAW needs a DashScope key
  (`QWEN_FLASH_API_KEY` or `QWEN_API_KEY`). There is no offline tutor fallback.

Production: `docker compose up --build` (PostgreSQL 16 + backend with durable
LangGraph persistence).

## Quickstart — Flutter app

Flutter 3.24+ with an Android/iOS emulator or a browser.

```bash
cd app
flutter pub get
flutter run --dart-define=API_BASE_URL=http://10.0.2.2:8000   # Android emulator
# iOS simulator / desktop: --dart-define=API_BASE_URL=http://127.0.0.1:8000
```

`10.0.2.2` is the host machine as seen from the Android emulator; on a physical
device use your machine's LAN IP and bind the backend to `0.0.0.0`.

## How a lesson works

1. **Home** → student types a topic, picks level + duration → `POST /api/v1/lessons`.
2. The backend creates the lesson, initialises the LangGraph lesson state and
   builds a concept plan.
3. Flutter opens `/api/v1/ws/lessons/{id}`. The backend authenticates the
   student, takes the lesson lease and opens **Grok Live Voice** with the tutor
   instructions and exactly two tools: `write_to_board` and `draw_on_board`.
4. The student speaks naturally. Grok answers in real time (speech-to-speech,
   server VAD, barge-in). When it teaches, it calls WRITE; the backend validates,
   measures, places the content in the world and persists one board event per
   block. When a picture helps, it calls DRAW; Qwen Flash authors the SVG, the
   backend sanitizes it, reserves a region and persists one `svg_illustration`.
5. Flutter applies board events in sequence order and paints natively. The
   horizontal camera follows new content; dragging right revisits earlier
   material without interrupting the tutor.
6. **End lesson** → transcript is already persisted; the app can generate
   structured notes with consent. **Notes** lists sessions and notes;
   **Profile** holds settings, subscription and data deletion.

## Tutoring time & pricing

Clasrum sells tutoring **time**, not app access. Balances are held in seconds in
two separate wallets: membership allowance and prepaid credits (subscription
allowance is spent first). Prices live in the backend catalog and are
admin-editable; the displayed currency is always the charged currency.

| product | USD |
|---|---|
| Single hour | $12.99 |
| 3 hours | $35.99 |
| 5 hours | $54.99 |
| 10 hours | $99.99 |
| Student membership (120 min/mo) | $19.99 |
| Pro membership (240 min/mo) | $39.99 |
| Premium membership (540 min/mo) | $79.99 |
| Top-up 30 / 60 / 120 min | $4.99 / $9.99 / $17.99 |

UK and Eurozone prices are configured for the hourly pack and all memberships.
Top-ups expire after 90 days unless a refund/chargeback is unresolved. See
`docs/BILLING.md` for the ledger, engine, provider and migration details.



## The board

One continuous surface:

* `x ≥ 0` grows without bound to the right (board-height units),
* `y` is fixed to the board height (`0..1`),
* the camera moves horizontally only,
* content flows down a reading column and opens a new region to the right when
  the column is full,
* illustrations can sit beside the text they explain,
* related and unrelated elements never overlap (backend reservation +
  commit-time guard),
* old page-based lessons are projected deterministically into the same world
  at read time, so no history is lost.

## Providers

| role | provider | config |
|---|---|---|
| Tutor voice (speech-to-speech) | xAI Grok Live Voice | `GROK_LIVE_API_KEY`, `GROK_LIVE_MODEL`, `GROK_LIVE_VOICE` |
| SVG illustration (DRAW) | Qwen 3.7 Flash | `QWEN_FLASH_API_KEY` / `QWEN_API_KEY`, `QWEN_FLASH_MODEL`, `QWEN_FLASH_BASE_URL` |
| Notes / flashcards / quiz | Qwen 3.7 Flash | `NOTES_MODEL`, `NOTES_BASE_URL`, `NOTES_API_KEY` |

The xAI key never leaves the backend. Flutter only talks to our WebSocket.

## Tests

```bash
# backend (SQLite, no external services)
cd backend && .venv/bin/python -m pytest -q

# Flutter logic + widgets
cd app && flutter analyze && flutter test
```

Contract parity is enforced by `backend/tests/test_contract_parity.py` and
`app/test/contract_parity_test.dart`, both reading
`docs/contracts/event_types.json`.

Real Grok/Qwen API calls are only exercised when credentials are configured
(`backend/scripts/live_validation.py`); the unit suites use fake transports.

## Deploying the Flutter web app (`/clasrum/`)

The web build is served from `https://realtime.avelut.xyz/clasrum/`, so always
build with `--base-href /clasrum/`:

```bash
scripts/build_web.sh            # flutter build web --release --base-href /clasrum/
```

Verify `build/web/index.html` contains `<base href="/clasrum/">`, upload
`build/web/*` to the web root and reload nginx. `scripts/deploy.py` does this
automatically. See `docs/ENVIRONMENT.md` for the full deployment procedure.

## Security

* Every lesson/transcript/note/board/memory record is scoped to the
  authenticated student; ownership is verified server-side on every access.
* Tool arguments are schema-validated; no eval/SQL/filesystem/shell/network
  tool is exposed to the model.
* SVG is sanitized with an allow-list before persistence and rendering.
* Provider keys stay in the backend; clients only get lesson-scoped JWTs.
* `DELETE /api/v1/me/data` removes the student's lessons, transcripts, board
  history, notes and learning memory.
