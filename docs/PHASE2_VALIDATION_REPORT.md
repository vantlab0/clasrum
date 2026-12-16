# Phase 2 validation report: live speech integration and production readiness

Date: 2026-12-16 · Branch: `main` · Engine: segment-based teaching
(`TEACHING_ENGINE=segment`), legacy realtime engine retained as default.

> Superseded for the remaining items by `docs/PHASE3_VALIDATION_REPORT.md`
> (Grok timestamps, structured tables, visibility/reorder, speculation
> measurement, device matrix). This report records the Phase 2 state.

Reproduce the live run from `backend/` with:

```bash
.venv/bin/python scripts/live_validation.py
```

## 1. Verified live functionality

Real requests against the configured providers (no mocks for these):

| check | result |
|---|---|
| Qwen 3.7 Flash roadmap generation | **OK** - 4 sections returned |
| Qwen 3.7 Flash LessonSegment generation | **OK** - segment with `write, write, draw` operations |
| Qwen 3.7 Flash independent DRAW request | **OK** - 2 validated SVG illustrations, non-overlapping regions |
| Backend-owned DRAW placement | **OK** - 2 regions, 0 overlaps |
| Whisper.cpp health (binary + `ggml-base.en.bin`) | **OK** - `ready: true` |
| Whisper.cpp student transcription | **OK** - 11 s JFK speech → correct English transcript |
| Whisper.cpp resampling | **OK** - correct transcript from both 16 kHz and 48 kHz PCM16 |
| Grok TTS authentication | **OK** - `GET /v1/models` and `POST /v1/tts` both 200 |
| Grok TTS generation | **OK** - streaming TTS WebSocket produced 3 ordered PCM16 chunks (76 320 bytes) |
| Grok TTS → Whisper roundtrip | **OK** - generated speech transcribed back correctly ("Hello from Classroom. Newton's second law…") |
| Orchestrator full path | **OK** - segment → WRITE/DRAW → interruption → Qwen answer → resume → lesson completed |
| Interruption with real audio | **OK** - frame depth 1, playback cancelled, real transcript reached Qwen |

Note: the earlier HTTP 403 came from calling the OpenAI-style
`/audio/speech` path. The documented xAI surface is `POST /v1/tts` (and the
streaming TTS WebSocket on the same path); the adapter now uses it.

Final live run (64.18 s total):

| metric | value |
|---|---|
| Qwen teaching | 2 436 input / 2 632 output tokens, 3 requests, 0 failures |
| Qwen drawing | 850 input / 4 339 output tokens, 2 requests, 0 failures |
| Grok TTS | 3 ordered chunks, 76 320 bytes PCM16, provider `grok_tts` |
| Whisper.cpp | 1 request, 11.0 s audio, 0 failures, 9 796 ms latency (2 CPU threads) |
| Generation metrics | 3 segment requests, 3 segments generated, 0 speculative generated, 0 validation failures |
| Board | 3 native writes, 2 SVG illustrations |

## 2. Mock-tested functionality

Deterministic tests (no provider calls) cover:

- Grok TTS REST and WebSocket request shapes, PCM chunking/ordering,
  duplicate-chunk prevention, cancellation closing the stream, provider error
  events, and REST fallback after a transport failure (`tests/test_grok_tts.py`).
- Nested interruptions, interruption stack preservation and cursor restoration
  (`tests/test_session_orchestrator.py`).
- Slow DRAW never blocking speech; late SVG delivered after the lesson
  advanced; DRAW failure isolated from speech; duplicate SVG requests do not
  duplicate board objects.
- Speculative segment reuse and invalidation by context hash.
- DB-backed WRITE placement, page overflow path, SVG persistence and AI-only
  erase protection.
- Reconnect/recovery: orchestrator snapshot round-trip, `session.recovering` /
  `session.restored`, board snapshot + event replay.
- SVG sanitizer security gates and Flutter SVG/LaTeX widget rendering.

## 3. Outstanding problems

1. **No physical-device verification.** SVG/LaTeX rendering and PCM playback are
   covered by Flutter widget tests, not an actual phone/tablet.
2. **Anchor timing** still uses the labelled deterministic fallback; the TTS
   API's per-character timestamps are not yet wired into board reveal.
3. **Speculation is not being emitted by the live model** (0 generated in the
   validation run). The reuse/invalidation paths are tested, but there is no
   cost benefit until the model reliably returns speculative segments.
4. **Tables** render as aligned monospace text.
5. **Board visibility/reorder** management events await a paired Flutter
   reducer change.
6. **Whisper latency** is ~9.8 s for 11 s of audio on 2 CPU cores; acceptable
   for a submitted turn, but noticeable.

## 4. Deployment instructions

1. Apply migrations: `cd backend && alembic upgrade head` (`0011_segment_teaching`).
2. Install whisper.cpp and an English ggml model on the host
   (`docs/ENVIRONMENT.md` has exact commands). Never commit the model.
3. Configure `WHISPER_BINARY`, `WHISPER_MODEL_PATH`, `WHISPER_THREADS`,
   `WHISPER_TIMEOUT_SECONDS` (this host uses `/opt/whisper.cpp`).
4. Verify `GET /healthz/whisper` → `"ready": true`.
5. Configure `GROK_TTS_API_KEY`, `GROK_TTS_VOICE` (from `GET /v1/tts/voices`)
   and `GROK_TTS_STREAMING=true`; verify one real `audio.delta` before teaching.
6. Keep `TEACHING_ENGINE=qwen_realtime` until a staging lesson with audio
   passes; then switch to `segment`.
7. Compose deployments: the backend service receives the teaching/TTS/
   Whisper variables and mounts `/opt/whisper.cpp` read-only. Systemd
   deployments read `backend/.env`; the service template's `MemoryMax` is 1G
   because Whisper runs as a child process.
8. Rollback: set `TEACHING_ENGINE=qwen_realtime` (no schema rollback needed).

## 5. Recommended next actions

1. Device-test the classroom on at least one Android device and one iPhone
   (SVG, LaTeX, PCM playback, barge-in).
2. Wire Grok TTS per-character timestamps (`with_timestamps`) into the board
   reveal manifest to replace the deterministic anchor fallback.
3. Measure the speculation hit rate from `generation_metrics`; if the model
   keeps returning no speculative segments, disable speculation to avoid
   prompt/complexity cost or tune the prompt to emit one future segment.
4. Consider `ggml-tiny.en.bin` or more `WHISPER_THREADS` if 9.8 s latency is too
   high for the target hardware.
5. Cap drawing `max_tokens` and cache aggressively: DRAW is the largest output
   cost (~2 170 output tokens per illustration in this run).
6. Pick a production voice from `GET /v1/tts/voices` and confirm pronunciation
   with the `replace` map for subject-specific terms.
