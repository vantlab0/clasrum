# Clasrum Architecture

Clasrum is a native Flutter classroom with a speech-to-speech AI tutor that
teaches on an infinite horizontal blackboard.

```
┌──────────────────────── Flutter (Android / iOS / Web) ─────────────────┐
│ Home · Notes · Profile                Live classroom                    │
│   │ REST /api/v1                      │ WS /api/v1/ws/lessons/{id}      │
│   │                                  ├── board events → world painters  │
│   │                                  ├── audio deltas → PCM playback     │
│   │                                  └── transcripts / teacher state     │
│   │          BoardDocument · BoardTransform · BoardViewportController    │
└───┼──────────────────────────────────┼──────────────────────────────────┘
    ▼                                  ▼
┌──────────────────────── FastAPI backend ───────────────────────────────┐
│ auth/ownership · leases · billing · transcripts · snapshots             │
│   │                                                                    │
│   ├── Grok Live Voice gateway ──► wss://api.x.ai/v1/realtime            │
│   │      (speech-to-speech, server VAD, WRITE/DRAW tools)                │
│   │                                                                    │
│   ├── Board tool executor ──► world layout engine ──► board event log    │
│   │                                                                    │
│   └── DRAW ──► Qwen 3.7 Flash ──► SVG sanitizer ──► svg_illustration     │
└────────────────────────────────────────────────────────────────────────┘
                    PostgreSQL (lessons, board events, snapshots, notes)
```

There is exactly **one** teaching architecture. The previous Qwen Realtime
engine and the segment-based teaching engine were removed; no `TEACHING_ENGINE`
switch remains.

## 1. Component responsibilities

### Flutter (`app/`)

* Owns the whole mobile experience, the native blackboard rendering engine,
  microphone capture, PCM playback, board gestures and the horizontal camera.
* Renders text, LaTeX, tables and SVG natively (`CustomPainter`,
  `flutter_math_fork`, `flutter_svg`). There is no WebView, no Excalidraw and no
  separately hosted whiteboard.
* Speaks only the application protocol in `docs/CONTRACTS.md` §7; Grok event
  names never cross into the client.

### FastAPI (`backend/`)

* Authentication/authorization, lesson ownership and leases.
* Grok realtime WebSocket gateway and tool execution.
* Qwen request orchestration for DRAW.
* Board validation, world-coordinate layout authority and persistence.
* WebSocket event distribution, snapshots, replay and backfill.
* Billing and provider usage accounting.
* MinGPT conversation voice through the same Grok adapter.

### Grok Live Voice

The conversational agent: real-time speech-to-speech, natural turn taking,
interruption handling, and the decision to call `write_to_board` or
`draw_on_board`. Configured with `GROK_LIVE_MODEL` (default
`grok-voice-latest`) and `GROK_LIVE_VOICE`.

### Qwen 3.7 Flash

An independent text-model provider used for educational SVG illustration
authoring when DRAW is requested, plus the existing structured-notes features.
It receives a natural-language drawing description and returns SVG. It never
controls board coordinates or conversation state.

## 2. The continuous board world

### 2.1 Coordinate model

* `x ≥ 0`, unbounded to the right, in **board-height units**.
* `y ∈ [0, 1]`, the fixed vertical content area.
* One world unit = one viewport height, so x and y share one scale and the
  board never stretches with the device aspect ratio.
* `cameraY` is the constant 0. `cameraX` is the only camera axis. The visible
  world width is `viewportWidth / viewportHeight`.
* One authoritative transform (`BoardTransform`) maps world → pixels for every
  renderer, hit test, SVG placement, text measurement and annotation.
* The painter clips to the board bounds; the spatial index culls everything
  outside the camera slice, so lesson length never costs full-board repaints.

### 2.2 Layout engine (`backend/app/board/layout.py`)

The backend is the placement authority. A layout pass reads the world-projected
document and:

1. measures the element (text style metrics mirror Flutter's
   `ChalkTextStyleSpec`; equations and tables have their own estimators),
2. tries to place it below the preceding content in the current reading column,
3. lets an illustration sit beside the explanation it belongs to when the
   remaining horizontal space allows it (semantic `related_to` / side hint),
4. scans downward for the first collision-free slot,
5. when the column is full, opens a new region to the right of everything
   written so far and continues at the top,
6. reserves the rectangle atomically and persists a durable flow cursor in the
   element payload (`layout_cursor`), so placement is deterministic across
   reconnects without mutable document state.

Concurrency:

* `board_layout_lock(lesson_id)` serialises placement+commit in one process.
* A slow DRAW reserves its provisional region (`reserve_world_region`) before
  releasing the lock for generation; a concurrent WRITE sees it as an obstacle.
* `BoardService.append_event` re-validates at commit time against the
  persisted document (the cross-process guard) and relocates a stale position
  into free world space instead of persisting an overlap.

Nothing is ever erased to make room. The world simply extends to the right.

### 2.2b Responsive profiles

`BoardProfile.forViewport` (Flutter) and `LayoutProfile.from_viewport`
(backend) derive `mobile_landscape`, `tablet` or `desktop` from the real
viewport dimensions. They share typography multipliers, pixel floors/heading
caps, reading-column width, margins, gaps, a reserved bottom control band and
a text safety factor. Flutter reports the viewport in `board.layout_context`;
the backend applies the same profile before reserving space. Desktop constants
remain the previous values.

### 2.3 Viewport (`BoardViewportController`)

* `cameraX`, fixed `cameraY = 0`, no zoom.
* Manual drag pans horizontally; drag right reveals earlier content, drag left
  explores later content.
* Auto-follow tracks the newest AI content and animates (never jumps) when a
  new writing region appears.
* Manual exploration suspends following; the AI keeps writing in the
  background. "Back to live" explicitly returns to the newest content.
* Navigation clamps to `[0, maxCameraX]`; the last camera position can be saved
  and restored.

### 2.4 Legacy migration

Old documents are projected at read time with `LEGACY_ASPECT = 16/9`; page
origins come from persisted workspace origins or deterministic content packing.
The same formula exists in `backend/app/board/world.py` and
`app/lib/blackboard/model/board_world.dart`, so backend and client agree.
Historical events, snapshots and Alembic migrations are never deleted.

## 3. Voice session lifecycle

```
Flutter                FastAPI                         Grok
  │ connect + token      │                               │
  ├─────────────────────►│ auth + ownership + lease       │
  │                      ├──────────────────────────────►│ connect (server-side key)
  │                      │◄──────────────────────────────┤ session.created
  │                      ├──────────────────────────────►│ session.update
  │                      │◄──────────────────────────────┤ session.updated
  │◄── session.ready ────┤                               │
  │◄── mic.unlock ───────┤                               │
  ├── PCM16 frames ─────►├── input_audio_buffer.append ──►│
  │                      │◄── speech_started / stopped ───┤ server VAD
  │                      │◄── audio + transcript deltas ──┤
  │◄── audio.delta ──────┤                               │
  │◄── transcript.entry ─┤                               │
  │                      │◄── function_call arguments ────┤
  │                      ├── execute WRITE/DRAW            │
  │                      ├── board event → Flutter         │
  │                      ├── function_call_output ───────►│
  │                      ├── response.create (continue) ──►│
  │◄── board.event ──────┤                               │
```

* The microphone is hands-free: one unlock at session start, server VAD
  segments turns, and barge-in cancels the active response.
* Tool execution is asynchronous relative to the event stream, but a
  continuation is requested only after every call of that response settles.
* Results are cached per `call_id`, so replayed function calls never execute
  twice.
* Interruptions cancel uncommitted generation; committed board content is
  never rolled back.
* On provider disconnect the adapter reconnects with bounded attempts and the
  provider conversation id when resumption is enabled. The board is restored
  from snapshot + event log, so no board operation is lost.
* Billing runs as a prepaid-minute ticker on the lesson socket; when the
  subscription pool is exhausted the lesson ends server-side and the socket
  closes with code `4021`.

## 4. Board event pipeline

`Grok tool call → BoardTools validation → world layout → BoardService.append_event
→ DB transaction (sequence allocation, idempotency, commit-time guard) →
publish to live sockets → Flutter BoardDocument reducer → native painter`.

Properties:

* append-only, gap-free per-lesson sequences,
* stable event/element ids and idempotent `event_id` replay,
* snapshot + replay + backfill for reconnect,
* soft deletion so replay is stable,
* the AI never touches widgets and the client never allocates ids.

## 5. Tools exposed to Grok

Exactly two (see `docs/CONTRACTS.md` §5):

* `write_to_board` — structured teaching content (headings, paragraphs,
  definitions, bullet/numbered lists, tables, LaTeX equations, style, colour,
  alignment, groups).
* `draw_on_board` — a natural-language illustration brief executed by Qwen
  Flash, sanitized, placed and persisted as one `svg_illustration` object.

No shell, SQL, filesystem, HTTP, graph primitive or SVG-authoring tool is
exposed.

## 6. Security and reliability

* API credentials are backend-only; Flutter receives lesson-scoped JWTs.
* Every lesson/board/transcript/note write verifies ownership.
* Tool arguments are validated by closed pydantic schemas before any mutation.
* SVG is sanitized by an allow-list: no scripts, `foreignObject`, `image`,
  `use`, external `url()`, DTD/entities, event handlers, unbounded dimensions or
  excessive complexity.
* Request timeouts and bounded retries wrap Grok, Qwen and the drawing cache.
* Idempotency: board `event_id`, tool `call_id` cache, sequence uniqueness.
* Session leases: a newer socket supersedes an older one (close `4001`).
* WebSocket disconnects are handled; mic interruptions cancel playback;
  active Grok responses are cancelled on barge-in; committed content survives.
* Provider usage and failures are logged/recorded.

## 7. What was removed and what was kept

Removed:

* Qwen Realtime teaching engine (`app/realtime/`, adapter, VAD/response gating,
  rollover, page-transition protocol),
* segment teaching engine (`app/teaching/` planner, segments, orchestrator,
  speech/TTS, Whisper transcription, session board/writer),
* Grok TTS and Whisper.cpp ASR flows,
* page-based board navigation, two-lane layout and vertical board scrolling,
* `TEACHING_ENGINE` switching and its debug REST endpoints.

Kept:

* authentication, ownership, Supabase compatibility, notes, flashcards, quiz,
  videos, courses, uploads, profile, subscription/billing and the LangGraph
  lesson state/memory,
* board event log, reducer, snapshots, replay and historical event rendering,
* SVG sanitizer and the Qwen Flash SVG drawing service,
* Flutter native renderers (chalk text, LaTeX, tables, SVG, drawing plans),
  audio capture/playback and caching infrastructure.

## 8. Database ownership

| data | owner | notes |
|---|---|---|
| users, profiles, mastery, observations | auth/graph | unchanged |
| lessons, plans, checkpoints | lessons/graph | checkpoint is a resume index |
| board events and snapshots | board service | source of board truth |
| transcripts | lesson transcript service | append-only |
| notes | notes service | structured notes + voice captures |
| subscriptions/usage | billing | prepaid-minute gate |
| provider usage | voice bridge | per-lesson counters |

## 9. Non-goals

* No vertical board scrolling, page boundaries or page navigation.
- No Excalidraw, embedded WebView whiteboard or externally hosted board.
* No second teaching engine or provider switch.
* No model-authored Flutter widgets, executable rendering instructions or
  low-level drawing commands from Grok.
