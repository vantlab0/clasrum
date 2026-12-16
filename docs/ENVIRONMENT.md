# Environment configuration

Copy `.env.example` to `.env` at the repo root (or `backend/.env`). All values
are read by `backend/app/config.py::Settings`.

## Engine selector

| variable | default | meaning |
|---|---|---|
| `TEACHING_ENGINE` | `qwen_realtime` | `qwen_realtime` = legacy hub; `segment` = Session Orchestrator on the same WebSocket |

## Teaching model (Qwen 3.7 Flash)

| variable | default | notes |
|---|---|---|
| `TEACHING_MODEL` | `qwen3.7-flash` | roadmap, segments, answers, SVG |
| `TEACHING_BASE_URL` | DashScope compatible endpoint | OpenAI-compatible `/chat/completions` |
| `TEACHING_API_KEY` | empty | falls back to `NOTES_API_KEY` then `QWEN_API_KEY` |
| `TEACHING_TIMEOUT_SECONDS` | `90` | per request |
| `TEACHING_MAX_RETRIES` | `2` | 429/5xx/timeout only |
| `TEACHING_MAX_CONCURRENCY` | `4` | teaching requests |
| `DRAWING_MAX_CONCURRENCY` | `2` | independent drawing requests |
| `DRAWING_TIMEOUT_SECONDS` | `120` | drawing request |
| `DRAWING_MAX_CORRECTION_ATTEMPTS` | `1` | invalid SVG repairs |
| `DRAWING_CACHE_SIZE` | `64` | identical illustration cache |
| `TEACHING_SPECULATIVE_SEGMENTS` | `2` | future segments (0–2) |
| `TEACHING_CONTEXT_RECENT_SEGMENTS` | `4` | compact context window |

## Tutor speech (Grok TTS)

| variable | default | notes |
|---|---|---|
| `SPEECH_PROVIDER` | `grok` | `mock` in tests |
| `GROK_TTS_API_KEY` | empty | required for real speech |
| `GROK_TTS_BASE_URL` | `https://api.x.ai/v1` | OpenAI-compatible |
| `GROK_TTS_MODEL` | `grok-tts` | provider model id |
| `GROK_TTS_VOICE` | `ara` | tutor voice |
| `GROK_TTS_TIMEOUT_SECONDS` | `60` | |
| `GROK_TTS_SAMPLE_RATE` | `24000` | PCM16 mono output |

## Student ASR

| variable | default | notes |
|---|---|---|
| `ASR_PROVIDER` | `qwen` | `mock` in tests |
| `ASR_API_KEY` | empty | falls back to `QWEN_API_KEY` |
| `ASR_BASE_URL` | DashScope compatible endpoint | `/audio/transcriptions` |
| `ASR_MODEL` | `qwen3-asr-flash` | |
| `ASR_TIMEOUT_SECONDS` | `60` | |

The ASR endpoint must expose an OpenAI-compatible
`POST {ASR_BASE_URL}/audio/transcriptions`. The DashScope compatible endpoint
used for teaching does **not** expose that route (HTTP 404), so point
`ASR_BASE_URL` at an ASR-capable service (or enable Qwen ASR for the key and use
its supported model). Grok TTS is a separate key from ASR.

## Existing settings still used

`QWEN_API_KEY`, `QWEN_REALTIME_URL`, `QWEN_MODEL`, `QWEN_VOICE` for the legacy
engine; `DATABASE_URL`, `JWT_SECRET`, `CORS_ORIGINS`; Bachs subscription keys
for the live-session gate; `BOARD_SNAPSHOT_INTERVAL_EVENTS`,
`BOARD_SNAPSHOT_KEEP`.

## Production notes

- Missing teaching key → the lesson socket closes with `4010` (no offline
  fallback).
- Missing TTS key → the lesson continues silently with an explicit
  `speech.cancelled(provider_error)` event; it never fakes audio.
- Missing ASR key → interruption still stops the tutor; the question falls back
  to an explicit "no transcript" prompt.
- Provider usage is persisted in `provider_usage_records`; the client is never
  trusted to authorize paid usage, and live sessions remain gated server-side by
  the subscription check.
