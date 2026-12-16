# ADR 0001: Segment-based teaching with an independent SVG drawing engine

- Status: Accepted (phased migration; legacy realtime engine retained behind
  `TEACHING_ENGINE=qwen_realtime`)
- Date: 2026-12-16
- Supersedes: the Qwen Realtime-owns-teaching architecture described in
  `docs/ARCHITECTURE.md` prior to this change

## Context

The existing classroom couples four concerns inside one Qwen Realtime session:
teaching decisions, speech synthesis, student ASR and blackboard tool calls.
Board reveals depend on transcript deltas and phrase anchors from that single
stream, and the teaching model can call a large primitive drawing registry.
That works for short conversational turns but has structural problems for long
lessons:

1. Drawing work competes with speech generation in the same session; a slow
   illustration can delay or corrupt the spoken explanation.
2. There is no durable, explicit lesson cursor: interruption recovery relies on
   the realtime provider's conversation state.
3. The model, not the backend, effectively chooses board geometry and identity.
4. There is no provider boundary for speech or ASR, so they cannot be replaced.
5. Every new drawing capability expands the tool surface exposed to the model.

## Decision

Replace the teaching methodology with a **segment-based architecture**:

- **Qwen 3.7 Flash** (chat-completions adapter) becomes the teaching
  intelligence: it produces a roadmap and progressive `LessonSegment`s.
- A **Session Orchestrator** owns the lesson cursor, segment queue, speech and
  board pipelines, interruption stack and phase machine.
- **DRAW** and **WRITE** are the only two teaching tools.
  - DRAW carries a concept and instruction, never SVG. It is executed by an
    **independent Qwen 3.7 Flash request** in `SvgDrawingService`; the SVG is
    strictly validated before it becomes one board object.
  - WRITE carries structured text/LaTeX, placed by the backend layout engine
    and rendered natively by Flutter.
- **Grok TTS** generates tutor speech through a `SpeechProvider`; **student
  transcription** is a separate interface, implemented by self-hosted
  Whisper.cpp (no external ASR provider).
- The blackboard remains deterministic and event-sourced: the teaching model
  never mutates Flutter state directly.

## Why Qwen 3.7 Flash for drawing too

The teaching model already reasons about the concept, the student's level and
what belongs on the board. Reusing it for the illustration prompt keeps the
pedagogical intent consistent while the *request* stays logically independent:
the drawing call has its own provider instance, concurrency limit, timeout,
cache and failure path. The drawing prompt is a separate system prompt and
returns raw SVG, not a segment.

## Alternatives considered

| alternative | why rejected |
|---|---|
| Keep Qwen Realtime as the teacher, add a side-channel drawer | Realtime still owns progression; no explicit cursor; interruption recovery remains provider-state-dependent |
| Let the teaching model emit SVG inline | Huge token cost, blocks speech, bypasses validation, mixes teaching and rendering |
| Let DRAW emit Flutter primitive lists | Couples the model to renderer internals; the requirement is an independent SVG engine with a freehand educational appearance |
| Add dozens of primitive board tools | Tool-selection noise; the model should express intent (draw/write), not geometry |
| New orchestration framework (LangChain, Temporal) | Unnecessary dependency; asyncio + the existing BoardService/event log already provide concurrency and durability |
| One model call that returns the whole lesson script | No interruption resumption, no speculation invalidation, large context cost |

## Consequences

Positive:
- Speech and drawing are independent; a late illustration is still delivered.
- Interruptions preserve completed board objects and an explicit cursor.
- Every event has a backend-owned id and sequence; recovery is deterministic.
- Providers (teaching, speech, transcription) are replaceable adapters.
- Speculative segments are cancellable and invalidated by a context hash.

Costs / risks:
- More moving parts: orchestrator, segment persistence, speech/transcription providers.
- Anchor alignment without provider word timestamps is approximate; the
  deterministic fallback is explicitly labelled, never presented as exact.
- Two engines coexist until the segment engine is enabled everywhere; the
  legacy hub remains the default to avoid breaking working lessons.
- The Grok TTS endpoint must be verified against real credentials before
  production; Whisper.cpp runs locally and was verified on the backend host.

## Migration rules

1. Do not delete legacy infrastructure until the replacement is tested.
2. `TEACHING_ENGINE=segment` selects the new engine on the same WebSocket.
3. Board content keeps the same event log and Flutter reducer; new objects are
   ordinary `write_*` / `svg_illustration` events.
4. Database changes are additive (Alembic `0011_segment_teaching`).
