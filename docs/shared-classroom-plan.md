# Shared Classroom Plan (Room = Classroom)

Status: in progress (Phase 1 landed, Phase 2/3 scaffolded)
Date: 2026-03-30

## Goal

Make the Room the single shared classroom:
- one board (one sequence, one source of truth)
- one live AI tutor session (room-owned)
- one audio/transcript stream to all members
- one speaking lease (arbitrator)
- one WebSocket channel for host + participants (`/ws/rooms/{room_id}`)

Host and participants differ only by role/permissions, not by separate board/audio systems.

## Current state (baseline)

- Room wraps a host-owned lesson (`rooms.lesson_id` created in `start_room()`).
- Host teaches via `/ws/lessons/{lesson_id}` (`LessonVoiceSession`: Grok/Qwen realtime, billing, board tools).
- Participants join via `/ws/rooms/{room_id}` (`RoomParticipantSession`: receive-only + speaking/annotations).
- Board is lesson-keyed (`lesson_board_events` / snapshots / `lesson.last_board_sequence`).
- Hub publishes board events to host lesson socket then fans out to room participants.
- Audio/transcript are produced by host lesson session and broadcast to room participants (but ownership is lesson-session-centric).

## Decisions (locked for implementation)

- **Delivery:** room WS is the shared classroom channel for room mode. Lesson WS remains for 1:1 personal lessons.
- **Board key (phase 1):** keep existing lesson-backed board document as the room's shared document (`room.lesson_id`), but treat it as room-owned/shared (not host-personal UI concept). Add room-scoped read/publish semantics. Revisit native `room_id` board tables after room-owned AI session lands.
- **Authority:** server-owned board sequence/event log stays authoritative; clients are reducers.
- **Annotations:** allowed; attributed by role/student.
- **Speaking:** existing room speaking lease (room-scoped). Host has admin force-release.
- **Persistence:** keep board/transcript persistence; final snapshot on end.

## Phases

### Phase 1 — Unified room channel + single publish path (backend) [STARTED]
**Goal:** one shared board/event stream for room mode; host can be a room WS subscriber.

Changes:
- [x] Make `/ws/rooms/{room_id}` a unified `RoomSession` (host + participant roles).
- [x] Hub registers all room connections (`register_room_connection`) and broadcasts to all.
- [x] Host role allowed on room WS; host gets same initial state/snapshot/events.
- [x] `speaking.force_release` (host-only).
- [x] Board publish path made room-first (`publish_board_event` broadcasts to room connections; lesson socket kept for legacy/1:1 compat).
- [x] Backward-compatible aliases kept (`RoomParticipantSession`, register/unregister/close participant methods).
- [ ] Add room-scoped board snapshot REST endpoint (`GET /rooms/{room_id}/board`) for recovery/debug.
- [ ] Make room state/board messages include room ownership metadata consistently.
- [ ] Flutter: allow host room screen to consume room WS stream (or keep lesson WS but dedupe by sequence).

Acceptance:
- Host and participants receive identical board.event sequence for the same room.
- Participant-only behavior unchanged.
- 1:1 lesson WS unchanged.

### Phase 2 — Host uses room WS for room mode (transport unification) [DONE - transitional]
**Goal:** host no longer depends on a separate board delivery path.

Changes:
- [x] Backend room WS accepts host role (same endpoint, role-based auth).
- [x] Hub broadcasts to all room connections (host + participants).
- [x] RealtimeClient supports `connectToRoom(roomId)` + room-aware reconnect (`app/lib/services/realtime_client.dart`).
- [x] Presence broadcasts (`room.member_joined` / `room.member_left`) + room state broadcast on join.
- [x] Flutter host room start flow connects to room WS in room mode (`app_shell.dart`, `rooms_screen.dart`, `home_screen.dart`) and triggers `POST /rooms/{id}/ai/start`.
- [x] Room WS bridges host mic/control to room tutor session, with transitional fallback to legacy lesson session.
- [x] Client dedupe by `event_id`/`sequence` in `RealtimeClient` (board.event/board.snapshot).

Caveat: host classroom UI is still `LiveScreen` (lesson-oriented); for full “one socket only” in production, Phase 3 must make room tutor the sole driver and LiveScreen must handle room-mode lesson_id from room.connected.


Acceptance:
- In room mode, host and participants use the same WS endpoint.
- No host-first board delivery.

### Phase 3 — Room-owned AI tutor session [DONE - pragmatic]
**Goal:** AI session belongs to room, not host personal lesson socket.

Changes:
- [x] Added room tutor control surface: `backend/app/voice/room_tutor.py` (`RoomTutorController`, state/stop).
- [x] Hub exposes `get_room_tutor()`.
- [x] Room tutor state/control endpoints: `GET /rooms/{room_id}/tutor`, `POST /rooms/{room_id}/ai/start`, `POST /rooms/{room_id}/ai/stop` (host-only).
- [x] Cloned room-owned session: `backend/app/voice/room_lesson.py` (`RoomLessonVoiceSession`) with headless `run_headless()`, room-hub `_emit()` broadcast, inbox control/audio loop.
- [x] Hub start/stop registry for room tutor sessions; avoids double-start when legacy lesson WS session is active.
- [x] Room WS bridges host mic/control to room tutor session (and fallback to legacy session).
- [x] Speaking-lease participant audio routed to tutor session (`ingest_room_audio`/`note_room_speaker`).
- [x] Group-class prompt context added for room mode + speaker-aware turn injection.
- [x] Headless websocket-safety fixes (emit/close guards, realtime loop reconnect path) + mocked-provider smoke.
- [ ] Full engine dedupe with `LessonVoiceSession` (deferred until stable; clone kept isolated for room mode).


Acceptance:
- Everyone hears same tutor audio and sees same transcript/board in real time.
- Host disconnect does not kill room board (policy-defined for AI session).

### Phase 4 — Room-native board ownership & cleanup
**Goal:** remove lesson-wrapper mental model from room mode.

Changes:
- [ ] Add room-scoped board read/write APIs and internal service methods.
- [ ] Migrate board storage key to room-native ownership (or formalize shared-document model with room_id FK).
- [ ] Room start no longer creates a "personal" host lesson; it creates/initializes room classroom state.
- [ ] Persist room transcript/board archive on end.
- [ ] Update Flutter host flow to open room classroom directly.
- [ ] Remove/limit room->lesson fan-out compatibility paths.

Acceptance:
- New room sessions do not depend on personal lesson ownership semantics.
- Board/transcript replay works by room.

### Phase 5 — Polish / scale / tests
- [ ] Integration tests for host+participant same-sequence board/audio.
- [ ] Reconnect/backfill tests.
- [ ] Late-join snapshot tests.
- [ ] Speaking lease arbitration tests across host+participants.
- [ ] Multi-worker pubsub plan (Redis) if needed.
- [ ] UI: participant list, speaking indicator, host controls.

## Risk notes

- `LessonVoiceSession` is large and tightly coupled (provider session, billing, board tools, WS). Phase 3 should extract a session core, not duplicate logic.
- Keep 1:1 lesson mode working throughout.
- Duplicates during migration are acceptable if clients dedupe by sequence/event_id.
- Billing ownership must remain explicit (host pays).

## Files touched so far

- `backend/app/voice/room.py` - unified room session (host+participant roles)
- `backend/app/voice/router.py` - room WS endpoint now unified
- `backend/app/voice/lesson.py` - hub supports room connections + room-first board publish
- `docs/shared-classroom-plan.md` - this plan
