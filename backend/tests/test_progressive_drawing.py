"""Progressive illustration rendering (requirement 2) + pen lifecycle (1).

Backend tests: genuine incremental batches, first batch before full completion,
stable ids + ordering, duplicate prevention, cancellation/partial failure,
drawing retry, and no blocking of ordinary teaching.
"""
from __future__ import annotations

import asyncio

import pytest

import app.board.intent_handler as ih
from app.board.intent_handler import BoardIntentHandler, IntentContext
from app.board.service import BoardService


def _rect(i: int, stage: int = 1) -> dict:
    return {
        "id": f"e{i}",
        "kind": "rectangle",
        "geometry": {"position": {"x": 0.05 * (i % 8), "y": 0.05 * (i % 8)}, "size": {"w": 0.1, "h": 0.1}},
        "stage": stage,
        "duration_ms": 300,
        "delay_ms": 0,
    }


def _batch(elements, done, stages=None, triggers=None):
    return {
        "protocol": "clasrum.drawing",
        "version": 1,
        "title": "T",
        "elements": elements,
        "stages": stages or [],
        "triggers": triggers or [],
        "done": done,
    }


class _Rec:
    def __init__(self, element_id, event_id, sequence):
        self.element_id = element_id
        self.event_id = event_id
        self.sequence = sequence


class _FakeBoard:
    """In-memory BoardService stand-in capturing append + transient order."""

    def __init__(self, *, fail_on_batch=None, cancel_on_batch=None):
        self.appended = []  # (type, payload, event_id)
        self.transients = []  # (type, payload)
        self.order = []  # interleaved 'append'/'transient'/'call'
        self._fail_on_batch = fail_on_batch or set()
        self._cancel_on_batch = cancel_on_batch or set()
        self.sequence = 0

    def set_publisher(self, p): ...

    async def publish_transient(self, lesson_id, event_type, payload):
        self.transients.append((event_type, payload))
        self.order.append(("transient", event_type))

    async def append_event(self, db, lesson_id, event_type, payload, **kw):
        event_id = kw.get("event_id") or f"ev{self.sequence}"
        batch_index = (payload or {}).get("batch_index")
        self.order.append(("append", event_type, batch_index))
        if batch_index in self._cancel_on_batch:
            raise asyncio.CancelledError()
        if batch_index in self._fail_on_batch:
            raise RuntimeError("persist boom")
        # only committed events are recorded
        self.appended.append((event_type, payload, event_id))
        self.sequence += 1
        return _Rec("el_plan", event_id, self.sequence)


def _ctx(intent="draw X"):
    return IntentContext(
        board_summary=[], lesson_state={}, transcript=[],
        intent=intent, focus="new_content", region_hint=None,
    )


async def _no_triggers(db, lid, plan, idmap, eid):
    return []


async def _emit(board, **kw):
    h = BoardIntentHandler(board=board)  # type: ignore[arg-type]
    h._register_triggers = _no_triggers  # type: ignore[assignment]
    return await h._emit_progressive_plan(
        None, "lesson", _ctx(), source="qwen_tool", animate=True,
        region=(0.1, 0.1, 0.5, 0.5), context_payload={}, **kw,
    )


# ---------------------------------------------------------------------------
# requirement 1 + 2 ordering
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_drawing_requested_reserves_region_before_generation(monkeypatch):
    board = _FakeBoard()
    calls = {"n": 0}

    async def fake(context):
        calls["n"] += 1
        # region reservation + pen signal must already have happened
        assert any(t == "drawing_requested" for t, _ in board.transients)
        return _batch([_rect(1)], done=True)

    monkeypatch.setattr(ih, "call_board_director", fake)
    await _emit(board)
    req = [p for t, p in board.transients if t == "drawing_requested"][0]
    assert req["region"]["w"] > 0 and req["region"]["h"] > 0
    assert board.transients[0][0] == "drawing_requested"


# ---------------------------------------------------------------------------
# progressive batch delivery
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_progressive_batch_delivery(monkeypatch):
    board = _FakeBoard()
    state = {"n": 0}

    async def fake(context):
        state["n"] += 1
        n = state["n"]
        if n == 1:
            return _batch([_rect(1), _rect(2)], done=False)
        return _batch([_rect(3)], done=True)

    monkeypatch.setattr(ih, "call_board_director", fake)
    res = await _emit(board)
    assert res["ok"] is True
    types = [t for t, _, _ in board.appended]
    assert types == ["draw_plan", "extend_draw_plan"], types
    # first batch published before second generated/published
    assert board.order[0][1] == "drawing_requested"
    appends = [o for o in board.order if o[0] == "append"]
    assert appends[0][1] == "draw_plan"
    assert appends[1][1] == "extend_draw_plan"


@pytest.mark.asyncio
async def test_first_batch_arrives_before_full_drawing_completion(monkeypatch):
    board = _FakeBoard()
    gate = asyncio.Event()

    async def fake(context):
        n = len([a for a in board.appended if a[0] in ("draw_plan", "extend_draw_plan")])
        if n == 0:
            return _batch([_rect(1)], done=False)
        await gate.wait()  # second batch held back
        return _batch([_rect(2)], done=True)

    monkeypatch.setattr(ih, "call_board_director", fake)
    task = asyncio.create_task(_emit(board))
    # wait until first batch committed while second still blocked
    for _ in range(50):
        if any(a[0] == "draw_plan" for a in board.appended):
            break
        await asyncio.sleep(0.01)
    assert any(a[0] == "draw_plan" for a in board.appended)
    assert not task.done()
    # first batch's complete=false; not waiting for the rest
    dp = [a for a in board.appended if a[0] == "draw_plan"][0]
    assert dp[1].get("complete") is False
    gate.set()
    await asyncio.wait_for(task, timeout=2)


# ---------------------------------------------------------------------------
# stable ids + ordering
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_stable_element_ids_and_ordering(monkeypatch):
    board = _FakeBoard()
    seq = {"n": 0}

    async def fake(context):
        seq["n"] += 1
        if seq["n"] == 1:
            return _batch([_rect(1), _rect(2)], done=False)
        return _batch([_rect(3), _rect(4)], done=True)

    monkeypatch.setattr(ih, "call_board_director", fake)
    await _emit(board)
    ids = []
    for t, payload, _ in board.appended:
        for e in payload.get("elements", []):
            ids.append(e["id"])
    assert ids == ["e1", "e2", "e3", "e4"], ids


# ---------------------------------------------------------------------------
# duplicate batches / duplicate ids
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_duplicate_batches_and_ids_prevented(monkeypatch):
    board = _FakeBoard()
    seq = {"n": 0}

    async def fake(context):
        seq["n"] += 1
        if seq["n"] == 1:
            return _batch([_rect(1)], done=False)
        # second batch repeats e1 and adds e2
        return _batch([_rect(1), _rect(2)], done=True)

    monkeypatch.setattr(ih, "call_board_director", fake)
    await _emit(board)
    ids = [e["id"] for _, p, _ in board.appended for e in p.get("elements", [])]
    assert ids == ["e1", "e2"], ids
    # stable deterministic event ids -> idempotent replay, no duplicate events
    event_ids = [eid for _, _, eid in board.appended]
    assert len(event_ids) == len(set(event_ids))


# ---------------------------------------------------------------------------
# cancellation + partial failure
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_cancellation_keeps_committed_batches(monkeypatch):
    board = _FakeBoard(cancel_on_batch={2})
    seq = {"n": 0}

    async def fake(context):
        seq["n"] += 1
        if seq["n"] == 1:
            return _batch([_rect(1)], done=False)
        return _batch([_rect(2)], done=True)

    monkeypatch.setattr(ih, "call_board_director", fake)
    # cancellation raised at append of batch 2
    with pytest.raises(asyncio.CancelledError):
        await _emit(board)
    assert any(a[0] == "draw_plan" for a in board.appended)  # batch 1 committed
    assert any(t == "drawing_cancelled" for t, _ in board.transients)


@pytest.mark.asyncio
async def test_cancellation_during_generation(monkeypatch):
    board = _FakeBoard()
    seq = {"n": 0}

    async def fake(context):
        seq["n"] += 1
        if seq["n"] == 1:
            return _batch([_rect(1)], done=False)
        raise asyncio.CancelledError()

    monkeypatch.setattr(ih, "call_board_director", fake)
    with pytest.raises(asyncio.CancelledError):
        await _emit(board)
    assert any(a[0] == "draw_plan" for a in board.appended)
    assert any(t == "drawing_cancelled" for t, _ in board.transients)


@pytest.mark.asyncio
async def test_partial_failure_keeps_committed_batches(monkeypatch):
    board = _FakeBoard(fail_on_batch={2})
    seq = {"n": 0}

    async def fake(context):
        seq["n"] += 1
        if seq["n"] == 1:
            return _batch([_rect(1)], done=False)
        return _batch([_rect(2)], done=True)

    monkeypatch.setattr(ih, "call_board_director", fake)
    await _emit(board)
    # batch 1 remains; batch 2 failed; drawing_failed signalled; not raised
    assert any(a[0] == "draw_plan" for a in board.appended)
    ids = [e["id"] for _, p, _ in board.appended for e in p.get("elements", [])]
    assert ids == ["e1"], ids
    assert any(t == "drawing_failed" for t, _ in board.transients)


@pytest.mark.asyncio
async def test_partial_failure_model_batch_invalid(monkeypatch):
    board = _FakeBoard()
    seq = {"n": 0}

    async def fake(context):
        seq["n"] += 1
        if seq["n"] == 1:
            return _batch([_rect(1)], done=False)
        # invalid element kind in later batch
        return {"protocol": "clasrum.drawing", "version": 1, "elements": [{"id": "x", "kind": "drop_table", "geometry": {}}], "done": True}

    monkeypatch.setattr(ih, "call_board_director", fake)
    with pytest.raises(ih.IntentHandlingError):
        await _emit(board)
    assert any(a[0] == "draw_plan" for a in board.appended)  # committed batch 1 stays
    assert any(t == "drawing_failed" for t, _ in board.transients)


# ---------------------------------------------------------------------------
# drawing retry
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_drawing_retry_on_invalid_batch(monkeypatch):
    board = _FakeBoard()
    attempts = {"n": 0}

    async def fake(context):
        attempts["n"] += 1
        # first attempt invalid, correction retry valid
        if attempts["n"] == 1:
            return {"protocol": "clasrum.drawing", "version": 1, "elements": [{"id": "x", "kind": "drop_table", "geometry": {}}], "done": True}
        return _batch([_rect(1)], done=True)

    monkeypatch.setattr(ih, "call_board_director", fake)
    res = await _emit(board)
    assert res["ok"] is True
    assert attempts["n"] == 2  # one bounded correction retry


@pytest.mark.asyncio
async def test_drawing_retry_transport(monkeypatch):
    board = _FakeBoard()
    attempts = {"n": 0}

    async def fake(context):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise ih.IntentHandlingError("rate limited", code="qwen_rate_limited", retryable=True)
        return _batch([_rect(1)], done=True)

    # transport retry happens inside call_board_director; here simulate by
    # retrying _generate_batch's call. call_board_director itself raises; our
    # progressive layer surfaces it. We test bounded validation retry instead.
    monkeypatch.setattr(ih, "call_board_director", fake)
    # _generate_batch re-raises transport errors (not validation retry);
    # drawing retry for transport is handled inside call_board_director.
    with pytest.raises(ih.IntentHandlingError):
        await _emit(board)


# ---------------------------------------------------------------------------
# no drawing request blocks ordinary teaching
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_drawing_request_does_not_block_other_work(monkeypatch):
    board = _FakeBoard()
    started = asyncio.Event()
    release = asyncio.Event()

    async def fake(context):
        started.set()
        await release.wait()  # drawing director slow
        return _batch([_rect(1)], done=True)

    monkeypatch.setattr(ih, "call_board_director", fake)
    task = asyncio.create_task(_emit(board))
    await asyncio.wait_for(started.wait(), timeout=1)
    # ordinary teaching work on the same loop proceeds while drawing runs
    await asyncio.sleep(0)
    ordinary = asyncio.create_task(asyncio.sleep(0))
    await asyncio.wait_for(ordinary, timeout=1)
    assert not task.done()
    release.set()
    await asyncio.wait_for(task, timeout=2)
