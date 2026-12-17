# Migration plan and status

Target: replace the Qwen Realtime teaching methodology with the segment-based
architecture without rebuilding the app or deleting working infrastructure.
Decision record: `docs/adr/0001-segment-based-teaching.md`.

## Rollout

1. Deploy the additive schema (`alembic upgrade head` → `0011_segment_teaching`).
2. Configure providers (see `docs/ENVIRONMENT.md`).
3. Set `TEACHING_ENGINE=segment` in one environment and run a real lesson;
   the legacy engine remains the default elsewhere.
4. Keep `TEACHING_ENGINE=qwen_realtime` as the immediate rollback (no schema
   downgrade needed: the new tables are unused by the legacy engine).
5. Only after production verification, decide whether to remove the legacy
   hub.

## File-by-file work

### Phase 1 — contracts and board engine

| file | change |
|---|---|
| `backend/app/teaching/contracts.py` | new: LessonSegment, roadmap, DRAW/WRITE, cursor, interruption, drawing request/result |
| `backend/app/board/objects.py` | new: unified board object model + management operations |
| `backend/app/board/svg_sanitizer.py` | hardened: allow-lists, attribute/colour/url/CSS checks, DTD rejection, dimension/path/text/element bounds, `validate_svg` metadata |
| `backend/app/teaching/drawing.py` | new: independent SVG Drawing Service, region allocation, cache, one correction |
| `backend/app/teaching/writing.py` | new: structured WRITE → native board events, page transitions, SVG object commit, AI-only management |
| `backend/app/board/service.py` | `segment_ai` board event source accepted |
| `backend/app/db/constants.py` | `BoardEventSource.SEGMENT_AI` |

### Phase 2 — teaching intelligence

| file | change |
|---|---|
| `backend/app/teaching/providers.py` | new: provider protocol, Qwen 3.7 Flash chat-completions adapter with retries/concurrency/json extraction, mock |
| `backend/app/teaching/prompts.py` | new: compact teaching/roadmap/answer/drawing prompts + schemas |
| `backend/app/teaching/planner.py` | new: roadmap generation/normalization/repair |
| `backend/app/teaching/segments.py` | new: segment generation, id remapping, speculation tagging, repair, speculative dropping |
| `backend/app/config.py` | teaching/drawing/speech/Whisper settings |

### Phase 3 — Session Orchestrator

| file | change |
|---|---|
| `backend/app/teaching/events.py` | new: envelope, per-lesson sequencer, event factory, publishers |
| `backend/app/teaching/orchestrator.py` | new: phase machine, cursor, segment queue, concurrent pipelines, completion policy, ack, pause/close, snapshots/recovery |
| `backend/app/teaching/session_board.py` | new: BoardExecutor bridge + backend-owned placement |

### Phase 4 — speech and interruptions

| file | change |
|---|---|
| `backend/app/teaching/speech.py` | new: SpeechProvider, Grok TTS streaming adapter, dedupe/cancellation coordinator, mock |
| `backend/app/teaching/transcription.py` | new: `SpeechTranscriber` interface + self-hosted Whisper.cpp process adapter, PCM16→16 kHz resampling, WAV wrapper, local metrics |
| `backend/app/teaching/orchestrator.py` | immediate cancel, interruption stack, nested answer generations, resume from cursor |

### Phase 5 — Flutter integration

| file | change |
|---|---|
| `app/lib/services/realtime_client.dart` | teaching event parsing/getters, `board.operation.ack`, `teaching.pause/resume` |
| `app/lib/features/live/live_screen.dart` | teaching event handling (playback flush, drawing indicators), board operation acknowledgement after queueing |
| `app/test/teaching_events_client_test.dart` | new client contract tests |

Existing SVG rendering (`flutter_svg`), LaTeX (`flutter_math_fork`), audio
playback, board reducer and reconnect/backfill remain unchanged.

### Phase 6 — persistence and hardening

| file | change |
|---|---|
| `backend/app/db/models.py` | 7 new lesson-scoped tables |
| `backend/alembic/versions/0011_segment_teaching.py` | additive migration |
| `backend/app/teaching/persistence.py` | new: save/load roadmap, segment, op, speech, frames, session, usage |
| `backend/app/api/teaching.py` | new read APIs: state, segments, usage, session |
| `backend/app/api/router.py` | mount teaching router |
| `backend/app/realtime/segment_session.py` | new: segment engine on the existing lesson socket, billing gate, local Whisper turns, acks, persistence |
| `backend/app/realtime/router.py` | `TEACHING_ENGINE=segment` branch on the same endpoint |

### Phase 7 — cleanup

Legacy Qwen Realtime teaching logic, the primitive drawing registry and the
LangGraph teaching path are **retained behind the default flag** until the
segment engine is verified in production. Nothing was deleted in this
migration. The new engine exposes only DRAW and WRITE to its teaching model.

## Follow-up migration: self-hosted Whisper.cpp (2026-12-16)

The external OpenAI-compatible ASR adapter was removed from the segment engine.

| file | change |
|---|---|
| `backend/app/teaching/asr.py` | **deleted** (external ASR protocol/adapter/mock) |
| `backend/app/teaching/transcription.py` | **new**: `SpeechTranscriber` interface, `WhisperCppTranscriber`, PCM16→16 kHz linear resampling, WAV wrapping, timeout/process handling, local metrics |
| `backend/app/teaching/errors.py` | ASR errors replaced by `TranscriptionError` / `TranscriptionTimeout` / `TranscriptionUnavailable` |
| `backend/app/teaching/orchestrator.py` | dependency `asr` → `transcriber`; uses `TranscriptionRequest` |
| `backend/app/realtime/segment_session.py` | builds the local transcriber and persists `whisper_cpp` metrics |
| `backend/app/config.py` | `ASR_*` settings removed; `WHISPER_*` added |
| `backend/app/api/health.py` | `/healthz/whisper` readiness (binary + model present) |
| `.env.example`, `production.env.template`, docs | Whisper installation/runtime configuration |

No microphone capture, interruption, Qwen answering, Grok TTS, board or
orchestration logic was changed.

## Follow-up migration: continuous board world (2026-12-17)

The page-based board became one continuous horizontal canvas. The change is
additive: no database column was added or removed and every existing event,
element id and sequence number is preserved.

| file | change |
|---|---|
| `backend/app/board/layout.py` | two-lane placement (`TEXT_LANE`/`VISUAL_LANE`), per-lane flow cursors, world origin helpers (`world_origins`, `world_right_edge`, `world_origin_for_new_workspace`) |
| `backend/app/board/service.py` | document keeps `world.origins` alongside legacy `active_page`/`pages`; page-transition events persist `world_origin_x`; elements from earlier workspaces stay updatable |
| `backend/app/teaching/writing.py` | text lane width 0.48; workspace allocation carries `world_origin_x` |
| `backend/app/board/registry.py` | visual/text overflow allocation carries `world_origin_x` |
| `backend/app/realtime/hub.py` | page-transition allocator persists `world_origin_x` |
| `app/lib/blackboard/model/board_world.dart` | **new**: continuous world layout, packed legacy migration, lane classification |
| `app/lib/blackboard/model/board_document.dart` | world origins serialized/restored; canvas composition uses world coordinates; spatial index |
| `app/lib/blackboard/model/board_spatial_index.dart` | **new**: uniform-grid visible-region index |
| `app/lib/blackboard/runtime/board_viewport_controller.dart` | world-extent clamping and right-aligned latest-content follow |
| `app/lib/features/live/live_screen.dart` | page HUD/slide/transition requests removed; continuous pan/zoom/follow; landscape-first |
| `app/lib/features/live/device_orientation.dart` | **new**: landscape policy + rotate-device screen |
| `app/lib/features/live/orientation_lock_web.dart` | **new**: Screen Orientation API (fullscreen) with graceful fallback |
| `app/lib/features/live/lesson_board_screen.dart` | saved lessons render the whole world, pannable |
| `app/android/app/src/main/AndroidManifest.xml` | `screenOrientation="fullUser"` (runtime landscape lock while teaching) |

Compatibility: legacy clients still read `active_page`/`pages` and receive the
same `clear`+`page_transition` event; they simply see one workspace at a time.
New clients compose every workspace using persisted origins, or packed origins
derived from content for lessons written before this migration. No snapshot
format version bump was needed because `world` is optional and unknown keys are
preserved in the JSON document.

## Known limitations / follow-up

- Qwen teaching + drawing, Whisper.cpp and Grok TTS were verified live.
  Physical Flutter devices were not available; see
  `docs/PHASE2_VALIDATION_REPORT.md`.
- Tables render as aligned monospace text (no dedicated table widget yet).
- Board `set_visibility` / `reorder_object` management events need a paired
  Flutter reducer change; they are not exposed yet.
- The Flutter UI intentionally keeps its current layout; roadmap/segment text is
  consumed but not displayed in new screens.
- Anchor reveal without provider word timestamps uses the labelled
  deterministic fallback.
