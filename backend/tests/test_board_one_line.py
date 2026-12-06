"""Board write tool accepts full teaching content (no silent truncation)."""

from app.board.schemas import WriteHeadingArgs, WriteOnBoardArgs


def _write(text: str, style: str = "body") -> dict:
    return WriteOnBoardArgs(
        text=text,
        style=style,
        position="next_line",
        writing_style="progressive",
    ).build_payload()


def test_short_line_is_untouched() -> None:
    assert _write("Sunlight")["text"] == "Sunlight"
    assert _write("Plants make food")["text"] == "Plants make food"


def test_multiline_content_is_preserved() -> None:
    payload = _write("Photosynthesis\n- makes food\n- uses sunlight")
    assert "Photosynthesis" in payload["text"]
    assert "makes food" in payload["text"]
    assert "uses sunlight" in payload["text"]
    assert "\n" in payload["text"]


def test_paragraph_is_not_silently_truncated() -> None:
    text = (
        "Photosynthesis is the process by which green plants use sunlight to "
        "make food from carbon dioxide and water in the presence of chlorophyll."
    )
    payload = _write(text)
    assert payload["text"] == text


def test_title_is_a_single_h2_heading_line() -> None:
    payload = _write("Introduction to Photosynthesis", "h1")
    assert payload["text"] == "Introduction to Photosynthesis"
    assert payload["style"] == "subheading"
    assert payload["heading_level"] == 2
    assert _write("Introduction to Photosynthesis", "h2") == payload


def test_legacy_write_heading_level_one_renders_as_h2() -> None:
    payload = WriteHeadingArgs(
        text="Photosynthesis",
        position={"x": 0.1, "y": 0.1},
        level=1,
    ).build_payload()
    assert payload["level"] == 2
