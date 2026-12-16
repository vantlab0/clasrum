# WebSocket events (segment engine)

Transport: the existing authenticated lesson socket
`GET /api/v1/ws/lessons/{lesson_id}?token=<jwt>`. No second socket exists.
Full contract: `docs/CONTRACTS.md` §12.5–12.6.

## Teaching envelope

```json
{
  "event_id": "tev_<backend>",
  "schema_version": "1.0",
  "event_type": "board.operation.completed",
  "lesson_id": "...",
  "segment_id": "... | null",
  "operation_id": "... | null",
  "sequence": 14,
  "timestamp": "2026-12-16T10:00:00.000Z",
  "payload": {}
}
```

On the wire: `{"type": "<event_type>", "event": <envelope>}`.

## Server → client

| event | payload highlights |
|---|---|
| `lesson.plan.ready` | roadmap id, topic, section titles |
| `lesson.segment.ready` | full validated segment |
| `lesson.segment.started` | sequence, section index, operation ids |
| `speech.started` | utterance id, text, language |
| `speech.audio.delta` | utterance id, sequence, sample rate, base64 PCM (`audio.delta` is the playback frame) |
| `speech.completed` | utterance id, chunk count |
| `speech.cancelled` | utterance id, reason (`interrupted`/`cancelled`/`provider_error`), message |
| `board.operation.pending` | tool, concept/content type, intended region (loading indicator) |
| `board.write` | board event id, element id, board sequence, content type |
| `board.svg.ready` | board event id, element id, board sequence, drawing id, viewBox, element count, content hash (**no SVG copy**) |
| `board.operation.completed` | acknowledged flag, event id, ack sequence |
| `board.operation.failed` | code, error, retryable |
| `student.transcript` | text, turn id, provider, is_final |
| `tutor.interrupted` | depth, question, cursor, utterance id |
| `tutor.answer.started` | question, depth, segment id, `requires_board_action`, `fast_answer` |
| `tutor.resumed` | depth, cursor, remaining depth |
| `lesson.paused` / `lesson.resumed` | reason, cursor |
| `lesson.completed` | cursor, sections completed |
| `session.recovering` / `session.restored` | cursor, queue length, interruption depth, last event sequence |

Board content also arrives as the pre-existing `board.event` messages. The SVG
payload is delivered once through that reliable ordered channel; the teaching
event only references it, avoiding WebSocket payload inflation.

### Provider-timestamp reveal manifests

When Grok TTS timings are available, the backend sends the existing `board.sync`
message (same shape as the legacy manifest):

```json
{
  "type": "board.sync",
  "response_id": "utt_<segment_id>",
  "total_words": 12,
  "total_samples": 144000,
  "alignment_source": "grok_tts_timestamps",
  "events": [{
    "event_id": "evt_...",
    "sequence": 31,
    "anchor_phrase": "force equals mass",
    "anchor_type": "phrase",
    "anchor_word_index": 4,
    "reveal_sample": 24000,
    "segment_start_sample": 24000,
    "segment_end_sample": 58800,
    "synchronization_mode": "provider_timestamps",
    "confidence": "high"
  }]
}
```

`reveal_sample` is derived from the provider's per-character timestamps
multiplied by the audio sample rate, never from a word-count guess. When no
timings exist the backend sends no manifest and the client keeps its
deterministic fallback. `speech.cancelled` / `tutor.interrupted` invalidate held
events for that response.

### Structured board events

`write_table` (layer 2) carries structured columns/rows with text and LaTeX
cells; `set_visibility` and `reorder_element` are targeted management events.
The Flutter reducer applies all three and snapshot replay is identical to
incremental replay (`docs/CONTRACTS.md` §3).

## Client → server additions

| type | payload |
|---|---|
| `board.operation.ack` | `{operation_id, event_id, sequence, status, error?}` |
| `teaching.pause` | `{reason?}` |
| `teaching.resume` | `{}` |

Existing client messages (`audio.start/stop`, binary PCM16, `session.interrupt`,
`board.backfill`, `board.request_snapshot`, `ping`) keep their meaning.
