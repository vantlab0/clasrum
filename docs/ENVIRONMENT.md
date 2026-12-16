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
| `TEACHING_SPECULATIVE_SEGMENTS` | `0` | future segments (0–2); off by default — live measurement showed no cache hits |
| `TEACHING_CONTEXT_RECENT_SEGMENTS` | `4` | compact context window |

## Tutor speech (Grok TTS)

| variable | default | notes |
|---|---|---|
| `SPEECH_PROVIDER` | `grok` | `mock` in tests |
| `GROK_TTS_API_KEY` | empty | required for real speech |
| `GROK_TTS_BASE_URL` | `https://api.x.ai/v1` | xAI Voice API base (`/tts`) |
| `GROK_TTS_VOICE` | `helios` | voice id from `GET /v1/tts/voices` |
| `GROK_TTS_TIMEOUT_SECONDS` | `60` | |
| `GROK_TTS_SAMPLE_RATE` | `24000` | PCM16 mono output |
| `GROK_TTS_STREAMING` | `true` | use the streaming TTS WebSocket; REST fallback |

## Student transcription (self-hosted Whisper.cpp)

Student recordings are transcribed **locally** by whisper.cpp. There is no
external ASR provider, API key or `/audio/transcriptions` request.

| variable | default | notes |
|---|---|---|
| `WHISPER_BINARY` | `whisper-cli` | absolute path to the whisper.cpp CLI (or a name on `PATH`) |
| `WHISPER_MODEL_PATH` | `models/ggml-base.en.bin` | local ggml model file |
| `WHISPER_LANGUAGE` | `en` | English initially; any whisper language code |
| `WHISPER_THREADS` | `4` | CPU threads per transcription |
| `WHISPER_TIMEOUT_SECONDS` | `120` | process timeout (killed on expiry) |
| `WHISPER_MAX_CONCURRENCY` | `1` | parallel transcriptions (CPU-bound; keep 1–2) |

### Installation (backend host)

```bash
# 1. Build whisper.cpp (https://github.com/ggerganov/whisper.cpp)
git clone --depth 1 https://github.com/ggerganov/whisper.cpp /opt/whisper.cpp
cd /opt/whisper.cpp
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DWHISPER_BUILD_TESTS=OFF
cmake --build build -j"$(nproc)" --config Release --target whisper-cli

# 2. Download an English model (base.en ≈ 142 MB; small.en ≈ 466 MB)
mkdir -p models
curl -L --fail -o models/ggml-base.en.bin \
  https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin
```

Model binaries are **not** committed to the repository. Point
`WHISPER_MODEL_PATH` at wherever the model is stored on the host.

### Runtime and health checks

```bash
# CLI sanity check
/opt/whisper.cpp/build/bin/whisper-cli -m /opt/whisper.cpp/models/ggml-base.en.bin \
  -f /opt/whisper.cpp/samples/jfk.wav -nt -np

# App readiness (binary + model present, no model load)
curl -s https://<host>/healthz/whisper
# {"provider":"whisper_cpp","binary_found":true,"model_found":true,"ready":true,...}
```

Audio handling: Flutter sends PCM16 mono; the transcriber resamples to
whisper.cpp's 16 kHz requirement with linear interpolation, wraps it in a WAV
container in a temporary file, runs the local process and deletes the file.
Turns are capped at 120 s; empty recordings return an empty transcript without
spawning a process. Transcription only happens after `audio.stop {submitted}`,
never continuously while the tutor speaks.

Run the backend (and the health check) as the same OS user that can read the
binary and model. If the CLI cannot locate its shared libraries, set
`LD_LIBRARY_PATH=/opt/whisper.cpp/build/bin` for the service or install with
`cmake --install build --prefix /usr/local`.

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
- Missing whisper.cpp binary/model → the interruption still stops the tutor;
  transcription fails explicitly and the question falls back to an explicit
  "no transcript" prompt. `/healthz/whisper` reports readiness.
- Provider usage is persisted in `provider_usage_records`
  (`whisper_cpp` rows carry local request/audio/failure/latency metrics, never
  external ASR cost); the client is never trusted to authorize paid usage, and
  live sessions remain gated server-side by the subscription check.
- whisper.cpp runs as a child of the backend service: size the systemd
  `MemoryMax` for the Python process **plus** the model (the template uses 1G
  for `base.en`; increase for `small.en`/larger).


