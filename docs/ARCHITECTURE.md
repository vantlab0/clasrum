# Architecture

This document explains **why** the system is shaped the way it is. Wire-level
rules live in [`CONTRACTS.md`](CONTRACTS.md); the segment-teaching contracts are
summarized in §12 there and detailed in [`TEACHING_ENGINE.md`](TEACHING_ENGINE.md).

The codebase is mid-migration between two engines:

| engine | selector | status |
|---|---|---|
| Legacy realtime tutor (Qwen Realtime owns teaching) | `TEACHING_ENGINE=qwen_realtime` (default) | working, retained |
| Segment teaching engine (Qwen 3.7 Flash + Grok TTS + self-hosted Whisper + Session Orchestrator) | `TEACHING_ENGINE=segment` | implemented and tested; enable per environment |

Both engines share the same authenticated lesson WebSocket, the same board
event log and the same Flutter renderer. There is no second transport and no
second board implementation.

## 1. Components and responsibility boundaries

| component | owns | never does |
|---|---|---|
| Flutter app | rendering (text, LaTeX, SVG, drawing plans), audio device I/O, microphone capture, local board document, animations, acknowledgements | server state, prompt logic, direct AI access, id/sequence allocation |
| FastAPI backend | auth/ownership, lesson lifecycle, provider custody, contract validation, persistence, orchestration, billing | UI layout, executing model-authored code |
| Qwen 3.7 Flash (teaching) | roadmap, LessonSegments, explanations, student answers, DRAW/WRITE intent | geometry, ids, persistence, direct board mutation |
| Qwen 3.7 Flash (drawing) | one SVG illustration per DRAW request | teaching, speech, board placement |
| Session Orchestrator | lesson cursor, segment queue, speech/board task coordination, interruption stack, completion policy | rendering, provider transport details |
| Grok TTS (`SpeechProvider`) | tutor audio chunks | teaching decisions |
| Whisper.cpp (local transcription) | student speech → text | lesson progression |
| BoardService | append-only board event log, sequence allocation, snapshots, document reduction | teaching decisions |
| LangGraph (legacy path) | pedagogical checkpoint state in the legacy engine | speaking, drawing, board geometry |

Principle: **the teaching model is never the source of truth.** All model output
that changes state passes through a validated, persisted boundary.

## 2. Segment teaching flow

```
Flutter                FastAPI                          Qwen 3.7 Flash
  │ WS connect          │                                    │
  ├────────────────────►│ auth + ownership + billing gate     │
  │◄─ session.ready ────┤ (board snapshot, cursor, audio cfg) │
  │                     │                                    │
  │                     │ Session Orchestrator               │
  │                     ├── roadmap request ────────────────►│
  │                     │◄──────────────── roadmap JSON ─────┤
  │◄ lesson.plan.ready ─┤                                    │
  │                     ├── segment request ────────────────►│
  │                     │◄──── LessonSegment (speech+WRITE/DRAW)
  │◄ segment.ready ─────┤                                    │
  │                     │                                    │
  │                     ├── Grok TTS (speech task) ──► audio.delta
  │                     ├── WRITE → BoardService ────► board.event
  │                     ├── DRAW → drawing request ─────────►│ (independent)
  │                     │◄──────────────── SVG ──────────────┤
  │                     │   validate → board.event (svg_illustration)
  │◄ board.svg.ready ───┤                                    │
  │◄ board.event ───────┤                                    │
  │ ack ───────────────►│                                    │
  │                     │ completion policy satisfied        │
  │                     └── next segment (speculative queue)  │
  │                     │                                    │
  │ student speaks      │                                    │
  │ audio ─────────────►│ local Whisper → interrupt state machine│
  │◄ tutor.interrupted ─┤ (speech cancelled immediately)      │
  │                     ├── answer segment ─────────────────►│
  │◄ tutor.answer.started                                    │
  │◄ tutor.resumed ─────┤ resume from saved lesson cursor     │
```

Key properties:

* Speech and drawing are independent asyncio tasks. Neither awaits the other.
* A DRAW result is delivered the moment it validates, even if its speech
  anchor has passed or the lesson has advanced (`speech_only`).
* The orchestrator, not the model, assigns segment/operation ids, sequence
  numbers, board placement and workspace/world identity.
* Interruption cancels speech and speculative work, never completed board
  objects.

## 3. Legacy realtime flow (retained)

When `TEACHING_ENGINE=qwen_realtime`, `LessonRealtimeHub` keeps the previous
behaviour: Qwen Realtime handles conversation, tool calls and native audio, with
LangGraph checkpointing the pedagogical state. The legacy hub is documented by
`docs/CONTRACTS.md` §6. It remains available so production is never sacrificed
for architectural cleanliness.

## 4. Board model

`BoardDocument` is the durable state: `elements {id → element}` plus
`revision`/`last_sequence`. Every mutation is an append-only
`lesson_board_events` row with a stable `event_id` and per-session `sequence`
allocated inside a transaction. Snapshots (structured JSON, never images) are
written every 40 events (configurable) or on pause/end, keeping the last 5.

Reconstruction: latest snapshot (`document`, `last_sequence`) + events with
`sequence > last_sequence`. Flutter's reducer is pure and idempotent, so replay,
reconnect and duplicate delivery converge to the same document.

Positions are normalized `[0,1]`; `BoardTransform` is the only place normalized
coordinates become pixels.

### Board objects

On top of the event log, the segment engine uses a unified object contract
(`app/board/objects.py`, CONTRACTS §13):

| type | owner | content | rendered by |
|---|---|---|---|
| `text` | ai/system | bounded text + style | native chalk text |
| `equation` | ai/system | LaTeX | `flutter_math_fork` |
| `svg_illustration` | ai/system | validated SVG + hash + viewBox | `flutter_svg`/`vector_graphics` |
| `annotation` | student only | normalized freehand points | board painter |

The content unions are closed (`extra="forbid"`), so no executable rendering
instructions can enter the document. Student annotations are isolated by
ownership: AI management operations refuse to erase them.

## 5. Teaching memory and continuity

* The **lesson cursor** (`LessonCursor`: roadmap section, segment sequence,
  phase, pending question) is the resume position. It is persisted in
  `lesson_teaching_sessions` with the orchestrator snapshot and open
  `lesson_interruption_frames`.
- **Long-term memory** remains the existing student mastery/observation store
  (legacy graph path) and is summarized into a bounded prompt context.
- **Session archive** (transcripts, board events, notes) is independent of the
  engine so it survives state pruning and engine switches.

## 6. Reliability model

| failure | behaviour |
|---|---|
| WS drop | client reconnects with backoff; `session.ready` carries the board snapshot; `board.backfill` replays the gap; teaching session row keeps the cursor |
| backend restart | lesson rows, board events/snapshots, teaching session snapshot and interruption frames survive; the orchestrator restores and emits `session.recovering`/`session.restored` |
| duplicate board event | unique `event_id`/`(lesson, sequence)`; client reducer ignores `sequence <= applied` |
| out-of-order event | client buffers gaps and requests backfill; server emits strictly increasing sequence |
| invalid model output | contract validation rejects it; one bounded repair; nothing executes or renders |
| invalid/unsafe SVG | sanitizer rejects; one controlled correction; then `board.operation.failed` and teaching continues |
| drawing timeout / outage | DRAW fails independently; speech and WRITE continue; recoverable error event |
| TTS outage | `speech.cancelled` with provider error; board teaching continues (honest degradation) |
| transcription failure | interruption still stops the tutor; the question falls back to an explicit "no transcript" prompt |
| duplicate teaching event | backend-owned event ids + per-lesson sequence; client acknowledges idempotently |
| two clients same lesson | segment engine lease: newest socket takes over; old gets `session.interrupted` + close 4001 |
| billing exhausted | `billing.exhausted` + close 4021 (server-side gate, never client-trusted) |

## 7. Ownership and deletion

`lessons.student_id` is the ownership root. Every read/write path resolves the
lesson and compares `lesson.student_id` to the JWT subject; client-supplied ids
are never trusted. `DELETE /api/v1/me/data` cascades lessons → transcripts →
board events/snapshots → notes/assessments and the new teaching tables
(roadmaps, segments, operations, utterances, interruption frames, sessions,
provider usage via `ON DELETE CASCADE`/`SET NULL`).

## 8. Deliberate non-goals

* No second WebSocket transport for teaching events.
* No WebView/HTML/canvas board, no screenshots or image-based board.
* No model-authored executable code, widget trees or arbitrary SVG attributes.
* No duplicate lesson-state copies: board events/snapshots are authoritative
  for the board; the teaching session snapshot is authoritative for the
  segment cursor.
* No automatic structured notes without explicit student consent.
