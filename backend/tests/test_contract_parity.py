"""Contract parity: the machine fixture, backend constants and tool schemas."""
from __future__ import annotations

import json
from pathlib import Path

from app.board.service import BOARD_EVENT_TYPES
from app.board.tools import (
    DRAW_TOOL_NAME,
    WRITE_TOOL_NAME,
    DrawOnBoardArgs,
    WriteToBoardArgs,
    tool_schemas,
)
from app.board.layout import LayoutProfile
from app.board.world import LEGACY_ASPECT
from app.voice.lesson import CLIENT_MESSAGE_TYPES, SERVER_MESSAGE_TYPES

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "docs" / "contracts" / "event_types.json"
CONTRACTS = ROOT / "docs" / "contracts"


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_tool_examples_validate() -> None:
    write = json.loads((CONTRACTS / "write_to_board.example.json").read_text(encoding="utf-8"))
    draw = json.loads((CONTRACTS / "draw_on_board.example.json").read_text(encoding="utf-8"))
    assert WriteToBoardArgs.model_validate(write).blocks
    assert DrawOnBoardArgs.model_validate(draw).description


def test_exactly_two_board_tools_match_the_fixture() -> None:
    data = _fixture()
    names = [schema["name"] for schema in tool_schemas()]
    assert names == [WRITE_TOOL_NAME, DRAW_TOOL_NAME]
    assert data["board_tools"] == names
    assert set(names) == {"write_to_board", "draw_on_board"}


def test_active_event_types_are_known_board_events() -> None:
    data = _fixture()
    active = set(data["active_board_event_types"])
    assert active <= BOARD_EVENT_TYPES
    # No page-management event is produced by the active engine.
    assert "page_transition" not in json.dumps(data).lower()


def test_legacy_event_types_cover_the_full_historical_set() -> None:
    data = _fixture()
    assert set(data["legacy_board_event_types"]) == set(BOARD_EVENT_TYPES)


def test_world_coordinate_contract() -> None:
    data = _fixture()
    coords = data["coordinate_system"]
    assert coords["x"]["bounded"] is False
    assert coords["y"] == {"min": 0.0, "max": 1.0, "bounded": True}
    assert coords["camera"] == ["x"]
    assert coords["legacy_aspect"] == LEGACY_ASPECT
    assert coords["unit"] == "board_height"


def test_responsive_profiles_match_the_contract() -> None:
    data = _fixture()["responsive_profiles"]
    selection = data["selection"]
    assert LayoutProfile.from_viewport(844, selection["mobile_landscape_max_height_px"]).name == "mobile_landscape"
    assert LayoutProfile.from_viewport(1024, 768).name == "tablet"
    assert LayoutProfile.from_viewport(
        selection["desktop_min_width_px"], selection["desktop_min_height_px"]
    ).name == "desktop"
    for name, viewport in (
        ("mobile_landscape", (844, 390)),
        ("tablet", (1024, 768)),
        ("desktop", (1440, 900)),
    ):
        profile = LayoutProfile.from_viewport(*viewport)
        expected = data[name]
        for field, value in expected.items():
            assert getattr(profile, field) == value, (name, field)


def test_websocket_vocabulary_matches_the_backend() -> None:
    data = _fixture()
    assert set(data["ws_server_messages"]) == SERVER_MESSAGE_TYPES
    assert set(data["ws_client_messages"]) == CLIENT_MESSAGE_TYPES


def test_audio_contract_is_provider_neutral() -> None:
    audio = _fixture()["audio"]
    assert audio["turn_detection"] == "server_vad"
    assert audio["input_sample_rate"] == 16000
    assert audio["output_sample_rate"] == 24000
    assert audio["format"] == "pcm16"
