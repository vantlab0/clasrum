# Segment teaching migration report

Date: 2026-12-16 · Branch: `main` · Decision record:
`docs/adr/0001-segment-based-teaching.md`

## Outcome

The segment-based teaching architecture is implemented end-to-end in the
backend, wired onto the existing lesson WebSocket behind
`TEACHING_ENGINE=segment`, persisted in new additive tables, and consumed by the
existing Flutter client (event parsing, immediate SVG path unchanged,
operation acknowledgements, playback/interruption handling).

Student speech is transcribed by **self-hosted Whisper.cpp**; the external ASR
provider was removed. The legacy Qwen Realtime engine remains the default and
is untouched, so the migration is reversible with one environment variable and
no schema rollback.

## Phase status

| phase | status | evidence |
|---|---|---|
| 1. Contracts + board engine | implemented | strict contracts, unified objects, hardened SVG validator, DRAW/WRITE services; 89 new backend tests |
| 2. Teaching intelligence | implemented | Qwen 3.7 Flash adapter, roadmap planner, segment generator, compact context, repair policy |
| 3. Session Orchestrator | implemented | cursor, queue, speculation invalidation, concurrent pipelines, completion policy, acks, snapshots |
| 4. Speech + interruptions | implemented | Grok TTS provider, self-hosted Whisper.cpp transcription, immediate cancel, nested stack, resume from cursor |
| 5. Flutter integration | implemented | teaching event parsing, ack send, drawing indicators, playback flush; `flutter test` green for touched areas |
| 6. Persistence + hardening | implemented | 7 tables + Alembic `0011`, persistence module, REST state APIs, billing gate, provider usage |
| 7. Cleanup | deliberately deferred | legacy code retained behind the default flag until production verification |

## Files

### Added (backend)

- `app/teaching/`: `__init__.py`, `contracts.py`, `errors.py`, `events.py`,
  `providers.py`, `prompts.py`, `planner.py`, `segments.py`, `drawing.py`,
  `writing.py`, `session_board.py`, `orchestrator.py`, `speech.py`,
  `transcription.py`, `persistence.py`
- `app/board/objects.py`
- `app/api/teaching.py`
- `app/realtime/segment_session.py`
- `alembic/versions/0011_segment_teaching.py`

### Added (tests)

- `tests/test_teaching_contracts.py`
- `tests/test_teaching_events.py`
- `tests/test_teaching_planner_segments.py`
- `tests/test_svg_sanitizer_security.py`
- `tests/test_svg_drawing_service.py`
- `tests/test_grok_tts.py`
- `tests/test_whisper_transcription.py`
- `tests/test_session_orchestrator.py`
- `tests/test_board_segment_objects.py`
- `tests/test_teaching_api.py`
- `tests/test_segment_session.py`
- `tests/test_teaching_contract_fixtures.py`
- `app/test/teaching_events_client_test.dart`

### Modified

- `app/config.py` (engine selector + provider settings)
- `app/board/service.py` (`segment_ai` source accepted)
- `app/board/svg_sanitizer.py` (hardened validation)
- `app/db/constants.py` (`BoardEventSource.SEGMENT_AI`)
- `app/db/models.py` (7 teaching tables)
- `app/api/router.py` (teaching router)
- `app/realtime/router.py` (engine branch on the same endpoint)
- `app/realtime/hub.py` (`publish_board_snapshot` gap closed)
- `app/lib/services/realtime_client.dart`, `app/lib/features/live/live_screen.dart`
- `app/api/health.py` (`/healthz/whisper` readiness)
- `.env.example`, `production.env.template`

### Documentation

- `docs/ARCHITECTURE.md` (rewritten)
- `docs/CONTRACTS.md` §12 (new)
- `docs/adr/0001-segment-based-teaching.md`
- `docs/TEACHING_ENGINE.md`, `docs/SVG_DRAWING_SERVICE.md`,
  `docs/WRITE_SERVICE.md`, `docs/SPEECH_PIPELINE.md`,
  `docs/INTERRUPTIONS.md`, `docs/WEBSOCKET_EVENTS.md`,
  `docs/MIGRATION.md`, `docs/ENVIRONMENT.md`
- `docs/contracts/`: `lesson_segment.example.json`,
  `drawing_request.example.json`, `write_request.example.json`,
  `teaching_event.example.json`, `board_object.example.json`,
  `teaching_event_types.json`

## Tests executed

| suite | result |
|---|---|
| New segment-teaching backend tests (104 tests across 12 files) | **104 passed** |
| Existing SVG/board tests (`test_svg_illustration`, `test_board_sync`, `test_drawing_protocol`) | 45 passed |
| Full backend suite | **688 passed, 14 failed** |
| Flutter: `realtime_client`, `svg_illustration`, `board_reveal_coordinator` | 55 passed |
| Flutter: `teaching_events_client_test` | 3 passed |
| Flutter full suite | **376 passed, 2 failed** — `app_shell_sheet_navigation_test` and `home_menus_and_loader_test`, both untouched UI navigation tests outside the migrated code path |

The 14 backend failures were reproduced on a pristine `HEAD` worktree with the
same environment file; they are pre-existing (registration lockout, prompt/tool
drift, notes offline path) and unrelated to this migration.

## Live provider verification

Run against the deployed `backend/.env` credentials (only status/shape printed;
no secrets):

| provider | result |
|---|---|
| Qwen 3.7 Flash teaching (`qwen3.7-flash`, DashScope compatible endpoint) | **OK** - returned valid JSON (`{"ok":true,"subject":"physics"}`, 37 input / 11 output tokens) |
| Qwen 3.7 Flash drawing (independent request) | **OK** - returned a valid 14-element SVG, viewBox `0 0 800 500`, 1341 bytes, one attempt |
| Whisper.cpp (self-hosted, `ggml-base.en.bin`, `/opt/whisper.cpp`) | **OK** - the JFK speech sample was transcribed correctly from both 16 kHz and 48 kHz (resampled) PCM16: "And so my fellow Americans, ask not what your country can do for you, ask what you can do for your country." (~8.8 s / ~9.9 s for 11 s audio on 2 CPU cores) |
| Grok TTS | **Not authorized** - the key authenticates (`GET /models` 200) but `/audio/speech` returns HTTP 403 and the account lists no TTS model. See `docs/PHASE2_VALIDATION_REPORT.md` |

Whisper is operational on this backend host. Tutor audio remains blocked on
xAI TTS entitlement; the speech adapter is ready and mock-tested.

## Outstanding problems

1. **Provider verification.** Qwen teaching/drawing and self-hosted Whisper.cpp
   are verified live with the deployed credentials/host. Grok TTS authenticates
   but the team is not authorized for speech generation (HTTP 403), so its
   adapter remains mock-tested only. See "Live provider verification" above and
   `docs/PHASE2_VALIDATION_REPORT.md`.
2. **Anchor timing.** Without provider word timestamps the client uses the
   labelled deterministic fallback; it is never presented as exact alignment.
3. **Tables** render as aligned monospace text; no dedicated table widget yet.
4. **Board visibility/reorder** management events need a paired Flutter
   reducer change and are therefore not exposed.
5. **Legacy cleanup** (Phase 7) is intentionally deferred; the Qwen Realtime
   path remains the default until the segment engine is production-verified.
6. The Flutter UI keeps its current layout; roadmap/segment metadata is
   consumed but no new teaching screen was added.

## Deployment requirements

1. `cd backend && alembic upgrade head` (adds `0011_segment_teaching`).
2. Build whisper.cpp and place a ggml English model on the backend host
   (`docs/ENVIRONMENT.md` has the exact commands); set `WHISPER_BINARY`,
   `WHISPER_MODEL_PATH`, `WHISPER_THREADS`, `WHISPER_TIMEOUT_SECONDS`.
   Model binaries are never committed.
3. Verify readiness: `GET /healthz/whisper` must report `"ready": true`.
4. Configure `TEACHING_*` and `GROK_TTS_*` (see `docs/ENVIRONMENT.md`).
5. Keep `TEACHING_ENGINE=qwen_realtime` until a staging lesson passes.
6. Switch to `TEACHING_ENGINE=segment`; monitor `provider_usage_records`
   (including the `whisper_cpp` latency metrics), `lesson_teaching_sessions`
   and `board.operation.failed` events.
7. Rollback: set `TEACHING_ENGINE=qwen_realtime` (no data migration needed).
