---
name: ae-remotion-bridge
description: Translate Remotion motion (interpolate, spring, Easing.bezier, Sequence, transitions) into After Effects through the MCP. Use when a brief or reference is in Remotion terms or a Remotion composition is ported. Load ae-motion-core first.
---

# Remotion → After Effects bridge

Remotion's skills (`remotion-dev/skills`, e.g. `remotion-best-practices`, `remotion-markup`) are the best written rules for *code-precise* motion: every value is a function of the frame, every curve is named, timing is in frames from `fps`. This skill lets you think and spec in those terms, then build the result as native, editable After Effects through this MCP server.

Load `ae-motion-core` first: it owns building, checking and rendering. This skill only adds the translation layer. If the Remotion skills are installed, you MAY read their reference files (`timing.md`, `transitions.md`, `sequencing.md`, `text-highlights.md`, `motion-blur.md`) to pick a technique; never run Remotion code for an AE job.

## 1. Spec in Remotion terms, in frames

Write the motion spec before building, one line per animated property, Remotion-style:

```
Title 01  translate  f12→f30  [0,80]→[0,0]   Easing.bezier(0.16,1,0.3,1)
Title 01  opacity    f12→f22  0→1           Easing.bezier(0.16,1,0.3,1)
Hero      scale      f0→f24   0.6→1         spring({damping:12,stiffness:200}) perceptual
Words     stagger    3f per word, start f30
Scene A→B transition wipe(from-left) 15f linearTiming
BG        drift      continuous, never stops (wiggleSmooth 0.3 Hz)
```

Convert frames to AE seconds with the comp's frame rate (`t = f / fps`). Keep the spec as a comment at the top of `build.jsx` and as comp markers, as `ae-motion-core` describes.

## 2. Translation table

| Remotion | After Effects through the MCP |
|---|---|
| `fps`, `durationInFrames`, `width/height` | `createComposition` / `updateCompSettings`. All times in seconds = frames / fps |
| `interpolate(f,[a,b],[x,y])` with clamp | Two keyframes at `a/fps`, `b/fps` (`setKeyframes`). AE holds the end values, which is Remotion's `clamp` |
| `extrapolateRight: 'extend'` | `loopOut("continue")` on the property |
| `extrapolateRight: 'wrap'` | `loopOut("cycle")` (`applyMotionPreset loopCycle`) |
| Multi-stop `interpolate` with an `easing` array | One keyframe per stop; one bezier expression per segment curve, or native eases per key (section 3) |
| `Easing.bezier(x1,y1,x2,y2)` | Bezier-between-keyframes expression (exact) or native temporal ease (editable in the Graph Editor), section 3 |
| `Easing.linear` | `interpolation: "linear"`. Only for constant drift, loops and wipes progress, never for entrances |
| `spring({fps, frame, config})` | `ae-motion-core` spring-between-keyframes with `w = √(stiffness/mass)`, `z = min(1, damping / (2·√(stiffness·mass)))`. Exact, section 4 |
| `interpolate(..., {easing: Easing.spring(cfg)})` over T s | Same spring expression with `w_eff` from the table in section 4 (the spring is squeezed to fit T) |
| `output: 'perceptual-scale'` | Bezier expression with `perceptual = true` (interpolates in area, s²) |
| `posterize: n` | Add `posterizeTime(fps / n);` as the first line of the property's expression |
| `<Sequence from={f} durationInFrames={d}>` | Layer or precomp with `setLayerTiming` (`startTime = f/fps`, out point at `(f+d)/fps`). Shared timing for a group = precompose it |
| `<Series>` | Precomps placed end to end (startTime of each = sum of the previous durations) |
| `<TransitionSeries>` + `Transition` (d frames) | Scene precomps overlapping by `d/fps`; total = Σ scenes − Σ transitions. Animate the transition on the overlap, section 5 |
| `TransitionSeries.Overlay` | An adjustment or solid layer over the cut, centred on it, no overlap of the scenes |
| `<Track>` of non-overlapping items | Layers on one comp with explicit start/out points; `staggerLayers` for even offsets |
| Per-item delay `i * k` frames | `staggerLayers { offsetSeconds: k/fps }`; for characters/words `textAnimatorPreset` (`cascadeIn`, `typewriter`, `scaleIn`, `blurIn`, `waveY`) or a Range Selector offset keyed with the same curve |
| `@remotion/rough-notation` highlight/underline/circle/box | Shape layer behind/over the word, sized from `getLayerBounds`; animate **Trim Paths End** 0→100 with the spec's curve. Circle: ellipse stroke, slightly rotated start, `wiggle(2,1.5)` on the path for the hand-drawn look |
| `@remotion/motion-blur`, `motionBlur` on transitions | Comp and layer motion blur switches, shutter 180° (`ae-motion-core`) |
| `lightLeak()` overlay | Screen/Add-mode layer over the cut: Magnific stock light-leak footage, or Fractal Noise + Colorama on a solid, opacity bell over the overlay span |
| `useCurrentFrame()` + custom maths | Expression on the property using `time` (seconds). Port the maths line by line; `Math.*` works in AE expressions |
| Measuring text (`measureText`, DOM nodes) | `getLayerBounds`, `fitTextToBox`, `layoutTextStack` |
| Remotion Studio preview | `render-frame`, `renderFrames` + contact sheet, draft render (`ae-motion-core` Checking) |

## 3. Bezier easing

### Exact: expression

`reference/bezier-between-keyframes.js` reproduces `interpolate()` with `Easing.bezier`, including overshooting curves (y outside 0–1) and `perceptual-scale`. Checked against Remotion 4.0 in Node: max error 2·10⁻⁶ over four curves. Put linear keyframes at the stops, paste the expression, set `x1,y1,x2,y2` (and `perceptual` for Scale) and read back `expressionError`. Works on any 1D or multi-dimensional property.

### Editable: native keyframe ease

For curves with `0 ≤ y1, y2 ≤ 1`, native eases give the same shape and stay draggable in the Graph Editor. For a segment from value `v0` at `t0` to `v1` at `t1` (`Δ = |v1 − v0|`, path length for Position, `T = t1 − t0`):

- key at `t0`: `easeOut { influence: x1·100, speed: y1·Δ / (x1·T) }`
- key at `t1`: `easeIn { influence: (1 − x2)·100, speed: (1 − y2)·Δ / ((1 − x2)·T) }`

Speeds are in units per second. Clamp influence to at least 0.1. For overshooting curves (`y < 0` or `y > 1`) use the expression. After setting eases, `sampleProperty` at `t0 + T/4`, `T/2`, `3T/4` and compare with the curve; if they differ by more than 1 %, use the expression.

### Named curves

| Name | Remotion | Use |
|---|---|---|
| Expo out (default entrance) | `Easing.bezier(0.16, 1, 0.3, 1)` | Things arriving, type landing |
| Expo in | `Easing.bezier(0.7, 0, 0.84, 0)` | Things leaving |
| In-out (camera, UI glide) | `Easing.bezier(0.65, 0, 0.35, 1)` | Moves between two rests |
| Back out (small overshoot) | `Easing.bezier(0.34, 1.56, 0.64, 1)` | Pops, buttons, icons (expression only) |

## 4. Springs

`ae-motion-core`'s spring-between-keyframes expression is the same damped-spring maths as Remotion's `spring()`. Mapping (verified frame by frame against Remotion 4.0, exact to 3 decimals for under-damped springs; Remotion treats damping ratios above 1 as critical, and so does the AE expression):

- `w = √(stiffness / mass)`, `z = min(1, damping / (2·√(stiffness·mass)))`
- Defaults `mass 1, stiffness 100, damping 10` → `w 10, z 0.5`.

For `Easing.spring(cfg)` inside an `interpolate` of T seconds, Remotion squeezes the spring to fit the range. Use `w_eff = w · D / T`, `z` as above, with D (rest duration at 30 fps):

| Config | z | w_eff |
|---|---|---|
| `{damping: 200}` (smooth, no bounce) | 1 | 7.67 / T |
| `{}` (default, bouncy) | 0.5 | 9.33 / T |
| `{damping: 20, stiffness: 200}` | 0.71 | 7.07 / T |
| `{damping: 8}` | 0.4 | 12 / T |

## 5. Transitions (TransitionSeries presentations)

Overlap the two scene precomps by the transition length, then animate across the overlap with the spec's timing (`linearTiming` = linear keys; `springTiming` = spring expression on the progress slider).

| Presentation | In AE |
|---|---|
| `fade()` | Incoming layer Opacity 0→100 over the overlap |
| `slide({direction})` | Both layers' Position, outgoing to off-frame, incoming from the opposite side, same curve |
| `wipe({direction})` | Linear Wipe (`ADBE Linear Wipe`) on the outgoing layer, Transition Completion 0→100, angle from the direction, small feather |
| `clockWipe()` | Radial Wipe (`ADBE Radial Wipe`) |
| `iris()` | Iris Wipe (`ADBE Iris Wipe`) or an expanding ellipse mask on the incoming layer |
| `flip()` | Both layers 3D, Y Rotation 0→90 out / −90→0 in, camera or comp perspective |
| `none()` | Hard cut on the marker |

If an effect match name fails, apply it by display name (`applyEffect`) and read back its properties with `searchProperties`.

## 6. Motion quality rules (from Remotion practice, enforced here)

1. No linear entrances or exits. Every move names its curve in the spec.
2. Stagger related elements by 2–4 frames; nothing important starts on the same frame as its siblings.
3. Animate Scale perceptually (`perceptual = true`) whenever it changes by more than 2×.
4. Keep background life continuous and independent of the type animation: a drift, breathe or loop that never stops at a landing or a cut.
5. Overlap moves: the next element starts while the previous one is still settling (offset ≈ 60 % of its duration).
6. Hold readable text at least `0.4 s + 0.06 s × words` after it settles.
7. One accent per moment: a flash, a pop or a highlight, not all three.
8. Check numbers first (`sampleProperty` at the spec's frames), then a contact sheet of the moves, then a draft render. Report the timestamps to watch.

## Credits

Concepts and APIs from Remotion's agent skills (`remotion-dev/skills`, Remotion 4.0); no Remotion code is used or required. Spring and bezier mappings were checked numerically against the `remotion` package's `spring`, `interpolate` and `Easing` functions.
