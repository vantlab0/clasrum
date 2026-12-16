# Speech pipeline

Tutor speech and student recognition are separate providers; neither is the
teaching model.

## Tutor speech (Grok TTS)

`backend/app/teaching/speech.py`

- `SpeechSynthesisRequest{text, lesson_id, segment_id, utterance_id, language,
  voice?, delivery_hints, sample_rate, audio_format}`.
- `SpeechProvider` protocol → `GrokTtsProvider` (OpenAI-compatible
  `POST {GROK_TTS_BASE_URL}/audio/speech`, PCM16, streaming response) or
  `MockSpeechProvider` in tests.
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

## Student speech (ASR)

`backend/app/teaching/asr.py`

- `AsrRequest{audio PCM16, sample_rate, language?, lesson_id, turn_id, prompt?}`.
- `SpeechRecognitionProvider` protocol → `HttpAsrProvider` (multipart WAV to
  `POST {ASR_BASE_URL}/audio/transcriptions`, `model=ASR_MODEL`) or
  `MockAsrProvider` in tests.
- Turns are capped at 120 s; errors are explicit (`AsrProviderError`).
- Empty transcripts are surfaced honestly; the tutor never pretends to have
  heard a question.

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
