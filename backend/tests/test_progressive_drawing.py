"""Complete-illustration generation (no batches, no staged reveals).

The drawing director produces ONE complete plan which is published as a single
``draw_plan`` event. Generation runs in a background task owned by the realtime
hub; stale results are rejected before they can touch the board.
"""
from __future__ import annotations

import asyncio

import pytest

import app.board.intent_handler as ih
from app.board.intent_handler import (
    BoardIntentHandler,
    IntentContext,
    IntentHandlingError,
)
from app.board.service import BoardService


def _element(i: int, *, stage: int = 1, animation: dict | None = None) -> dict:
    element = {
        "id": f"e{i}",
        "kind": "rectangle",
        "geometry": {
            "position": {"x": 0.05 * (i % 8), "y": 0.05 * (i % 8)},
            "size": {"w": 0.1, "h": 0.1},
        },
        "stage": stage,
        "duration_ms": 300,
        "delay_ms": 0,
    }
    if animation is not None:
        element["animation"] = animation
    return element


def _plan(elements=None, *, stages=None, triggers=None) -> dict:
    return {
        "protocol": "clasrum.drawing",
        "version": 1,
        "title": "Complete illustration",
        "elements": elements if elements is not None else [_element(1)],
        "stages": stages or [],
        "triggers": triggers or [],
    }


class _Rec:
    def __init__(self, element_id, event_id, sequence):
        self.element_id = element_id
        self.event_id = event_id
        self.sequence = sequence


class _FakeBoard:
    """In-memory BoardService stand-in capturing append + transient order."""

    def __init__(self, *, fail_append=False):
        self.appended = []  # (type, payload, event_id)
        self.transients = []  # (type, payload)
        self.order = []  # interleaved 'append'/'transient'/'call'
        self.animate_flags = []
        self._fail_append = fail_append
        self.sequence = 0

    def set_publisher(self, p): ...

    async def publish_transient(self, lesson_id, event_type, payload):
        self.transients.append((event_type, payload))
        self.order.append(("transient", event_type))

    async def append_event(self, db, lesson_id, event_type, payload, **kw):
        event_id = kw.get("event_id") or f"ev{self.sequence}"
        self.order.append(("append", event_type))
        self.animate_flags.append(kw.get("animate"))
        if self._fail_append:
            raise RuntimeError("persist boom")
        self.appended.append((event_type, payload, event_id))
        self.sequence += 1
        return _Rec("el_plan", event_id, self.sequence)

    async def reconstruct_document(self, db, lesson_id):
        return {"elements": [], "last_sequence": 0}


def _ctx(intent="draw X"):
    return IntentContext(
        board_summary=[], lesson_state={}, transcript=[],
        intent=intent, focus="new_content", region_hint=None,
    )


async def _emit(board, *, is_stale=None, **kw):
    handler = BoardIntentHandler(board=board)  # type: ignore[arg-type]
    return await handler.emit_complete_plan(
        None, "lesson", _ctx(), source="qwen_tool", animate=False,
        region=(0.1, 0.1, 0.5, 0.5), context_payload={},
        is_stale=is_stale, **kw,
    )


# ---------------------------------------------------------------------------
# one complete illustration
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_drawing_requested_reserves_region_before_generation(monkeypatch):
    board = _FakeBoard()
    calls = {"n": 0}

    async def fake(context):
        calls["n"] += 1
        assert any(t == "drawing_requested" for t, _ in board.transients)
        return _plan()

    monkeypatch.setattr(ih, "call_board_director", fake)
    await _emit(board)
    req = [p for t, p in board.transients if t == "drawing_requested"][0]
    assert req["region"]["w"] > 0 and req["region"]["h"] > 0
    assert board.transients[0][0] == "drawing_requested"
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_single_draw_plan_event_and_no_extend_batches(monkeypatch):
    board = _FakeBoard()
    calls = {"n": 0}

    async def fake(context):
        calls["n"] += 1
        return _plan([_element(1), _element(2), _element(3)])

    monkeypatch.setattr(ih, "call_board_director", fake)
    result = await _emit(board)
    assert result["ok"] is True
    assert [t for t, _, _ in board.appended] == ["draw_plan"]
    assert calls["n"] == 1, "one complete plan, not incremental batches"
    assert board.appended[0][1]["complete"] is True
    assert board.animate_flags == [False], "illustration renders immediately, no chalk animation"
    assert result["cue_phrases"] == []


@pytest.mark.asyncio
async def test_staged_reveals_are_removed_from_complete_plan(monkeypatch):
    board = _FakeBoard()

    async def fake(context):
        return _plan(
            [_element(1, stage=1), _element(2, stage=2)],
            stages=[{"stage": 1, "description": "outline", "element_ids": ["e1"], "pause_ms": 0},
                    {"stage": 2, "description": "detail", "element_ids": ["e2"], "pause_ms": 0}],
            triggers=[{"phrase": "detail", "target": "stage_2", "action": "reveal"}],
        )

    monkeypatch.setattr(ih, "call_board_director", fake)
    await _emit(board)
    payload = board.appended[0][1]
    assert "stages" not in payload
    assert "triggers" not in payload
    assert all(element["stage"] == 1 for element in payload["elements"])
    # Every element is shown at once: no chalk-writing duration/delay timeline.
    assert all(element["duration_ms"] == ih.MIN_DURATION_MS for element in payload["elements"])
    assert all(element["delay_ms"] == 0 for element in payload["elements"])


@pytest.mark.asyncio
async def test_optional_subtle_animation_is_preserved(monkeypatch):
    board = _FakeBoard()
    motion = {"kind": "flow", "amplitude": 0.15, "period_ms": 2400, "phase_ms": 100}

    async def fake(context):
        return _plan([_element(1), _element(2, animation=motion)])

    monkeypatch.setattr(ih, "call_board_director", fake)
    await _emit(board)
    elements = board.appended[0][1]["elements"]
    assert "animation" not in elements[0]
    assert elements[1]["animation"]["kind"] == "flow"
    assert elements[1]["animation"]["amplitude"] == 0.15


@pytest.mark.asyncio
async def test_invalid_model_output_fails_without_publishing(monkeypatch):
    board = _FakeBoard()

    async def fake(context):
        return {"protocol": "clasrum.drawing", "version": 1, "elements": "bad"}

    monkeypatch.setattr(ih, "call_board_director", fake)
    with pytest.raises(IntentHandlingError):
        await _emit(board)
    assert board.appended == []
    assert any(t == "drawing_failed" for t, _ in board.transients)


@pytest.mark.asyncio
async def test_validation_retry_then_success(monkeypatch):
    board = _FakeBoard()
    state = {"n": 0}

    async def fake(context):
        state["n"] += 1
        if state["n"] == 1:
            return {"protocol": "clasrum.drawing", "version": 1, "elements": []}
        return _plan([_element(1)])

    monkeypatch.setattr(ih, "call_board_director", fake)
    result = await _emit(board)
    assert result["ok"] is True
    assert state["n"] == 2
    assert len(board.appended) == 1


@pytest.mark.asyncio
async def test_transport_failure_publishes_drawing_failed(monkeypatch):
    board = _FakeBoard()

    async def fake(context):
        raise ih.IntentHandlingError("Board director timed out", code="qwen_unavailable")

    monkeypatch.setattr(ih, "call_board_director", fake)
    with pytest.raises(IntentHandlingError):
        await _emit(board)
    assert board.appended == []
    assert any(t == "drawing_failed" for t, _ in board.transients)


@pytest.mark.asyncio
async def test_stale_result_is_not_published(monkeypatch):
    board = _FakeBoard()

    async def fake(context):
        return _plan()

    monkeypatch.setattr(ih, "call_board_director", fake)
    with pytest.raises(IntentHandlingError) as err:
        await _emit(board, is_stale=lambda: True)
    assert err.value.code == "stale_drawing"
    assert board.appended == []
    assert any(t == "drawing_cancelled" for t, _ in board.transients)


@pytest.mark.asyncio
async def test_generation_does_not_block_other_work(monkeypatch):
    board = _FakeBoard()
    gate = asyncio.Event()

    async def fake(context):
        await gate.wait()
        return _plan()

    monkeypatch.setattr(ih, "call_board_director", fake)
    task = asyncio.create_task(_emit(board))
    tick = asyncio.create_task(asyncio.sleep(0))
    await asyncio.wait_for(tick, timeout=1)
    assert not task.done()
    gate.set()
    await asyncio.wait_for(task, timeout=2)
    assert len(board.appended) == 1
