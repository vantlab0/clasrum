# míngbai — Implementation Contracts (v1, authoritative)

This document is the single source of truth for every boundary between the three
implementations: **Python backend**, **Qwen Realtime**, and the **Flutter app**.
If code and this document disagree, fix the code (or raise the discrepancy to the
Lead and update this document in the same commit). Do not invent parallel
schemas.

Repository root: `pwony/`

```
backend/   Python 3.12 + FastAPI + LangGraph          (owner: backend-core / backend-ai)
app/       Flutter 3.x (Android + iOS)                (owner: flutter-app / flutter-board)
docs/      architecture + this contract + event schema
docker-compose.yml, .env.example, README.md           (owner: lead)
```

Module ownership (write scopes) is listed in the team task board. Never edit a
file outside your own scope; request changes through the Lead.

---

## 1. Conventions

* Timestamps: RFC 3339 UTC with milliseconds, `2026-11-11T05:50:00.123Z`.
* All ids are opaque strings (UUID4 for DB rows, ULID-ish for events/elements).
* Normalized board coordinates: `x` in `[0,1]`, `y` grows downward. Logical content
  `y` starts at `0`; on mobile the vertical layout may stack content beyond `1`.
  Flutter owns a virtual vertical extent (one screen = `1.0` logical unit) and
  maps logical coordinates through one `BoardTransform`. **Never** send pixels
  from the backend.
* JSON keys are `snake_case` everywhere (REST, WS, board events, Dart models use
  the same wire names with `@JsonKey`-free manual parsing).
* Colors: hex strings `#RRGGBB`. Two palettes are enforced at both boundaries:
  * Teaching text uses the readable chalk roles: `primary` `#F2F0E8`,
    `secondary` `#A8A79E`, `blue` `#9CC9E3`, `yellow` `#E8D58C`,
    `red` `#E39C9C`, `green` `#A9D3A0`.
  * Illustrations, diagrams, arrows, nodes, graph axes/points/curves/labels and
    generated visuals use **bright** colours only: `cyan` `#00D9FF`, `blue`
    `#2979FF`, `violet` `#B388FF`, `coral` `#FF5252`, `yellow` `#FFD740`, `lime`
    `#76FF03`, `orange` `#FF9100`, `pink` `#FF80AB`, `teal` `#1DE9B6`.
  Backend sends a role name or an explicit `#RRGGBB`; both are sanitized before
  persistence/broadcast and again by the Flutter renderer. Legacy chalk roles and
  dark/gray/off-white hex values are snapped to the bright palette for
  illustrations, so invisible ink can never reach the black board.
* Errors use a stable envelope (see §7).
* Auth: `Authorization: Bearer <jwt>` for REST. For WebSocket, `?token=<jwt>`
  query param is allowed (browsers cannot set headers).
* Ownership: every lesson/transcript/note/event row is reachable only through
  the authenticated `student_id`. The client never supplies a student id.

---

## 2. Board event envelope

Every board operation is exactly one persistent event. The AI never touches
widgets; Qwen → tool call → registry validation → board service → persisted
event → WS publish → Flutter renderer.

```json
{
  "event_id": "evt_01JABCDEF",
  "session_id": "6f1c8a9e-6d2f-4c55-9d0e-1f2a3b4c5d6e",
  "sequence": 7,
  "type": "write_text",
  "element_id": "el_01JABCDEG",
  "payload": { "text": "Introduction to Differentiation", "style": "heading", "position": { "x": 0.08, "y": 0.08 }, "color": "primary" },
  "created_at": "2026-11-11T05:50:00.123Z",
  "board_revision": 7,
  "depends_on": [],
  "source": "qwen_tool",
  "animate": true
}
```

| field | type | notes |
|---|---|---|
| `event_id` | string | globally unique, generated backend-side, idempotency key |
| `session_id` | string | lesson id (one lesson == one session) |
| `sequence` | int | per-session, strictly increasing starting at 1, allocated in a DB transaction (`SELECT ... FOR UPDATE` on lesson row or unique constraint retry) |
| `type` | enum | one of the event types in §3 |
| `element_id` | string \| null | target/created element; `null` only for `clear`, `erase(scope=all)` |
| `payload` | object | per-type schema in §3 |
| `created_at` | string | |
| `board_revision` | int | monotonic revision counter of the board document (== sequence for a single-writer board) |
| `depends_on` | string[] | event ids that must render first (ordering, not data dependency) |
| `source` | enum | `qwen_tool`, `system`, `student` |
| `animate` | bool | false for restoration/replay (instant apply) |

Rules:
* Flutter applies events in `sequence` order. If `sequence <= last_applied` →
  ignore (idempotent). If a gap exists → buffer and request
  `board.request_missing` / REST backfill; never apply out of order.
* Element ids are stable for the life of the session; updates always reference an
  existing element. Unknown target ⇒ event rejected server-side, and client-side
  becomes a no-op warning, never a crash.
* Board levels: element `level` is derived from type, not sent redundantly:
  1 background, 2 text/handwriting, 3 equation, 4 drawing/diagram, 5 graph,
  6 highlight/annotation.
* Animations must never block audio; client schedules them (see §6).
* Deletion is soft in the document (`removed_at_sequence`) so replay is stable.

---

## 3. Board event types and payloads

`position` = `{ "x": float, "y": float }` normalized, meaning the **top-left of
the element's bounding box** unless stated otherwise. `size` =
`{ "w": float, "h": float }` normalized; if omitted the client measures text
and grows downward (headings/body) or derives from points (paths/graphs).

### 3.1 Text (layer 2)

| type | payload |
|---|---|
| `write_text` | `{ text, style, position, size?, color?, align?, font_scale?, max_width? }` |
| `write_heading` | `{ text, position, level?: 1\|2, color?, underline?: bool }` |
| `write_definition` | `{ term, text, position, color?, term_style?: "chalk_blue" }` |
| `write_bullet_list` | `{ items: string[], position, style?: "bullet"\|"numbered", color?, marker_color? }` |
| `write_table` | `{ columns: [{key, label?, width_flex, alignment}], rows: [{cells: [{text, latex?, header, colspan, alignment?}]}], header, caption?, style: {font_size, alignment}, color, row_count, column_count, position, size, page_index, page_id }` |
| `update_text` | `{ text?, style?, color?, position?, size? }` — full replacement of the text |

`write_table` is structured native content: cells may hold plain text and/or
LaTeX, and Flutter renders the grid (borders, header, padding, wrapping) with
the blackboard palette. It is never generated as SVG. Legacy lessons that wrote
a monospace table through `write_text` keep rendering exactly as before.

`style` ∈ `body`, `heading`, `subheading`, `definition`, `label`, `caption`,
`note`, `code` (monospace / code-block presentation for programming lessons).
Chalk-style font: bundled `PatrickHand`/`Caveat`-like asset
(flutter-board may substitute `google_fonts`-free bundled asset; fallback UI
font). Text writes animate left→right as if chalk is drawing; whole-element
fade is not acceptable.

### 3.2 Equations (layer 3)

| type | payload |
|---|---|
| `write_equation` | `{ latex, position, size?, color?, font_scale?, caption? }` |
| `update_equation` | `{ latex, color?, font_scale? }` |
| `highlight_equation` | `{ color?, style?: "box"\|"underline" }` — element must be equation |

LaTeX is the interchange format, rendered locally with `flutter_math_fork`.
Progressive reveal is by meaningful sections (client tokenizes top-level LaTeX
groups) — no screenshots.

### 3.3 Drawings (layer 4)

| type | payload |
|---|---|
| `draw_line` | `{ start, end, color?, stroke_width?, dash?: float[], arrowhead?: bool }` |
| `draw_shape` | `{ shape, position, size, color?, fill_color?, stroke_width?, corners?: float, points?: {x,y}[] }` |
| `draw_path` | `{ points: {x,y}[], closed?: bool, smooth?: bool, color?, stroke_width?, fill_color? }` |
| `draw_arrow` | `{ start, end, curve?: float (-1..1), label?: string, color?, stroke_width? }` |
| `draw_diagram` | `{ kind, nodes: [{id, label?, shape?, position, size?, color?}], edges: [{from, to, label?, style?, arrow?, curve?, color?}], title?, coordinate_note?, color? }` — node/edge colours are independent bright roles |

`draw_shape.shape` ∈ `rect`, `circle`, `ellipse`, `triangle`, `polygon`,
`rhombus`, `cylinder`. `draw_diagram.kind` ∈ `flowchart`, `circuit`, `force`,
`biology`, `concept_map`, `geometry`, `generic`. Nodes with a `shape` and edges
always exist; labels are rendered as chalk text and appear last.

### 3.4 Graphs (layer 5)

| type | payload |
|---|---|
| `create_coordinate_system` | `{ position, size, x_range:[min,max], y_range:[min,max], grid?: bool, x_label?, y_label?, x_step?, y_step?, color? }` |
| `plot_function` | `{ coordinate_system_id, expression, x_domain?: [min,max], samples: [[x,y],...], color?, stroke_width?, style?: "solid"\|"dashed", label? }` |
| `plot_points` | `{ coordinate_system_id, points: [{x, y, label?, color?, radius?}], color? }` |
| `add_graph_label` | `{ coordinate_system_id, at: {x, y}, text, color?, with_leader?: bool }` |

Plotting is data-first: **the backend samples the function** with a safe,
sandboxed expression evaluator and sends `samples` (data coordinates, ordered by
x). Flutter maps data→screen using the coordinate system and progressively
unveils the polyline. If `samples` is absent (shouldn't happen), the client
draws nothing and records a non-fatal warning.

### 3.5 Board management / annotations (layer 6)

| type | payload |
|---|---|
| `erase` | `{ scope: "all"\|"region", region?: {x,y,w,h} }` — element_id null unless region |
| `erase_element` | `{}` — element_id required |
| `highlight` | `{ target_ids: string[], style, color?, label? }` style ∈ `underline`, `circle`, `box`, `strike`, `arrow` |
| `clear` | `{}` — wipes document, element_id null |
| `move_element` | `{ position?, delta? }` |
| `set_visibility` | `{ visible: bool }` — element_id required |
| `reorder_element` | `{ z_index: int }` — element_id required; clamped -100..10000 |

`highlight` computes its geometry from the target elements' current bounds in
Flutter. Backend stores only the annotation record referencing `target_ids`; a
minimum of one existing target is enforced.

### 3.6 Teaching events (no board mutation)

These are emitted alongside tool calls so the UI can react; they are **not**
board events and are not persisted by the board service (`lesson_events` table
or `lessons` metadata instead — see DB ownership):

* `lesson.state_changed` — teaching state after any lesson tool
* `lesson.question_asked` `{ question, concept, expected_answer? , question_id }`
* `lesson.answer_evaluated` `{ question_id, correct, feedback, mastery_delta }`
* `lesson.progress_updated` `{ current_concept, completed_concepts, progress }`
* `lesson.finished` `{ summary, duration_seconds, assessment }`

Delivered to Flutter as WS `lesson.state` messages (see §6), never as board
events.

---

## 4. Tool registry (Qwen function calling)

Qwen receives OpenAI-style function tools
(`{"type":"function","function":{"name","description","parameters"}}`).
Tools are grouped; every tool maps to exactly one board event type or one
lesson action. **The registry exposes exactly 22 board tools + 6 lesson tools =
28 tools (the PRD §7 list, verbatim), and nothing else.** JSON Schema must be closed (`additionalProperties: false`),
required fields explicit, and every numeric field bounded (positions 0..1,
stroke widths 0.5..4 logical px, text length ≤ 2000, list lengths bounded).

### Board tools → event type

| tool | event type |
|---|---|
| `board_write_text` | `write_text` |
| `board_write_heading` | `write_heading` |
| `board_write_definition` | `write_definition` |
| `board_write_bullet_list` | `write_bullet_list` |
| `board_update_text` | `update_text` |
| `board_write_equation` | `write_equation` |
| `board_update_equation` | `update_equation` |
| `board_highlight_equation` | `highlight_equation` |
| `board_draw_line` | `draw_line` |
| `board_draw_shape` | `draw_shape` |
| `board_draw_path` | `draw_path` |
| `board_draw_arrow` | `draw_arrow` |
| `board_draw_diagram` | `draw_diagram` |
| `board_create_coordinate_system` | `create_coordinate_system` |
| `board_plot_function` | `plot_function` |
| `board_plot_points` | `plot_points` |
| `board_add_graph_label` | `add_graph_label` |
| `board_erase` | `erase` |
| `board_erase_element` | `erase_element` |
| `board_highlight` | `highlight` |
| `board_clear` | `clear` |
| `board_move_element` | `move_element` |

### Lesson tools (LangGraph actions via backend orchestrator)

`lesson_next_concept`, `lesson_update_progress`, `lesson_ask_question`,
`lesson_check_answer`, `lesson_revisit_concept`, `lesson_finish`.

Tool-call result contract returned to Qwen (string content = JSON):

```json
{ "ok": true, "event_id": "evt_…", "sequence": 7, "element_id": "el_…" }
{ "ok": false, "error": "invalid_arguments", "message": "position.x must be within [0,1]", "retryable": true }
{ "ok": true, "lesson_state": { "current_concept": "…", "progress": 0.4 } }
```

Never include secrets, transcripts, or raw DB rows in tool results. A rejected
call must not mutate board or lesson state. The backend logs rejects at WARNING
and returns `{ok:false}` rather than letting Qwen continue undetected.

> The registry must expose **only** these functions. No eval, no SQL, no
> filesystem, no shell, no arbitrary HTTP.

---

## 5. REST API

Base path `/api/v1`. JSON in/out, `snake_case`. Errors per §7.

Auth:
| method | path | body | response |
|---|---|---|---|
| POST | `/auth/register` | `{email, password, display_name}` | `{access_token, token_type:"bearer", student: Student}` |
| POST | `/auth/login` | `{email, password}` | same |
| GET | `/me` | — | `Student` |
| PATCH | `/me` | `{display_name?, default_level?, default_duration_minutes?, preferences?}` | `Student` |
| DELETE | `/me/data` | `{confirm: true}` | `{deleted: true}` (cascade: lessons, transcripts, board, notes, memory) |

Lessons:
| method | path | body/query | response |
|---|---|---|---|
| POST | `/lessons` | `{topic, learning_level, duration_minutes, subject?, description?}` | `LessonDetail` (creates DB lesson + LangGraph state; optional description is stored as `lessons.learning_description` and added to tutor instructions) |
| GET | `/lessons` | `?status=&limit=&offset=` | `{items: [LessonSummary]}` |
| GET | `/lessons/{id}` | — | `LessonDetail` |
| POST | `/lessons/{id}/resume` | — | `{lesson, board: BoardSnapshotEnvelope, transcript_cursor, needs_notes_prompt}` |
| POST | `/lessons/{id}/end` | `{reason?}` | `LessonDetail` |
| GET | `/lessons/{id}/board` | — | `BoardSnapshotEnvelope` |
| GET | `/lessons/{id}/board/events` | `?after_sequence=0` | `{events: [BoardEvent]}` |
| GET | `/lessons/{id}/transcript` | — | `{entries: [TranscriptEntry]}` |
| GET | `/lessons/{id}/notes` | — | `{notes: NoteSummary[]}` |
| POST | `/lessons/{id}/notes/generate` | `{consent: true}` | `{note: NoteDetail, status: "pending"\|"ready"}` (consent false ⇒ 422) |
| POST | `/lessons/{id}/flashcards/generate` | `{topic, subject?, class_level?, description?}` | `FlashcardSetSummary` — optional description feeds the shared generation prompt |
| POST | `/lessons/{id}/quiz/generate` | `{topic, question_count?, duration_minutes?, subject?, class_level?, description?}` | `QuizGenerationResponse` — uses the same generation prompt as flashcards |
| GET | `/notes` | `?limit=` | `{items: [NoteSummary]}` — includes transcript-only sessions? **No**: only structured notes; transcripts are reachable via `/lessons/{id}/transcript`. |
| GET | `/notes/{note_id}` | — | `NoteDetail` |
| GET | `/healthz` | — | `{status:"ok", version, db:"ok", qwen_configured: bool}` |

AI helpers:
| method | path | body/query | response |
|---|---|---|---|
| POST | `/ai/learning-context` | `{topic, learning_level?}` | `{description: str}` — topic-specific teaching brief for lesson setup; no state is created |

DTOs:
```
Student      { id, email, display_name, default_level, default_duration_minutes, preferences, created_at }
LessonSummary{ id, topic, subject, status, learning_level, duration_minutes, progress,
               current_concept, started_at, last_activity_at, ended_at,
               has_transcript, has_notes, board_revision }
LessonDetail { ...LessonSummary, plan: LessonPlan, teaching_state: TeachingState,
               elapsed_seconds, remaining_seconds, assessment_summary }
LessonPlan   { objectives: string[], concepts: [{ id, title, order, status, objectives: string[] }] }
TeachingState{ current_concept_id, current_concept_title, completed_concept_ids,
               pending_concept_ids, progress, understanding_score, assessment_results,
               recommended_action, is_finished }
BoardSnapshotEnvelope { session_id, revision, last_sequence, snapshot: BoardDocument|null,
                        snapshot_at, board_events?: [...] }
BoardDocument{ session_id, revision, last_sequence, elements: [BoardElement], created_at, updated_at }
BoardElement { element_id, type, level, payload, position, size, style, color,
               created_sequence, updated_sequence?, removed_at_sequence?, animation }
TranscriptEntry { id, session_id, sequence, speaker: "tutor"|"student"|"system",
                  text, started_at, ended_at? }
NoteSummary  { id, lesson_id, title, subject, status: "pending"|"ready"|"failed",
               created_at, updated_at, word_count }
NoteDetail   { ...NoteSummary, content_markdown, sections: [{heading, body, latex?}],
               source_transcript_id, generated_by, error? }
```

Pagination: `{items, total, limit, offset}` where list endpoints support it.

---

## 6. Realtime WebSocket protocol

Endpoint: `GET /api/v1/ws/lessons/{lesson_id}?token=<jwt>` (upgrade to WS).
One socket per active lesson. Audio flows through the backend (the Qwen API key
never reaches the client).

Server→client (JSON text frames unless noted):

| type | payload |
|---|---|
| `session.ready` | `{lesson_id, student_id, lease_id, board: BoardSnapshotEnvelope, transcript_cursor, lesson: LessonDetail, audio: {input_sample_rate:16000, output_sample_rate:24000, format:"pcm16", channels:1, turn_detection:"semantic_vad_ec", mic_locked:true}}` (turn_detection is the type Qwen actually negotiated in `session.updated`) |
| `board.event` | `{event: BoardEvent}` |
| `board.events` | `{events: [BoardEvent], from_sequence, to_sequence}` (replay/backfill) |
| `board.snapshot` | `{board: BoardSnapshotEnvelope}` (periodic compaction / on request) |
| `board.sync` | `{response_id, total_words, total_samples, events:[{event_id, sequence, anchor_phrase, anchor_word_index, reveal_sample, synchronization_mode}]}` speech-sync manifest sent just before a response's gated audio is released (and singly for late completions) |
| `audio.delta` | `{data: "<base64 pcm16>", sample_rate: 24000, sequence}` tutor speech chunk |
| `audio.done` | `{response_id}` end of a tutor utterance |
| `audio.truncated` | `{response_id, reason}` interruption truncation: flush playback for this response |
| `user.speech_started` | `{source:"qwen", response_id, interrupt:bool, item_id}` provider VAD heard the student; `interrupt:true` means a tutor response was just cancelled server-side and the client must flush tutor playback immediately (mic capture stays running) |
| `teacher.state` | `{speaking: bool, listening: bool, thinking: bool}` |
| `mic.unlock` | `{lesson_id, request_id, reason, requires_answer: true, turn_detection:"semantic_vad_ec"}` — only after `wait_for_student` |
| `mic.lock` | `{lesson_id, request_id, reason}` — answer turn ended or was cancelled |
| `transcript.entry` | `{entry: TranscriptEntry}` |
| `lesson.state` | `{lesson: LessonDetail}` |
| `session.interrupted` | `{reason, at_sequence}` |
| `session.ended` | `{reason, needs_notes_prompt: bool}` |
| `error` | `{code, message, retryable}` |
| `pong` | `{t}` |

Client→server:

| type | payload |
|---|---|
| binary frame | raw little-endian PCM16 mono 16 kHz microphone audio (preferred) |
| `audio.start` | `{sample_rate:16000, format:"pcm16", reason:"answer"\|"barge_in", request_id}` — `answer` accepted only while unlocked; `barge_in` accepted any time: cancels tutor generation, discards stale uncommitted input, opens a student turn. A submitted `audio.stop` commits it like an answer; a discarded barge-in locks the mic and resumes teaching |
| `audio.stop` | `{submitted: bool, request_id}` — `true` commits and submits; `false` clears the buffer and keeps the question open for retry (answer turns) or resumes teaching (barge-in turns) |
| `session.interrupt` | `{keep_mic_unlocked?: bool}` — barge-in at any time (with or without an open answer window): server cancels Qwen response and sends `audio.truncated` for interrupted playback |
| `session.end` | `{reason?}` |
| `board.request_snapshot` | `{}` |
| `board.backfill` | `{after_sequence}` |
| `board.viewport_full` | `{sequence, coverage, visible_rect, scale, offset, layout_mode?, content_extent, reason}` — advisory telemetry only; never clears the board. `layout_mode` is client-supplied and ignored for authorization. Clears originate only from the server layout engine or an explicit `board.clear` |
| `board.clear` | `{sequence}` — explicit student clear; server persists one system-owned clear and broadcasts it through the normal event path |
| `ping` | `{}` |

Typed questions are **not** part of the realtime contract: Qwen-Omni realtime
accepts audio (and image) input only — there is no text turn, so a typed
question cannot be answered by the live tutor. The Live screen therefore
requires a working microphone for the AI teacher (with a clear permission/error
state). Typed input is limited to lesson setup on Home: topic, duration and the
optional learning-context description; none of these create a text turn.

### Qwen Realtime wire facts (verified against DashScope)

* Endpoint: `wss://dashscope.aliyuncs.com/api-ws/v1/realtime?model=<model>`,
  headers `Authorization: Bearer <key>` and
  `X-DashScope-DataInspection: disable`.
* `session.update` shape:
  ```json
  {"type":"session.update","session":{
    "instructions":"...", "modalities":["audio","text"], "voice":"Cherry",
    "input_audio_format":"pcm", "output_audio_format":"pcm",
    "turn_detection":{"type":"semantic_vad_ec","threshold":-0.5,"silence_duration_ms":900},
    "input_audio_transcription":{"model":"qwen3-asr-flash-realtime"},
    "tools":[...]}}
  ```
  Readiness is signalled by a `session.updated` frame (timeout ≈15 s).
* Client events: `input_audio_buffer.append` (base64 PCM16 16 kHz mono),
  `input_audio_buffer.commit`, `response.create`, `response.cancel`,
  `conversation.item.create` with `{"type":"function_call_output","call_id",...}`.
* Server events consumed: `response.created`, `response.audio.delta` (base64
  PCM16 24 kHz), `response.audio_transcript.delta`, `response.done`,
  `input_audio_buffer.speech_started/stopped`,
  `conversation.item.input_audio_transcription.completed`,
  `response.output_item.added` (function_call name), 
  `response.function_call_arguments.delta/done`, `error`.
* Semantic VAD EC is the default (`qwen_turn_detection=semantic_vad_ec`,
  `silence_duration_ms=900`, clamped to Alibaba's documented [200, 6000];
  `threshold` -0.5 within the documented [-1.0, 1.0]). Only documented
  client fields (`type`/`threshold`/`silence_duration_ms`) are sent, and
  the adapter validates the negotiated type echoed in `session.updated`
  (handshake fails on mismatch instead of assuming acceptance). The
  provider detects speech start/end (`input_audio_buffer.speech_started/
  stopped`, both carrying the student-turn `item_id`), commits the student
  buffer, and auto-creates the reply. `speech_started` during a tutor
  response is the barge-in: the hub immediately sends `response.cancel`,
  discards that response's gated audio/board sync, preserves the student's
  in-flight input buffer and turn correlation, blocks automatic teaching
  resume while the student speaks, and notifies the client
  (`user.speech_started` with `interrupt:true`, plus `audio.truncated`)
  to flush playback. The hub consumes a provider-created reply for the
  committed-but-awaiting-response turn exactly once (late/duplicate commit
  acks and audio.stop are no-ops) and closes capture on `speech_stopped`
  via `mic.lock` (the client immediately reopens passive listening in VAD
  mode, keeping the recorder continuous). Microphone audio is forwarded
  only while a student turn is open (answer window or hands-free listening),
  including during tutor playback in VAD mode so the provider can hear
  interruptions; browser AEC + the provider's semantic filtering handle
  tutor bleed, and manual mode retains the hard tutor-active block.
  Push-to-talk is the retained fallback: releasing before `speech_stopped`
  sends `audio.stop`, and a bounded watchdog commits
  (`input_audio_buffer.commit` → committed ack → one prompted response)
  only if the provider never auto-commits. Setting
  `qwen_turn_detection=manual` sends `turn_detection:null` (pure
  manual/push-to-talk) and disables all provider-VAD consumption.
* Barge-in is available at any time, not only inside an answer window, and
  needs no button press in VAD mode: continuous hands-free capture lets the
  provider VAD interrupt the tutor (see above). The button path remains as
  fallback: the client checks mic permission, stops local playback, sends
  `session.interrupt`, then captures with `audio.start` reason `barge_in`
  (echo-gated during a short decay; the recorder starts immediately). A
  press during an already-capturing hands-free turn continues the same
  utterance (no buffer clear, no new turn id). Release submits the turn;
  an empty/cancelled barge-in resumes teaching.
* Teaching continues automatically across multiple responses: tool results
  continue per completed response, and plain speech auto-continues are bounded
  by `MAX_AUTO_CONTINUES_PER_TURN=8` per student turn (counted separately from
  tool continuations), with a bounded empty-response recovery. Only
  `wait_for_student` pauses the tutor, and it is the sole trigger for
  `mic.unlock`; local silence detection in the client is the fallback turn-end
  signal, and `user.speech_started` with `interrupt:true` flushes tutor
  playback immediately without touching the running microphone capture.
* **No `conversation.item.truncate` support** on this API. Barge-in is handled
  by `response.cancel` plus a client-side playback flush; `audio.truncated` is a
  backend→client instruction with the client-measured `played_ms`, not a Qwen
  call.
* The API key never leaves the backend.

### Speech-synchronized board reveal (phrase-level)

Board events are published to the client as soon as their tool call commits,
but visibility is synchronized with speech on the client:

* Live `board.event` envelopes may carry `sync: {response_id, anchor_phrase,
  synchronization_mode, event_id, event_sequence}` (transient — never
  persisted in the event payload; replay/snapshot events have no `sync` and
  reveal immediately). `anchor_phrase` is the exact short phrase the tutor
  says as the content is taught (model-supplied via the optional
  `anchor_phrase` tool argument, else derived server-side from the term /
  heading / opening words).
* At audio release the hub sends `board.sync` resolving each anchor against
  the response transcript. Reveal samples come from *causal segment marks*:
  transcript deltas (wire field `delta`) interleave with audio deltas in
  generation order, so each word is marked with the cumulative audio samples
  received when its delta first appeared (`synchronization_mode:
  "causal_segment"`, with `segment_start_sample`/`segment_end_sample` and
  `confidence`). Words past the delta-covered prefix interpolate only inside
  the final segment (`"segment_interpolated"`); with no causal evidence the
  manifest uses sequential placement (`"sequential_fallback"`, low
  confidence). Anchor occurrences resolve in teaching order (a repeated
  anchor binds to the next occurrence). Qwen exposes transcript
  deltas/done and sequenced audio but **no word-level timestamps** — this is
  measured segment alignment, not provider word timing, and never a
  whole-response word-count proportion presented as alignment.
* The client holds synced events until its actual played-sample count
  (native remaining-frames reports + playback clock, never network arrival)
  reaches `reveal_sample`, releasing strictly in board-sequence order.
  Without a manifest sample the client holds until the response completes
  rather than guessing an offset. Interruption/cancel (`audio.truncated`,
  local barge-in) drops the held events of that response and skips their
  sequences; already-revealed content is preserved. `transcript.entry`
  entries carry `response_id` and `is_final`; delta fragments are forwarded
  to the client (not persisted as transcript rows).

### Board world (continuous horizontal canvas)

* The teaching surface is one continuous horizontal world, not a set of
  visible pages. World units match the renderer: `1.0` is one viewport width.
  Every element keeps its `page_index`/`page_id` as a *legacy workspace key*
  (assigned by the backend reducer from the payload stamp or the active
  workspace at its creation sequence), but the client no longer switches
  between pages: all workspaces are composed on one world axis and the
  viewport pans/zooms over them.
* Workspace origins are persisted (`pages[].world_origin_x` and
  `world.origins` in the snapshot document). For lessons written before world
  coordinates, origins are migrated deterministically by packing each
  workspace's real content width (`BoardWorldLayout` in Flutter,
  `world_origins` in `app/board/layout.py`): origins are monotonic, so no two
  workspaces overlap and no history is lost.
* When the next block cannot fit the active workspace's lane, the layout
  engine allocates fresh workspace to the right: a persisted `clear` event
  with `payload.page_transition = true` (`from_page`, `to_page`, `page_id`,
  `transition_id`, `world_origin_x`) advances the writing cursor without
  removing anything. Previous workspaces stay intact and revisitable.
  Nothing is erased to make room. Legacy `clear` events (no marker) keep
  their remove-all meaning for the displayed workspace.
* Two-lane teaching geometry: written explanations (headings, definitions,
  equations, lists, tables) flow down the LEFT lane; diagrams, graphs and SVG
  illustrations flow down the RIGHT lane. The lanes grow independently and
  a long equation or large illustration may span both lanes when the other
  lane is free at that y. Lane constants live in `app/board/layout.py`
  (`TEXT_LANE`/`VISUAL_LANE`) mirrored by `BoardWorldLayout` in Flutter.
* Client protocol: the client follows the newest world position
  automatically and suspends following while the student explores older
  material (`board.viewport_full` is telemetry only). The legacy
  `board.page_transition_request`/`ack` handshake remains for old clients
  and is idempotent by `transition_id`; the world client never needs it.
  `board.clear` (student) routes through the same allocator.

Reliability:
* `audio.delta.sequence` is the Qwen audio chunk order; client may drop late
  chunks but must not stall the pipeline. Reordering that resolves before
  `audio.done` is not a gap. A sequence still missing at `audio.done` discards
  the partial speech (`audio.truncated`) and asks Qwen once for a speech-only
  repeat; Qwen has no audio replay event, so this is regeneration, not
  retransmission.
* Board events are the source of truth and arrive with `sequence`; duplicates
  ignored. On reconnect the client sends `board.backfill` with its last applied
  sequence and then `session.ready` is followed by `board.events`.
* Server keeps a `lease_id` per socket; a newer socket for the same lesson takes
  over (old one gets `session.interrupted` then close 4001).
* Max frame 512 KiB; heartbeat ping every 20 s; close codes:
  `4001` superseded, `4003` forbidden/not owner, `4004` lesson ended,
  `4010` Qwen unavailable.

---

## 6b. Conversation voice WebSocket (MinGPT live voice)

Endpoint: `GET /api/v1/ws/conversations/{conversation_id}/voice?token=<jwt>`
(upgrade to WS). One socket per active conversation voice session. Audio flows
through the backend (the Qwen API key never reaches the client).

This is **distinct** from the classroom lesson WS (`/ws/lessons/{id}`). A
MinGPT conversation id must never be passed to `connect(lessonId: ...)`.

Server→client (JSON text frames unless noted):

| type | payload |
|---|---|
| `connected` | `{lease_id, lesson_id}` |
| `session.ready` | `{lesson_id, student_id, lease_id, conversation_id, conversation_mode, thread_id, audio: {input_sample_rate:16000, output_sample_rate:24000, format:"pcm16", channels:1, turn_detection:"server_vad", mic_locked:false}}` |
| `audio.delta` | `{data: "<base64 pcm16>", sample_rate: 24000, response_id}` tutor speech chunk |
| `audio.done` | `{response_id}` end of a tutor utterance |
| `transcript.entry` | `{entry: TranscriptEntry}` |
| `teacher.state` | `{speaking: bool, listening: bool, thinking: bool}` |
| `session.interrupted` | `{reason, at_sequence}` — superseded by a newer voice socket |
| `session.ended` | `{reason}` voice session ended |
| `error` | `{code, message, retryable}` |
| `pong` | `{t}` |

Client→server:

| type | payload |
|---|---|
| binary frame | raw little-endian PCM16 mono 16 kHz microphone audio (continuous, streamed while the session is active) |
| `session.interrupt` | `{}` — barge-in: server cancels Qwen response, truncates playback |
| `session.end` | `{reason?}` |
| `ping` | `{}` |

### Turn detection

MinGPT voice uses **server VAD** (`turn_detection:"server_vad"`), not the
classroom manual/mic.unlock PTT. The client streams PCM16 continuously while
the session is active; Qwen's server VAD segments turns. Barge-in is supported
via `session.interrupt`.

### Voice tools (Qwen function calling)

The voice session exposes the classroom realtime tools plus voice-specific
note-capture tools. The registry exposes exactly the registered tools; voice
mode adds `note_capture` (below) and does not require blackboard tools unless
topic-learning explicitly needs them.

| tool | purpose |
|---|---|
| `note_capture` | Emit a note candidate during the voice session: `{title, body, kind, concept?}` where `kind ∈ {key_fact, definition, step, correction, action_item, observation}`. Backend persists a `lesson_notes` row (status `ready`) against the conversation and writes educational memory (observation / mastery) when the kind signals a teachable moment. |

### Voice session REST

| method | path | body/query | response |
|---|---|---|---|
| POST | `/conversations/{id}/voice/sessions` | `{}` | `{session_id, conversation_id, thread_id, conversation_mode, course_title, topic_title, subject, ws_path}` |
| POST | `/conversations/{id}/voice/sessions/end` | `{reason?}` | `{ok, conversation_id, thread_id, reason, status, notes[], note_count}` |
| GET | `/conversations/{id}/notes` | — | `[NoteSummary]` — includes voice-captured notes |

Every voice-scoped row is owned by the authenticated `student_id`; the client
never supplies a student id.

---

## 7. Error envelope

```json
{ "error": { "code": "invalid_arguments", "message": "human readable", "details": {...}, "retryable": true } }
```

Codes: `unauthorized`(401), `forbidden`(403), `not_found`(404), `conflict`(409),
`invalid_arguments`(422), `validation_error`(422), `rate_limited`(429),
`qwen_unavailable`(503), `internal_error`(500). UI must show a friendly message
and never leak stack traces.

---

## 8. Database schema and ownership

SQLAlchemy 2.0 async models, PostgreSQL in production (`asyncpg`), SQLite
(`aiosqlite`) allowed only for tests/dev. Alembic owns migrations. LangGraph
checkpoint + Store tables are created by the `langgraph-checkpoint-postgres`
library (`setup()` on startup), **not** by Alembic.

| table | key columns | owner of writes |
|---|---|---|
| `users` | id, email uq, password_hash, display_name, created_at | auth |
| `student_learning_profiles` | student_id PK/FK, level, default_duration_minutes, preferences JSON | profile |
| `student_concept_mastery` | student_id, subject, concept, mastery_level 0–5, status, attempts, correct_answers, misconceptions JSON, updated_at; uq(student_id, subject, concept) | graph/memory |
| `student_learning_observations` | id, student_id, lesson_id, subject, concept, observation, kind, created_at | graph/memory |
| `lessons` | id, student_id, topic, subject, learning_description?, learning_level, duration_minutes, status, current_concept, progress, started_at, last_activity_at, ended_at, board_revision, transcript_id? | lessons service |
| `lesson_plans` | id, lesson_id uq, objectives JSON, concepts JSON, created_at, updated_at | graph/lessons |
| `lesson_checkpoints` | id, lesson_id uq, langgraph_thread_id, state JSON (denormalized resume info), created_at, updated_at | graph (LangGraph checkpoint remains authoritative; this is a **resume index only**) | 
| `lesson_transcripts` | id, lesson_id uq, content JSONB optional | transcript |
| `lesson_transcript_entries` | id, lesson_id, transcript_id, sequence, speaker, text, started_at, ended_at; uq(lesson_id, sequence) | transcript |
| `lesson_board_events` | id, lesson_id, event_id uq, sequence, type, element_id, payload JSON, created_at; uq(lesson_id, sequence) | board service |
| `lesson_board_snapshots` | id, lesson_id, revision, last_sequence, document JSON, created_at; uq(lesson_id, revision) | board service |
| `lesson_assessments` | id, lesson_id, question, expected_answer?, student_answer?, correct bool?, concept, feedback, created_at | graph/lessons |
| `lesson_notes` | id, lesson_id, student_id, title, subject, status, content_markdown, sections JSON, source_transcript_id, generated_by, error, created_at, updated_at | notes service |

Rules:
* `lesson_checkpoints.state` must never be treated as teaching truth — LangGraph
  checkpoint (`thread_id = lesson id`) is authoritative for teaching state.
* Board event history + latest snapshot are the board truth; Flutter reconstructs
  by snapshot@revision then events with `sequence > last_sequence`.
* Snapshots every N=40 events or on session end; keep last 5.
* Every write checks `lesson.student_id == current_student.id`.

---

## 9. LangGraph contract

Thread id = lesson id. State (`LessonState` TypedDict, all JSON-safe):

```python
{
  "lesson_id": str, "student_id": str, "topic": str, "subject": str,
  "learning_level": str, "duration_minutes": int,
  "plan": {"objectives": [...], "concepts": [{"id","title","objectives":[...],"status"}]},
  "current_concept": str|None,
  "completed_concepts": [str], "pending_concepts": [str],
  "understanding_score": float, "assessment_results": [...],
  "student_memory": {...},          # retrieved long-term memory snapshot for prompt
  "board_revision": int, "board_snapshot_ref": str|None,
  "elapsed_seconds": int, "remaining_seconds": int,
  "status": "created"|"live"|"paused"|"completed"|"error",
  "recommended_action": str|None,
  "last_updated": str,
}
```

Nodes: `retrieve_memory` → `plan_lesson` (or `load_plan`) → `teach_step`
(no-op placeholder for between-tool state) → `record_answer` →
`evaluate_and_advance` → `persist_observations` → `finalize_lesson`.
Tool calls invoke the orchestrator which performs `graph.update_state` /
`graph.ainvoke` with the appropriate action, then returns compact JSON.

Long-term memory Store namespaces:
* `("students", student_id, "profile")` → preferences/level history
* `("students", student_id, "concepts")` → per-concept mastery docs
* `("students", student_id, "observations")` → append-only learning observations
Mastery is updated only from evidence (answer evaluation, explicit revisit), with
`mastery_level` clamped 0..5.

---

## 10. Flutter app contract (Dart API surface)

Package name: `pwony`. Entry `lib/main.dart`.

Blackboard module (`lib/blackboard/`) — owner flutter-board, public barrel
`lib/blackboard/blackboard.dart` must export exactly:

```dart
class BoardEvent {           // parsed from JSON per §2/§3
  final String eventId, sessionId, type;
  final int sequence, boardRevision;
  final String? elementId;
  final Map<String, dynamic> payload;
  final List<String> dependsOn;
  final bool animate;
  final DateTime createdAt;
  factory BoardEvent.fromJson(Map<String, dynamic> json);
}

class BoardDocument {        // structured document per §5
  final String sessionId;
  final int revision, lastSequence;
  final Map<String, BoardElement> elements;   // insertion = z-order within level
  BoardDocument.fromJson(Map<String, dynamic> json);
  Map<String, dynamic> toJson();
  BoardDocument apply(BoardEvent event);      // pure, idempotent
  BoardDocument restore(List<BoardEvent> events); // replay
}

class BlackboardController extends ChangeNotifier {
  BlackboardController({BoardEventQueue? queue});
  BoardDocument get document;
  int get appliedSequence;
  bool get isAnimating;
  void loadSnapshot(BoardDocument? doc);
  void enqueue(BoardEvent event);        // ordered queue + idempotency + gap buffer
  void enqueueAll(List<BoardEvent> events);
  void backfill(List<BoardEvent> events); // older events during reconnect
  Listenable get repaint;                // animation ticker neverifier
  Future<void> waitForIdle();
  void dispose();
}

class BlackboardView extends StatelessWidget {  // the tutorial board widget
  const BlackboardView({super.key, required this.controller, this.interactive = true});
  final BlackboardController controller;
  final bool interactive;
}
```

Rendering requirements: layered `CustomPainter`s (background, text, equation,
drawing, graph, annotations), `flutter_math_fork` for LaTeX, progressive stroke
reveal driven by a single `Ticker`/`AnimationController`, `RepaintBoundary` per
level, no WebView/canvas-html/screenshots, normalized→pixel mapping via one
`BoardTransform` (content rect with padding), and chalk-style text rendering
(stroke reveal over glyphs, not whole-widget fade).

Realtime client (`lib/services/realtime_client.dart`): connects §6 WS, exposes
broadcast streams `boardEvents`, `audioDeltas`, `transcriptEntries`,
`lessonStates`, `teacherStates`, `connectionStates`, sends mic PCM16 frames and
control messages. Audio: `record` for 16 kHz PCM16 mic, `flutter_pcm_sound` (or
platform channel) for 24 kHz PCM16 playback; playback and rendering are
independent — never `await` audio before board.

Screens: `lib/features/home`, `notes`, `profile`, `live`; shell with exactly
three `NavigationDestination`s (Home, Notes, Profile). Selecting a notes-list
session shows a modal with **View notes** and **Continue Live Session**. On
lesson end, ask "Would you like me to generate structured lesson notes from this
tutorial?" and only call `POST .../notes/generate` with `consent: true` on yes.

State: no heavy external state framework; `ChangeNotifier`/`ValueNotifier` +
`StreamBuilder` is fine. `http` for REST, `web_socket_channel` for WS,
`shared_preferences` for token. API base URL from `--dart-define=API_BASE_URL`.

---

## 11. Testing gates

* Backend: `pytest` green; coverage of board registry validation, event
  sequencing/idempotency, ownership enforcement, lesson lifecycle, transcript
  persistence, notes consent gate, LangGraph state transitions, board
  reconstruction from snapshot+events.
* Flutter: `flutter analyze` clean; `flutter test` green for pure logic (document
  reducer, coordinate transform, event ordering/gap handling, audio decode).
* Integration: tests inject local Qwen/director stand-ins and a websocket test
  server; production has no offline/fake transport.
* Contract drift: `backend/tests/test_contract_parity.py` asserts every tool name
  in §4 exists in the registry and every event type in §3 is handled by the
  Flutter document reducer list exported from Dart (kept as a checked-in JSON
  fixture `docs/contracts/event_types.json`; Flutter test reads it).

---

## 12. Segment teaching engine (`TEACHING_ENGINE=segment`)

Authority for the motivation: `docs/adr/0001-segment-based-teaching.md`.
Implementation: `backend/app/teaching/`. Example payloads:
`docs/contracts/lesson_segment.example.json`,
`docs/contracts/drawing_request.example.json`,
`docs/contracts/write_request.example.json`,
`docs/contracts/teaching_event.example.json`,
`docs/contracts/board_object.example.json`.

### 12.1 LessonSegment

The teaching model emits progressive segments instead of a whole lesson script.
A segment is validated by `app.teaching.contracts.LessonSegment`:

| field | rule |
|---|---|
| `id`, `lesson_id` | backend-assigned ids, 1–64 chars `[A-Za-z0-9][A-Za-z0-9_.:-]*` |
| `sequence` | ≥ 1, backend-owned lesson position |
| `teaching_goal` | 1–300 chars |
| `speech` | `{text 1–4000, language, delivery_hints}`; hints are flat primitives only |
| `board_operations` | 0–8 items, discriminated by `tool` ∈ {`write`,`draw`}; ≤3 draws; unique operation ids |
| `anchors` | ≤8 `{anchor_id, phrase ≤160, operation_ids, mode}`; every referenced op must exist |
| `completion_policy` | `speech_and_required_board_ops` (default) \| `speech_only` \| `board_ops_only` \| `manual` |
| `speculative` | true only for future queued segments |
| `context_hash` | fingerprint that invalidates speculation when the lesson context changes |

Model-proposed ids are local references; `normalize_segment` remaps them to
server ids and rewrites anchors/triggers. A segment containing any third tool,
SVG, primitive geometry, code or unknown field is rejected before execution.

Speculative generation: the current segment is mandatory, up to two future
segments are optional. A speculative segment is used only if its
`context_hash` matches the current context; otherwise it is dropped.

### 12.2 DRAW (visual teaching tool)

```json
{
  "tool": "draw",
  "operation_id": "op_...",
  "concept": "Newton's second law of motion",
  "drawing_instruction": "Illustrate a box being pushed horizontally with an applied force arrow.",
  "visual_style": "educational_freehand",
  "complexity": "simple|medium|detailed",
  "labels": ["Applied force", "Mass", "Acceleration"],
  "preferred_region": "auto|top|center|left|right|bottom",
  "required": true
}
```

DRAW never carries `svg`, `points`, `path`, `commands` or renderer code. The
orchestrator dispatches it to `SvgDrawingService`, which makes an independent
Qwen 3.7 Flash request and returns a validated SVG. Placement is decided by
the backend (`allocate_region` + `BlackboardLayoutManager`), never by the model.

Validation (`app/board/svg_sanitizer.py`): SVG namespace root; allow-listed
elements/attributes only; no script, `foreignObject`, `image`, `use`, `iframe`,
`style`, animation, event handlers, `href`/`src`, external `url()`, DTD/entities,
unsafe CSS, unbounded dimensions, >600 elements, >400 path commands per path,
>4000 total, >2000 text chars, or >150 KiB. Failure gets exactly one controlled
correction request; then `board.operation.failed` (recoverable) and teaching
continues.

### 12.3 WRITE (textual/mathematical teaching tool)

```json
{
  "tool": "write",
  "operation_id": "op_...",
  "content_type": "heading|subheading|definition|explanation|bullet_list|numbered_steps|equation|chemical_equation|formula|variables|derivation|example|table|note|label",
  "content": "F = ma",
  "format": "plain|markdown|latex|table",
  "style": {"font_size": 38, "emphasis": "normal", "alignment": "left"},
  "placement": {"preferred_region": "auto"},
  "trigger": {"type": "immediate|speech_anchor", "anchor_id": "anc_..."},
  "required": true
}
```

WRITE maps to existing native board events: `write_heading`, `write_text`,
`write_definition`, `write_bullet_list`, `write_equation`. Content is bounded
(5000 chars; LaTeX 1200 chars and no angle brackets). Tables render as aligned
monospace text in this version. Placement uses the backend layout engine; a
full page allocates a persisted fresh page (`clear` with `page_transition`),
never erasure. `speech_anchor` triggers carry the anchor for client-side
reveal; the backend still commits the event immediately so it is never lost.

### 12.4 Board object contract

```
{id, page_id, type: text|equation|svg_illustration|annotation,
 owner: ai|student|system, source_event_id, segment_id, z_index,
 bounds:{x,y,w,h normalized}, content: discriminated union,
 animation:{mode: draw|fade|none, duration_ms}, revision, visibility}
```

Closed content unions: `TextContent`, `EquationContent`,
`SvgIllustrationContent` (validated SVG + hash + viewBox), `AnnotationContent`
(student-only normalized points). `bounds` must fit the board; `type` must
match `content.kind`; AI may never own an annotation.

Internal board management (never exposed as teaching tools): erase AI object,
clear AI layer, highlight, move, resize/update, create page, restore snapshot,
visibility, reorder. Erase/clear refuse student-owned material.

### 12.5 Teaching event envelope

Every teaching event:

```json
{
  "event_id": "tev_<server-generated>",
  "schema_version": "1.0",
  "event_type": "board.svg.ready",
  "lesson_id": "...",
  "segment_id": "... | null",
  "operation_id": "... | null",
  "sequence": 12,
  "timestamp": "2026-12-16T10:00:00.000Z",
  "payload": {}
}
```

Ids and `sequence` (strictly increasing per lesson) are always backend-owned.
Event types:

`lesson.plan.ready`, `lesson.segment.ready`, `lesson.segment.started`,
`lesson.paused`, `lesson.resumed`, `lesson.completed`,
`speech.started`, `speech.audio.delta`, `speech.completed`, `speech.cancelled`,
`board.operation.pending`, `board.write`, `board.svg.ready`,
`board.operation.completed`, `board.operation.failed`,
`student.transcript`, `tutor.interrupted`, `tutor.answer.started`,
`tutor.resumed`, `session.recovering`, `session.restored`.

On the wire each event is one JSON text frame:
`{"type": "<event_type>", "event": <envelope>}` on the existing lesson socket.
Board mutations additionally arrive as ordinary `board.event` frames (the SVG
itself rides the board event; `board.svg.ready` carries only the reference,
sequence and content hash to avoid payload inflation).

### 12.6 Client → server additions

| type | payload | meaning |
|---|---|---|
| `board.operation.ack` | `{operation_id, event_id, sequence, status: rendered\|failed, error?}` | client rendered a segment-engine board operation |
| `teaching.pause` | `{reason?}` | persist cursor and stop the tutor |
| `teaching.resume` | `{}` | resume from the persisted cursor |

Student speech continues to use the existing binary PCM16 frames plus
`audio.start` / `audio.stop`; `audio.stop {submitted:true}` triggers local
Whisper.cpp transcription and the interruption answer. `session.interrupt`
silences the tutor immediately while keeping the interruption stack.

The segment engine advertises `audio.turn_detection: "manual"` in
`session.ready`: the Flutter client uses push-to-talk (red mic control) instead
of passive VAD, so a student turn starts only when the button is pressed
(`audio.start` reason `barge_in`), streams PCM16 frames, and submits on release,
second tap or a detected pause (`audio.stop {submitted:true}`). Automatic
barge-in on local speech is not used in this mode.

### 12.7 Orchestrator state machine

`PLANNING → SPEAKING → (LISTENING → INTERRUPTING → ANSWERING → RESUMING) →
SPEAKING … → PAUSED | COMPLETED`; `RECOVERING` on restore. Nested
interruptions push frames; a frame stores the question and lesson cursor and is
only popped by `resume`. A nested answer never loses the outer question.

### 12.8 Persistence

Additive tables (Alembic `0011_segment_teaching`): `lesson_roadmaps`,
`lesson_segments`, `lesson_segment_operations`, `lesson_speech_utterances`,
`lesson_interruption_frames`, `lesson_teaching_sessions`,
`provider_usage_records`. All are lesson-scoped; SVG payloads stay in the board
event/snapshot log (one copy, referenced by hash), so they survive restarts and
reconnection.

### 12.9 Provider configuration

`TEACHING_ENGINE`, `TEACHING_MODEL`, `TEACHING_BASE_URL`, `TEACHING_API_KEY`,
`TEACHING_TIMEOUT_SECONDS`, `TEACHING_MAX_RETRIES`,
`TEACHING_MAX_CONCURRENCY`, `DRAWING_MAX_CONCURRENCY`,
`DRAWING_TIMEOUT_SECONDS`, `DRAWING_MAX_CORRECTION_ATTEMPTS`,
`DRAWING_CACHE_SIZE`, `TEACHING_SPECULATIVE_SEGMENTS`,
`TEACHING_CONTEXT_RECENT_SEGMENTS`, `SPEECH_PROVIDER`, `GROK_TTS_API_KEY`,
`GROK_TTS_BASE_URL`, `GROK_TTS_VOICE`, `GROK_TTS_STREAMING`,
`GROK_TTS_SAMPLE_RATE`, `WHISPER_BINARY`, `WHISPER_MODEL_PATH`,
`WHISPER_LANGUAGE`, `WHISPER_THREADS`, `WHISPER_TIMEOUT_SECONDS`,
`WHISPER_MAX_CONCURRENCY`. Keys fall back to `QWEN_API_KEY` / `NOTES_API_KEY`
where noted in `docs/ENVIRONMENT.md`.

