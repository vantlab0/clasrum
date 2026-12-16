# Segment teaching migration report

Date: 2026-12-16 · Branch: `main` · Decision record:
`docs/adr/0001-segment-based-teaching.md`

## Outcome

The segment-based teaching architecture is implemented end-to-end in the
backend, wired onto the existing lesson WebSocket behind
`TEACHING_ENGINE=segment`, persisted in new additive tables, and consumed by the
existing Flutter client (event parsing, immediate SVG path unchanged,
operation acknowledgements, playback/interruption handling).

The legacy Qwen Realtime engine remains the default and is untouched, so the
migration is reversible with one environment variable and no schema rollback.

## Phase status

| phase | status | evidence |
|---|---|---|
| 1. Contracts + board engine | implemented | strict contracts, unified objects, hardened SVG validator, DRAW/WRITE services; 89 new backend tests |
| 2. Teaching intelligence | implemented | Qwen 3.7 Flash adapter, roadmap planner, segment generator, compact context, repair policy |
| 3. Session Orchestrator | implemented | cursor, queue, speculation invalidation, concurrent pipelines, completion policy, acks, snapshots |
| 4. Speech + interruptions | implemented | Grok TTS provider, ASR provider, immediate cancel, nested stack, resume from cursor |
| 5. Flutter integration | implemented | teaching event parsing, ack send, drawing indicators, playback flush; `flutter test` green for touched areas |
| 6. Persistence + hardening | implemented | 7 tables + Alembic `0011`, persistence module, REST state APIs, billing gate, provider usage |
| 7. Cleanup | deliberately deferred | legacy code retained behind the default flag until production verification |

## Files

### Added (backend)

- `app/teaching/`: `__init__.py`, `contracts.py`, `errors.py`, `events.py`,
  `providers.py`, `prompts.py`, `planner.py`, `segments.py`, `drawing.py`,
  `writing.py`, `session_board.py`, `orchestrator.py`, `speech.py`, `asr.py`,
  `persistence.py`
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
- `tests/test_teaching_speech_asr.py`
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
| New segment-teaching backend tests (92 tests across 11 files) | **92 passed** |
| Existing SVG/board tests (`test_svg_illustration`, `test_board_sync`, `test_drawing_protocol`) | 45 passed |
| Full backend suite | **667 passed, 14 failed** |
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
| ASR (`/audio/transcriptions`) | **Unavailable** - endpoint returns HTTP 404; the visible ASR models are `qwen-audio-3.0-asr-flash` (HTTP 403: key restrictions) and `qwen3-asr-flash-realtime` (realtime only); the configured `qwen3-asr-flash` is not listed |
| Grok TTS | **Not configured** - no `GROK_TTS_API_KEY` in the environment |

To complete live speech verification: enable Qwen ASR for the key (or set
`ASR_BASE_URL`/`ASR_MODEL` to an endpoint that exposes file transcription) and
add a `GROK_TTS_API_KEY`. The adapters need no code change for a compatible
endpoint.

## Outstanding problems

1. **Real provider verification.** Qwen teaching and drawing are verified live
   with the deployed key. Qwen ASR is not reachable at the configured endpoint
   (404; available ASR models are restricted/realtime-only) and Grok TTS has no
   key yet, so those two adapters remain mock-tested only. See "Live provider
   verification" above.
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
2. Configure `TEACHING_*`, `GROK_TTS_*`, `ASR_*` (see `docs/ENVIRONMENT.md`).
3. Keep `TEACHING_ENGINE=qwen_realtime` until a staging lesson passes.
4. Switch to `TEACHING_ENGINE=segment`; monitor `provider_usage_records`,
   `lesson_teaching_sessions` and `board.operation.failed` events.
5. Rollback: set `TEACHING_ENGINE=qwen_realtime` (no data migration needed).
