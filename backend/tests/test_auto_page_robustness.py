"""Automatic page allocation robustness + layout/memory cleanup regressions.

Covers: oversized single elements on a full page, idempotent backend
page transitions (retries cannot double-allocate), measured-geometry
reuse inside one layout rebuild, bounded per-lesson layout locks, and
bounded transcript-trigger lesson state.
"""
from __future__ import annotations

import pytest

from app.board import layout
from app.board.layout import build_layout_state
from app.board.registry import ToolRegistry
from app.board.service import BoardService
from app.db.session import session_scope
from app.realtime.transcript_triggers import TranscriptTriggerSystem


@pytest.mark.asyncio
async def test_oversized_equation_allocates_fresh_page(seeded_student, make_lesson):
    lesson = await make_lesson(seeded_student, topic="Calculus", subject="Mathematics")
    registry = ToolRegistry(board=BoardService())

    async with session_scope() as db:
        for index in range(40):
            result = await registry.execute_structured(
                db, lesson["id"], "write_on_board",
                {"text": f"Filler line {index} to fill the page", "style": "body",
                 "position": "next_line", "writing_style": "instant"},
                source="qwen_tool",
            )
            assert result["ok"] is True, result

        equation = await registry.execute_structured(
            db, lesson["id"], "write_on_board",
            {"text": r"\(\int_0^1 x^2\,dx = \frac{1}{3}\)", "style": "equation",
             "position": "next_line", "writing_style": "instant"},
            source="qwen_tool",
        )
        assert equation["ok"] is True, equation
        document = await BoardService().reconstruct_document(db, lesson["id"])

    active_page = int(document.get("active_page") or 0)
    assert active_page >= 1
    live_equations = [
        e for e in document["elements"]
        if e.get("removed_at_sequence") is None
        and (e.get("payload") or {}).get("style") == "equation"
    ]
    assert live_equations, "oversized equation must land on the fresh page, not no_space"
    assert int(live_equations[0].get("page_index") or 0) == active_page


@pytest.mark.asyncio
async def test_backend_page_transition_is_idempotent_per_lesson(seeded_student, make_lesson):
    lesson = await make_lesson(seeded_student, topic="History", subject="Humanities")
    registry = ToolRegistry(board=BoardService())

    async with session_scope() as db:
        first = await registry._append_page_transition(db, lesson["id"], 0, reason="layout_full")
        second = await registry._append_page_transition(db, lesson["id"], 0, reason="layout_full")
        events = await BoardService().get_events(db, lesson["id"])

    assert first == 1 and second == 1
    transitions = [
        e for e in events
        if e.type == "clear" and (e.payload or {}).get("page_transition") is True
    ]
    assert len(transitions) == 1, "retry must not allocate a second page"


def test_layout_state_measures_each_text_element_once(monkeypatch):
    calls = {"count": 0}
    original = layout.estimate_text_size

    def counting(*args, **kwargs):
        calls["count"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(layout, "estimate_text_size", counting)
    doc = {"elements": [
        {
            "element_id": f"h_{i}",
            "type": "write_text",
            "created_sequence": i + 1,
            "position": {"x": 0.08, "y": 0.08 + i * 0.12},
            "payload": {"text": f"Heading {i}", "style": "heading", "heading_level": 2},
        }
        for i in range(3)
    ]}

    build_layout_state(doc)
    assert calls["count"] == 3, (
        "each sizeless text element is measured once per rebuild; the "
        "flow-cursor pass reuses the measured rects"
    )


def test_layout_locks_are_bounded_and_reused():
    first = layout.board_layout_lock("lesson-lock-a")
    assert layout.board_layout_lock("lesson-lock-a") is first
    for i in range(300):
        layout.board_layout_lock(f"lesson-lock-{i}")
    assert len(layout._layout_locks) <= 256


def test_trigger_lesson_state_is_bounded_and_clearable():
    system = TranscriptTriggerSystem(board=BoardService())
    for i in range(200):
        system.register_trigger(f"lesson-{i}", "photosynthesis", f"el_{i}")
    assert system.tracked_lesson_count <= 128
    # The most recent (active) lesson keeps its trigger after pruning.
    assert system.trigger_count("lesson-199") == 1
    removed = system.clear_triggers("lesson-199")
    assert removed == 1
    assert system.tracked_lesson_count <= 128
