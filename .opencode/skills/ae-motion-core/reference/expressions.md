# Expression library

Tested in After Effects 26.5 (JavaScript expression engine). All use `var`/`function` only, so they also run on the Legacy ExtendScript engine. Vector maths uses `add`/`sub`/`mul`/`div`, which work for numbers and arrays alike.

Set them with `setExpressionByPath { compName, layerName, path, expression }`; the result reports `expressionError` if anything is wrong. Check the motion with `sampleProperty`, not by eye.

## Springs

### Spring between keyframes (the workhorse)

Each keyframe is a new **target**; the value springs to it from the key's time. Keys are targets and times, the expression is the physics, so the motion stays editable in the timeline. Use hold keyframes (the interpolation in between is ignored). Put a key where the move should **start**.

Measured: `w 14, z 0.7` from 600 → 1300 overshoots to 1331 (4.5 %) after 0.3 s and settles by 0.8 s.

```js
// Spring between keyframes: each keyframe is a new target, reached with a damped spring.
var w = 14, z = 0.82;   // speed: 8 slow, 14 normal, 22 snappy. damping: 1 = no overshoot
function spring(t) {
  if (t <= 0) return 0;
  if (z >= 1) return 1 - Math.exp(-w * t) * (1 + w * t);
  var wd = w * Math.sqrt(1 - z * z);
  return 1 - Math.exp(-z * w * t) * (Math.cos(wd * t) + (z * w / wd) * Math.sin(wd * t));
}
if (numKeys < 2) { value; } else {
  var v = key(1).value;
  for (var i = 2; i <= numKeys; i++) {
    v = add(v, mul(sub(key(i).value, key(i - 1).value), spring(time - key(i).time)));
  }
  v;
}
```

Presets (`w`, `z`): camera and UI glides `8, 1` · normal morph `14, 0.82` · impact with a little overshoot `18, 0.65` · snappy leading edge `22, 0.9` · trailing edge `10, 0.95`.

Works on any property with keyframes: Position, Scale, Rotation, Opacity, a rectangle's Size or Roundness, a Fill Color, a Slider.

### Stretchy indicator (two edges, two springs)

A highlight that moves between items stretches if its leading edge is faster than its trailing edge. Put two Slider Controls on the shape layer, `Left` and `Right`, keyframe both with hold keys at the same times, and give each the spring expression above: `w 22, z 0.9` on the edge that moves forward, `w 10, z 0.95` on the other (swap them when the direction reverses). Then drive the rectangle:

```js
// Rectangle Path > Size
var l = effect("Left")("Slider"), r = effect("Right")("Slider");
[Math.max(1, r - l), value[1]];
```
```js
// Rectangle Path > Position (inside the shape group)
var l = effect("Left")("Slider"), r = effect("Right")("Slider");
[(l + r) / 2, value[1]];
```

## Physics

### Ballistic hops between contact points

Each Position keyframe is a **contact** (put them on beats). Between contacts, x moves linearly and y falls under one constant gravity, solved so the layer lands on the next key exactly at its time. Layer markers at a key's time change the segment that starts there: `slide` makes it slide (eased) instead of hop, and `slowmo <T>` makes it a real `T`-second flight played over the whole segment, slowest at its apex (a launch that hangs in the air, with the same gravity).

Measured: keys at 0.5 / 1.0 / 1.4 / 2.0 s land exactly on their values; the 0.5 s hop peaks 125 px up at its midpoint. In the Relay example (17 contacts) every contact is exact to the pixel, and a `slowmo 1.25` launch over a 2.5 s segment peaks where planned and slows from 4,550 px/s at take-off to 430 px/s at the apex.

```js
// Ballistic hops between position keyframes (each key = a contact point on a beat).
// x moves linearly; y falls under constant gravity g and lands on the next key exactly at its time.
// Layer marker comments at a key's time change the segment that starts there:
//   "slide"         the segment slides (eased) instead of hopping
//   "slowmo <T>"    the hop is a real <T>-second flight played over the whole segment,
//                   slowest at its apex (a launch that hangs in the air)
var g = 4000;   // px/s², +down. Keep one value for the whole video.
function markerAt(t) {
  var m = thisLayer.marker;
  for (var j = 1; j <= m.numKeys; j++) { if (Math.abs(m.key(j).time - t) < thisComp.frameDuration / 2) return m.key(j).comment; }
  return "";
}
if (numKeys < 2 || time <= key(1).time || time >= key(numKeys).time) { value; } else {
  var i = 1;
  while (i < numKeys && key(i + 1).time <= time) i++;
  var a = key(i), b = key(i + 1), T = b.time - a.time, u = (time - a.time) / T;
  var cm = markerAt(a.time);
  if (cm == "slide") {
    ease(time, a.time, b.time, a.value, b.value);
  } else {
    var Tr = T, s = u;
    var dy = b.value[1] - a.value[1];
    if (cm.indexOf("slowmo") === 0) {
      Tr = parseFloat(cm.split(" ")[1]) || T;
      // speed dips to 15 % around the apex; invert the cumulative time to find physics progress s
      var vy0 = (dy - 0.5 * g * Tr * Tr) / Tr;
      var sa = Math.min(1, Math.max(0, -vy0 / g / Tr));
      var N = 80, acc = [0], total = 0;
      for (var k = 1; k <= N; k++) {
        var sk = (k - 0.5) / N, d = (sk - sa) / 0.22;
        total += 1 / (1 - 0.85 * Math.exp(-d * d));
        acc.push(total);
      }
      var want = u * total, j2 = 1;
      while (j2 < N && acc[j2] < want) j2++;
      s = (j2 - 1 + (want - acc[j2 - 1]) / (acc[j2] - acc[j2 - 1])) / N;
    }
    var tp = s * Tr;
    var x = a.value[0] + (b.value[0] - a.value[0]) * s;
    var vy = (dy - 0.5 * g * Tr * Tr) / Tr;
    var y = a.value[1] + vy * tp + 0.5 * g * tp * tp;
    value.length > 2 ? [x, y, value[2]] : [x, y];
  }
}
```

Gravity guide at 1080p: `3000` floaty, `4000` lively (default), `6000` heavy. A hop of duration `T` between equal heights peaks `g·T²/8` above them, so pick `T` from the beat grid and check the peak stays in frame.

### Squash on contact, stretch in flight

Pairs with the hops above (it reads their keyframes as contacts, and skips keys reached by a `slide`, where nothing lands). Set the **anchor point on the contact edge** (bottom centre for a ball) so the squash sits on the surface. Area is preserved.

Measured: exactly 1.25 × 0.8 at the contact frame, back to round within ~0.1 s, then a vertical stretch while falling.

```js
// Squash on every contact (the Position keyframes), stretch with speed in flight. Area stays constant.
// Put the anchor point on the contact edge (bottom centre) so the squash sits on the surface.
var squash = 0.25;     // 0.25 = 1.25 x 0.8 on impact
var stretch = 0.15;    // max stretch in flight
var topSpeed = 2500;   // px/s at which stretch is full
var pos = transform.position, e = 0, since = 1e9;
function slideAt(t) {   // a key that ends a "slide" segment is not an impact
  var m = thisLayer.marker;
  for (var j = 1; j <= m.numKeys; j++) { if (Math.abs(m.key(j).time - t) < thisComp.frameDuration / 2 && m.key(j).comment == "slide") return true; }
  return false;
}
for (var i = pos.numKeys; i >= 1; i--) {
  if (pos.key(i).time <= time) {
    since = time - pos.key(i).time;
    var impact = (i === 1) || !slideAt(pos.key(i - 1).time);
    if (impact) e = squash * Math.exp(-since * 30) * Math.cos(since * 35);   // ~60 ms squash, springs back
    break;
  }
}
var v = pos.velocity, speed = Math.sqrt(v[0] * v[0] + v[1] * v[1]);
var fadeIn = 1 - Math.exp(-since * 25);   // no stretch during the squash itself
e -= fadeIn * stretch * Math.min(speed / topSpeed, 1) * Math.abs(v[1]) / Math.max(speed, 1);
var sx = 1 + e, sy = 1 / (1 + e);
[value[0] * sx, value[1] * sy];
```

Whatever was hit gets a small push-down on the same contact: a Position Y keyframe pair 6–10 px down and back, with the spring expression (`w 18, z 0.6`).

### Slow motion at the apex (time warp)

For a hop, use the `slowmo` marker above. For anything else (a whole precomposed move): precompose the hero's move, enable Time Remap on the precomp layer and warp its speed with an expression. `u` is the progress through the arc (0 → 1); the speed dips to 10 % at the apex.

Measured with a 1 s arc stretched over 2 s: continuous at both ends, never runs backwards, 0.23× speed at the apex. Because the whole window is fixed, the start and end of the arc play faster than real time (1.75× here): give the window at least 2.5× the arc's real length so the edges stay near 1×.

```js
// Time Remap: slow the arc between tA and tB, slowest at its apex (speed = 1 − 0.9·sin(πu)^0.6).
var tA = 6.0, tB = 6.8;          // the arc in the precomp's time
var outA = 6.0, outB = 8.0;      // where it should play in this comp (longer = slower)
if (time <= outA) { time; } else if (time >= outB) { tB + (time - outB); } else {
  // integrate 1/speed numerically: find source time s whose warped time matches
  var N = 60, acc = [0], total = 0;
  for (var k = 1; k <= N; k++) { var u = (k - 0.5) / N; var sp = 1 - 0.9 * Math.pow(Math.sin(Math.PI * u), 0.6); total += 1 / sp; acc.push(total); }
  var want = (time - outA) / (outB - outA) * total, j = 1;
  while (j < N && acc[j] < want) j++;
  var frac = (want - acc[j - 1]) / (acc[j] - acc[j - 1]);
  tA + (tB - tA) * ((j - 1 + frac) / N);
}
```

## Camera

### Follow with a critically damped spring

The target (the hero, plus a little velocity lead) convolved with the spring's impulse response `τ·e^(−wτ)` over the recent past: an exact critically damped follow that never jerks on impacts and needs no baking.

Measured with `w 6`: trails the hero smoothly through bounces (no snap at contacts) and settles exactly on its final position ~0.8 s after it stops.

```js
// Camera follow: the hero's position (+ a small velocity lead), smoothed by a critically damped spring.
// Exact spring filter = the target convolved with the spring's impulse response w²·τ·e^(−wτ) over the recent past.
var target = thisComp.layer("Hero").transform.position;
var w = 6;          // follow speed (higher = tighter)
var lead = 0.15;    // seconds of velocity lead
var win = 1.5;      // seconds of history (≈ 9/w is plenty)
var loop = false;   // true for a seamless loop: before 0 s, read the end of the loop instead of clamping
var dt = thisComp.frameDuration;
var sum = [0, 0], wsum = 0;
for (var tau = 0; tau <= win; tau += dt) {
  var t = time - tau;
  if (t < 0) t = loop ? t + thisComp.duration : 0;
  var k = tau * Math.exp(-w * tau);
  var p = target.valueAtTime(t), v = target.velocityAtTime(t);
  sum = add(sum, mul([p[0] + v[0] * lead, p[1] + v[1] * lead], k));
  wsum += k;
}
var s = div(sum, wsum);
value.length > 2 ? [s[0], s[1], value[2]] : s;
```

### Follow with station anchors

To keep a station framed during an interaction, blend the hero toward a fixed anchor and smooth the blend. Add to the camera-target null a Point Control `Anchor` (hold keys, one framing point per station) and a Slider `Anchor weight` (keyed: 1 at the start, 0.7 interacting, 0.15 in falls and hops, 0.85 on the payoff hold).

Measured: starts exactly on the first anchor, blends into following without a jump, and with weight 0.85 rests at exactly 85 % of the way from the hero to the anchor.

```js
// Camera follow with station anchors: blend the hero (+ lead) toward a fixed station anchor,
// then smooth the blend with a critically damped spring. Needs on this layer:
//   Point Control "Anchor" (hold keys: one framing point per station)
//   Slider "Anchor weight" (0.7 interacting, 0.15 in flight, 0.85 on the payoff hold, 1 = locked to the anchor)
var target = thisComp.layer("Hero").transform.position;
var anchor = effect("Anchor")("Point"), weight = effect("Anchor weight")("Slider");
var w = 6, lead = 0.15, win = 1.5, dt = thisComp.frameDuration;
var loop = false;   // true for a seamless loop: before 0 s, read the end of the loop instead of clamping
var sum = [0, 0], wsum = 0;
for (var tau = 0; tau <= win; tau += dt) {
  var t = time - tau;
  if (t < 0) t = loop ? t + thisComp.duration : 0;
  var k = tau * Math.exp(-w * tau);
  var p = target.valueAtTime(t), v = target.velocityAtTime(t), a = anchor.valueAtTime(t);
  var wg = Math.min(1, Math.max(0, weight.valueAtTime(t)));
  var hx = p[0] + v[0] * lead, hy = p[1] + v[1] * lead;
  sum = add(sum, mul([hx + (a[0] - hx) * wg, hy + (a[1] - hy) * wg], k));
  wsum += k;
}
var s = div(sum, wsum);
value.length > 2 ? [s[0], s[1], value[2]] : s;
```

**2D camera rig:** build the world in a precomp (about 3× the frame), place it in the main comp, and drive the world layer's **Anchor Point** with the follow expression (pointing at a null inside the precomp: `comp("World").layer("Hero")`), its **Position** fixed at the frame centre and its **Scale** as the zoom (spring-between-keyframes). Turn on Collapse Transformations so vector layers stay sharp when zoomed.

**3D camera:** a two-node camera whose Point of Interest takes the follow expression and whose Position follows the same target offset in z. Use `setupDOF` for depth of field and keep 3D only where the tilt sells depth.

## Text

### Typing

```js
// Typing: reveal the string at a steady rate from t0; the caret blinks only while idle.
var full = "Build me a CRM for dentists";
var t0 = 0.5, cps = 25;          // start time (s), characters per second
var n = Math.max(0, Math.floor((time - t0) * cps));
var typing = time >= t0 && n < full.length;
var caret = (typing || Math.floor(time * 2) % 2 === 0) ? "|" : " ";
full.substr(0, n) + caret;
```

Measured: `|` → `Bu|` (0.6 s) → `Build me a C|` (1.0 s) → the full string with a blinking caret. Typing a word into a box that should not grow: keep the text layer left-justified and let the camera follow the caret (measure the line with `sourceRectAtTime().width`).

### Count-up

Add a Slider `Value` with two eased keyframes, then on Source Text:

```js
// Count-up: format a keyframed Slider "Value" with thousands separators.
var v = effect("Value")("Slider").value, dec = 0, prefix = "", suffix = "";
var parts = v.toFixed(dec).split(".");
var whole = parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ",");
prefix + whole + (parts[1] ? "." + parts[1] : "") + suffix;
```

Measured: 0 → `6,240` → `12,480`. Note `.value`: in the JavaScript engine `effect(...)(...)` is the property itself, not its number.

Only count to a number the user or their website gave. Digits that blur while spinning: Directional Blur (`ADBE Motion Blur`) with its length keyed to the slider's speed: `Math.min(40, Math.abs(effect("Value")("Slider").velocity) / 20)`.

### Content swap (soft enter and exit)

Trim each content layer to the time it is visible (In = enters, Out = leaves). Exit is fast, entry waits a moment so old and new never overlap.

```js
// Opacity: blur in shortly after the In point, out fast before the Out point.
var din = 0.08, lin = 0.18, lout = 0.10;
var a = ease(time, inPoint + din, inPoint + din + lin, 0, 1);
var b = (outPoint >= thisComp.duration - thisComp.frameDuration) ? 1 : ease(time, outPoint - lout, outPoint, 1, 0);
Math.min(a, b) * value;
```
```js
// Gaussian Blur > Blurriness (add the effect "ADBE Gaussian Blur 2"), same timing
var o = thisLayer.transform.opacity.value / 100;
(1 - o) * 24;
```

## Character and secondary motion

### Overlap / follow-through

A child part (ear, hair, coat tail, hand) lags behind its parent's rotation and settles a moment after it stops.

```js
// Rotation of a child: follow the parent's rotation with a delay, damped.
var delay = 0.06, amount = 0.8;   // seconds behind, share of the parent's swing
var p = thisLayer.parent.transform.rotation;
value + amount * (p.valueAtTime(time - delay) - p.value);
```

### Breathing / idle

```js
// Scale: slow breathing, phase from the layer index so several characters don't sync.
var rate = 0.25, amt = 1.5;   // breaths per second, percent
var s = amt * Math.sin(2 * Math.PI * rate * time + index);
[value[0] - s * 0.3, value[1] + s];
```

### Animate on 2s (cutout look)

Add Posterize Time (`ADBE Posterize Time`) at half the comp frame rate to a precomp, or per property: `valueAtTime(Math.floor(time * 12) / 12)`.

### Seeded randomness

`seedRandom(index, true); random(-10, 10)` gives a fixed value per layer that never changes between renders. For grain and jitter use `wiggle(freq, amp)` with `seedRandom` set first. Never rely on unseeded randomness: renders must be repeatable.

## HUD and texture

```js
// Timecode (Source Text): running timecode
timeToTimecode(time);
```
```js
// Scene counter (Source Text): counts comp markers whose comment starts with "scene"
var m = thisComp.marker, n = 0, total = 0;
for (var i = 1; i <= m.numKeys; i++) { if (m.key(i).comment.indexOf("scene") === 0) { total++; if (m.key(i).time <= time) n++; } }
function pad(x) { return (x < 10 ? "0" : "") + x; }
"SCENE " + pad(Math.max(1, n)) + " / " + pad(total);
```

Film grain: Add Grain (`VISINF Grain Implant`) or Noise (`ADBE Noise2`) on an adjustment layer at low intensity. Vignette: CC Vignette (`CS Vignette`). Glow: `ADBE Glo2`. Soft gradients: Gradient Ramp (`ADBE Ramp`) or 4-Color Gradient (`ADBE 4ColorGradient`); "silk" bands: Fractal Noise (`ADBE Fractal Noise`) stretched wide, blurred, slowly evolving, coloured with Tint.

## Loops

- Keyframed loops: `loopOut("cycle")` on each animated property.
- Expression loops: compute everything from `var t = time % thisComp.duration` instead of `time`, and read other properties with `valueAtTime(t)`.
- **Smoothed or delayed values** (camera follow, overlap) need history: set `loop = true` in the follow expressions so time before 0 reads the end of the loop. Then the first frame is computed from the same history as the frame after the last, and the seam matches by construction.
- **Seam check:** run `checkLoop { compName }`. It compares value and speed on both sides of the seam for every animated property, precomps included. By hand: expressions evaluate past the comp's end, so `sampleProperty` every animated property at `0` and at `duration` (one frame after the last) and confirm the values match; then `render-frame` the first and the last frame side by side. Anything that straddles the seam (a landing squash, a sound tail) must exist at both ends.
