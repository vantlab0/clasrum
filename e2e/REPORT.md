# Clasrum production E2E test & recording report

Date: 2026-12-22 · Target: https://mingbai.vantlabltd.com (production VPS, this host)

## What was run

A Playwright (1.66.1) end-to-end run against the production web app, fully
recorded:

* **Desktop** run: 1440×900 Chromium, full lesson.
* **Mobile rotated** run: 844×390 landscape viewport with touch emulation
  (the live board is landscape-only), full lesson.
* Flow per run: topic entry → lesson setup → **subject / methodology /
  objective selection** → Start Learning → board → microphone enable →
  **pen stroke** and **text note on the board** → tutor response → exit.
* The microphone is synthesized speech (espeak-ng WAV) fed through Chromium's
  fake audio capture, so the real tutor can hear a real utterance without a
  physical device.
* **Audio included**: the tutor's voice is captured from a PulseAudio null
  sink and muxed with the Playwright video into `session.mp4`.

Recordings (video + tutor audio, plus extracted frames, milestone screenshots,
`summary.json` and the raw WebSocket board frames):

| run | recording | length |
|---|---|---|
| Desktop, after fixes | `artifacts/2026-12-22T20-09-59-desktop/session.mp4` | 5:29 |
| Mobile rotated, after fixes | `artifacts/2026-12-22T20-19-20-mobile/session.mp4` | 5:21 |
| Desktop, before fixes (evidence of the two live defects) | `artifacts/2026-12-22T19-10-42-desktop/session.mp4` | 4:41 |

Reproduce with:

```bash
cd e2e
node run.mjs desktop   # or: node run.mjs mobile
```

## Issues found and fixed (deployed to production)

1. **Subject & methodology selector was dead in production (HTTP 404).**
   The deployed web bundle called `GET /api/v1/teaching-profiles`, but the
   backend process was started before that router existed, so the setup sheet
   showed "Could not load teaching options (HTTP 404)." The code was already
   in the repo; production was simply running an older process. Restarted
   `clasrum.service` → the picker now lists all subjects/methodologies/
   objectives.

2. **Student drawing was always rejected by the backend.**
   `StudentOpEnvelope` declared a field named `op` whose type is a
   discriminated union keyed on `op`. Pydantic therefore expected a nested
   `{"op": {"op": "ink", ...}}` document, while the client correctly sends
   `{"op": "ink", ...}`. Every ink/shape/text operation failed with
   `invalid student operation: Input should be a valid dictionary...`.
   Fixed by making the envelope a `RootModel[StudentOp]`
   (`backend/app/board/student_ops.py`, `backend/app/voice/lesson.py`) and
   added `backend/tests/test_student_ops.py`.

3. **Student annotations disappeared right after being drawn.**
   The server echo of a student operation crashed the client with
   `Unsupported operation: 'add': Cannot add to a constant list`:
   `_StudentAction.elementIds` defaulted to a `const []` and the echo handler
   does `elementIds.add(elementId)`. The exception aborted the event before it
   reached the board document, so the stroke vanished. Fixed with a growable
   default in `app/lib/features/live/student_board_controller.dart` and added
   `app/test/student_board_controller_test.dart` and
   `app/test/student_annotation_replay_test.dart`.

4. **The text tool could never be used by tapping.**
   The board only handled pan gestures; a tap with the Text tool did nothing
   (the dialog only appeared if the student dragged past the touch slop).
   Added an `onTapUp` handler in `app/lib/features/live/live_screen.dart`.
   Verified in the recordings: one tap opens "Add text" and the note persists.

The fixed web bundle was rebuilt and redeployed
(`app/build/web_root`, previous build backed up), and the backend was
restarted with the fixed code.

## Verification from the recordings

* Teaching profile applied and stored: `mathematics / step_by_step /
  learn_topic` (desktop) and `... / solve_question / worked` (mobile).
* Student board events persisted in production: `draw_path` and `write_text`
  with `owner: student` (e.g. board sequences 9 and 12 on the desktop run).
* On the mobile run the tutor **heard the synthetic student** and answered:
  the transcript contains the student turn "I wrote one half plus one third
  equals two fifths on the board. Is that correct?" followed by the tutor's
  "Ooh, I love the confidence! But let me gently check that with
  you. Two fifths would mean..." (twice). The desktop run got no student turn
  (the utterance landed while the tutor was speaking continuously).

## Open issues (documented, not changed)

1. **Lessons stay `status=live` forever after an abrupt disconnect.**
   Billing sessions are ended correctly, but several lessons from closed
   browser sessions remain `live` with no `ended_at` (e.g.
   `112507c2…`, `cfcde232…`). A graceful Leave marks the lesson completed.
   Needs a lifecycle decision/reconciler; not changed here.
2. **Uncaught async errors during microphone bursts.**
   The final runs logged 243 (desktop) and 1141 (mobile) page errors, exactly
   one per binary audio frame sent, in 9 s bursts. The app kept working
   (speech was transcribed), and the minified stack points at app code
   (`main.dart.js:4599`, `53838`, …). Needs a debug/profile build to map the
   stack; left open.
3. **Intermittent DRAW failures.**
   Journal shows `drawing.svg.invalid` ("no `<svg>` root element", then
   "unsupported svg element 'filter'") from the illustration model. The
   existing one-shot correction retry handled it in other turns; this is a
   provider-quality issue, not a sanitizer defect.
4. **`lessons.subject` is NULL even when a subject category was chosen.**
   The profile is stored in `session_metadata.teaching_profile`, but the
   denormalized `subject` column is not written. Minor data-consistency gap.
5. **Avatar iframe requests abort on teardown** (`avatar.html/js/css`
   `net::ERR_ABORTED`) — harmless; the files exist and load when the overlay
   is active.
6. Harness note (not an app bug): overriding the Chromium user agent with an
   Android UA in headless mode stops Flutter's accessibility placeholder from
   enabling semantics; the mobile run therefore emulates the viewport and
   touch only.

## Round 2 - Android device feedback

Reported from a real Android session:

1. **Tutor audio goes silent after a board write, then resumes 30-60 s
   later while the board keeps writing.** Most likely trigger: the phone
   speaker's own output reaches the mic, clears the fixed local barge-in
   threshold and flushes tutor playback. The response is then marked stale,
   so its remaining audio deltas are dropped while already-released board
   events keep animating. Mitigation: the local barge-in peak floor now
   follows the tutor's current output level (`MicCaptureGate
   .bargeInPeakThreshold`), and the flush diagnostic records peak + tutor
   level. A device `logcat` of a recurrence is still needed to confirm.
2. **Sparse regions: a column containing only a title before content opens
   to the right.** The layout reserved conservatively estimated heights even
   when the client had measured the real painted bounds, and a heading could
   be stranded at the bottom of a column. The engine now uses measured bounds
   for every element and moves a heading to the next region when less than
   `MIN_HEADING_FOLLOW_HEIGHT` remains below it.

## Code changes

```
 .gitignore                                            | 4 ++
 app/lib/features/live/live_screen.dart                 | 8 ++
 app/lib/features/live/student_board_controller.dart    | 4 +-
 backend/app/board/student_ops.py                       | 12 +--
 backend/app/voice/lesson.py                           | 2 +-
 + new: backend/tests/test_student_ops.py
 + new: app/test/student_board_controller_test.dart
 + new: app/test/student_annotation_replay_test.dart
 + new: e2e/ (Playwright harness)
```

Test results: backend suite **283 passed**; Flutter suite **383 passed**
(`flutter test`).
