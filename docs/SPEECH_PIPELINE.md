# Speech pipeline

Tutor speech and student transcription are separate components; neither is the
teaching model.

## Tutor speech (Grok TTS)

`backend/app/teaching/speech.py`

- `SpeechSynthesisRequest{text, lesson_id, segment_id, utterance_id, language,
  voice?, delivery_hints, sample_rate, audio_format}`.
- `SpeechProvider` protocol → `GrokTtsProvider` (xAI Voice API) or
  `MockSpeechProvider` in tests.
- Primary path: the streaming TTS WebSocket
  `wss://api.x.ai/v1/tts?voice=…&language=…&codec=pcm&sample_rate=…`
  (`text.delta` / `text.done` → `audio.delta` with base64 PCM → `audio.done`).
  Fallback: `POST {GROK_TTS_BASE_URL}/tts` with
  `{text, voice_id, language, output_format:{codec:"pcm", sample_rate}}`,
  which returns raw `audio/pcm` (or a JSON envelope with base64 `audio`).
- `SpeechChunk{utterance_id, segment_id, sequence, audio, sample_rate}`;
  `to_audio_delta()` emits the existing Flutter `audio.delta` shape
  (`data` base64, `sample_rate`, `sequence`, `response_id`).
- `SpeechCoordinator` tracks the last sequence per utterance (duplicate chunks
  are never played twice), marks completed utterances and implements immediate
  cancellation: `cancel(utterance_id)` makes the streaming generator stop and
  raise `SpeechCancelled`.
- Missing credentials raise `SpeechProviderNotConfigured`; the orchestrator
  reports `speech.cancelled` with `reason=provider_error` and keeps teaching on
  the board (honest degradation, never fake audio).
- Verified live: the configured key authenticates, the TTS WebSocket returns
  ordered PCM16 chunks, and local Whisper transcribes the generated audio back
  correctly.

## Student speech transcription (self-hosted Whisper.cpp)

`backend/app/teaching/transcription.py`

- `TranscriptionRequest{audio PCM16, sample_rate, language?, lesson_id, turn_id, prompt?}`.
- `SpeechTranscriber` is the small internal interface; `WhisperCppTranscriber`
  is the only production implementation. There is no external ASR provider, no
  API key and no HTTP transcription request.
- Audio is resampled to 16 kHz (linear interpolation), wrapped as a WAV in a
  temporary file, transcribed by the local `whisper-cli` process and deleted.
- Turns are capped at 120 s; empty recordings return an empty transcript
  without spawning a process; timeouts kill the process and raise
  `TranscriptionTimeout`; failures are explicit (`TranscriptionError`,
  `TranscriptionUnavailable` when the binary/model is missing).
- Local metrics are kept for request count, audio seconds, failures and average
  latency, and persisted to `provider_usage_records` as `whisper_cpp`. No
  external ASR cost is recorded.
- Configuration and installation: `docs/ENVIRONMENT.md`.


## Independence from drawing

Speech runs in its own asyncio task. DRAW runs in another. The orchestrator
never awaits one from the other:

- `speech_and_required_board_ops` waits for both only to decide when to advance
  the lesson, not to start or finish either pipeline.
- `speech_only` advances on speech while a drawing finishes later.
- A validated drawing is published immediately even after the lesson advanced.

## Playback sync

Flutter's existing playback clock and `BoardRevealCoordinator` remain the
authority for when board content becomes visible. The segment engine attaches
anchor ids/phrases to board events; without provider word timestamps the reveal
falls back to deterministic sequential placement, explicitly labelled
(`sequential_fallback`), never presented as exact alignment. `speech.cancelled`
and `tutor.interrupted` flush playback and drop held reveals for the utterance.
