from __future__ import annotations

import asyncio

from app.board.service import BoardService
from app.db.constants import BoardEventSource
from app.db.session import session_scope
from app.voice.lesson import LessonVoiceHub, apply_student_board_operation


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


def _ink_op(op_id: str, x: float = 0.1, y: float = 0.1):
    return {
        'op': 'ink',
        'op_id': op_id,
        'tool': 'pen',
        'points': [{'x': x, 'y': y}, {'x': x + 0.02, 'y': y + 0.02}],
        'color': '#FFFFFF',
        'width': 2.0,
    }


async def test_participant_op_persists_author_and_broadcasts_to_room(make_lesson, seeded_student):
    lesson = await make_lesson(seeded_student)
    board = BoardService()
    hub = LessonVoiceHub()
    hub.bind_board(board)

    p1 = FakeParticipant('room1', 'c1', 'u1', 'Alice')
    p2 = FakeParticipant('room1', 'c2', 'u2', 'Bob')
    await hub.register_room_participant('room1', p1)
    await hub.register_room_participant('room1', p2)
    hub.lesson_room_cache[lesson['id']] = 'room1'

    ok, err = await apply_student_board_operation(
        board=board,
        lesson_id=lesson['id'],
        operation=_ink_op('op-0001'),
        author_id='u1',
        author_display_name='Alice',
        author_role='participant',
        room_id='room1',
    )
    assert ok is True, err
    assert err is None

    p1_events = [m for m in p1.sent if m.get('type') == 'board.event']
    p2_events = [m for m in p2.sent if m.get('type') == 'board.event']
    assert len(p1_events) == 1
    assert len(p2_events) == 1
    event = p1_events[0]['event']
    assert event['type'] == 'draw_path'
    assert event['payload']['author_id'] == 'u1'
    assert event['payload']['author_display_name'] == 'Alice'
    assert event['payload']['owner'] == 'student'
    assert event['author_id'] == 'u1'
    assert event['author_display_name'] == 'Alice'
    assert event['room_id'] == 'room1'
    assert event['source'] == BoardEventSource.STUDENT


async def test_participant_cannot_impersonate_other_author(make_lesson, seeded_student):
    lesson = await make_lesson(seeded_student)
    board = BoardService()
    hub = LessonVoiceHub()
    hub.bind_board(board)
    hub.lesson_room_cache[lesson['id']] = 'room1'

    # Client tries to smuggle author identity inside op; schema forbids unknown
    # fields so this is rejected. Server-stamped identity is the only source.
    op = _ink_op('op-imp')
    op['author_id'] = 'evil'
    op['author_display_name'] = 'Evil'
    ok, err = await apply_student_board_operation(
        board=board,
        lesson_id=lesson['id'],
        operation=op,
        author_id='u-real',
        author_display_name='Real User',
        room_id='room1',
    )
    assert ok is False
    assert err is not None

    # A clean op is accepted and stamped with authenticated identity.
    ok2, err2 = await apply_student_board_operation(
        board=board,
        lesson_id=lesson['id'],
        operation=_ink_op('op-clean'),
        author_id='u-real',
        author_display_name='Real User',
        room_id='room1',
    )
    assert ok2 is True, err2
    async with session_scope() as db:
        events = await board.get_events(db, lesson['id'], after_sequence=0)
    assert len(events) == 1
    payload = events[0].payload
    assert payload['author_id'] == 'u-real'
    assert payload['author_display_name'] == 'Real User'


async def test_duplicate_operation_id_is_idempotent(make_lesson, seeded_student):
    lesson = await make_lesson(seeded_student)
    board = BoardService()

    op = _ink_op('dup-op')
    ok1, err1 = await apply_student_board_operation(
        board=board, lesson_id=lesson['id'], operation=op,
        author_id='u1', author_display_name='Alice', room_id='room1')
    ok2, err2 = await apply_student_board_operation(
        board=board, lesson_id=lesson['id'], operation=op,
        author_id='u1', author_display_name='Alice', room_id='room1')
    assert ok1 is True
    assert ok2 is True
    async with session_scope() as db:
        events = await board.get_events(db, lesson['id'], after_sequence=0)
    assert len(events) == 1


async def test_duplicate_op_id_different_authors_does_not_collide(make_lesson, seeded_student):
    lesson = await make_lesson(seeded_student)
    board = BoardService()
    op_id = 'same-op-id'
    ok1, _ = await apply_student_board_operation(
        board=board, lesson_id=lesson['id'], operation=_ink_op(op_id, 0.1, 0.1),
        author_id='u1', author_display_name='Alice', room_id='room1')
    ok2, _ = await apply_student_board_operation(
        board=board, lesson_id=lesson['id'], operation=_ink_op(op_id, 0.3, 0.3),
        author_id='u2', author_display_name='Bob', room_id='room1')
    assert ok1 is True
    assert ok2 is True
    async with session_scope() as db:
        events = await board.get_events(db, lesson['id'], after_sequence=0)
    assert len(events) == 2
    assert {e.payload['author_id'] for e in events} == {'u1', 'u2'}


async def test_cannot_erase_other_participants_work(make_lesson, seeded_student):
    lesson = await make_lesson(seeded_student)
    board = BoardService()
    ok1, _ = await apply_student_board_operation(
        board=board, lesson_id=lesson['id'], operation=_ink_op('op-aaa1', 0.1, 0.1),
        author_id='u1', author_display_name='Alice', room_id='room1')
    assert ok1 is True
    async with session_scope() as db:
        events = await board.get_events(db, lesson['id'], after_sequence=0)
    element_id = events[0].element_id
    assert element_id

    ok2, err2 = await apply_student_board_operation(
        board=board, lesson_id=lesson['id'],
        operation={'op': 'erase', 'op_id': 'erase1', 'element_ids': [element_id]},
        author_id='u2', author_display_name='Bob', room_id='room1')
    assert ok2 is False
    assert 'own annotations' in (err2 or '').lower()

    ok3, err3 = await apply_student_board_operation(
        board=board, lesson_id=lesson['id'],
        operation={'op': 'erase', 'op_id': 'erase2', 'element_ids': [element_id]},
        author_id='u1', author_display_name='Alice', room_id='room1')
    assert ok3 is True, err3


async def test_clear_only_clears_own_annotations(make_lesson, seeded_student):
    lesson = await make_lesson(seeded_student)
    board = BoardService()
    await apply_student_board_operation(
        board=board, lesson_id=lesson['id'], operation=_ink_op('aa-0001', 0.1, 0.1),
        author_id='u1', author_display_name='Alice', room_id='room1')
    await apply_student_board_operation(
        board=board, lesson_id=lesson['id'], operation=_ink_op('bb-0001', 0.3, 0.3),
        author_id='u2', author_display_name='Bob', room_id='room1')

    ok, err = await apply_student_board_operation(
        board=board, lesson_id=lesson['id'],
        operation={'op': 'clear', 'op_id': 'clear-a'},
        author_id='u1', author_display_name='Alice', room_id='room1')
    assert ok is True, err

    async with session_scope() as db:
        doc = await board.reconstruct_document(db, lesson['id'])
    active = [e for e in doc.get('elements', []) if e.get('removed_at_sequence') is None]
    authors = {((e.get('payload') or {}).get('author_id')) for e in active}
    assert authors == {'u2'}


async def test_events_do_not_leak_into_other_room(make_lesson, seeded_student):
    lesson1 = await make_lesson(seeded_student)
    lesson2 = await make_lesson(seeded_student)
    board = BoardService()
    hub = LessonVoiceHub()
    hub.bind_board(board)
    p_room1 = FakeParticipant('room1', 'c1', 'u1', 'Alice')
    p_room2 = FakeParticipant('room2', 'c2', 'u2', 'Bob')
    await hub.register_room_participant('room1', p_room1)
    await hub.register_room_participant('room2', p_room2)
    hub.lesson_room_cache[lesson1['id']] = 'room1'
    hub.lesson_room_cache[lesson2['id']] = 'room2'

    await apply_student_board_operation(
        board=board, lesson_id=lesson1['id'], operation=_ink_op('r1op-001'),
        author_id='u1', author_display_name='Alice', room_id='room1')

    r1_events = [m for m in p_room1.sent if m.get('type') == 'board.event']
    r2_events = [m for m in p_room2.sent if m.get('type') == 'board.event']
    assert len(r1_events) == 1
    assert len(r2_events) == 0


async def test_simultaneous_ops_get_valid_sequence_order(make_lesson, seeded_student):
    lesson = await make_lesson(seeded_student)
    board = BoardService()

    async def submit(i: int):
        return await apply_student_board_operation(
            board=board, lesson_id=lesson['id'], operation=_ink_op(f'par-00{i}', 0.05 * i + 0.01, 0.1),
            author_id=f'u{i}', author_display_name=f'U{i}', room_id='room1')

    results = await asyncio.gather(*(submit(i) for i in range(6)))
    assert all(ok for ok, _ in results)
    async with session_scope() as db:
        events = await board.get_events(db, lesson['id'], after_sequence=0)
    seqs = [e.sequence for e in events]
    assert seqs == sorted(seqs)
    assert len(set(seqs)) == len(seqs)
    assert seqs == list(range(1, len(seqs) + 1))


async def test_backfill_restores_after_reconnect(make_lesson, seeded_student):
    lesson = await make_lesson(seeded_student)
    board = BoardService()
    for i in range(3):
        await apply_student_board_operation(
            board=board, lesson_id=lesson['id'], operation=_ink_op(f'op-000{i}', 0.05 * i + 0.01, 0.1),
            author_id='u1', author_display_name='Alice', room_id='room1')

    async with session_scope() as db:
        events = await board.get_events(db, lesson['id'], after_sequence=1)
    assert [e.sequence for e in events] == [2, 3]
    assert all(e.payload['author_id'] == 'u1' for e in events)
