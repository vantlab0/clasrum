// Remotion-style easing between keyframes: Easing.bezier(x1, y1, x2, y2) / CSS cubic-bezier.
// Each keyframe is a stop of interpolate(); the curve below shapes every segment.
// perceptual = true reproduces interpolate(..., {output: 'perceptual-scale'}) (use it on Scale).
var x1 = 0.16, y1 = 1, x2 = 0.3, y2 = 1;   // Remotion's go-to entrance curve (expo out)
var perceptual = false;
function cbPart(a, b, s) { return 3 * a * s * (1 - s) * (1 - s) + 3 * b * s * s * (1 - s) + s * s * s; }
function cb(u) {
  var lo = 0, hi = 1, s = u;
  for (var i = 0; i < 30; i++) { s = (lo + hi) / 2; if (cbPart(x1, x2, s) < u) lo = s; else hi = s; }
  return cbPart(y1, y2, s);
}
function mix(av, bv, e) {
  if (!perceptual) return av + (bv - av) * e;
  var A = av * Math.abs(av), B = bv * Math.abs(bv), r = A + (B - A) * e;
  return r < 0 ? -Math.sqrt(-r) : Math.sqrt(r);
}
if (numKeys < 2 || time <= key(1).time || time >= key(numKeys).time) { value; } else {
  var i = 1;
  while (i < numKeys && key(i + 1).time <= time) i++;
  var a = key(i), b = key(i + 1);
  var e = cb((time - a.time) / (b.time - a.time));
  var av = a.value, bv = b.value;
  if (typeof av === "number") { mix(av, bv, e); } else {
    var out = [];
    for (var k = 0; k < av.length; k++) out.push(mix(av[k], bv[k], e));
    out;
  }
}
