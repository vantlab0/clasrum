# Interruption lifecycle

Implementation: `SessionOrchestrator` (`interrupt`, `cancel_active_speech`,
`_answer`, `resume`) in `backend/app/teaching/orchestrator.py`.

## State machine

```
PLANNING → SPEAKING → LISTENING → INTERRUPTING → ANSWERING → RESUMING → SPEAKING
                ↘ PAUSED ↗                              ↘ COMPLETED
RECOVERING (restore) → SPEAKING
```

## Sequence on student barge-in

1. `audio.start {reason: barge_in|listen}` → `cancel_active_speech`:
   - mark the active utterance cancelled;
   - `SpeechCoordinator.cancel` stops TTS streaming;
   - cancel the speech and monitor tasks;
   - flush client playback (`audio.truncated` / `speech.cancelled`);
   - clear speculative/queued segments;
   - **never touch completed board objects**.
2. `audio.stop {submitted:true}` → `interrupt(audio=...)`:
   - Whisper transcribes the turn (`student.transcript`);
   - a frame `{id, depth, question, cursor}` is pushed on the interruption stack
     and persisted;
   - `tutor.interrupted` is emitted;
   - a **fast spoken answer** is generated first (a short speech-only model
     call) and sent to TTS immediately; `tutor.answer.started` carries
     `requires_board_action` and `fast_answer: true`;
   - only when `requires_board_action` is true is a full WRITE/DRAW segment
     generated afterwards (`fast_answer: false`) with the student's concern
     and the board request.
3. When the answer settles, `resume` pops the frame and emits `tutor.resumed`;
   the lesson loop restarts from the saved cursor and regenerates the
   interrupted segment (completed board content remains).

## Nesting

A second question during an answer pushes a second frame (depth 2). The first
question and its cursor remain on the stack. Generation counters ensure only
the newest answer owns the resume path; when it finishes, the outer question is
answered again with the nested answer in context, then the lesson resumes.
Depth is bounded (default 8).

## What is cancelled vs preserved

| cancelled | preserved |
|---|---|
| active TTS stream | completed WRITE objects |
| queued/speculative segments | completed SVG illustrations |
| stale future board operations | in-flight DRAW tasks of the current segment (late arrival still displays) |
| held board reveals for the utterance | last acknowledged board sequence |

## Persistence

Each frame is written to `lesson_interruption_frames` and the cursor snapshot to
`lesson_teaching_sessions`. After a restart, `SessionOrchestrator.from_snapshot`
restores the stack and `recover()` emits `session.recovering`/`session.restored`.

## Tests

`backend/tests/test_session_orchestrator.py` covers immediate stop, board
preservation, resume, nested stack preservation, ack and snapshot recovery.
