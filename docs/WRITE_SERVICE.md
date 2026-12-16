# WRITE service

Implementation: `backend/app/teaching/writing.py`.

WRITE puts textual and mathematical teaching content on the board using
**native Flutter rendering**, never generated SVG.

## Content mapping

| `content_type` | board event | notes |
|---|---|---|
| `heading` | `write_heading` | H2, underlined, blue |
| `subheading` | `write_text` (subheading) | |
| `definition` | `write_definition` when `Term: body`, else `write_text` (definition style) | |
| `explanation`, `example`, `variables`, `derivation` | `write_text` (body) | |
| `bullet_list` | `write_bullet_list` (bullet) | lines or `a; b; c` |
| `numbered_steps` | `write_bullet_list` (numbered) | |
| `equation`, `chemical_equation`, `formula` | `write_equation` | LaTeX without `$` delimiters |
| `table` | `write_text` (code/monospace) | aligned text rows in v1 |
| `note` | `write_text` (note, yellow) | |
| `label` | `write_text` (label, secondary) | |

`font_size` (12–96) maps to the existing `font_scale` (0.5–2.5), `alignment`
maps to `align`, and the backend chooses a chalk colour role per content type
(the model may not pick arbitrary colours).

## Placement and pages

All placement goes through `BlackboardLayoutManager` under a per-lesson layout
lock. The model never supplies coordinates. If the active page is full:

1. the element is test-fitted on an empty page;
2. a persisted `clear` event with `page_transition: true` is appended
   (deterministic transition id, previous pages intact);
3. the element is placed on the new page.

If it cannot fit even an empty page, the WRITE fails with an explicit,
recoverable validation error and teaching continues.

## Identity and anchoring

The event id is deterministic: `seg_<segment_id>_<operation_id>`, so retries are
idempotent. The payload carries `operation_id` and `segment_id` for association
and client acknowledgement. A `speech_anchor` trigger keeps its anchor id in the
payload for client-side reveal; the event itself is committed immediately so it
can never be lost if the anchor passes.

## Updates and management

`update_text`, `update_equation`, `move_object`, `highlight_object`,
`erase_ai_object` and `create_page` are deterministic backend operations, not
teaching tools. `erase_ai_object` resolves the creating event's owner and
refuses student-owned material.
