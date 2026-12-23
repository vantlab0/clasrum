"""Wire-level validation of student blackboard operations.

The client sends ``{"type": "board.student_op", "operation": {...}}`` where the
operation is a discriminated union keyed on its own ``op`` field. These tests
lock the exact wire shape so the envelope can never regress into expecting a
nested ``{"op": {"op": ...}}`` document.
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.board.student_ops import (
    InkOp,
    ShapeOp,
    StudentOpEnvelope,
    TextOp,
    ink_payload,
)


def _wire_ink() -> dict:
    return {
        "op": "ink",
        "op_id": "ink-1797965728966000-0",
        "tool": "pen",
        "points": [
            {"x": 0.4645390070921986, "y": 0.32269503546099293},
            {"x": 0.47635933806146574, "y": 0.3262411347517731},
            {"x": 0.58274231678487, "y": 0.35815602836879434},
        ],
        "color": "#F2F0E8",
        "width": 2.4,
    }


def test_envelope_accepts_the_exact_client_wire_shape() -> None:
    envelope = StudentOpEnvelope.model_validate(_wire_ink())

    assert isinstance(envelope.root, InkOp)
    assert envelope.root.op_id == "ink-1797965728966000-0"
    assert len(envelope.root.points) == 3


@pytest.mark.parametrize(
    "operation",
    [
        {
            "op": "shape",
            "op_id": "shape-1-0",
            "shape": "ellipse",
            "start": {"x": 0.1, "y": 0.2},
            "end": {"x": 0.3, "y": 0.4},
        },
        {
            "op": "text",
            "op_id": "text-1-0",
            "position": {"x": 0.2, "y": 0.3},
            "text": "2 + 2 = 5?",
        },
    ],
)
def test_envelope_dispatches_every_union_member(operation: dict) -> None:
    envelope = StudentOpEnvelope.model_validate(operation)

    assert envelope.root.op == operation["op"]


def test_envelope_rejects_unknown_and_out_of_world_operations() -> None:
    with pytest.raises(ValidationError):
        StudentOpEnvelope.model_validate({"op": "teleport", "op_id": "x-1-0"})

    bad = _wire_ink()
    bad["points"] = [{"x": -1.0, "y": 0.5}, {"x": 0.5, "y": 0.5}]
    with pytest.raises(ValidationError):
        StudentOpEnvelope.model_validate(bad)


def test_ink_payload_is_stamped_as_student_owned() -> None:
    envelope = StudentOpEnvelope.model_validate(_wire_ink())
    payload = ink_payload(envelope.root)

    assert payload["owner"] == "student"
    assert payload["coordinate_space"] == "world"
    assert payload["client_op_id"] == "ink-1797965728966000-0"
    assert payload["stroke_width"] == 2.4
