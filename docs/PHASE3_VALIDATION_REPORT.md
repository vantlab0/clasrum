# Phase 3 production readiness report

Date: 2026-12-16 · Branch: `main` · Engine: segment-based teaching
(`TEACHING_ENGINE=segment`); legacy realtime engine remains the default.

No architecture was replaced. The work below closes the outstanding items from
`docs/PHASE2_VALIDATION_REPORT.md` and keeps Qwen 3.7 Flash teaching/drawing,
Grok TTS, local Whisper.cpp, the Session Orchestrator, interruptions,
persistence and Flutter playback intact.

## Summary

| task | status | verification |
|---|---|---|
| 1. Grok timestamp board sync | implemented | live provider timestamps + 2 real reveal manifests; unit/fallback/cancel tests |
| 2. Speculative generation | implemented + measured | reuse test passes; live run: 1 attempt, 0 hits, 8.9 s cost → disabled by default |
| 3. Structured tables | implemented | backend + Flutter model, reducer, widget, replay/persistence tests |
| 4. Visibility/reorder events | implemented | backend reducer/persistence + Flutter reducer/paint-order tests |
| 5. Device validation | automated coverage + matrix | **no Android/iOS device attached → not physically verified** |
| 6. Regression/performance/cost | executed | see final metrics |

## 1. Grok TTS timestamp-based board synchronization

Verified live against `POST /v1/tts` and the TTS WebSocket
(`with_timestamps=true`):

- Response metadata: `audio_timestamps.graph_chars` mirrors the input text;
  `graph_times` is a list of `[start, end]` seconds (the docs' `{start,end}`
  object form is also accepted). Timing frames arrive incrementally, each
  continuing where the previous stopped (e.g. 32 chars, then 56, then 65).
- `SpeechChunk` now carries `graph_chars`, `graph_times` and `audio_duration`.
- `SpeechCoordinator` merges them defensively into a per-utterance
  `SpeechTimeline`: continuation frames, repeated prefixes and substring
  updates are aligned by character position; malformed lengths,
  negative/non-monotonic times and unrelated runs are discarded and counted,
  never interpolated and presented as provider data.
- `text_alignment.find_phrase_span` maps anchor phrases to character spans with
  punctuation, unicode apostrophes, contraction expansion, spoken math symbols
  and monotonic resolution of repeated words.
- The orchestrator emits a standard `board.sync` manifest with
  `alignment_source: grok_tts_timestamps`,
  `synchronization_mode: provider_timestamps` and sample offsets derived from
  the real character times. The Flutter reveal coordinator and playback clock
  are unchanged.
- WRITE board events carry `sync.response_id = utt_<segment_id>` so the
  manifest can bind to the event.
- Missing/incomplete timings → no manifest, existing deterministic fallback.
- Interruption cancels speech and marks the runtime cancelled; the reveal path
  refuses to emit afterwards, and the client drops held events for the
  cancelled response.

Live evidence (final run): 2 manifests, both `provider_timestamps`, confidence
`high`; first anchor at word 134 with `reveal_sample=1051200`
(`segment_start_sample=1051200`, `segment_end_sample=1094640` at 24 kHz).

Tests: `tests/test_speech_timeline.py`, `tests/test_text_alignment.py`,
orchestrator manifest / no-timings fallback / interruption tests.

## 2. Speculative segment generation

- Investigation: the batch prompt produced zero speculative segments live;
  with speculation enabled, one idle-window attempt ran while board ops were
  pending, cost ~8.9 s of model time and produced **zero cache hits** (the
  lesson advanced first, so it was invalidated).
- Mechanism: speculation now runs only after the current speech has finished
  and only while required board operations are still pending. It can never
  delay current speech. A speculative segment is queued only if its context
  hash still matches and the lesson cursor has not passed it; duplicates and
  in-flight speculation are cancelled when a segment is needed.
- Metrics: attempts, generated, hits, invalidations, discards, speculation
  latency, generation latency, speculative input/output tokens; exposed in the
  session snapshot and `/lessons/{id}/teaching/state`.
- Decision: default `TEACHING_SPECULATIVE_SEGMENTS=0` because there is no
  measured benefit yet. Set it to 1–2 to measure again; the deterministic reuse
  test proves one generation serves two segments when the window is real.

## 3. Structured blackboard tables

- Backend: `TableData`/`TableColumn`/`TableRow`/`TableCell` contracts (text and
  LaTeX cells, spans, header, caption, width flex, alignment), a new
  `write_table` board event (layer 2), layout sizing from `row_count`/
  `column_count`, and `BlackboardWriteService` mapping. Legacy monospace table
  strings through `write_text` remain valid.
- Flutter: `BoardTableData` model, `write_table` event/payload, reducer create
  and update, native widget rendering (header styling, borders, padding,
  wrapping, flexible column widths, scale-down for wide tables) with LaTeX
  cells rendered by `flutter_math_fork`; hidden objects are not painted.
- Persistence/replay: it is a normal board event, so snapshots and incremental
  replay converge; `update_text` supports caption/size/rows/columns updates.
- Tests: `app/test/board_table_test.dart` (model, serialization, reducer,
  idempotent replay, snapshot roundtrip, widget text+LaTeX, legacy table) and
  backend contract/WRITE persistence tests.

## 4. Visibility and reorder events

- Backend: `set_visibility {visible}` and `reorder_element {z_index}` events
  (targeted, clamped −100…10000), reducer support, snapshot persistence, and
  `BlackboardWriteService.set_visibility/reorder_object` that refuse
  student-owned ink (ownership resolved from the creating event).
- Flutter: `BoardElement.visibility/zIndex`, reducer cases, paint order by
  level → z-index → insertion, `elementsForLayer` ordering, hidden elements
  excluded from painting, snapshot roundtrip, idempotent duplicate handling and
  sequence-sorted replay.
- Tests: backend persistence/ownership; `app/test/board_visibility_reorder_test.dart`.

## 5. Physical device and real-time classroom validation

`flutter devices` reports only a Linux desktop target: **no Android or iOS
device/emulator was available.** Physical-device verification is therefore
NOT claimed.

Automated coverage added/confirmed:
- platform audio channel contract (`setup` sample rate/channels, feed threshold,
  PCM16 feed bytes, release on stop/release);
- playback drain, chunk ordering, buffering, interruption, queue flushing,
  consecutive interruptions and stale-response rejection;
- playback clock pause/resume and per-response windows;
- SVG, LaTeX and structured-table widget rendering;
- long board content, scrolling and page overflow;
- slow local transcription keeps the tutor silent while remaining resumable;
- simultaneous speech and board operations, reconnect/recovery.

Manual test matrix: `docs/DEVICE_TEST_MATRIX.md` (Android and iOS checklists,
device matrix template, platform risks). Nothing there is marked as passed.

## 6. Regression, performance and cost

### Final verification

| check | result |
|---|---|
| Full backend suite | **727 passed, 14 failed** (the same 14 pre-existing failures reproduced at `HEAD` before this work: registration lockout, prompt/tool drift, notes offline path) |
| New segment-teaching backend tests (14 files) | **143 passed** |
| Full Flutter suite | **387 passed, 2 failed** (`app_shell_sheet_navigation_test`, `home_menus_and_loader_test`; untouched UI navigation tests) |
| Targeted Flutter tests for changed areas | all passed (table, visibility/reorder, teaching events, PCM lifecycle, reveal, SVG, LaTeX) |
| `flutter analyze lib test` | **no errors** (warnings/infos are pre-existing style issues) |
| Alembic | `upgrade head` on a fresh SQLite DB → `0011_segment_teaching (head)` |

### Live measurements

Live provider measurements (final run, 72.09 s):

| measurement | value |
|---|---|
| Qwen teaching tokens / requests | 2 519 in / 2 355 out / 3 requests |
| Qwen drawing tokens / requests | 447 in / 2 141 out / 1 request |
| Grok TTS audio delivered | 69 chunks / 113.57 s of audio |
| Whisper transcription | 11.0 s audio, 8 784 ms average latency |
| First-audio latency | 1 314 ms |
| Speech generation latency (3 segments) | 13 125 ms |
| SVG drawing latency | 22 041 ms |
| Segment generation latency | 19 231 ms |
| Backend peak RSS | 97 MB |
| Backend CPU (self) | 1.65 s |
| Whisper child CPU | 15.43 s |
| Speculation | 0 attempts (disabled by default); enabled run: 1 attempt, 0 hits, 8.9 s |
| Lesson duration | 72.09 s |

### Before / after

| metric | Phase 2 | Phase 3 |
|---|---|---|
| Whisper latency (11 s audio) | 9 796 ms | 8 784 ms |
| Qwen teaching requests | 3 | 3 |
| Qwen drawing requests | 2 | 1 |
| Grok TTS | 3 chunks observed (verification only) | 69 chunks / 113.57 s delivered |
| Speculation | 0 generated | mechanism measured; off by default |
| Structured tables | monospace text | native table widget |
| Visibility/reorder | backend only | paired Flutter reducer |
| Board reveal alignment | deterministic fallback | provider timestamps when available |

Lesson content differs between runs, so token counts are not a controlled A/B;
the speculation comparison is the only direct before/after (enabled: 8.9 s cost,
0 hits → disabled).

Cost observations: DRAW dominates output tokens; teaching context stays small
(~800 input tokens per request). Speculation was disabled after measuring no
hits. Whisper is CPU-bound on 2 cores (~0.9× realtime); `tiny.en` or more
threads would cut latency. Board-sync drift is measured on the client by the
existing playback-clock tests rather than on the backend.

## 7. Deployment instructions

1. `cd backend && alembic upgrade head` (head remains `0011_segment_teaching`;
   no new schema was required for tables/visibility).
2. Ensure whisper.cpp and an English ggml model are on the host; verify
   `GET /healthz/whisper` → `"ready": true`.
3. Configure Grok TTS: `GROK_TTS_API_KEY`, `GROK_TTS_VOICE=helios`,
   `GROK_TTS_STREAMING=true`.
4. Keep `TEACHING_ENGINE=qwen_realtime` until staging passes; then set
   `segment`. Keep `TEACHING_SPECULATIVE_SEGMENTS=0` unless a measured hit rate
   justifies it.
5. Compose deploys receive the variables and the read-only whisper mount;
   systemd reads `backend/.env` and uses `MemoryMax=1G`.
6. Rollback: `TEACHING_ENGINE=qwen_realtime` (no schema change).

## 8. Unresolved limitations

- No physical Android/iOS verification.
- Grok timings arrive late in the utterance stream; manifests can be sent after
  playback has already passed an anchor, in which case the client reveals
  immediately rather than prematurely. No fake timing is used.
- LaTeX reveal is per board object, not per sub-expression.
- Speculation has no measured benefit yet (default off).
- Tables render as a scaled native widget; very wide tables scale down.
- Board visibility/reorder are management-only (not exposed to the teaching
  model), by design.
- Whisper latency on 2 CPU cores is ~9 s for an 11 s turn.

## 9. Commits

- `aafadb6` feat(teaching): timestamp-aligned reveals, measured speculation, structured board content
- `ba93e49` test(validation): cover timestamps, speculation, tables, visibility and live metrics
- `77e4ce2` feat(flutter): native table rendering plus visibility/reorder board reducer
- the documentation commit containing this report follows them on `main`
