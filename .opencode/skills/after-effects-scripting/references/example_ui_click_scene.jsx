// Example build script (tested): a square macOS-style window; a cursor clicks three checkboxes and a button.
// Run:  ae_run.sh example_ui_click_scene.jsx          (lib.jsx is prepended by the runner)
// Shows the patterns: freshComp + own folder, parenting to one window layer, keyframes only, named shape
// groups re-fetched with vp(), draw-on ticks with Trim Paths, hold-key ripple, Source Text keys, cursor clicks.
RUN(function () {
  app.beginUndoGroup("Example UI click scene");
  AE_OPTS.threeD = false;                       // set true if the project's comps are collapsed 3D stacks
  var W = 1080, H = 1080;
  freshComp("EXAMPLE_ui_click", "Claude builds", W, H, 30, 7, "#EEF1FA");

  var INK = hex("#1C1C1E"), GRAY = hex("#8E8E93"), LINE = hex("#E5E5EA"), ROW = hex("#F4F5F9"), WHITE = [1, 1, 1];
  var ACCENT = hex("#5E5CE6"), GREEN = hex("#34C759"), IDLE = hex("#C7C7CC");
  var FONT_B = "SFProText-Semibold", FONT_M = "SFProText-Medium", FONT_R = "SFProText-Regular", FONT_D = "SFProDisplay-Semibold";

  gradientBg("bg gradient", ["#E6ECFF", "#F1E8FF", "#E4F6F1", "#FFF0E4"]);

  // window (everything else is parented to it, so it moves as one piece)
  var C = [540, 575];
  var win = shapeLayer("window"); rect(win, 760, 760, 40, WHITE); place(win, C, null);
  var shadow = shapeLayer("window shadow"); rect(shadow, 700, 710, 60, hex("#1E2440")); softBlur(shadow, 45);
  place(shadow, add(C, [0, 34]), win); shadow.moveAfter(win);
  var lights = shapeLayer("traffic lights");
  ellipse(lights, 16, hex("#FF5F57"), [-26, 0]); ellipse(lights, 16, hex("#FEBC2E"), [0, 0]); ellipse(lights, 16, hex("#28C840"), [26, 0]);
  place(lights, [222, 232], win);
  var title = txt("title", "Weekly digest", FONT_D, 40, INK, true, [276, 300], win, -12);

  // rows: circle check + label, parented to the row
  var labels = ["Review the new designs", "Ship version 2.1", "Reply to Anna"], rowY = [420, 516, 612], CHX = 238;
  var rows = [];
  for (var i = 0; i < 3; i++) {
    var row = shapeLayer("row " + (i + 1)); rect(row, 680, 80, 22, ROW); place(row, [540, rowY[i]], win);
    var chk = shapeLayer("check " + (i + 1));
    var cg = group(chk.property("ADBE Root Vectors Group"), "circle"), cgc = cg.property("ADBE Vectors Group");
    cgc.addProperty("ADBE Vector Shape - Ellipse").property("ADBE Vector Ellipse Size").setValue([34, 34]);
    cgc.addProperty("ADBE Vector Graphic - Fill"); cgc.addProperty("ADBE Vector Graphic - Stroke");
    strokePath(chk, tickVerts(1.05), WHITE, 3.6, "tick");
    var fill = vp(chk, "circle", "ADBE Vector Graphic - Fill"); fill.property("ADBE Vector Fill Color").setValue(GREEN);
    fill.property("ADBE Vector Fill Opacity").setValue(0);
    var stroke = vp(chk, "circle", "ADBE Vector Graphic - Stroke");
    stroke.property("ADBE Vector Stroke Color").setValue(IDLE); stroke.property("ADBE Vector Stroke Width").setValue(3);
    var trim = vp(chk, "tick", "ADBE Vector Filter - Trim"); trim.property("ADBE Vector Trim End").setValue(0);
    place(chk, [CHX, rowY[i]], row);
    var lab = txt("label " + (i + 1), labels[i], FONT_M, 29, INK, true, [274, rowY[i]], row, -8);
    rows.push({ row: row, chk: chk, fill: fill, stroke: stroke, trim: trim, lab: lab });
  }
  var prog = txt("progress label", "0 of 3 done", FONT_M, 23, GRAY, true, [200, 700], win, 0);
  var BTN = [540, 860];
  var btn = shapeLayer("button"); rect(btn, 680, 76, 22, ACCENT); place(btn, BTN, win);
  var btnFill = vp(btn, "rect", "ADBE Vector Graphic - Fill");
  var btnT = txt("button text", "Mark week as done", FONT_B, 27, WHITE, false, BTN, btn, -6);

  // cursor + ripple on top, not parented
  var ripple = shapeLayer("click ripple");
  var rg = group(ripple.property("ADBE Root Vectors Group"), "ring"), rgc = rg.property("ADBE Vectors Group");
  rgc.addProperty("ADBE Vector Shape - Ellipse").property("ADBE Vector Ellipse Size").setValue([60, 60]);
  var rst = rgc.addProperty("ADBE Vector Graphic - Stroke");
  rst.property("ADBE Vector Stroke Color").setValue(ACCENT); rst.property("ADBE Vector Stroke Width").setValue(3);
  var cur = cursorLayer("cursor"); setv(T(cur).property("ADBE Scale"), s3(115));

  // ---- animation: keyframes only ----
  var wp = T(win).property("ADBE Position").value;
  keys(T(win).property("ADBE Position"), springFrom(0.15, wp, [0, 90, 0]), 55);
  keys(T(win).property("ADBE Scale"), [[0.15, s3(94)], [0.45, s3(101)], [0.7, s3(100)]], 55);
  fadeIn(T(win).property("ADBE Opacity"), 0.15); fadeIn(T(shadow).property("ADBE Opacity"), 0.2, 16);
  fadeIn(T(lights).property("ADBE Opacity"), 0.35); fadeIn(T(title).property("ADBE Opacity"), 0.5);
  for (var r = 0; r < 3; r++) {
    var R = 0.8 + r * 0.15, o = rows[r], rp = T(o.row).property("ADBE Position").value;
    keys(T(o.row).property("ADBE Position"), [[R, add(rp, [44, 0, 0])], [R + 0.3, add(rp, [-4, 0, 0])], [R + 0.46, rp]], 55);
    fadeIn(T(o.row).property("ADBE Opacity"), R); fadeIn(T(o.chk).property("ADBE Opacity"), R); fadeIn(T(o.lab).property("ADBE Opacity"), R);
  }
  fadeIn(T(prog).property("ADBE Opacity"), 1.3); fadeIn(T(btn).property("ADBE Opacity"), 1.3); fadeIn(T(btnT).property("ADBE Opacity"), 1.3);

  var clicks = [2.15, 2.95, 3.75, 4.5];
  var tg = [[CHX + 4, rowY[0] + 4], [CHX + 4, rowY[1] + 4], [CHX + 4, rowY[2] + 4], [BTN[0] + 90, BTN[1] + 6]];
  var path = [[1.5, [930, 1010, 0]]];
  for (var c = 0; c < 4; c++) { path.push([clicks[c] - 0.07, [tg[c][0], tg[c][1], 0]]); path.push([clicks[c] + 0.18, [tg[c][0], tg[c][1], 0]]); }
  path.push([5.5, [tg[3][0] + 120, tg[3][1] + 70, 0]]);
  keys(T(cur).property("ADBE Position"), path, 72);
  fadeIn(T(cur).property("ADBE Opacity"), 1.5);
  var csc = [[1.5, s3(115)]], rpos = [], rsc = [], rop = [[0, 0]];
  for (var c1 = 0; c1 < 4; c1++) {
    var t = clicks[c1];
    csc.push([t - 0.02, s3(115)]); csc.push([t + 0.05, s3(98)]); csc.push([t + 0.16, s3(115)]);
    rpos.push([t + 0.02, [tg[c1][0] - 4, tg[c1][1] - 4, 0]]);
    rsc.push([t + 0.02, s3(20)]); rsc.push([t + 0.4, s3(150)]);
    rop.push([t + 0.02, 0]); rop.push([t + 0.04, 70]); rop.push([t + 0.4, 0]);
  }
  keys(T(cur).property("ADBE Scale"), csc, 50);
  keys(T(ripple).property("ADBE Position"), rpos, "hold");
  keys(T(ripple).property("ADBE Scale"), rsc, 0);
  keys(T(ripple).property("ADBE Opacity"), rop, 0);

  var counter = [[0, "0 of 3 done"]];
  for (var c2 = 0; c2 < 3; c2++) {
    var t0 = clicks[c2] + 0.05, o2 = rows[c2];
    keys(o2.fill.property("ADBE Vector Fill Opacity"), [[t0, 0], [t0 + 0.1, 100]], 0);
    keys(o2.stroke.property("ADBE Vector Stroke Color"), [[t0, IDLE], [t0 + 0.1, GREEN]], 0);
    keys(T(o2.chk).property("ADBE Scale"), [[t0 - 0.05, s3(100)], [t0 + 0.03, s3(88)], [t0 + 0.14, s3(118)], [t0 + 0.3, s3(96)], [t0 + 0.44, s3(100)]], 55);
    keys(o2.trim.property("ADBE Vector Trim End"), [[t0 + 0.06, 0], [t0 + 0.3, 100]], 60);
    keys(T(o2.lab).property("ADBE Opacity"), [[t0 + 0.05, 100], [t0 + 0.25, 45]], 0);
    counter.push([t0 + 0.1, (c2 + 1) + " of 3 done"]);
  }
  textKeys(prog, counter);
  var bt = clicks[3];
  keys(T(btn).property("ADBE Scale"), [[bt - 0.03, s3(100)], [bt + 0.06, s3(95)], [bt + 0.24, s3(101.5)], [bt + 0.4, s3(100)]], 55);
  keys(btnFill.property("ADBE Vector Fill Color"), [[bt + 0.04, ACCENT], [bt + 0.16, GREEN]], 0);
  textKeys(btnT, [[0, "Mark week as done"], [bt + 0.1, "Done"]]);

  app.endUndoGroup();
  COMP.openInViewer(); COMP.time = 0;
  return "built " + COMP.name + " layers=" + COMP.numLayers;
});
