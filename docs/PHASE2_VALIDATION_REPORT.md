# Phase 2 validation report: live speech integration and production readiness

Date: 2026-12-16 · Branch: `main` · Engine: segment-based teaching
(`TEACHING_ENGINE=segment`), legacy realtime engine retained as default.

Reproduce the live run from `backend/` with:

```bash
.venv/bin/python scripts/live_validation.py
```

## 1. Verified live functionality

Real requests against the configured providers (no mocks for these):

| check | result |
|---|---|
| Qwen 3.7 Flash roadmap generation | **OK** - 4-5 sections returned |
| Qwen 3.7 Flash LessonSegment generation | **OK** - segment with `write, write, draw, write` operations |
| Qwen 3.7 Flash independent DRAW request | **OK** - 2 validated SVG illustrations (29 and 42 elements) |
| Backend-owned DRAW placement | **OK** - 2 regions, 0 overlaps |
| Whisper.cpp health (binary + `ggml-base.en.bin`) | **OK** - `ready: true` |
| Whisper.cpp student transcription | **OK** - 11 s JFK speech → correct English transcript |
| Whisper.cpp resampling | **OK** - correct transcript from both 16 kHz and 48 kHz PCM16 |
| Orchestrator full path | **OK** - segment → WRITE/DRAW → interruption → Qwen answer → resume → lesson completed |
| Interruption with real audio | **OK** - frame depth 1, playback cancelled, real transcript reached Qwen |
| Grok authentication | **OK** - `GET https://api.x.ai/v1/models` returned 200 (12 models) |
| Grok TTS generation | **NOT AUTHORIZED** - `POST /audio/speech` returned HTTP 403: "Team is not authorized to perform this action."; no TTS/voice/audio model is listed for this account |

Final live run (71.99 s total):

| metric | value |
|---|---|
| Qwen teaching | 2 469 input / 4 483 output tokens, 3 requests, 0 failures |
| Qwen drawing | 855 input / 3 103 output tokens, 2 requests, 0 failures |
| Whisper.cpp | 1 request, 11.0 s audio, 0 failures, 8 771 ms average latency (2 CPU threads) |
| Speech pipeline | 5 chunks / 0.5 s audio through the labelled silent provider (Grok not verified) |
| Generation metrics | 3 segment requests, 3 segments generated, 0 speculative generated, 0 validation failures |
| Board | 6 native writes, 2 SVG illustrations |

**Grok TTS is not verified.** No claim of live Grok audio is made: the team/key
is authenticated but not authorized for speech generation, and the account
lists no TTS model. The segment engine therefore cannot yet produce tutor audio
in production.

## 2. Mock-tested functionality

Deterministic tests (no provider calls) cover:

- Grok TTS request shape, PCM chunking/ordering, duplicate-chunk prevention,
  cancellation, and HTTP/provider error handling (`tests/test_grok_tts.py`).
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

1. **Grok TTS authorization (blocking tutor audio).** The xAI key authenticates
   but the team cannot call `/audio/speech` (403) and has no TTS model. Nothing
   in the code can work around an entitlement; xAI must grant TTS access or a
   different TTS provider/key must be configured (`GROK_TTS_BASE_URL`,
   `GROK_TTS_MODEL` are configurable).
2. **No physical-device verification.** SVG/LaTeX rendering is covered by
   Flutter widget tests, not an actual phone/tablet.
3. **Anchor timing** still uses the labelled deterministic fallback (no provider
   word timestamps).
4. **Speculation is not being emitted by the live model** (0 generated in the
   validation run). The reuse/invalidations paths are tested, but there is no
   cost benefit until the model reliably returns speculative segments.
5. **Tables** render as aligned monospace text.
6. **Board visibility/reorder** management events await a paired Flutter
   reducer change.
7. **Whisper latency** is ~8.8 s for 11 s of audio on 2 CPU cores; acceptable
   for a submitted turn, but noticeable.

## 4. Deployment instructions

1. Apply migrations: `cd backend && alembic upgrade head` (`0011_segment_teaching`).
2. Install whisper.cpp and an English ggml model on the host
   (`docs/ENVIRONMENT.md` has exact commands). Never commit the model.
3. Configure `WHISPER_BINARY`, `WHISPER_MODEL_PATH`, `WHISPER_THREADS`,
   `WHISPER_TIMEOUT_SECONDS` (this host uses `/opt/whisper.cpp`).
4. Verify `GET /healthz/whisper` → `"ready": true`.
5. Obtain Grok TTS authorization and set `GROK_TTS_API_KEY`; verify a real
   `audio.delta` before teaching.
6. Keep `TEACHING_ENGINE=qwen_realtime` until a staging lesson with audio
   passes; then switch to `segment`.
7. Compose deployments: the backend service now receives the teaching/TTS/
   Whisper variables and mounts `/opt/whisper.cpp` read-only. Systemd
   deployments read `backend/.env`; the service template's `MemoryMax` was
   raised to 1G because Whisper runs as a child process.
8. Rollback: set `TEACHING_ENGINE=qwen_realtime` (no schema rollback needed).

## 5. Recommended next actions

1. Resolve xAI TTS entitlement, then rerun `scripts/live_validation.py`; the
   expected change is `grok_tts.live: OK` and real audio chunks.
2. Test the classroom on at least one physical Android device and one iPhone
   (SVG, LaTeX, PCM playback, barge-in).
3. Measure the speculation hit rate from `generation_metrics`; if the model
   keeps returning no speculative segments, disable speculation to avoid
   prompt/complexity cost or tune the prompt to emit one future segment.
4. Consider `ggml-tiny.en.bin` or more `WHISPER_THREADS` if 8.8 s latency is too
   high for the target hardware.
5. Cap drawing `max_tokens` and cache aggressively: DRAW is the largest output
   cost (~1 550 output tokens per illustration in this run).
6. Add a `board.sync` manifest per segment so WRITE reveal follows speech
   anchors instead of the current immediate/sequential behaviour.
