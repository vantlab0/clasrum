from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from app.voice.lesson import LessonVoiceHub


class FakeWS:
    def __init__(self):
        self.sent = []
        self.accepted = False
        self.closed = False
    async def accept(self):
        self.accepted = True
    async def send_json(self, payload):
        self.sent.append(payload)
    async def close(self, code=None):
        self.closed = True


class FakeParticipant:
    def __init__(self, room_id, connection_id, student_id, name='P'):
        self.room_id = room_id
        self.connection_id = connection_id
        self.student_id = student_id
        self.display_name = name
        self.sent = []
        self.closed = False
    async def send_json(self, payload):
        self.sent.append(payload)
    async def close(self, *, reason='room_ended'):
        self.closed = True


async def test_lease_first_acquire_wins_and_second_denied():
    hub = LessonVoiceHub()
    ok, state = await hub.acquire_speaking(room_id='r1', participant_id='u1', display_name='Alice', connection_id='c1')
    assert ok is True
    assert state['active'] is True
    assert state['participant_id'] == 'u1'

    ok2, denied = await hub.acquire_speaking(room_id='r1', participant_id='u2', display_name='Bob', connection_id='c2')
    assert ok2 is False
    assert denied['type'] == 'room.speaking_denied'
    assert 'Alice' in denied['message']


async def test_host_and_student_compete_same_lease():
    hub = LessonVoiceHub()
    ok, _ = await hub.acquire_speaking(room_id='r1', participant_id='host', display_name='Host', connection_id='h1')
    assert ok is True
    ok2, denied = await hub.acquire_speaking(room_id='r1', participant_id='student', display_name='Student', connection_id='s1')
    assert ok2 is False
    assert denied['owner_participant_id'] == 'host'
    # host releases, student can acquire
    released = await hub.release_speaking(room_id='r1', participant_id='host')
    assert released is True
    ok3, _ = await hub.acquire_speaking(room_id='r1', participant_id='student', display_name='Student', connection_id='s1')
    assert ok3 is True


async def test_simultaneous_requests_one_wins():
    hub = LessonVoiceHub()
    # simulate near-simultaneous by running sequentially under lock (atomic)
    results = []
    for uid, cid in [('u1','c1'), ('u2','c2'), ('u3','c3')]:
        results.append(await hub.acquire_speaking(room_id='r1', participant_id=uid, display_name=uid, connection_id=cid))
    assert sum(1 for ok,_ in results if ok) == 1
    assert results[0][0] is True
    assert results[1][0] is False
    assert results[2][0] is False


async def test_expired_lease_released_and_cannot_forward_audio():
    hub = LessonVoiceHub()
    ok, state = await hub.acquire_speaking(room_id='r1', participant_id='u1', display_name='Alice', connection_id='c1', ttl_seconds=1)
    assert ok is True
    lease = hub.speaking_leases['r1']
    lease.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
    await hub.expire_all_stale_leases()
    assert hub.current_speaking_lease('r1') is None
    # expired lease cannot forward
    # fake session forwarding path checks lease
    ok2 = await hub.forward_room_audio(room_id='r1', participant_id='u1', display_name='Alice', turn_id=lease.turn_id, pcm_bytes=b'123')
    assert ok2 is False


async def test_disconnect_style_release_makes_available():
    hub = LessonVoiceHub()
    await hub.acquire_speaking(room_id='r1', participant_id='u1', display_name='Alice', connection_id='c1')
    # simulate disconnect cleanup
    released = await hub.release_speaking(room_id='r1', participant_id='u1', lease_id=hub.speaking_leases['r1'].lease_id)
    assert released is True
    ok, _ = await hub.acquire_speaking(room_id='r1', participant_id='u2', display_name='Bob', connection_id='c2')
    assert ok is True


async def test_stale_connection_cannot_use_new_lease():
    hub = LessonVoiceHub()
    ok, st = await hub.acquire_speaking(room_id='r1', participant_id='u1', display_name='Alice', connection_id='c1')
    assert ok is True
    old_lease_id = st['lease_id']
    # release and new owner acquires
    await hub.release_speaking(room_id='r1', participant_id='u1', lease_id=old_lease_id)
    ok2, st2 = await hub.acquire_speaking(room_id='r1', participant_id='u2', display_name='Bob', connection_id='c2')
    assert ok2 is True
    # old participant cannot release new lease
    released = await hub.release_speaking(room_id='r1', participant_id='u1', lease_id=st2['lease_id'])
    assert released is False
    # and cannot be treated as owner
    lease = hub.current_speaking_lease('r1')
    assert lease is not None
    assert lease.participant_id == 'u2'
    assert lease.lease_id != old_lease_id


async def test_room_broadcast_isolated_and_no_host_duplication():
    hub = LessonVoiceHub()
    # register participants
    p1 = FakeParticipant('r1', 'c1', 'u1', 'Alice')
    p2 = FakeParticipant('r1', 'c2', 'u2', 'Bob')
    p_other = FakeParticipant('r2', 'c3', 'u3', 'Other')
    await hub.register_room_participant('r1', p1)
    await hub.register_room_participant('r1', p2)
    await hub.register_room_participant('r2', p_other)

    await hub.broadcast_room_event('r1', {'type': 'audio.delta', 'data': 'abc'})
    assert len(p1.sent) == 1
    assert len(p2.sent) == 1
    assert len(p_other.sent) == 0
    # host sockets are not in room_participants registry; broadcast_room_event targets only participants


async def test_forward_room_audio_rejects_non_owner():
    hub = LessonVoiceHub()
    ok, st = await hub.acquire_speaking(room_id='r1', participant_id='u1', display_name='Alice', connection_id='c1')
    assert ok is True
    # wrong participant
    ok_fwd = await hub.forward_room_audio(room_id='r1', participant_id='u2', display_name='Bob', turn_id=st['turn_id'], pcm_bytes=b'x')
    assert ok_fwd is False
    # wrong turn
    ok_fwd2 = await hub.forward_room_audio(room_id='r1', participant_id='u1', display_name='Alice', turn_id='wrong', pcm_bytes=b'x')
    assert ok_fwd2 is False

async def test_transcript_entry_persists_speaker_metadata(client, seeded_student, auth_headers):
    # Create a lesson via API, then append transcript directly.
    from app.db.session import session_scope
    from app.lessons.transcripts import append_transcript_entry
    from app.db.models import Lesson, LessonTranscriptEntry
    from sqlalchemy import select

    # create lesson directly
    import uuid
    from app.db.models import Lesson
    async with session_scope() as db:
        lesson = Lesson(id=str(uuid.uuid4()), student_id=seeded_student['id'], subject='Math', topic='Fractions', status='active')
        db.add(lesson)
        await db.flush()
        lesson_id = lesson.id

    async with session_scope() as db:
        await append_transcript_entry(
            db,
            lesson_id,
            'student',
            'Hello teacher',
            metadata={'speaker_type': 'participant', 'speaker_id': 'u1', 'speaker_name': 'Alice', 'turn_id': 't1', 'room_id': 'r1'},
        )

    async with session_scope() as db:
        row = (await db.execute(select(LessonTranscriptEntry).where(LessonTranscriptEntry.lesson_id == lesson_id).order_by(LessonTranscriptEntry.sequence.desc()))).scalars().first()
        assert row is not None
        assert row.text == 'Hello teacher'
        assert (row.metadata_json or {}).get('speaker_name') == 'Alice'
        assert (row.metadata_json or {}).get('speaker_type') == 'participant'
        assert (row.metadata_json or {}).get('turn_id') == 't1'


async def test_room_board_snapshot_requires_active_session():
    hub = LessonVoiceHub()
    ok = await hub.submit_room_board_snapshot(room_id='nope', participant_id='u1', display_name='Alice', image_base64='abc')
    assert ok is False

async def test_simultaneous_requests_concurrent_one_wins():
    hub = LessonVoiceHub()
    async def attempt(uid, cid):
        return await hub.acquire_speaking(room_id='r1', participant_id=uid, display_name=uid, connection_id=cid)
    results = await asyncio.gather(*(attempt(f'u{i}', f'c{i}') for i in range(5)))
    winners = [r for r in results if r[0] is True]
    denied = [r for r in results if r[0] is False]
    assert len(winners) == 1
    assert len(denied) == 4

