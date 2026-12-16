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
| `tutor.answer.started` | question, depth, segment id |
| `tutor.resumed` | depth, cursor, remaining depth |
| `lesson.paused` / `lesson.resumed` | reason, cursor |
| `lesson.completed` | cursor, sections completed |
| `session.recovering` / `session.restored` | cursor, queue length, interruption depth, last event sequence |

Board content also arrives as the pre-existing `board.event` messages. The SVG
payload is delivered once through that reliable ordered channel; the teaching
event only references it, avoiding WebSocket payload inflation.

## Client → server additions

| type | payload |
|---|---|
| `board.operation.ack` | `{operation_id, event_id, sequence, status, error?}` |
| `teaching.pause` | `{reason?}` |
| `teaching.resume` | `{}` |

Existing client messages (`audio.start/stop`, binary PCM16, `session.interrupt`,
`board.backfill`, `board.request_snapshot`, `ping`) keep their meaning.
