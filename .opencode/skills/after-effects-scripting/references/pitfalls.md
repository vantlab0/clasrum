# After Effects scripting pitfalls (found the hard way)

## Running scripts
- **DoScriptFile returns nothing.** Results must be written to a file (`w()` in lib.jsx → `~/.ae-bridge/out.txt`). `ae_run.sh` prints it.
- **Uncaught errors open a modal dialog** in AE that blocks the user until clicked. Always wrap in `RUN()` (suppresses dialogs, reports `ERR ... @line`).
- **Non-ASCII text** (Cyrillic, "·", emoji) in a UTF-8 .jsx without BOM is mis-read. `ae_run.sh` converts every non-ASCII char to `\uXXXX`, so write strings normally.
- **ExtendScript is ES3**: no `let/const`, arrow functions, `Array.map/forEach`, `JSON`, template strings.
- The user may be working in AE while you run scripts. Keep scripts short and wrapped in an undo group. Some AE MCP plugins crashed AE when used concurrently; plain DoScriptFile has been stable.

## Shapes
- **Group order**: `addProperty("ADBE Vector Group")` appends at the bottom of Contents; lower = drawn behind. A check mark added after its circle is hidden behind the circle's fill → `group.moveTo(1)` (lib: `onTop`, `strokePath` does it automatically).
- **Reference invalidation**: adding a property to a group invalidates earlier references to its siblings (`Object is invalid`). Name groups and re-fetch (`vp(layer, "circle", "ADBE Vector Graphic - Fill")`) after the layer is fully built.
- Shape gradient fill colours are not scriptable (value type NO_VALUE). Use a solid with Gradient Ramp / 4-Color Gradient, or Set Matte.
- Rect roundness is in pixels; for a pill use `height/2`.
- SVG import via scripting returns null. Rebuild logos as shape paths (convert SVG paths to vertices/tangents in Python) or ask the user to import manually.

## Effects
- Parameter indices differ between effects/versions. 4-Color Gradient's property 1 is a NO_VALUE group. Set by value type (`setByType`) or by matchName.
- Box Blur: property 1 = radius, property 2 = iterations. Setting property 2 to 40 gives 40 iterations of a tiny radius (a hard-edged "shadow ledge"). Use `softBlur(layer, radius)`.
- `comp.saveFrameToPng` produced wrong colours in real projects. Render through the Render Queue and read frames with ffmpeg.

## Text
- AE silently substitutes a font (e.g. Myriad Pro) when the requested one is missing or lacks glyphs for the text; `td.font` then reads back the substitute. `txt()` reports it in WARNINGS.
- A text layer's anchor is at the baseline start. For scaling from the centre, set the anchor from `sourceRectAtTime(0,false)`, as a static value.
- Source Text keyframes are hold keys, fine for counters/labels (`textKeys`). With centre justification a changed string stays centred; with left justification it grows to the right.

## Transforms, parenting, 3D
- Child position is in the parent's space. For shape-layer parents (anchor [0,0]) the child's local position = comp point − parent's comp position through the whole chain (`compPos`). Place children before keying the parent.
- Opacity is not inherited by children: every child needs its own fade-in, or it shows while the parent is still invisible.
- 2D vs 3D properties have 2 vs 3 dimensions; `keys()`/`setv()` fit arrays to the property.
- In projects built as collapsed 3D stacks (every layer 3D + Collapse Transformations, driven by a 3D camera), a new 2D layer inside those comps renders tiny/misplaced and breaks track mattes. Make new layers 3D + collapse there, and prefer per-layer effects over track mattes.
- Motion blur: keep it off unless the user asks.

## Render / verify
- Render Queue: uncheck other queued items instead of deleting them. Pick an existing H.264 output template (names differ per version; `render_preview.jsx` searches).
- The render has the comp's frame rate. When matching audio/other edits to it, remember an element becomes visible 2-3 frames after its layer's in-point (fade/scale from 0). Time things to the rendered frame, checked on a contact sheet.
