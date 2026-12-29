"""Turn After Effects comp markers into a cues.json for the sound-effects skill's sound_pass.py.

Markers are written while building: comment "sfx: <type> | <description>", and for long
sounds (typing, a riser) the marker's duration is the sound's length.
<type> is either a sound category (whoosh, pop, click, typing, riser, impact, tick, glitch,
ding, ambience, cut) or one of sound_pass.py's cue types (movement, scene_cut, appear, click,
typing, build_up, reveal, success, error_or_tech, hover_or_small_ui, bed).

usage: python3 markers_to_cues.py markers.json cues.json [--offset SECONDS]
  markers.json = the JSON returned by the MCP command listMarkers { compName } (saved to a file)
  --offset     = subtract this from every time (the comp time where the rendered video starts,
                 e.g. the work area start if you rendered only the work area)
"""
import argparse, json

CATEGORY_TO_TYPE = {
    "whoosh": "movement", "transition": "scene_cut", "cut": "scene_cut",
    "pop": "appear", "click": "click", "typing": "typing",
    "riser": "build_up", "impact": "reveal", "tick": "hover_or_small_ui", "ui-blip": "hover_or_small_ui",
    "glitch": "error_or_tech", "ding": "success", "chime": "success", "ambience": "bed",
}
CUE_TYPES = {"movement", "scene_cut", "appear", "click", "typing", "build_up", "reveal",
             "success", "error_or_tech", "hover_or_small_ui", "bed"}

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("markers")
ap.add_argument("cues")
ap.add_argument("--offset", type=float, default=0.0)
A = ap.parse_args()
offset = A.offset

data = json.load(open(A.markers, encoding="utf-8"))
markers = data if isinstance(data, list) else data.get("markers", [])
cues, skipped = [], []
for m in markers:
    comment = (m.get("comment") or "").strip()
    if not comment.lower().startswith("sfx:"):
        continue
    body = comment[4:].strip()
    kind, _, desc = body.partition("|")
    kind = kind.strip().lower()
    cue_type = kind if kind in CUE_TYPES else CATEGORY_TO_TYPE.get(kind)
    if not cue_type:
        skipped.append(f"{m.get('time')}s: unknown sound type '{kind}'")
        continue
    t = round(float(m["time"]) - offset, 3)
    if t < 0:
        skipped.append(f"{m.get('time')}s: before the render start (offset {offset})")
        continue
    cue = {"t": t, "type": cue_type, "desc": desc.strip() or kind}
    if float(m.get("duration") or 0) > 0:
        cue["dur"] = round(float(m["duration"]), 3)
    elif cue_type in ("typing", "build_up"):
        skipped.append(f"{m.get('time')}s: '{kind}' has no marker duration; using sound_pass.py's default length")
    cues.append(cue)

cues.sort(key=lambda c: c["t"])
json.dump(cues, open(A.cues, "w", encoding="utf-8"), indent=1)
print(f"{len(cues)} cue(s) -> {A.cues}")
for s in skipped:
    print("note:", s)
