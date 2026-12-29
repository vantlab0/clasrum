// Render a comp (or a time span of it) to an H.264 mp4 through the Render Queue, for checking the result.
// usage: AE_ARGS='{"comp":"My Comp","out":"/abs/path/preview.mp4","half":true,"start":0,"dur":4}' ae_run.sh render_preview.jsx 600
//   half  : render at half resolution (default true; fast, enough to judge motion)
//   start/dur : optional time span (seconds); default = whole comp
// Other queued items are unchecked (not deleted) so the user's render queue is left as it was.
// Note: comp.saveFrameToPng renders colours wrong in some projects, which is why stills go through the queue too
// (render a short span and pull frames with contact_sheet.py).
RUN(function () {
  var a = ARGS(), c = compByName(a.comp);
  if (!c) throw "no comp named " + a.comp;
  if (!a.out) throw "pass out: absolute .mp4 path";
  var rq = app.project.renderQueue;
  for (var i = rq.numItems; i >= 1; i--) if (rq.item(i).status != RQItemStatus.DONE) rq.item(i).render = false;
  var it = rq.items.add(c);
  it.applyTemplate("Best Settings");
  try { it.setSettings({ "Resolution": a.half === false ? [1, 1] : [2, 2] }); } catch (e) {}
  if (a.start !== undefined) it.timeSpanStart = a.start;
  if (a.dur !== undefined) it.timeSpanDuration = a.dur;
  var om = it.outputModule(1), tpl = null, tl = om.templates;
  for (var t = 0; t < tl.length; t++) if (/H\.264/.test(tl[t]) && /Match Render/.test(tl[t])) { tpl = tl[t]; break; }
  if (!tpl) for (var t2 = 0; t2 < tl.length; t2++) if (/H\.264/.test(tl[t2])) { tpl = tl[t2]; break; }
  if (!tpl) throw "no H.264 output module template; templates: " + tl.join(", ");
  om.applyTemplate(tpl);
  var out = new File(a.out); if (out.exists) out.remove(); om.file = out;
  var s = new Date().getTime(); rq.render(); var ok = out.exists; it.remove();
  return "rendered=" + ok + " " + a.out + " (" + ((new Date().getTime() - s) / 1000) + " s, template " + tpl + ")";
});
