"""Check every cue against the music's beat grid, as heard in the mix.

sound_pass.py reports the beat error only for cuts and reveals. In animation driven by contacts
(bounces, key presses, impacts) every cue should land on a beat, so check them all.

usage: .sound-effects/bin/python cue_beat_check.py --music track.mp3 --cues cues.json --sound-md out/SOUND.md
  --sound-md  reads where the music starts in the mix and the kick-drum grid shift from sound_pass's log
  --start / --shift-ms  give those numbers by hand instead
  --tolerance-ms  flag cues further than this from a beat (default 40)
"""
import argparse, json, re
import numpy as np
import librosa

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--music", required=True)
ap.add_argument("--cues", required=True)
ap.add_argument("--sound-md")
ap.add_argument("--start", type=float, help="seconds into the track where the mix starts")
ap.add_argument("--shift-ms", type=float, help="grid shift sound_pass applied (from its log)")
ap.add_argument("--tolerance-ms", type=float, default=40.0)
A = ap.parse_args()

start, shift = A.start, A.shift_ms
if A.sound_md:
    log = open(A.sound_md, encoding="utf-8").read()
    m = re.search(r"Music starts ([\d.]+)s into the track", log)
    if m and start is None: start = float(m.group(1))
    m = re.search(r"median offset ([+-]?\d+) ms -> SHIFTED", log)
    if shift is None: shift = float(m.group(1)) if m else 0.0
if start is None:
    raise SystemExit("Need --start or a --sound-md whose log says where the music starts")
shift = shift or 0.0

y, sr = librosa.load(A.music, sr=22050, mono=True)
tempo, beats = librosa.beat.beat_track(y=y, sr=sr, units="time")
grid = beats + shift / 1000.0 - start
cues = json.load(open(A.cues, encoding="utf-8"))

print(f"music tempo {float(np.atleast_1d(tempo)[0]):.1f} BPM, mix starts {start:.3f}s into the track, grid shift {shift:+.0f} ms")
errors = []
for c in cues:
    d = (grid[np.argmin(np.abs(grid - c["t"]))] - c["t"]) * 1000
    flag = "  <-- off the beat" if abs(d) > A.tolerance_ms else ""
    errors.append(abs(d))
    print(f'{c["t"]:7.3f}s  {c["type"]:10s} {c.get("desc", ""):24s} {d:+5.0f} ms{flag}')
print(f"median |error| {np.median(errors):.0f} ms, max {max(errors):.0f} ms; "
      f"{sum(e > A.tolerance_ms for e in errors)} of {len(errors)} cues beyond {A.tolerance_ms:.0f} ms")
