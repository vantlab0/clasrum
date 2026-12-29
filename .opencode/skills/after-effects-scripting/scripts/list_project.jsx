// Read-only overview of the open AE project: comps (size, fps, duration, layers, share of 3D layers), folders.
// usage: ae_run.sh list_project.jsx            (optional AE_ARGS='{"filter":"SC0"}' to match comp names)
RUN(function () {
  var a = ARGS(), out = [];
  out.push("project: " + (app.project.file ? app.project.file.fsName : "(unsaved)"));
  for (var k = 1; k <= app.project.numItems; k++) {
    var it = app.project.item(k);
    if (!(it instanceof CompItem)) continue;
    if (a.filter && it.name.indexOf(a.filter) < 0) continue;
    var n3 = 0, nc = 0;
    for (var i = 1; i <= it.numLayers; i++) { var l = it.layer(i); if (l.threeDLayer) n3++; try { if (l.collapseTransformation) nc++; } catch (e) {} }
    out.push(it.name + " | " + it.width + "x" + it.height + " @" + it.frameRate + " | " + it.duration.toFixed(2) + "s | layers " +
      it.numLayers + " (3D " + n3 + ", collapse " + nc + ") | folder " + (it.parentFolder ? it.parentFolder.name : "-"));
  }
  return out.join("\n");
});
