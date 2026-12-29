// ============================================================================
// After Effects scripting helpers. ae_run.sh prepends this file to every script, so a build script can use
// everything below directly (no #include needed). ExtendScript is ES3: no let/const, arrow functions,
// Array.map/forEach, or JSON; use plain for-loops.
// ============================================================================

// ---- output / arguments ----------------------------------------------------------
var AE_DIR = Folder("~/.ae-bridge").fsName;
function w(s) {
  var d = new Folder(AE_DIR); if (!d.exists) d.create();
  var f = new File(AE_DIR + "/out.txt"); f.encoding = "UTF-8"; f.open("w"); f.write(s); f.close();
}
// Arguments passed as AE_ARGS='{"comp":"X"}' ae_run.sh ... (trusted local JSON, parsed with eval: ES3 has no JSON)
function ARGS() {
  var f = new File(AE_DIR + "/args.json");
  if (!f.exists) return {};
  f.encoding = "UTF-8"; f.open("r"); var t = f.read(); f.close();
  try { return eval("(" + (t || "{}") + ")"); } catch (e) { return {}; }
}
var WARN = [];
// Run main() with dialogs suppressed: an uncaught error in AE otherwise pops a modal dialog that blocks the
// user's session. Every result or error goes to out.txt.
function RUN(main) {
  app.beginSuppressDialogs();
  try {
    var res = main();
    w((res === undefined ? "ok" : String(res)) + (WARN.length ? "\nWARNINGS:\n" + WARN.join("\n") : ""));
  } catch (err) {
    w("ERR " + err.toString() + " @line " + err.line + (WARN.length ? "\nWARNINGS:\n" + WARN.join("\n") : ""));
    try { app.endUndoGroup(); } catch (e2) {}
  } finally {
    app.endSuppressDialogs(false);
  }
}

// ---- project items ---------------------------------------------------------------------
function compByName(n) {
  for (var k = 1; k <= app.project.numItems; k++) { var it = app.project.item(k); if (it instanceof CompItem && it.name == n) return it; }
  return null;
}
function folderByName(n, create) {
  for (var k = 1; k <= app.project.numItems; k++) { var it = app.project.item(k); if (it instanceof FolderItem && it.name == n) return it; }
  return create ? app.project.items.addFolder(n) : null;
}
// Global build context: freshComp() sets COMP; builders below add layers to it.
var COMP = null;
var AE_OPTS = { threeD: false, collapse: true };   // set AE_OPTS.threeD = true when the project's comps are 3D stacks
// Replace (delete + recreate) a comp that this script owns. Never call this on a comp the user edits by hand.
function freshComp(name, folderName, w_, h_, fps, dur, bgHex) {
  for (var k = 1; k <= app.project.numItems; k++) {
    var it = app.project.item(k);
    if (it instanceof CompItem && it.name == name) { it.remove(); k--; }
  }
  var c = app.project.items.addComp(name, w_, h_, 1, dur, fps);
  if (folderName) c.parentFolder = folderByName(folderName, true);
  if (bgHex) c.bgColor = hex(bgHex);
  c.motionBlur = false;
  COMP = c;
  return c;
}

// ---- colours / vectors -------------------------------------------------------------------
function hex(h) { return [parseInt(h.substr(1, 2), 16) / 255, parseInt(h.substr(3, 2), 16) / 255, parseInt(h.substr(5, 2), 16) / 255]; }
function mix(a, b, t) { return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]; }
function s3(v) { return [v, v, v]; }
function add(a, b) { return [a[0] + b[0], a[1] + b[1], (a[2] || 0) + (b[2] || 0)]; }
function sub(a, b) { return [a[0] - b[0], a[1] - b[1], (a[2] || 0) - (b[2] || 0)]; }
function T(l) { return l.property("ADBE Transform Group"); }

// Fit an array value to the property's dimension count (2D layers take [x,y], 3D take [x,y,z]),
// so the same build code works for 2D and 3D layers.
function fitDims(prop, v) {
  if (!(v instanceof Array)) return v;
  var cur = prop.value;
  if (!(cur instanceof Array) || cur.length == v.length) return v;
  var out = [];
  for (var i = 0; i < cur.length; i++) out.push(i < v.length ? v[i] : (i == 2 && v.length == 2 ? (prop.matchName == "ADBE Scale" ? v[0] : 0) : 0));
  return out;
}
function setv(prop, v) { prop.setValue(fitDims(prop, v)); }

// ---- keyframes ----------------------------------------------------------------------------
// keys(prop, [[time, value], ...], ease)
//   ease > 0 : smooth ease in/out with that influence % (55-70 feels like a spring settle)
//   ease = 0 : linear
//   "hold"   : hold keys (jumps, e.g. a ripple that moves to the next click)
// Plain keyframes, no expressions: users want to grab and edit the animation afterwards.
function keys(prop, list, ease) {
  for (var i = 0; i < list.length; i++) prop.setValueAtTime(list[i][0], fitDims(prop, list[i][1]));
  var dims = 1;
  if (!prop.isSpatial && (prop.propertyValueType == PropertyValueType.ThreeD || prop.propertyValueType == PropertyValueType.TwoD))
    dims = prop.value.length;
  for (var j = 1; j <= prop.numKeys; j++) {
    if (ease == "hold") {
      prop.setInterpolationTypeAtKey(j, KeyframeInterpolationType.HOLD, KeyframeInterpolationType.HOLD);
    } else if (ease) {
      var e = [];
      for (var d = 0; d < dims; d++) e.push(new KeyframeEase(0, ease));
      prop.setInterpolationTypeAtKey(j, KeyframeInterpolationType.BEZIER, KeyframeInterpolationType.BEZIER);
      prop.setTemporalEaseAtKey(j, e, e);
    } else {
      prop.setInterpolationTypeAtKey(j, KeyframeInterpolationType.LINEAR, KeyframeInterpolationType.LINEAR);
    }
  }
}
// Scale spring in: 0 -> peak -> slight undershoot -> 100 (use with keys(..., 55))
function springIn(S, peak) {
  var p = peak || 112;
  return [[S, s3(0)], [S + 0.18, s3(p)], [S + 0.34, s3(100 - (p - 100) * 0.3)], [S + 0.5, s3(100)]];
}
// Position spring: arrives from P+offset, overshoots a little, settles on P
function springFrom(S, P, offset) {
  return [[S, add(P, offset)], [S + 0.25, sub(P, [offset[0] * 0.1, offset[1] * 0.1, 0])], [S + 0.42, add(P, [offset[0] * 0.04, offset[1] * 0.04, 0])], [S + 0.6, P]];
}
function fadeIn(prop, S, to, dur) { keys(prop, [[S, 0], [S + (dur || 0.14), to === undefined ? 100 : to]], 0); }

// ---- layers ----------------------------------------------------------------------------------
// Every created layer: motion blur off; 3D + collapse/continuous rasterize when AE_OPTS.threeD (2D layers
// inside a user's collapsed 3D stack render wrong, so match the project).
function setupLayer(l) {
  l.motionBlur = false;
  if (AE_OPTS.threeD) { l.threeDLayer = true; if (AE_OPTS.collapse) { try { l.collapseTransformation = true; } catch (e) {} } }
  return l;
}
// Comp-space position of a layer through its parent chain (parents are shape layers with anchor [0,0],
// scale 100 and no rotation while building, so positions simply add up).
function compPos(l) {
  var p = T(l).property("ADBE Position").value;
  return l.parent ? add(compPos(l.parent), p) : [p[0], p[1], p[2] || 0];
}
// Parent first, then set the position in the parent's space. Build parents at their final place and add
// their keyframes after all children are placed.
function place(l, P, parent) {
  if (parent) { l.parent = parent; setv(T(l).property("ADBE Position"), sub(P, compPos(parent))); }
  else setv(T(l).property("ADBE Position"), [P[0], P[1], P[2] || 0]);
}

// ---- shapes ------------------------------------------------------------------------------------
// Two AE gotchas handled here:
//  * addProperty() appends a group at the BOTTOM of the contents list, and lower groups draw BEHIND upper ones.
//    Use onTop (moveTo(1)) for anything that must sit above what was added before it (ticks, icon details).
//  * adding a property invalidates earlier references to its siblings ("Object is invalid"). Groups get names;
//    fetch the property you animate afterwards with vp(layer, groupName, matchName).
function shapeLayer(name) { var l = COMP.layers.addShape(); l.name = name; return setupLayer(l); }
function group(contents, name) { var g = contents.addProperty("ADBE Vector Group"); g.name = name; return g; }
function vp(layer, groupName, matchName) {
  return layer.property("ADBE Root Vectors Group").property(groupName).property("ADBE Vectors Group").property(matchName);
}
function rect(layer, w_, h_, round, col, pos, name, onTop) {
  var g = group(layer.property("ADBE Root Vectors Group"), name || "rect"), c = g.property("ADBE Vectors Group");
  var r = c.addProperty("ADBE Vector Shape - Rect");
  r.property("ADBE Vector Rect Size").setValue([w_, h_]);
  r.property("ADBE Vector Rect Roundness").setValue(round || 0);
  if (pos) r.property("ADBE Vector Rect Position").setValue(pos);
  c.addProperty("ADBE Vector Graphic - Fill").property("ADBE Vector Fill Color").setValue(col);
  if (onTop) g.moveTo(1);
}
function ellipse(layer, d, col, pos, name, onTop) {
  var g = group(layer.property("ADBE Root Vectors Group"), name || "ellipse"), c = g.property("ADBE Vectors Group");
  var e = c.addProperty("ADBE Vector Shape - Ellipse");
  e.property("ADBE Vector Ellipse Size").setValue([d, d]);
  if (pos) e.property("ADBE Vector Ellipse Position").setValue(pos);
  c.addProperty("ADBE Vector Graphic - Fill").property("ADBE Vector Fill Color").setValue(col);
  if (onTop) g.moveTo(1);
}
// Open path (e.g. a check mark) with Trim Paths + round stroke; animate vp(l, name, "ADBE Vector Filter - Trim")
// "ADBE Vector Trim End" 0 -> 100 to draw it on. Drawn on top of the layer's other groups.
function strokePath(layer, verts, col, width, name, closed) {
  var g = group(layer.property("ADBE Root Vectors Group"), name || "path"), c = g.property("ADBE Vectors Group");
  var sh = new Shape(); sh.vertices = verts; sh.closed = !!closed;
  c.addProperty("ADBE Vector Shape - Group").property("ADBE Vector Shape").setValue(sh);
  c.addProperty("ADBE Vector Filter - Trim");
  var st = c.addProperty("ADBE Vector Graphic - Stroke");
  st.property("ADBE Vector Stroke Color").setValue(col);
  st.property("ADBE Vector Stroke Width").setValue(width);
  st.property("ADBE Vector Stroke Line Cap").setValue(2);
  st.property("ADBE Vector Stroke Line Join").setValue(2);
  g.moveTo(1);
}
function tickVerts(scale) { return [[-8 * scale, 0], [-2.5 * scale, 6 * scale], [9 * scale, -6.5 * scale]]; }
// macOS-style arrow cursor, tip at the layer origin (so the layer position = the click point)
function cursorLayer(name) {
  var l = shapeLayer(name || "cursor");
  var g = group(l.property("ADBE Root Vectors Group"), "arrow"), c = g.property("ADBE Vectors Group");
  var sh = new Shape();
  sh.vertices = [[0, 0], [0, 34], [8, 26.5], [13.5, 39], [19.5, 36.5], [14, 24.5], [24.5, 24.5]]; sh.closed = true;
  c.addProperty("ADBE Vector Shape - Group").property("ADBE Vector Shape").setValue(sh);
  var st = c.addProperty("ADBE Vector Graphic - Stroke");
  st.property("ADBE Vector Stroke Color").setValue([1, 1, 1]); st.property("ADBE Vector Stroke Width").setValue(3);
  st.property("ADBE Vector Stroke Line Join").setValue(2);
  c.addProperty("ADBE Vector Graphic - Fill").property("ADBE Vector Fill Color").setValue(hex("#111111"));
  return l;
}

// ---- text ----------------------------------------------------------------------------------------
// Text layer with a fixed anchor (left-middle or centre, measured once with sourceRectAtTime: no expression).
// Verifies the font really applied: AE silently falls back (e.g. to Myriad Pro) when the font is missing or
// lacks the glyphs, e.g. Cyrillic text in a Latin-only font. Fallbacks are reported as WARNINGS.
function txt(name, s, font, size, col, left, P, parent, tracking) {
  var l = COMP.layers.addText(s);
  l.name = name;
  var tp = l.property("Source Text"), td = tp.value;
  td.resetCharStyle();
  td.font = font; td.fontSize = size; td.applyFill = true; td.fillColor = col; td.applyStroke = false;
  td.tracking = tracking === undefined ? 0 : tracking;
  td.justification = left ? ParagraphJustification.LEFT_JUSTIFY : ParagraphJustification.CENTER_JUSTIFY;
  tp.setValue(td);
  var got = l.property("Source Text").value.font;
  if (got != font) WARN.push("font fallback on '" + name + "': wanted " + font + ", got " + got);
  setupLayer(l);
  var r = l.sourceRectAtTime(0, false);
  setv(T(l).property("ADBE Anchor Point"), left ? [r.left, r.top + r.height / 2, 0] : [r.left + r.width / 2, r.top + r.height / 2, 0]);
  place(l, P, parent);
  return l;
}
// Change the text over time with (hold) Source Text keyframes, e.g. a counter "1 of 3" -> "2 of 3".
function textKeys(layer, list) {
  var st = layer.property("Source Text");
  for (var i = 0; i < list.length; i++) { var td = st.value; td.text = list[i][1]; st.setValueAtTime(list[i][0], td); }
}

// ---- effects -------------------------------------------------------------------------------------
// Set an effect's parameters of one value type in listed order. Parameter indices differ between effects and
// AE versions (e.g. 4-Color Gradient starts with a NO_VALUE group), so match by type instead of index.
// ex: setByType(fx, PropertyValueType.TwoD_SPATIAL, [[0,0],[W,0],[0,H],[W,H]]); setByType(fx, PropertyValueType.COLOR, [...])
function setByType(effect, valueType, values) {
  var n = 0;
  for (var i = 1; i <= effect.numProperties && n < values.length; i++) {
    var p = effect.property(i);
    if (p.propertyValueType == valueType) p.setValue(values[n++]);
  }
}
function gradientBg(name, colors4) {   // pastel 4-colour gradient background solid
  var bg = COMP.layers.addSolid([1, 1, 1], name || "bg gradient", COMP.width, COMP.height, 1, COMP.duration);
  setupLayer(bg);
  var fx = bg.property("ADBE Effect Parade").addProperty("ADBE 4ColorGradient");
  setByType(fx, PropertyValueType.TwoD_SPATIAL, [[0, 0], [COMP.width, 0], [0, COMP.height], [COMP.width, COMP.height]]);
  setByType(fx, PropertyValueType.COLOR, [hex(colors4[0]), hex(colors4[1]), hex(colors4[2]), hex(colors4[3])]);
  return bg;
}
// Soft blur: Box Blur property 1 = radius, 2 = iterations (3 iterations looks gaussian)
function softBlur(layer, radius) {
  var fx = layer.property("ADBE Effect Parade").addProperty("ADBE Box Blur2");
  fx.property(1).setValue(radius); fx.property(2).setValue(3);
  return fx;
}
