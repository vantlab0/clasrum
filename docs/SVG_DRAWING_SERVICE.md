# SVG Drawing Service

Implementation: `backend/app/teaching/drawing.py` +
`backend/app/board/svg_sanitizer.py`.

## Purpose

DRAW is a teaching tool that requests a *picture*, not renderer instructions.
The drawing service executes it as an **independent Qwen 3.7 Flash request** with
its own provider instance, concurrency limit, timeout, cache and failure path.

## Flow

```
DrawOperation (from LessonSegment)
  → allocate_region (backend-owned, non-overlapping)
  → DrawingRequest
  → Qwen 3.7 Flash (drawing system prompt, raw SVG output)
  → validate_svg (allow-list, bounds, complexity)
      ├─ invalid → exactly one correction request with the validator error
      └─ valid   → DrawingResult(svg, viewBox, hash, attempts)
  → board.append_svg_illustration (one board object, backend ids)
  → board.svg.ready (reference + sequence + hash; SVG rides board.event)
```

The illustration is delivered immediately after validation. It never waits for
speech completion, segment completion or other drawing requests.

## Educational freehand look

The drawing prompt asks for a hand-drawn whiteboard aesthetic: organic
slightly-imperfect strokes, natural curves, clear labels, arrows/connectors,
bright distinguishable colours, generous spacing, readable 14–28 px labels and
no decorative clutter. The result is still SVG (vector paths/shapes/text) –
freehand appearance never means Flutter point lists.

## Supported drawing types

Scientific, physics, biology, chemistry apparatus, mathematical graphs,
geometric constructions, engineering, electrical circuits, flowcharts, process
diagrams, conceptual/mechanical illustrations, coordinate systems, anatomy,
educational maps/structures. The type is expressed through `concept`,
`drawing_instruction` and `labels`; no template registry is involved.

## Security gates

Rejected outright: non-SVG roots, DTD/entities, script/style/foreignObject/
image/use/iframe, animation elements, event handlers, `href`/`src`, external
`url()`, unsafe CSS, non-allow-listed attributes/elements, invalid colours,
unbounded width/height/viewBox, >600 elements, >400 commands per path,
>4000 total path commands, >2000 text chars, >150 KiB.

Only the sanitized document is persisted or rendered. Flutter renders it with
`flutter_svg`/`vector_graphics` as inert data; it never executes scripts or
fetches external resources.

## Caching and cost

A bounded LRU keyed by concept + instruction + style + complexity + labels
avoids regenerating an identical illustration. Drawing calls are only made when
a segment actually requests DRAW, and each DRAW is one model request (plus at
most one correction).

## Tests

`backend/tests/test_svg_drawing_service.py`,
`test_svg_sanitizer_security.py`, `test_svg_illustration.py` (legacy path).
