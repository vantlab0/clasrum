# Realtime Tutor Multiple-Response Investigation

Repository: `vantlab0/clasrum`. Scope: live AI tutor realtime response lifecycle.
Method: full-source trace of the realtime hub, Qwen transport, and Flutter client;
empirical reproduction harnesses against the real `LessonRealtimeHub`; existing +
new regression tests. **No UI redesign, no model change, no unrelated rewrites.**
Pre-existing uncommitted working-tree changes were left untouched.

Backend hub: `backend/app/realtime/hub.py`
Qwen transport: `backend/app/realtime/qwen_adapter.py`
Router: `backend/app/realtime/router.py`
Frontend: `app/lib/services/realtime_client.dart`,
`app/lib/features/live/live_screen.dart`,
`app/lib/features/live/ai_audio_playback.dart`

---

## TL;DR — Verdict

**The seven consecutive response IDs in one tutor turn are, on the evidence
available from source, *legitimate segmented teaching*, not accidental duplicate
`response.create`.** The architecture deliberately splits one teaching turn into
multiple realtime responses and chains them automatically. Seven is within the
configured cap. Multiple response IDs are **not**, by themselves, a bug.

**However**, a separate, *proven* concurrent-creation gap existed in the single
scheduler: `_request_response`. The pending-ack guard
(`response_request_pending`) auto-releases after
`RESPONSE_CREATED_GUARD_SECONDS = 1.0s`, and `_request_response` did **not**
re-check `response_create_in_flight` or any "create outstanding awaiting
`response.created`" flag, nor re-validate its reservation before sending
`response.create`. When Qwen is slow/absent to emit `response.created`, a second
caller (e.g. `_schedule_startup_watchdog`, `_request_teaching_continuation`,
`_maybe_auto_continue`, `_prompt_text`, `_on_audio_buffer_committed`) could issue
a **second `response.create` before the first was acknowledged** → concurrent
responses → extra response IDs. I reproduced this end-to-end (count rose to
2/3; under 60-way concurrency with a 5s ack delay, `create_response` was called
many times) **and fixed it** with a minimal hardening (see "Fixes"). This
explains *accidental duplicate* responses in degraded/race conditions; it is
**not** the cause of the observed well-formed seven-response chaining, which
occurs even with a perfectly responsive Qwen.

No accidental per-response duplicate was found in the normal working-Qwen path:
per completed `response.done`, at most one continuation is created.

---

## Phase 1 — Every code path capable of creating a realtime response

In manual turn-detection mode (`qwen_adapter.build_turn_detection` always
returns `None`; `session.update` sends `turn_detection: null`,
`qwen_adapter.py:93-115`, `connect` hardcodes `turn_detection = None`
`qwen_adapter.py:97`), **Qwen only starts a response when the client sends
`{"type": "response.create"}`**. `conversation.item.create`,
`conversation.item.create` with `function_call_output`, `input_audio_buffer.*`,
`response.cancel` do **not** create a response. There is no server-side VAD
auto-start. So the question reduces to: who sends `response.create`?

### Production code paths that send `response.create`

**P1 — `LessonRealtimeHub._request_response` (the single authoritative scheduler)**
`backend/app/realtime/hub.py:2305`, sends `socket.qwen.create_response()` at
`hub.py:2448`. `QwenRealtimeSession.create_response` emits
`{"type":"response.create"}` `qwen_adapter.py:162-165`. **Every** app-generated
`response.create` goes through `_request_response` (hub.py:103 comment; grep
confirms no other hub caller of `create_response`).
- Checks `waiting_for_student`/`lesson_finished`/`closed`/`qwen is None`
  (hub.py:2319-2333).
- Serialized with `socket.response_request_lock` (hub.py:2339).
- Refuses if `active_response_id is not None` **or** `response_request_pending`
  **or** `response_create_in_flight` **or** `response_create_awaiting_created`
  (hub.py:2344-2367; in-flight/awaiting checks added by this change).
- Refuses if any unresolved, non-finalized, non-discarded gate has unresolved
  audio (`has_unresolved_audio`) (hub.py:2368-2379).
- Cooldown `RESPONSE_REQUEST_COOLDOWN_SECONDS=0.5` unless `force`
  (hub.py:2380-2393; hub.py:105).
- `before_create` invoked only after guard reserved (hub.py:2413-2431).
- Re-validates reservation still ours before send (`still_reserved`,
  hub.py:2434-2445; added).
- `asyncio.wait_for(..., CREATE_RESPONSE_CALL_TIMEOUT_SECONDS=10.0)`
  (hub.py:2446-2451; hub.py:102).
- `_response_request_pending` cleared on `response.created`
  (`_clear_response_request_guard`, hub.py:2155, called hub.py:1203-1216) or
  1.0s timeout `_response_request_guard` (hub.py:2182-2216;
  `RESPONSE_CREATED_GUARD_SECONDS=1.0`, hub.py:99). `response_create_in_flight`
  cleared in `finally` (hub.py:2476-2479; `before_create` now covered).
- **Trigger callers** (only callers of `_request_response`):

  - **C1 `_request_teaching_continuation`** `hub.py:2218` → `_request_response`
    `hub.py:2278`. `force=True` default. One continuation per origin response:
    `continuation_by_response` (hub.py:350, checked hub.py:2241, added
    hub.py:2286-2293). Two callers:
    - **C1a tool continuation** `_finalize_response`, reason `tool_continuation`
      `hub.py:3341`, only when `lifecycle.has_function_call` **and**
      `lifecycle.function_call_executed_ok is True` **and** `gate.calls_settled_successfully()`
      **and** no flow-control call (`_gate_has_flow_control_call`:
      `wait_for_student`/`lesson_finish`, hub.py:3059-3065) **and** startup board
      ready **and** not `waiting_for_student`/`lesson_finished`/closed; mutually
      exclusive with `_maybe_auto_continue` (`return`, hub.py:3356); ordered
      after `_flush_audio_buffer`. Requires `origin_response_id`.
    - **C1b auto-continue** `_maybe_auto_continue` `hub.py:3637` → reason
      `auto_continue` `hub.py:3700`. Fires once per completed `_finalize_response`
      for a response with `has_audio or has_text` **and not** `has_function_call`
      **and not** failed/cancelled **and not** `waiting_for_student`/`lesson_finished`
      **and** `active_response_id is None` **and** startup board ready **and**
      `AUTO_CONTINUE_COOLDOWN_SECONDS=1.0` (hub.py:78) **and**
      `continuations_this_turn < MAX_AUTO_CONTINUES_PER_TURN=8` (hub.py:77,
      check hub.py:3693). `origin=response_id`.
  - **C2 `_prompt_text`** `hub.py:2480` → `_request_response(force=True)`
    `hub.py:2511`. `request_response=True` default (no caller passes False).
    Prompt sent via `before_create`. Callers:
    - `_on_audio_buffer_committed` **C2a student-answer** reason
      `student_answer_commit:<turn>:<req>` `hub.py:1142`, after one committed
      student turn (`committed_turn_ids`, `pending_commit_turn_id`, hub.py:1152-
      1167); exactly one `response.create` per committed `input_audio_buffer.committed`.
    - `_maybe_start_initial_teaching` **C2b initial teaching** reason
      `initial_teaching` `hub.py:3418`, `hub.py:3558`, once per lesson/lease,
      guarded by `_startup_locks`, `_startup_active_lease`, `_startup_completed_lessons`,
      `_startup_board_ready`, `initial_teaching_started`, `active_response_id`,
      and `_request_response`. `_schedule_startup_watchdog` scheduled `hub.py:719`.
    - `_finalize_response` **startup recovery nudges** reason
      `startup_recovery_no_board_call` `hub.py:3287`, `startup_recovery_board_failed`
      `hub.py:3305`, only while `can_nudge` (not waiting/finished/closed, no
      active response, no board yet, `startup_nudge_count<3`, 3s spacing,
      `director_busy` false); sets `recovery_nudged` → skips auto-continue `hub.py:3319`.
    - `_schedule_startup_watchdog` **C2d startup watchdog nudges** reason
      `watchdog_nudge_start`/`watchdog_nudge_board_intent` `hub.py:3727`, via
      `_safe_prompt_text` `hub.py:3711`, checkpoints 6/12/20/30s, `nudge<3`, no
      active response, no board, no director, 2s spacing. (Before my change this
      could produce concurrent creates; see Fixes.)
  - `_safe_prompt_text` `hub.py:3711` → `_prompt_text` (checks active + 2s spacing).
- **`_request_teaching_continuation(prompt=...)`** — `prompt` param exists but
  **no production caller passes it** (C1a/C1b call without `prompt`); when set,
  `prompt_text` would run in `before_create` then `_request_response`. `audio_only_recovery`
  is always `False` in production.

**P2 — `QwenRealtimeSession.function_call_output(continue_response=True)`**
`qwen_adapter.py:170-188`, calls `self.create_response()` `qwen_adapter.py:188`
sending `response.create` **directly, bypassing `_request_response`** (no lock,
no active/pending/awaiting checks, no `continuation_by_response`, no caps).
- **No production hub caller passes `continue_response=True`.** Hub passes
  `continue_response=False` explicitly at hub.py:1945, 2000, 2924 and defaults
  `False` at hub.py:1568, 1920, 2059, 2895. `qwen_adapter.function_call_output`
  default `False`. Proven dormant in the app; covered by
  `test_realtime_audio_tool_gating.py::test_adapter_does_not_implicitly_create_responses`.
  **Documented risk:** it is an unguarded escape hatch; if any future caller
  passes `continue_response=True` it must route through `_request_response`.

**Non-paths (verified NOT creating responses):**
- Tool execution `_handle_qwen_tool_call` `hub.py:1554`, `_execute_qwen_tool_call`
  `hub.py:1894`, `_submit_tool_call` `hub.py:2934`, `_run_tool_task`,
  `_on_tool_call_settled` `hub.py:3100`, `_abandon_tool_task`. They send
  `function_call_output`, never `response.create`. Tool **continuation** is
  decided separately once per response in `_finalize_response`. Replayed calls
  resend cached output without creating responses (hub.py:1566-1582). 
  `wait_for_student` (hub.py:1943) sends output `continue_response=False`, sets
  `waiting_for_student`, unlocks mic, blocks continuation; `lesson_finish`
  (hub.py:2021) sets `lesson_finished`. `_gate_has_flow_control_call` suppresses
  continuation.
- `_schedule_continuation_watchdog` `hub.py:3368` — after a completed response,
  5s `CONTINUATION_WATCHDOG_SECONDS`, only logs "empty teaching response…
  settled without creating a response"; **no `_request_response`**.
- `_response_watchdog` `hub.py:2567` (`RESPONSE_ACTIVITY_WATCHDOG_SECONDS=5.0`,
  `TOOL_RESPONSE_WATCHDOG_SECONDS=30.0`, `DISCARDED_GATE_SETTLE_SECONDS=0.5`) —
  `_cancel_buffered_audio`, `_abandon_tool_task`, `qwen.cancel_response`,
  `_flush_audio_buffer`, `_finalize_response(allow_continuation=False)`. Two
  branches call `_finalize_response(..., allow_continuation=False)`
  (hub.py:2598, 2619-2627, 2659). **Nuance:** the `watchdog_done_resolution` branch
  (hub.py:2638-2646) calls `_flush_audio_buffer`, which calls
  `_finalize_response` with default `allow_continuation=True` (hub.py:2828-2831)
  — it resolves a *held, already-received* `response.done`, not a manufactured
  one; `gate.finalized` + `continuation_by_response` + `_request_response`
  still prevent a duplicate. Not proven duplicate.
- `_schedule_startup_watchdog` separately `_safe_prompt_text` (C2d).
- `_cancel_pending_work` `hub.py:2907` (interrupt/disconnect) — cancels
  response + tools, clears guard, `_cancel_buffered_audio`; no creation.
- `_cancel_buffered_audio` `hub.py:2834` — discards buffered audio, sends
  `audio.truncated`, rolls back `wait_for_student`; no creation.
- Audio gap recovery `_confirm_audio_gap`/`_handle_audio_delta` `hub.py:2677`,
  `hub.py:2715` — `audio_gap_repeat` path removed; comment "Audio gaps never
  create a response on their own." `next_response_audio_only_recovery` is only
  set from `audio_only_recovery`, which production never passes `True`; dormant.
- `_lock_answer_mic` `hub.py:751` — sends `mic.lock`, no creation. `_lock_answer_mic`
  is called on `answer_submitted`, `answer_transcribed`, `interrupted`,
  `lesson_finished`, `unspoken_question_discarded`, `empty_answer`, `disconnected`,
  `lesson_ended`.
- Frontend `RealtimeClient` `app/lib/services/realtime_client.dart` and
  `LiveScreen` `app/lib/features/live/live_screen.dart` — **never send
  `response.create`.** Client sends only `audio.start`, `audio.stop`,
  `session.interrupt`, `session.end`, `board.*`, `ping`
  (`realtime_client.dart` audioStart/audioStop/interrupt/endSession/…).
  `_activateMic` sends `session.interrupt` + `audio.stop(submitted:false)`, not a create.
- `scripts/test_models.py:153` — standalone diagnostic script sends
  `response.create` on a raw websocket; **not** part of the app.
- `backend/tests/*` — fakes only.

### Per-path answers (trigger / active check / re-entrancy)

| Path | Trigger | Checks active response? | Can run while another response active? | Can run >1x per user turn? |
|---|---|---|---|---|
| C1a `tool_continuation` | response.done + successful settled tool | `_request_response` checks `active_response_id`+pending+awaiting+in_flight; `_finalize_response` runs after active cleared; `continuation_by_response`; `_request_response` clears active only for this response | No (blocked if active/pending/awaiting/unresolved; origin already continued) | Yes across a teaching chain; **once per completed response**; **not bounded by `MAX_AUTO_CONTINUES_PER_TURN`** (only auto-continue is) |
| C1b `auto_continue` | response.done, no tool, has audio/text, not waiting/finished, cap/cooldown | `active_response_id is None` + `_request_response`; `continuation_by_response` | No | Yes across chain; **once per response**; cap 8 + 1s cooldown per user turn |
| C2a `student_answer_commit` | `input_audio_buffer.committed` after one `audio.stop(submitted)` | `_request_response`; `committed_turn_ids`; `pending_commit_turn_id` | No | once per committed student turn; and if a tutor response is still active `_request_response` returns False |
| C2b `initial_teaching` | fresh/resume lesson connect | `_request_response` + startup locks/lease + `active_response_id` + `initial_teaching_started` | No | once per lesson |
| C2c startup recovery nudge | response.done w/o board / board_intent failed, no board | `active_response_id is None` + `_request_response`; `nudge<3`; spacing | No | ≤3 per startup; supersedes auto-continue |
| C2d startup watchdog nudge | 6/12/20/30s no board | `active_response_id is None` + `_request_response`; `_safe_prompt_text`; **now also `response_create_awaiting_created`** | **Was: yes (proven); Now: no** | ≤3; now deduped against outstanding create |
| P2 `continue_response=True` | tool output | **No (unguarded)** | **Yes** | Yes | **not used in app** |

---

## Phase 2 — Actual end-to-end lifecycle

All references `backend/app/realtime/hub.py` unless noted.

**Manual turn detection.** `qwen_adapter.build_turn_detection` → `None`
(`qwen_adapter.py:39-57`); `session.update` `turn_detection: null`
(`qwen_adapter.py:97-115`). No server VAD; every student turn is explicit
commit + `response.create`; every tutor response is hub-created.

**(1) User input committed.** Frontend `_finishListening` →
`widget.client.audioStop(submitted:true,...)` (`live_screen.dart`); 
`RealtimeClient.audioStop` sends `audio.stop` `realtime_client.dart`. Binary
PCM16 frames forwarded only while `mic_unlocked && audio_turn_active`
(hub `_client_loop` `hub.py:895-937`; `_suspendMicCapture`/`_isAiPlaybackActive`
block transmitting while tutor speaks, `live_screen.dart`). On `audio.stop`
submitted: `_lock_answer_mic(answer_submitted)`, `waiting_for_student=false`,
`pending_commit_turn_id`, `qwen.commit_audio()` `hub.py:990-1055`. No response
yet. (`audio.stop submitted:false` clears Qwen buffer, keeps window, no create
`hub.py:999-1010`.) Empty answer discarded `hub.py:1027-1037`. Duplicate
`audio.stop`/committed ack ignored `hub.py:1016-1020`, `hub.py:1152-1161`.

**(2) Realtime response requested.** `input_audio_buffer.committed` →
`_on_audio_buffer_committed` `hub.py:1142` (C2a) for student turns; or C1/C2 for
tutor chaining. `_request_response` (P1) reserves + sends `response.create`.
Student turn id: `active_student_turn_id` `student_turn_N`, `committed_turn_ids`.
**Tutor turn id:** `tutor_turn_id` (new diagnostic field, `hub.py`; minted in
`_lock_answer_mic` + `_request_response`).

**(3) Response created.** Qwen `response.created` `hub.py:1209`:
`_clear_response_request_guard(reason="response_created")`; clears
`response_request_pending` + `response_create_awaiting_created`; sets
`socket.active_response_id`; `audio_turn_active=false`; `ResponseLifecycle`
created (`status=created`, `hub.py:1224`); `_response_gate` created;
`_schedule_response_watchdog`; `startup_response_ids`. **No new user turn; no
new create.**

**(4) Audio deltas.** `response.audio.delta`/`response.output_audio.delta`
`hub.py:1255` → `_handle_audio_delta` `hub.py:2715`. Buffered per response in
`ResponseGate.buffer`, deduped/sorted by `sequence`, per-response sequence space,
gap tracking; **not forwarded immediately**; `lifecycle.has_audio=true`. Mic
capture suspended while tutor speaks (`_suspendMicCapture`).

**(5) Function calls received and executed.** `response.output_item.added`
(function_call) `hub.py:1235`; `response.function_call_arguments.delta`
`hub.py:1361`; `response.function_call_arguments.done` `hub.py:1379` →
`_submit_tool_call` `hub.py:2934`. `lifecycle.has_function_call=true`. Gate
audio re-gated; manifest `response.done.output` authoritative
(`_record_gate_done`, `_function_calls_from_done`, `hub.py:2105`, `hub.py:2134`);
manifest-only calls recovered `hub.py:1418-1430`; stale calls settled-failed.
Per-call `tool_tasks` keyed `response_id:call_id`; `tool_call_locks`;
`tool_call_results` replay cache; replays resend cached output, no execution;
late-after-manifest rejected. Tool runs in managed task `_run_tool_task` (30s
timeout); `_execute_qwen_tool_call` executes via `ToolRegistry.execute_structured`
or `_fast_ack_visual_tool` (drawing tools `board_intent`/`create_board_visual`/
`request_svg_illustration` → immediate ack + background `_run_background_visual`);
sends `function_call_output` `continue_response=False`. `waiting_for_student`/
`lesson_finish` handled locally. Board events committed + `publish_board_event`
→ client `board.event` (never discarded by response lifecycle). **Tool-call id**
in diagnostics.

**(6) Function results returned.** `_on_tool_call_settled` `hub.py:3100`:
`state.settled`, `ok`; `function_call_executed_ok` AND-ed; on `!ok`
`_cancel_buffered_audio(tool_failed)`; then `_flush_audio_buffer` once all
calls settled + manifest. `_finalize_response` re-reads settled state.
`conversation.item.create` + `function_call_output` sent before continuation.

**(7) Response completed.** Qwen `response.done` `hub.py:1394`:
`_record_gate_done` (first done authoritative); `lifecycle.completed_at`;
status; `active_response_id` cleared; `_cancel_buffered_audio` on
failed/cancelled; `_finalize_response` called **once** per response
(`gate.finalized`, `hub.py:3172`; also `_flush_audio_buffer` ordering +
`_on_tool_call_settled` + `_abandon_tool_task`). Audio flushed first
(`_flush_audio_buffer` `hub.py:2786`): buffered deltas, `pending_mic_unlock`,
`audio.done`, then `_finalize_response`.

**(8) Audio playback completed.** Server sends `audio.done` `MSG_AUDIO_DONE`
`hub.py:1291`, `hub.py:2825`, after buffered audio + before
`_finalize_response`. `audio.truncated` on discard. Frontend `RealtimeClient`
single-active-response filter `_acceptResponseEvent` `realtime_client.dart`
(drop extra `audio.delta`/`audio.done`; reset on `audio.done`/
`audio.truncated`/`session.*`); `AiAudioPlaybackController` shared queue across
responses, per-response sequence, `markDone`, `_completeIfDrained` +
native drain `_onFeedCallback`; `LiveScreen` `_onPlaybackChanged` "Tutor
playback started"/"Tutor playback fully drained". **Playback does not trigger
teaching continuation**; `_completeIfDrained` comment. Continuation is
server-side after response.done + tool settlement. `mic` re-open uses
`_waitForAiPlaybackIdle` + echo decay. 

**(9) Auto-continue decision.** `_finalize_response` `hub.py:3172`:
- flow-control (`wait_for_student`/`lesson_finish`) → skip; `waiting_for_student`.
- `lifecycle.has_function_call` → C1a (if ok) / skip-failed / deferred; `return`.
- startup recovery nudge (C2c) → `recovery_nudged` `return`.
- else `_maybe_auto_continue` (C1b) + `_schedule_continuation_watchdog`.
- `allow_continuation=False` (watchdog) → skip.
Caps/cooldowns `MAX_AUTO_CONTINUES_PER_TURN=8`, `AUTO_CONTINUE_COOLDOWN_SECONDS=1.0`,
`continuations_this_turn`, `continuation_by_response`, `_request_response`.
`_lock_answer_mic` resets `continuation_by_response` + `continuations_this_turn`
(and now mints `tutor_turn_id`); `wait_for_student` resets `continuations_this_turn`
+ clears ledger. `_cancel_pending_work` clears on interrupt.

**(10) Next response creation.** `_request_teaching_continuation` →
`_request_response` (P1). `_finalize_response` clears `active_response_id`
**before** scheduling; `_request_response` requires it `None` + no pending +
no in-flight + no awaiting + no unresolved gate. New `response.created` …
new response id. **The previous response's lifecycle is fully resolved
(manifest + tools + audio flushed + finalized) before the next `response.create`.**
(The next *Qwen* response need not wait for the *frontend* to finish *playing*;
the frontend appends to one ordered queue. See Risks.)

---

## Phase 3 — Race investigation

| Race | Finding |
|---|---|
| **Duplicate `response.create`** | Normal path: **not proven.** Single `_request_response`; lock; `active_response_id`+`response_request_pending`+`response_create_in_flight`; `continuation_by_response`; `gate.finalized`; per-turn `committed_turn_ids`. **Proven gap (pre-fix):** 1s `response_request_pending` auto-release + no `response_create_in_flight` check + no `response_create_awaiting_created` + no reservation re-validation → 2nd `response.create` before `response.created`. Reproduced. **Fixed.** |
| **Auto-continue firing multiple times** | `_maybe_auto_continue` called once per `_finalize_response`; `_finalize_response` once per response (`gate.finalized`, no await before set); `continuation_by_response`; mutual exclusion vs tool branch; cap. Not proven. |
| **Response completion triggering multiple continuation handlers** | `_finalize_response` guarded; `_flush_audio_buffer` re-checks `not gate.finalized`; `_on_tool_call_settled` checks `finalized`; `_abandon_tool_task` checks `done_event`+`finalized`. One `_request_teaching_continuation`/`_maybe_auto_continue`; `_schedule_continuation_watchdog` non-creating; `gate.manifest_received` first-done. Nuance: `_response_watchdog watchdog_done_resolution`→`_flush_audio_buffer`→`_finalize_response(allow_continuation=True)` (resolves held done); still deduped. Not proven duplicate. |
| **Function-call results triggering unintended responses** | `continue_response=False`; hub-managed once-per-response continuation; replay cache; manifest; late-call rejection; `waiting_for_student`/`lesson_finish`; failed-tool suppresses continuation; `_on_tool_call_settled` `!ok` discards audio. Not proven. (`continue_response=True` exists on adapter; **unused**, P2.) |
| **Concurrent response creation** | `response_request_lock`; pending+in_flight+awaiting; **re-validate `still_reserved` before send** (added); `_clear_response_request_guard`; `CREATE_RESPONSE_CALL_TIMEOUT`. Empirical: 60-way concurrency + ack delays 0→5s → `create_response`==1. |
| **Responses created before previous lifecycle resolved** | `_request_response` requires `active_response_id is None`, no unresolved gate; `_finalize_response` clears active after manifest+tools+audio; continuation after flush. **Pending-ack gap (pre-fix)** allowed create before `response.created`; **fixed** with `response_create_awaiting_created`. |
| **Frontend playback incorrectly replacing active response state** | `RealtimeClient._acceptResponseEvent` single-active + reset on `audio.done`; `AiAudioPlayback` shared queue + per-response sequence + `markDone` ignores stale; consecutive responses appended not replaced; `_completeIfDrained` requires `_responseDone`+drain; no discard of valid audio. Not proven. (`_schedule_startup_watchdog`/`_cancel_pending_work` can `audio.truncated` discard *unreleased buffered* audio only.) |
| **Microphone unlocking based on audio completion vs actual tutor-turn completion** | `mic.unlock` only on `wait_for_student` (flow-control), `gate.pending_mic_unlock` deferred until buffered audio flushed + `audio.done`; backend does not know frontend *playback* completion; frontend `_unlockMicForQuestion` + `_waitForAiPlaybackIdle` + echo decay + `_isAiPlaybackActive`. **Nuance (not proven bug):** `mic.unlock` is sent in `_flush_audio_buffer` **before** `audio.done`; frontend compensates by waiting for native drain. `mic.lock` on `_lock_answer_mic`. `_suspendMicCapture` on tutor playback. Unchanged. |

---

## Phase 4 — Implemented fixes (only proven)

**Minimal hardening of the single scheduler; no restructure; chaining preserved;
no arbitrary delays; auto-continue NOT disabled.**

`backend/app/realtime/hub.py`:

1. New `LessonSocket.response_create_awaiting_created: bool` (hub.py:381).
   Authoritative "a `response.create` is outstanding awaiting `response.created`."
   Set in `_request_response`; **not** released by `_response_request_guard` 1s
   latch-release; cleared on `response.created`, transport failure, cancellation
   (`_clear_response_request_guard`, `_cancel_pending_work`).
2. `_request_response` now refuses if `response_create_in_flight` **or**
   `response_create_awaiting_created`, in addition to `active_response_id` /
   `response_request_pending` (hub.py:2344-2367).
3. `_request_response` **re-validates** `still_reserved`
   (`response_request_pending` + `pending_at==ours` + `active_response_id is None`
   + not closed) after `before_create` and before `create_response`, to not send
   a duplicate if the guard expired or work was cancelled (hub.py:2434-2445).
4. `_request_response` restructured: `before_create` + transport are inside
   `try/finally`, so `response_create_in_flight` **cannot latch** on
   `before_create_failed`; `response_create_awaiting_created` cleared on
   `before_create_failed`/`create_timeout`/`create_failed`.
5. `_clear_response_request_guard` clears `response_create_awaiting_created`
   **independent of** `response_request_pending` (hub.py:2155).
6. `_cancel_pending_work` clears `response_create_awaiting_created` (interrupt/
   disconnect) (hub.py:2907).
7. `LessonSocket.tutor_turn_id` (diagnostic; `_lock_answer_mic` +
   `_request_response` mint `tutor_turn_<uuid12>`).

**Frontend (diagnostics only; no behavior change, no UI redesign):**
`app/lib/features/live/ai_audio_playback.dart` adds `activeResponseId`,
`responseDone`, `debugQueueState()`; `app/lib/features/live/live_screen.dart`
`_logMic` appends structured playback-queue state; 
`app/lib/services/realtime_client.dart` `_acceptResponseEvent` logs `audio.done`
active-response reset.

**Nothing else changed.** No model change; no removal of auto-continue; no
board/audio dropping; no mic changes; `continue_response=True` (P2) untouched
(still dormant) but documented.

---

## Phase 5 — Structured diagnostic logging

`backend/app/realtime/hub.py` emits `key=value` structured lines (no audio/content):
- `response.create.request` + `response.create.sent`
  (`hub.py:2324`, `hub.py:2453`) with **tutor_turn, response, reason, caller,
  active_response, lifecycle, pending, in_flight, awaiting_created, waiting,
  finished**. `caller=_response_create_caller()`, `lifecycle=_active_lifecycle_state()`.
- `response.create skipped … active_response=… pending=… in_flight=… awaiting_created=…`.
- `response.create guard cleared reason=…`.
- `response.created … response_id=… active_before=…`.
- `response.lifecycle … tutor_turn, response, state=finalized, status,
  active_response, allow_continuation, has_function_call, calls`.
- `qwen response.done … status has_audio has_text has_function_call board_tool_call`.
- `tool-call … tutor_turn, response, call_id, name, state=received|settled, ok, replay`.
- `auto-continue.trigger` + `auto-continue … tutor_turn, response, trigger,
  status, active_response, lifecycle, auto_continue_count, continuations_this_turn, cap`.
- `continuation executed response.create reason=…`.
Frontend `_logMic` + `[AiAudioPlayback]` + `RealtimeClient` log
**playback-queue state** (`state queue active responseDone playbackEnabled chunksPlayed`).
Required fields mapped: tutor turn id (`tutor_turn`/`tutor_turn_id`), response id,
response creation reason, response creation caller, active response id, response
lifecycle state, tool-call id, auto-continue trigger, playback queue state.

---

## Verification (Phase 5 tests)

**Backend** (`backend`, `.venv/bin/python -m pytest`): **408 passed**.
- Pre-existing realtime suites still green: `test_realtime_auto_continue.py`,
  `test_realtime_audio_tool_gating.py`, `test_realtime_startup_recovery.py`,
  `test_realtime_teaching_start.py`, `test_realtime_anti_echo.py`,
  `test_realtime_async_drawing.py`, `test_realtime_transcript_speaker.py`,
  `test_board_duplicate_events.py`, `test_qwen_turn_detection.py`, …
- **New** `backend/tests/test_realtime_response_scheduler.py` (13):
  1. no duplicate create after pending latch-release w/o ack;
  2. concurrent requests while in-flight deduped (exactly one wins);
  3. `response.created` clears `awaiting_created`;
  4. active response blocks new create;
  5. unresolved gate blocks new create;
  6. one continuation per completed response;
  7. tool-continuation and auto-continue cannot both fire;
  8. legitimate multi-stage chaining preserved (cap respected, no per-origin dup);
  9. `wait_for_student` stops chaining;
  10. `lesson_finished` stops chaining;
  11. structured diagnostic fields present;
  12. **one user question → one expected teaching sequence** (one student-answer
     create + bounded continuations; no duplicate origin; **board/audio not
     lost**; `audio.done` per response);
  13. **user interrupt** cancels + resets state; no outstanding create.
- Empirical harnesses (scratch): realistic single turn (board_write_on_board +
  speech) → `create_response == responses`, no duplicate; chaining to cap;
  `wait_for_student` stop; `session.interrupt` no extra create; 60-way
  concurrency + ack delays 0/0.02/0.3/5s → `create_response==1`;
  startup-watchdog silent-Qwen → no duplicate (pre-fix produced 2/3).

**Frontend** (`app`, `flutter test`): **218 passed**; `flutter analyze` clean
(only pre-existing deprecation infos).
- Pre-existing `ai_audio_playback_drain_test`, `realtime_client_test`,
  `mic_capture_gate_test`.
- **New** `app/test/ai_audio_playback_drain_test.dart`:
  consecutive responses appended not dropped/replaced; stale `audio.done` for
  older response ignored; queue-state snapshot.

**Verified by construction:** board events independent of response lifecycle
(`publish_board_event`, always persisted+broadcast); audio not interrupted/
replaced; no disable of auto-continue; no arbitrary delays added; user
interrupt + mic preserved.

---

## Root cause

**Primary (observed seven responses):** Not a duplicate-creation bug.
`LessonRealtimeHub` implements *continuous teaching*: every completed realtime
response without a flow-control call is automatically continued with one new
`response.create` (`_maybe_auto_continue`, hub.py:3637), and every response with
a successful tool is continued (`tool_continuation`, hub.py:3341), bounded by
`MAX_AUTO_CONTINUES_PER_TURN=8`, `AUTO_CONTINUE_COOLDOWN_SECONDS=1.0`, one
continuation per response, and session instructions telling the model to
"KEEP TEACHING AUTOMATICALLY". So one user turn → up to 1 + 8 consecutive
response IDs, each with its own `audio.delta`/`audio.done`, board events, in
one continuous playback stream. **Seven = legitimate segmented teaching.** The
correct instrument is the new diagnostic logging + `wait_for_student`, not
disabling chaining.

**Secondary (proven, now fixed):** `_request_response` could emit a second
`response.create` before the first was acknowledged, because
`response_request_pending` auto-releases after `RESPONSE_CREATED_GUARD_SECONDS=1.0s`,
`response_create_in_flight` was not re-checked, no outstanding-create flag
existed, and the reservation wasn't re-validated before send. Reachable
(`_schedule_startup_watchdog`, C1, C1b, C2a; slow/absent `response.created`).
Fixed; empirically no duplicate under concurrency + slow ack.

**Non-issues verified:** no duplicate `_finalize_response`; no double
continuation; tools don't independently create responses; no frontend
response-state replacement; no mic-on-playback-completion bug.

---

## Remaining risks / notes

- **Can't inspect live Qwen traffic or browser logs here.** Conclusion rests on
  complete source trace + reproductions against the real hub; no live-Qwen e2e.
  The new `response.create.*` / `response.lifecycle` / `tool-call` /
  `auto-continue.trigger` / playback logs are added precisely to confirm in a
  real session (`reason`, `caller`, `active_response`, `lifecycle`, counts).
- **`_request_teaching_continuation` (tool_continuation) is not bounded by
  `MAX_AUTO_CONTINUES_PER_TURN`.** Only `_maybe_auto_continue` checks the cap.
  A model emitting a successful tool call in *every* response can chain more
  than 8 (reproduced in a synthetic always-tool stream; real Qwen wouldn't
  always). Not a duplicate; not changed to avoid cutting legitimate board work.
  Consider bounding or monitoring `continuations_this_turn`.
- **`_response_request_pending` still latch-releases after 1s** (unchanged,
  for no-latching), but `response_create_awaiting_created` now independently
  blocks duplicates until `response.created`/failure/cancel. If Qwen drops
  `response.created` *and* no cancel/end arrives, new creates are blocked until
  `response.created`, `_cancel_pending_work`, or `_clear_response_request_guard`;
  `_schedule_startup_watchdog` retries are then suppressed. `_request_response`
  still times out `create_response()` at 10s; `_response_watchdog` still
  settles stalled responses at 5s. No permanent latch found; recoverable.
- **`_response_watchdog watchdog_done_resolution`** calls `_flush_audio_buffer`
  → `_finalize_response(allow_continuation=True)` unlike sibling branches
  (`allow_continuation=False`); resolves an already-received held `response.done`;
  deduped. Consider unifying `allow_continuation=False` for explicitness.
- **P2 `QwenRealtimeSession.function_call_output(continue_response=True)`**
  sends `response.create` outside `_request_response`. Dormant (no app caller
  passes `True`; adapter default `False`; tested). Route through the hub
  scheduler if ever used; ideally remove.
- **`mic.unlock` ordering:** sent in `_flush_audio_buffer` before `audio.done`;
  backend can't know frontend playback completion; frontend compensates
  (`_waitForAiPlaybackIdle`, echo decay, `_isAiPlaybackActive`, `_suspendMicCapture`).
  Preserved; not changed.
- **Next Qwen response may start before frontend finishes *playing* previous**
  (server continues after `response.done`+audio-flushed); frontend appends to
  one ordered queue; not observed as loss/interruption. "Fully drained" is a
  frontend native-drain signal, not a teaching boundary.
- **`scripts/test_models.py`** sends raw `response.create` on its own websocket;
  not app production.
- Scratch reproductions lived in `/tmp/opencode`; not part of the repo.

---

## Files modified

**Code**
- `backend/app/realtime/hub.py` — scheduler hardening + structured diagnostics
  (`response_create_awaiting_created`, `tutor_turn_id`, `_request_response`
  re-checks/re-validation/`finally`, `_clear_response_request_guard`,
  `_cancel_pending_work`, `_lock_answer_mic`, `_request_teaching_continuation`,
  `_finalize_response`, `_submit_tool_call`, `_on_tool_call_settled`,
  `_maybe_auto_continue`; `_response_create_caller`, `_active_lifecycle_state`).
- `app/lib/features/live/ai_audio_playback.dart` — `activeResponseId`,
  `responseDone`, `debugQueueState()`.
- `app/lib/features/live/live_screen.dart` — `_logMic` playback-queue state.
- `app/lib/services/realtime_client.dart` — `audio.done` active-response log.

**Tests added**
- `backend/tests/test_realtime_response_scheduler.py` (13).
- `app/test/ai_audio_playback_drain_test.dart` (+2).

**Docs**
- this file.

**Not changed:** model, UI, board pipeline, mic policy, Qwen adapter `continue_response`
semantic, auto-continue caps, `allow_continuation`, pre-existing uncommitted
working-tree changes.
