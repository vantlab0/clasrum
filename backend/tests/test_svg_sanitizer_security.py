"""SVG sanitizer security gates (never render untrusted SVG)."""
from __future__ import annotations

import pytest

from app.drawing.svg_sanitizer import MAX_ELEMENTS, sanitize_svg, validate_svg

VALID = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">'
    '<defs><marker id="arrow" markerWidth="8" markerHeight="8" refX="4" refY="4">'
    '<path d="M0,0 L8,4 L0,8 z" fill="#FFD740"/></marker></defs>'
    '<rect x="60" y="60" width="200" height="120" fill="#2979FF" stroke="#00D9FF"/>'
    '<text x="70" y="50" font-size="20" fill="#FFD740">Nucleus</text>'
    '<line x1="260" y1="120" x2="420" y2="120" stroke="#76FF03" marker-end="url(#arrow)"/>'
    "</svg>"
)


def test_valid_freehand_illustration_survives_with_metadata():
    info = validate_svg(VALID)
    assert info.view_box == "0 0 800 500"
    assert info.element_count >= 5
    assert "Nucleus" in info.svg
    assert 'marker-end="url(#arrow)"' in info.svg
    assert info.svg.count("xmlns=") == 1


@pytest.mark.parametrize(
    "payload",
    [
        '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg"><rect onclick="alert(1)" width="10" height="10"/></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg"><image href="https://evil.example/x.png"/></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><body xmlns="http://www.w3.org/1999/xhtml">x</body></foreignObject></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg"><iframe src="https://evil.example"/></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg"><style>@import url(https://evil.example/x.css);</style></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg"><a href="javascript:alert(1)"><text>x</text></a></svg>',
        '<svg xmlns="http://www.w3.org/2000/svg"><rect style="fill:url(https://evil.example/x)" width="2" height="2"/></svg>',
        '<!DOCTYPE svg [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><svg xmlns="http://www.w3.org/2000/svg">&xxe;</svg>',
    ],
)
def test_dangerous_svg_is_neutralized_or_rejected(payload):
    try:
        out = sanitize_svg(payload)
    except ValueError:
        return
    lowered = out.lower()
    for needle in ("<script", "onclick", "evil.example", "foreignobject", "<iframe", "javascript:", "@import"):
        assert needle not in lowered


def test_unbounded_dimensions_rejected():
    with pytest.raises(ValueError):
        sanitize_svg('<svg xmlns="http://www.w3.org/2000/svg" width="999999" height="999999"></svg>')
    with pytest.raises(ValueError):
        sanitize_svg('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 0 500"></svg>')
    with pytest.raises(ValueError):
        sanitize_svg('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800"></svg>')


def test_excessive_element_count_rejected():
    body = "".join('<rect x="1" y="1" width="1" height="1"/>' for _ in range(MAX_ELEMENTS + 5))
    with pytest.raises(ValueError):
        sanitize_svg(f'<svg xmlns="http://www.w3.org/2000/svg">{body}</svg>')


def test_path_complexity_bounded():
    d = "M0,0 " + " ".join("L1,1" for _ in range(500))
    with pytest.raises(ValueError):
        sanitize_svg(
            f'<svg xmlns="http://www.w3.org/2000/svg"><path d="{d}"/></svg>'
        )


def test_text_length_bounded():
    text = "word " * 100
    with pytest.raises(ValueError):
        sanitize_svg(
            '<svg xmlns="http://www.w3.org/2000/svg"><text>' + text + "</text></svg>"
        )


def test_external_url_reference_is_removed():
    out = sanitize_svg(
        '<svg xmlns="http://www.w3.org/2000/svg">'
        '<rect width="10" height="10" fill="url(https://evil.example/x)"/>'
        "</svg>"
    )
    assert "evil.example" not in out


def test_unsafe_attributes_are_dropped():
    out = sanitize_svg(
        '<svg xmlns="http://www.w3.org/2000/svg" data-evil="1">'
        '<rect width="10" height="10" fill="notacolor" stroke="#00D9FF"/>'
        "</svg>"
    )
    assert "data-evil" not in out
    assert "notacolor" not in out
    assert "#00D9FF" in out


def test_incomplete_svg_rejected_for_repair():
    with pytest.raises(ValueError, match="incomplete"):
        sanitize_svg('<svg xmlns="http://www.w3.org/2000/svg"><text>Hi</text>')
