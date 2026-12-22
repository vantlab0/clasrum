# Clasrum — Implementation Contracts (v2, authoritative)

This document is the single source of truth for every boundary in the
Grok-powered infinite classroom:

* **Flutter application** (`app/`) — native board, gestures, camera, mic, playback,
* **Grok Live Voice** (via the backend) — conversational speech-to-speech tutor,
* **Qwen 3.7 Flash** (via the backend) — SVG illustration authoring for DRAW,
* **FastAPI backend** (`backend/`) — auth, provider gateway, tools, layout,
  persistence, event distribution, billing,
* **PostgreSQL / SQLite** — durable state.

If code and this document disagree, fix the code (or raise the discrepancy and
update this document in the same commit). Do not invent parallel schemas.

The machine-readable companion is `docs/contracts/event_types.json`, read by
`backend/tests/test_contract_parity.py` and `app/test/contract_parity_test.dart`.

---

## 1. Conventions

* Timestamps: RFC 3339 UTC with milliseconds, `2026-11-11T05:50:00.123Z`.
* All ids are opaque strings (UUID4 for DB rows, prefixed random ids for
  events/elements: `evt_…`, `el_…`, `draw_…`).
* JSON keys are `snake_case` everywhere (REST, WS, board events, Dart models).
* Colors: a chalk role name or `#RRGGBB`. Teaching text uses the readable chalk
  palette: `primary` `#F2F0E8`, `secondary` `#A8A79E`, `blue` `#9CC9E3`,
  `yellow` `#E8D58C`, `red` `#E39C9C`, `green` `#A9D3A0`. Illustrations use
  bright colors only (never black/gray/white ink on the black board).
* Errors use the stable envelope in §8.
* Auth: `Authorization: Bearer <jwt>` for REST; `?token=<jwt>` for WebSocket
  (browsers cannot set WS headers).
* Ownership: every lesson/transcript/note/board/memory row is reachable only
  through the authenticated `student_id`. The client never supplies a student id.

---

## 2. World coordinate system

The board is **one continuous horizontal surface**, not a set of pages.

| axis | range | meaning |
|---|---|---|
| `x` | `[0, +∞)` | horizontal world position, unbounded to the right |
| `y` | `[0, 1]` | fixed vertical area; `0` top, `1` bottom |
| unit | board height | one world unit = one viewport height |

* The vertical camera is **always** `cameraY = 0`; there is no vertical
  scrolling, no pinch zoom and no page index in the active architecture.
* The horizontal camera `cameraX` selects the visible slice. The visible world
  width depends on the device aspect ratio (`viewportWidth / viewportHeight`),
  so a wide screen simply shows more of the same world.
* One authoritative transform maps world → pixels in Flutter
  (`BoardTransform`); the backend uses the same unit for measurement and
  placement (`app/board/world.py`, `app/board/layout.py`).
* All positions are top-left corners of an element's bounding box unless a
  payload explicitly says otherwise.

### 2.1 Responsive board profiles

The client selects one profile from the **actual board viewport** and reports
it with the layout hint. Both implementations share the constants in
`docs/contracts/event_types.json` (`responsive_profiles`).

| profile | selection | text scale | column | margins | bottom reserve |
|---|---|---|---|---|---|
| `mobile_landscape` | height ≤ 520 px | 1.15 | 0.74 | 0.025 / 0.055 | 0.12 |
| `tablet` | otherwise | 1.05 | 0.66 | 0.035 / 0.045 | 0.06 |
| `desktop` | width ≥ 1200 and height ≥ 700 px | 1.0 | 0.62 | 0.035 / 0.045 | 0.0 |

Typography applies the profile multiplier, then a pixel floor (`10–10.5 px`
text, `14–15 px` headings) and a heading ceiling (`40 px` mobile, `52 px`
tablet, none on desktop). Desktop fractions are unchanged. The tutor avatar is
`clamp(min(width,height) * 0.20, 72, 172)` px and the mic keeps a ≥48 px touch
target.

`board.layout_context` carries the hint:

```json
{
  "type": "board.layout_context",
  "avatar_rect": {"x": 0.03, "y": 0.75, "w": 0.26, "h": 0.23},
  "viewport": {"width": 844, "height": 390, "profile": "mobile_landscape"}
}
```

The backend applies the profile to its world layout engine (column width,
margins, gaps, reserved bottom band, text safety) before reserving a region.

### 2.2 Legacy migration

Old lessons stored page-local coordinates (`x`/`w` normalized to viewport
width, `y`/`h` to height) with a `page_index`. They are projected
deterministically at read time:

```
world_x = (page_origin + local_x) * LEGACY_ASPECT
world_w = local_w * LEGACY_ASPECT
world_y = local_y
world_h = local_h
LEGACY_ASPECT = 16 / 9
```

`page_origin` is the persisted workspace origin (old page-width units) or the
packed origin derived from real content. Legacy content stacked below `y = 1`
is folded into the next horizontal column instead of being lost. The original
page metadata and historical migrations are never deleted; they are simply not
used for navigation any more.

---

## 3. Board event envelope

Every board operation is exactly one persistent event.

```json
{
  "event_id": "evt_01JABCDEF",
  "session_id": "6f1c8a9e-6d2f-4c55-9d0e-1f2a3b4c5d6e",
  "sequence": 7,
  "type": "write_text",
  "element_id": "el_01JABCDEG",
  "payload": {
    "text": "Introduction to Differentiation",
    "style": "heading",
    "coordinate_space": "world",
    "position": { "x": 0.035, "y": 0.045 },
    "size": { "w": 0.62, "h": 0.09 }
  },
  "created_at": "2026-11-11T05:50:00.123Z",
  "board_revision": 7,
  "depends_on": [],
  "source": "grok_tool",
  "animate": true
}
```

| field | type | notes |
|---|---|---|
| `event_id` | string | globally unique, backend-generated, idempotency key |
| `session_id` | string | lesson id (one lesson = one board session) |
| `sequence` | int | per-session, strictly increasing from 1, allocated in a DB transaction |
| `type` | enum | §4 |
| `element_id` | string \| null | created/target element; null for `clear`/`erase(all)` |
| `payload` | object | per-type schema; `coordinate_space: "world"` marks new world geometry |
| `created_at` | string | |
| `board_revision` | int | monotonic document revision |
| `depends_on` | string[] | event ids that must render first |
| `source` | enum | `grok_tool`, `system`, `student` (legacy replay: `qwen_tool`, `segment_ai`) |
| `animate` | bool | false for restoration/replay |

Rules:

* Flutter applies events in `sequence` order; `sequence <= last_applied` or a
  duplicate `event_id` is ignored. A gap is buffered and backfilled with
  `board.backfill`; events are never applied out of order.
* Element ids are stable for the life of the session. Updates reference an
  existing element. Unknown targets are rejected server-side and become a
  no-op warning on the client, never a crash.
* Deletion is soft (`removed_at_sequence`) so replay is stable.
* Board history is append-only. Snapshots compact replay but never delete
  history rows.

---

## 4. Board event types

Active types produced by the Grok architecture are marked **active**. The rest
exist only to replay historical lessons and are **legacy**; no new event of a
legacy type is produced by the active engine.

### 4.1 Text (layer 2)

| type | status | payload |
|---|---|---|
| `write_text` | active | `{text, style, coordinate_space, position, size?, color?, align?, font_scale?, max_width?, bold?, highlight?, underline?, group_id?}` |
| `write_heading` | active | `{text, level: 1..6, coordinate_space, position, size?, color?, underline?, bold?, highlight?, style?}` |
| `write_definition` | active | `{term, text, coordinate_space, position, size?, color?, term_style?, bold?}` |
| `write_bullet_list` | active | `{items: string[], style: "bullet"\|"numbered", coordinate_space, position, size?, color?, marker_color?}` |
| `write_table` | active | `{columns: [{key,label,width_flex,alignment}], rows: [{cells: [{text,latex?,header,colspan,alignment?}]}], header, caption?, style, color, row_count, column_count, coordinate_space, position, size}` |
| `update_text` | legacy | `{text?, style?, color?, position?, size?}` |

`style` ∈ `body`, `heading`, `subheading`, `definition`, `label`, `caption`,
`note`, `code`, `equation`. Tables are structured native content; cells may hold
plain text and/or LaTeX. The AI never sends widgets or executable markup.

### 4.2 Equations (layer 3)

| type | status | payload |
|---|---|---|
| `write_equation` | active | `{latex, coordinate_space, position, size?, color?, font_scale?, caption?}` |
| `update_equation` | legacy | `{latex, color?, font_scale?}` |
| `highlight_equation` | legacy | `{color?, style?: "box"\|"underline"}` |

LaTeX is the interchange format, rendered natively with `flutter_math_fork`.

### 4.3 Drawings (layer 4)

| type | status | payload |
|---|---|---|
| `svg_illustration` | active | `{svg, view_box, content_hash, element_count, coordinate_space, position, size, region, drawing_id, title?, alt?, group_id?}` |
| `draw_line`, `draw_shape`, `draw_path`, `draw_arrow`, `draw_diagram`, `draw_plan`, `extend_draw_plan` | legacy | historical primitive/plan payloads; the Flutter renderers still replay them |

DRAW produces **one** `svg_illustration` element: a movable, resizable visual
board object. No Excalidraw, WebView or separately hosted whiteboard exists
anywhere.

### 4.4 Graphs (layer 5)

`create_coordinate_system`, `plot_function`, `plot_points`, `add_graph_label`
are **legacy** replay types. Grok has no graph tools; an illustration that needs
a graph is drawn as SVG by DRAW.

### 4.5 Board management / annotations (layer 6)

| type | status | payload |
|---|---|---|
| `clear` | active (student clear) | `{}` |
| `erase`, `erase_element`, `highlight`, `move_element`, `set_visibility`, `reorder_element` | legacy | see historical contract |

### 4.6 Transient lifecycle events (never persisted)

`drawing_requested`, `drawing_failed`, `drawing_cancelled` are broadcast as
`drawing.lifecycle` frames with `sequence: 0` and `transient: true`. They carry
the reserved world region so the client can show a waiting pen. They never
mutate the document.

---

## 5. Tool registry (Grok function calling)

Exactly **two** tools exist. Nothing else is reachable from Grok: no shell, no
SQL, no filesystem, no HTTP, no board primitives, no SVG authoring.

### 5.1 `write_to_board`

Structured teaching content. The backend validates the closed schema, measures
each block, places it in the world and persists one board event per block.

```json
{
  "blocks": [
    {
      "kind": "heading",
      "text": "Newton's Second Law",
      "level": 1,
      "color": "blue",
      "underline": true
    },
    {
      "kind": "paragraph",
      "text": "The net force on an object equals its mass times acceleration: \\(F = ma\\).",
      "bold": false,
      "highlight": false
    },
    { "kind": "equation", "latex": "F = m a" },
    {
      "kind": "bullet_list",
      "items": ["Force is a vector", "Mass resists acceleration"]
    },
    {
      "kind": "table",
      "columns": [{"label": "Quantity"}, {"label": "Unit"}],
      "rows": [
        [{"text": "Force", "header": true}, {"text": "N"}],
        [{"text": "Mass"}, {"text": "kg"}]
      ]
    }
  ],
  "group_id": "newton-2",
  "section_break": true
}
```

Block fields: `kind`, `text`, `term`, `items`, `latex`, `columns`, `rows`,
`caption`, `level` (1..3), `color`, `font_scale` (0.5..2.5), `bold`,
`highlight`, `underline`, `align`, `max_width`, `group_id`. Bounds: ≤12 blocks,
text ≤5000 chars, LaTeX ≤2000, ≤24 items, ≤8 table columns, ≤24 table rows.
No coordinates are accepted.

Result:

```json
{ "ok": true, "events": [{"event_id": "evt_…", "sequence": 7, "element_id": "el_…", "kind": "write_heading"}], "board_revision": 7 }
{ "ok": false, "error": "invalid_arguments", "message": "blocks.0: equation requires latex", "retryable": true }
```

### 5.2 `draw_on_board`

Natural-language illustration brief executed by Qwen 3.7 Flash.

```json
{
  "description": "A block on a frictionless surface pushed to the right by a force arrow; show the normal force upward and weight downward.",
  "style": "educational_freehand",
  "detail": "medium",
  "labels": ["Applied force", "Normal force", "Weight"],
  "title": "Forces on a sliding block",
  "placement": "auto"
}
```

Fields: `description` (4..1400), `style` ∈ `educational_freehand`,
`semi_realistic`, `diagram`; `detail` ∈ `simple`, `medium`, `detailed`;
`labels` ≤12 × 80 chars; `title` ≤160; `placement` ∈ `auto`, `beside_text`,
`new_region` (a semantic hint only).

The backend:

1. reserves a non-overlapping world region atomically,
2. sends an independent request to Qwen 3.7 Flash,
3. validates and sanitizes the SVG (allow-list, no scripts/external refs,
   bounded size/complexity),
4. performs **at most one** controlled correction attempt,
5. allocates the final region (Qwen never chooses coordinates),
6. persists one `svg_illustration` event and broadcasts it,
7. returns the result to Grok.

Result:

```json
{ "ok": true, "event_id": "evt_…", "sequence": 9, "element_id": "el_…", "kind": "svg_illustration", "region": {"x": 1.9, "y": 0.05, "w": 0.6, "h": 0.38}, "attempts": 1 }
{ "ok": false, "error": "drawing_failed", "message": "…", "retryable": true }
```

### 5.3 Tool result contract

Results are compact JSON strings delivered back into the Grok conversation.
They never contain secrets, transcripts or raw DB rows. A rejected call
mutates nothing. The backend caches results per `call_id` so a replayed
function call never executes twice.

---

## 6. REST API

Base path `/api/v1`. JSON in/out, `snake_case`. Errors per §8.

Auth:

| method | path | body | response |
|---|---|---|---|
| POST | `/auth/register` | `{email, password, display_name}` | `{access_token, token_type, student}` |
| POST | `/auth/login` | `{email, password}` | same |
| GET | `/me` | — | `Student` |
| PATCH | `/me` | `{display_name?, default_level?, default_duration_minutes?, preferences?}` | `Student` |
| DELETE | `/me/data` | `{confirm: true}` | `{deleted: true}` |

Lessons:

| method | path | body/query | response |
|---|---|---|---|
| POST | `/lessons` | `{topic, learning_level, duration_minutes, subject?, description?}` | `LessonDetail` |
| GET | `/lessons` | `?status=&limit=&offset=` | `{items: [LessonSummary]}` |
| GET | `/lessons/{id}` | — | `LessonDetail` |
| POST | `/lessons/{id}/resume` | — | `{lesson, board, transcript_cursor, needs_notes_prompt}` |
| POST | `/lessons/{id}/end` | `{reason?}` | `LessonDetail` |
| GET | `/lessons/{id}/board` | — | `BoardSnapshotEnvelope` |
| GET | `/lessons/{id}/board/events` | `?after_sequence=0` | `{events: [BoardEvent]}` |
| GET | `/lessons/{id}/transcript` | — | `{entries: [TranscriptEntry]}` |
| GET | `/lessons/{id}/notes` | — | `{notes: [NoteSummary]}` |
| POST | `/lessons/{id}/notes/generate` | `{consent: true}` | `{note, status}` (consent false ⇒ 422) |
| POST | `/lessons/{id}/flashcards/generate` | `{topic, subject?, class_level?, description?}` | `FlashcardSetSummary` |
| POST | `/lessons/{id}/quiz/generate` | `{topic, question_count?, duration_minutes?, subject?, class_level?, description?}` | `QuizGenerationResponse` |
| GET | `/notes` | `?limit=` | `{items: [NoteSummary]}` |
| GET | `/notes/{note_id}` | — | `NoteDetail` |
| GET | `/healthz` | — | `{status, version, db, qwen_configured, grok_configured}` |

Conversations (MiniGPT): CRUD, messages, stream, voice session create/end and
conversation notes remain under `/conversations`. Courses, uploads, images,
subscription and webhooks are unchanged; see the OpenAPI document at `/docs`
for the full surface.

DTOs:

```
Student      { id, email, display_name, default_level, default_duration_minutes, preferences, created_at }
LessonSummary{ id, topic, subject, status, learning_level, duration_minutes, progress,
               current_concept, started_at, last_activity_at, ended_at,
               has_transcript, has_notes, board_revision }
LessonDetail { ...LessonSummary, plan, teaching_state, elapsed_seconds,
               remaining_seconds, assessment_summary }
BoardSnapshotEnvelope { session_id, revision, last_sequence, snapshot, snapshot_at, board_events? }
BoardDocument{ session_id, revision, last_sequence, elements: [BoardElement], created_at, updated_at }
BoardElement { element_id, type, level, payload, position, size, style, color,
               created_sequence, updated_sequence?, removed_at_sequence?, animation }
TranscriptEntry { id, session_id, sequence, speaker, text, started_at, ended_at? }
```

### Tutoring-time billing (see docs/BILLING.md)

| method | path | purpose |
|---|---|---|
| GET | `/billing/overview?currency=&region=` | wallet, membership, products, history, consumed seconds |
| GET | `/billing/products?kind=&currency=&region=&provider=` | localized catalog |
| POST | `/billing/checkout` | `{product_code, provider?, currency?, region?}` -> hosted checkout or store product id |
| POST | `/billing/google-play/verify` | `{product_id, purchase_token, subscription}` -> verified grant |
| GET | `/billing/history?limit=` | payment records |
| GET | `/billing/admin/usage-report` | admin revenue/cost report |
| GET/PUT | `/billing/admin/config` | admin runtime configuration |
| PATCH | `/billing/admin/products/{code}` | admin product/price update |
| POST | `/billing/admin/adjust` | audited seconds adjustment |
| POST | `/billing/admin/reconcile/{student_id}` | wallet reconciliation |
| POST | `/webhooks/paddle` | signature-verified Paddle events |
| POST | `/webhooks/google-play?secret=` | RTDN push (re-verifies with Play) |

---

## 7. Realtime WebSocket protocol

Endpoint: `GET /api/v1/ws/lessons/{lesson_id}?token=<jwt>` (upgrade to WS).
One socket per active lesson. Audio flows through the backend; neither the xAI
key nor the DashScope key ever reaches the client.

### 7.1 Server → client

| type | payload |
|---|---|
| `connected` | `{lease_id, lesson_id}` |
| `session.ready` | `{lesson_id, student_id, lease_id, board: BoardSnapshotEnvelope, transcript_cursor, lesson: LessonDetail, audio: {input_sample_rate:16000, output_sample_rate:24000, format:"pcm16", channels:1, turn_detection:"server_vad", mic_locked:false}}` |
| `board.event` | `{event: BoardEvent}` |
| `board.events` | `{events: [BoardEvent], from_sequence, to_sequence}` |
| `board.snapshot` | `{board: BoardSnapshotEnvelope}` |
| `drawing.lifecycle` | `{event: {type: drawing_requested\|drawing_failed\|drawing_cancelled, payload: {drawing_id, region, …}}}` |
| `audio.delta` | `{data: "<base64 pcm16>", sample_rate: 24000, sequence, response_id}` |
| `audio.done` | `{response_id}` |
| `audio.truncated` | `{response_id, reason}` — flush playback for this response |
| `user.speech_started` | `{source:"grok", response_id, interrupt, item_id}` |
| `mic.unlock` | `{lesson_id, request_id, reason, requires_answer, turn_detection}` |
| `mic.lock` | `{lesson_id, request_id, reason}` |
| `teacher.state` | `{speaking, listening, thinking}` |
| `transcript.entry` | `{entry: TranscriptEntry}` |
| `lesson.state` | `{lesson: LessonDetail}` |
| `session.interrupted` | `{reason, at_sequence}` |
| `session.ended` | `{reason, needs_notes_prompt, lesson?, board?}` |
| `billing.tick` | `{lesson_id, remaining_seconds, remaining_minutes, warn_seconds?, exhausted, reason, subscription_seconds, prepaid_seconds}` — server billing clock |
| `billing.exhausted` | same shape with `remaining_seconds: 0`; the lesson is paused (board kept) and the socket closes `4021` |
| `session.recovering` | `{attempt}` |
| `session.restored` | `{attempt}` |
| `viewport.focus` | `{target_ids?, region?, position?, animate?}` |
| `error` | `{code, message, retryable}` |
| `pong` | `{t}` |

### 7.2 Client → server

| type | payload |
|---|---|
| binary frame | raw little-endian PCM16 mono 16 kHz microphone audio |
| `audio.start` | `{sample_rate, format, reason, request_id}` — informational; server VAD owns turns |
| `audio.stop` | `{submitted, request_id}` — `submitted:true` is a manual commit hint |
| `session.interrupt` | `{keep_mic_unlocked?}` — barge-in: cancel the active Grok response |
| `session.end` | `{reason?}` |
| `session.pause` | `{}` — explicit pause: paused seconds are not billable |
| `session.resume` | `{}` — resume the billing clock |
| `board.request_snapshot` | `{}` |
| `board.backfill` | `{after_sequence}` |
| `board.clear` | `{sequence}` — explicit student clear; persisted and broadcast |
| `board.layout_context` | `{avatar_rect: {x,y,w,h}, viewport?: {width,height,profile}}` world-space avatar exclusion + responsive profile |
| `board.bounds_report` | `{elements: [{element_id, bounds: {x,y,w,h}}]}` real painted world bounds (max 40, used to tighten placement) |
| `ping` | `{}` |
| `mic.diag` | `{event, …}` — diagnostics only |

Legacy clients may still send `board.viewport_full`,
`board.page_transition_request` / `ack` and `teaching.pause` / `resume`; the
server ignores them (they are no longer part of the active contract).

### 7.3 Grok Live Voice lifecycle (backend-internal)

The backend opens `wss://api.x.ai/v1/realtime?model=<grok_live_model>` with
`Authorization: Bearer <key>` and:

1. consumes `session.created`,
2. sends `session.update` with instructions, voice, reasoning effort, PCM
   input/output formats, `turn_detection: {type: "server_vad", threshold,
   silence_duration_ms}` and the two function tools,
3. waits for `session.updated`,
4. seeds a kickoff user turn and `response.create`,
5. forwards `input_audio_buffer.append` from the Flutter mic,
6. consumes audio/transcript deltas, `input_audio_buffer.speech_started/
   stopped`, `response.created`, `response.output_item.added`,
   `response.function_call_arguments.delta/done`, `response.done`,
   `response.cancelled` and `error`,
7. executes function calls, sends `conversation.item.create`
   (`function_call_output`) and one `response.create` continuation after all
   calls of that response settle,
8. cancels the active response on barge-in (`response.cancel`) and tells the
   client to flush (`audio.truncated`),
9. reconnects with bounded attempts (3 by default), reusing the provider
   conversation id when resumption is enabled.

Grok's realtime schema exposes only `server_vad` (or `null` for manual turns);
there is no semantic-VAD mode and no provider noise-reduction field. Clasrum
therefore keeps server VAD for turn boundaries, forwards mic audio through an
adaptive backend noise gate (low-energy frames are zeroed, preserving cadence),
and treats a VAD `speech_started` as a real barge-in only when the gated signal
level confirms speech. The red push-to-talk button is not part of the live
board: the microphone is hands-free after the one-time browser audio gesture.

Flutter never sees Grok event names: the backend normalises them to §7.1.

### 7.4 MiniGPT conversation voice

`GET /api/v1/ws/conversations/{conversation_id}/voice?token=<jwt>` uses the same
Grok adapter with server VAD and the `note_capture` tool. Server frames:
`connected`, `session.ready`, `audio.delta`, `audio.done`, `audio.truncated`,
`transcript.entry`, `teacher.state`, `user.speech_started`,
`session.interrupted`, `session.ended`, `error`, `pong`. Client frames:
binary PCM16, `session.interrupt`, `session.end`, `session.pause`,
`session.resume`, `ping`.

---

## 8. Error envelope

```json
{ "error": { "code": "invalid_arguments", "message": "human readable", "details": {}, "retryable": true } }
```

Codes: `unauthorized` (401), `forbidden` (403), `not_found` (404),
`conflict` (409), `invalid_arguments` (422), `validation_error` (422),
`rate_limited` (429), `tutor_unavailable` (503; legacy alias
`qwen_unavailable`), `payments_unavailable` (503), `internal_error` (500).
The UI shows a friendly message and never leaks stack traces.

---

## 9. Database schema and ownership

SQLAlchemy 2.0 async models, PostgreSQL in production, SQLite for tests/dev.
Alembic owns migrations; historical migrations are never removed. LangGraph
checkpoint/Store tables are created by the library, not Alembic.

| table | key columns | owner |
|---|---|---|
| `users` | id, email uq, password_hash, display_name | auth |
| `student_learning_profiles` | student_id, level, preferences | profile |
| `student_concept_mastery` | student_id, subject, concept, mastery_level | graph/memory |
| `student_learning_observations` | student_id, lesson_id, observation | graph/memory |
| `lessons` | id, student_id, topic, status, board_revision, last_board_sequence, token/live counters | lessons |
| `lesson_plans` | lesson_id, objectives, concepts | graph/lessons |
| `lesson_checkpoints` | lesson_id, thread_id, state (resume index only) | graph |
| `lesson_transcripts` / `lesson_transcript_entries` | lesson_id, sequence, speaker, text | transcript |
| `lesson_board_events` | lesson_id, event_id uq, sequence, type, element_id, payload | board service |
| `lesson_board_snapshots` | lesson_id, revision, last_sequence, document | board service |
| `lesson_assessments` | lesson_id, question, answer, feedback | graph/lessons |
| `lesson_notes` | lesson_id, student_id, title, content_markdown, sections | notes |
| `provider_usage_records` | lesson_id, provider, model, usage | voice/usage |
| subscription tables | plan, period, usage | billing |

Tables introduced by migration `0011_segment_teaching` remain in place for
historical data. The new engine no longer writes them; dropping them would
delete production history and is explicitly out of scope.

Rules:

* Board event history + latest snapshot are the board truth. Flutter
  reconstructs by snapshot@revision then events with `sequence > last_sequence`.
* Snapshots every N=40 events or on session end; keep the last 5.
* Every write checks `lesson.student_id == current_student.id`.
* `lesson_checkpoints.state` is a resume index, never teaching truth.

---

## 10. LangGraph contract

Thread id = lesson id. `LessonState` remains a JSON-safe TypedDict with the
lesson plan, current/completed/pending concepts, understanding score,
assessment results, memory snapshot, board revision, elapsed/remaining seconds
and status. Nodes: `retrieve_memory` → `plan_lesson` → `teach_step` →
`record_answer` → `evaluate_and_advance` → `persist_observations` →
`finalize_lesson`.

Long-term memory Store namespaces:

* `("students", student_id, "profile")`
* `("students", student_id, "concepts")`
* `("students", student_id, "observations")`

Mastery changes only from evidence, clamped 0..5. The Grok tutor reads the
projected checkpoint cursor for context and the backend finalizes the lesson
when the session ends.

---

## 11. Flutter API surface

Package `pwony`, entry `lib/main.dart`.

`lib/blackboard/blackboard.dart` is the public barrel. Core classes:

```dart
class BoardEvent { … }                 // envelope + typed payloads
class BoardElement { … }              // one rendered board object
class BoardDocument {                 // immutable world document + reducer
  Iterable<BoardElement> get visibleElements; // world-projected, all workspaces
  BoardDocument apply(BoardEvent event);
  BoardDocument replay(Iterable<BoardEvent> events);
  BoardRect? boundsOf(Iterable<String> ids, {Map<String, BoardRect>? measuredBounds});
  double get worldExtent;
}
class BlackboardController extends ChangeNotifier {
  BoardDocument get document;
  void loadSnapshot(BoardDocument? doc);
  void enqueue(BoardEvent event);
  void enqueueAll(List<BoardEvent> events);
  Listenable get repaint;
  Future<void> waitForIdle();
}
class BlackboardView extends StatelessWidget {
  const BlackboardView({required BlackboardController controller,
                        bool interactive, BoardViewportController? viewportController});
}
class BoardViewportController extends ChangeNotifier {
  double get cameraX;      // horizontal camera
  double get cameraY;     // always 0
  BoardRect get visibleRect;
  void panByPixels(double dx);
  Future<void> returnToLive();
  void suspendFollow();
  void saveViewport(String lessonKey);
  void restoreViewport(String lessonKey);
}
```

Architectural responsibilities map to concrete classes as follows:

| responsibility | implementation |
|---|---|
| BoardDocument | `model/board_document.dart` |
| BoardElement | `model/board_element.dart` |
| BoardEvent | `model/board_event.dart` |
| BoardWorld | `model/board_world.dart` |
| BoardTransform | `model/board_transform.dart` |
| BoardLayoutEngine | backend `app/board/layout.py` + client measured bounds (`render/board_render_cache.dart`, `model/board_spatial_index.dart`) |
| BoardViewportController | `runtime/board_viewport_controller.dart` |
| BlackboardController | `runtime/blackboard_controller.dart` |
| BoardGestureHandler | `features/live/live_screen.dart` (horizontal drag) |
| BoardRenderCache | `render/board_render_cache.dart` |
| BoardPainter | `_BoardPainter` in `blackboard_view.dart` |
| SvgRenderer | `_paintSvgIllustration` + `render/svg_picture_cache.dart` |
| ChalkTextRenderer | `render/chalk_text.dart` |
| EquationRenderer | `_LatexOverlay` in `blackboard_view.dart` |

Rendering requirements: native `CustomPainter` layers (background, text,
equation, drawing, graph, annotations), `flutter_math_fork` for LaTeX,
progressive chalk reveal driven by one ticker, `RepaintBoundary` per layer,
viewport culling through the spatial index, no WebView/HTML canvas/screenshots,
and world→pixel mapping through the single `BoardTransform`.

Realtime client (`lib/services/realtime_client.dart`) connects §7, exposes
streams for board events, audio deltas, transcript entries, teacher state and
connection state, and sends mic PCM16 frames + control messages.

Screens remain `home`, `notes`, `profile` and `live`; the shell has exactly
three navigation destinations (Home, Notes, Profile).

---

## 12. Testing gates

* Backend: `pytest` green. Coverage of world layout, WRITE/DRAW validation,
  SVG sanitizer, concurrent region allocation, sequence integrity, idempotency,
  persistence/snapshots, auth/ownership, Grok adapter lifecycle.
* Flutter: `flutter analyze` (no errors) and `flutter test` green for the world
  document reducer, transform, camera, event ordering/gap handling, text
  measurement, SVG rendering, audio decode.
* Contract drift: `backend/tests/test_contract_parity.py` and
  `app/test/contract_parity_test.dart` both read `docs/contracts/event_types.json`.
* Integration tests inject fake Grok/Qwen transports; production has no
  offline/fake transport.
* CI: `.github/workflows/backend.yml` and `.github/workflows/flutter.yml` run the
  same commands; the Flutter workflow also builds the release APK and web bundle.

---

## 13. Compatibility summary

| concern | active | compatibility |
|---|---|---|
| board coordinates | world (`x ≥ 0`, `y ∈ [0,1]`) | legacy page-local documents projected read-time |
| board events | WRITE/DRAW types + student clear | all historical event types still reduce/render |
| voice | Grok Live Voice | none (Qwen Realtime removed) |
| text model | Qwen 3.7 Flash for DRAW/notes | none |
| client protocol | §7.1/§7.2 | old page/teaching messages ignored |
| DB | existing tables | `0011` segment tables retained, never dropped |
