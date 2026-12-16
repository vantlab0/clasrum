# Teaching engine (segment-based)

Implementation: `backend/app/teaching/`. Contracts: `docs/CONTRACTS.md` §12.
Decision record: `docs/adr/0001-segment-based-teaching.md`.

## Responsibility split

| layer | module | owns |
|---|---|---|
| Teaching intelligence | `providers.QwenFlashProvider` | roadmap, segments, answers, DRAW/WRITE intent |
| Coarse plan | `planner.LessonPlanner` | `LessonRoadmap` (2–12 sections) |
| Progressive teaching | `segments.LessonSegmentGenerator` | current segment + ≤2 speculative |
| Visual teaching | `drawing.SvgDrawingService` | independent SVG generation |
| Text teaching | `writing.BlackboardWriteService` | structured WRITE → board events |
| Lifecycle | `orchestrator.SessionOrchestrator` | cursor, queue, tasks, interruptions |
| Identity/ordering | `events.EventFactory` / `EventSequencer` | event ids + per-lesson sequence |
| Durability | `persistence` | roadmaps, segments, ops, speech, stack, cursor |

## Segment lifecycle

1. `LessonPlanner.generate` returns a validated roadmap (one repair attempt).
2. `LessonSegmentGenerator.generate` returns `SegmentBatch{segment,
   speculative_segments}`. Ids are remapped server-side; speculative segments
   are tagged with the context hash.
3. The orchestrator starts **three concurrent tasks per segment**: speech,
   one task per board operation, and a completion monitor.
4. The monitor applies the segment's `completion_policy`. The teaching loop
   advances only after the policy is satisfied (or after an interruption).
5. Speculative segments are reused only while their `context_hash` matches.
   Any interruption, student question or cursor change invalidates them.

## Context compaction

Prompts contain: lesson topic/level, current roadmap section and objectives,
next section title, next segment number, up to six summarized recent segments
(goal + said + board ops, each truncated), up to twelve board summary entries,
and the current student question. The full transcript and full board document
are never resent.

## Failure policy

- Invalid model output → one repair request with the validator message.
- Two failures → `ContractValidationError`; the orchestrator pauses after three
  consecutive generation failures (`lesson.paused`) instead of spinning.
- Provider 429/5xx/timeout → bounded exponential retry in the adapter.
- DRAW/TTS/transcription failures are isolated: the lesson continues with an explicit
  recoverable event.

## Tests

`backend/tests/test_teaching_contracts.py`,
`test_teaching_planner_segments.py`, `test_session_orchestrator.py`,
`test_teaching_events.py`, `test_teaching_contract_fixtures.py`.
