"""SVG illustration pipeline: sanitization, generation and turn keywords."""
from __future__ import annotations

import pytest

import app.board.intent_handler as ih
from app.board.intent_handler import BoardIntentHandler, IntentContext
from app.board.svg_sanitizer import sanitize_svg


GOOD_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">'
    '<rect x="100" y="100" width="200" height="120" fill="#2979FF" stroke="#00D9FF" stroke-width="2"/>'
    '<text x="120" y="90" font-size="18" fill="#FFD740">Nucleus</text>'
    '<line x1="300" y1="160" x2="420" y2="160" stroke="#76FF03" marker-end="url(#arrow)"/>'
    '</svg>'
)


def test_sanitize_svg_keeps_valid_illustration():
    out = sanitize_svg(GOOD_SVG)
    assert out.startswith("<svg") and out.endswith("</svg>")
    assert "viewBox=\"0 0 800 500\"" in out
    assert "Nucleus" in out


def test_sanitize_svg_strips_dangerous_content():
    dirty = (
        '```svg\n<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500" onclick="alert(1)">'
        '<script>alert(2)</script><foreignObject><div>x</div></foreignObject>'
        '<image href="http://evil.example/x.png"/><a href="https://evil.example">x</a>'
        '<text x="10" y="20" font-size="18">ATP &amp; ADP</text></svg>\n```'
    )
    out = sanitize_svg(dirty)
    assert "<script" not in out.lower()
    assert "foreignObject" not in out
    assert "evil.example" not in out
    assert "onclick" not in out.lower()
    assert "ATP &amp; ADP" in out


def test_sanitize_svg_rejects_unsupported_elements_and_huge_input():
    with pytest.raises(ValueError):
        sanitize_svg('<svg xmlns="http://www.w3.org/2000/svg"><iframe/></svg>')
    with pytest.raises(ValueError):
        sanitize_svg('<svg xmlns="http://www.w3.org/2000/svg">' + "x" * 200_000 + "</svg>")


class _Rec:
    element_id = "el_svg"
    event_id = "evt_svg"
    sequence = 1


class _FakeBoard:
    def __init__(self):
        self.appended = []
        self.transients = []

    def set_publisher(self, p): ...

    async def publish_transient(self, lesson_id, event_type, payload):
        self.transients.append((event_type, payload))

    async def append_event(self, db, lesson_id, event_type, payload, **kw):
        self.appended.append((event_type, payload, kw))
        return _Rec()

    async def reconstruct_document(self, db, lesson_id):
        return {"elements": [], "last_sequence": 0}


class _FakeRegistry:
    def __init__(self):
        self.writes = []

    async def execute_structured(self, db, lesson_id, name, arguments, *, source="", **kw):
        self.writes.append((name, arguments, source))
        return {"ok": True, "event_id": "kw", "sequence": len(self.writes)}


@pytest.mark.asyncio
async def test_incomplete_svg_is_sent_back_for_repair(monkeypatch):
    board = _FakeBoard()
    registry = _FakeRegistry()
    handler = BoardIntentHandler(board=board, registry=registry)  # type: ignore[arg-type]
    calls: list[str] = []

    async def flaky_director(context, brief, *, feedback=""):
        calls.append(feedback)
        if not feedback:
            # Truncated response: sanitizer must reject it, not silently patch it.
            return {"svg": '<svg xmlns="http://www.w3.org/2000/svg"><text x="1" y="2">Hi</text>'}
        return {"svg": GOOD_SVG}

    monkeypatch.setattr(ih, "call_svg_director", flaky_director)
    context = IntentContext(
        board_summary=[], lesson_state={"topic": "Cells"}, transcript=[],
        intent="A detailed labelled cell diagram", focus="new_content", region_hint=None,
    )
    result = await handler.emit_svg_illustration(
        None, "lesson", context, source="qwen_tool", animate=False,
        region=(0.2, 0.2, 0.5, 0.35), context_payload={},
    )
    assert result["ok"] is True
    assert len(calls) == 2
    assert "incomplete" in calls[1].lower()
    assert board.appended[0][0] == "svg_illustration"


@pytest.mark.asyncio
async def test_svg_generation_publishes_event(monkeypatch):
    board = _FakeBoard()
    registry = _FakeRegistry()
    handler = BoardIntentHandler(board=board, registry=registry)  # type: ignore[arg-type]

    async def fake_director(context, brief, *, feedback=""):
        return {"title": "Cell membrane", "svg": GOOD_SVG}

    monkeypatch.setattr(ih, "call_svg_director", fake_director)
    context = IntentContext(
        board_summary=[],
        lesson_state={"topic": "Cells", "subject": "Biology"},
        transcript=[],
        intent="Cross-section of a cell membrane with labelled parts",
        focus="new_content",
        region_hint=None,
    )
    result = await handler.emit_svg_illustration(
        None,
        "lesson",
        context,
        source="qwen_tool",
        animate=False,
        region=(0.2, 0.2, 0.5, 0.35),
        context_payload={"topic": "Cells"},
    )
    assert result["ok"] is True
    assert [event[0] for event in board.appended] == ["svg_illustration"]
    payload = board.appended[0][1]
    assert payload["svg"].startswith("<svg")
    assert registry.writes == []  # keywords are written by the realtime tutor
    assert board.appended[0][2]["animate"] is False
    assert board.transients[0][0] == "drawing_requested"
    assert "relax" in board.transients[0][1]["message"].lower()


def test_sanitize_svg_output_is_valid_xml_with_single_namespace():
    import xml.etree.ElementTree as ET

    out = sanitize_svg(GOOD_SVG)
    # Output must re-parse cleanly and carry exactly one `xmlns`.
    root = ET.fromstring(out)
    assert root.tag.endswith("svg")
    assert out.count("xmlns=") == 1
    assert out.startswith("<svg") and out.endswith("</svg>")


def test_sanitize_svg_namespaces_bare_svg_root():
    import xml.etree.ElementTree as ET

    out = sanitize_svg('<svg viewBox="0 0 800 500"><rect x="1" y="1" width="2" height="2"/></svg>')
    assert out.count("xmlns=") == 1
    ET.fromstring(out)  # must re-parse


def test_svg_source_accepts_raw_svg_and_json_wrapper():
    from app.board.intent_handler import _svg_source_from_model

    raw = GOOD_SVG
    assert _svg_source_from_model(raw) == raw
    assert _svg_source_from_model(f"```svg\n{raw}\n```") == f"```svg\n{raw}\n```"
    assert _svg_source_from_model({"svg": raw, "title": "x"}) == raw
    import json

    assert _svg_source_from_model(json.dumps({"svg": raw})) == raw
    assert _svg_source_from_model({"title": "x"}) == ""
    assert _svg_source_from_model(None) == ""


def test_request_svg_illustration_context_is_optional():
    from app.board.schemas import CreateSvgIllustrationArgs

    args = CreateSvgIllustrationArgs.model_validate(
        {"visual_brief": "A labelled cross-section of a cell"}
    )
    assert args.visual_brief == "A labelled cross-section of a cell"
    assert args.context is None


def test_create_board_visual_context_is_optional():
    from app.board.schemas import CreateBoardVisualArgs

    args = CreateBoardVisualArgs.model_validate({"instruction": "Draw the water cycle"})
    assert args.instruction == "Draw the water cycle"
    assert args.context is None
    assert args.complexity == "detailed"
    assert args.visual_type == "diagram"
