// Health check of a comp after building it.
// usage: AE_ARGS='{"comp":"My Comp"}' ae_run.sh check_comp.jsx
// Reports: layers, keyframe count, expressions (should be 0 when the user wants editable keyframes) and any
// expression errors, the font each text layer really uses, motion blur flags, 3D/collapse counts.
RUN(function () {
  var a = ARGS(), c = compByName(a.comp);
  if (!c) return "no comp named " + a.comp;
  var exprs = [], errs = [], nk = 0, fonts = [], mb = 0, n3 = 0;
  function walk(g, ln) {
    for (var i = 1; i <= g.numProperties; i++) {
      var p = g.property(i);
      if (p.propertyType == PropertyType.PROPERTY) {
        if (p.canSetExpression && p.expression != "") { exprs.push(ln + " / " + p.name); if (p.expressionError) errs.push(ln + " / " + p.name + ": " + p.expressionError); }
        nk += p.numKeys;
      } else walk(p, ln);
    }
  }
  for (var i = 1; i <= c.numLayers; i++) {
    var l = c.layer(i); walk(l, l.name);
    if (l.motionBlur) mb++; if (l.threeDLayer) n3++;
    if (l instanceof TextLayer) fonts.push(l.name + "=" + l.property("Source Text").value.font);
  }
  return c.name + ": " + c.width + "x" + c.height + " @" + c.frameRate + "fps " + c.duration + "s\n" +
    "layers " + c.numLayers + ", keyframes " + nk + ", expressions " + exprs.length + ", expression errors " + errs.length +
    ", motion blur on " + mb + " layers (comp " + c.motionBlur + "), 3D layers " + n3 +
    (exprs.length ? "\nexpressions:\n" + exprs.join("\n") : "") + (errs.length ? "\nerrors:\n" + errs.join("\n") : "") +
    "\nfonts: " + fonts.join(", ");
});
