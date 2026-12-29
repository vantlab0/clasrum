"""Summarise a saved Premiere MCP `get_full_sequence_info` result (it is usually too big to read inline).

usage: timeline_summary.py <saved_result.txt|json> [--from S --to S] [--tracks 5-18]
Prints video/audio tracks with clips (start-end, in-point, name), optionally only clips overlapping a time range
or on given audio track indices. Use it to snapshot the timeline before and after changes and to find which
clips are the user's (anything you didn't place yourself is theirs: don't move, trim or delete it).
"""
import argparse, json


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("path"); ap.add_argument("--from", dest="t0", type=float); ap.add_argument("--to", dest="t1", type=float)
    ap.add_argument("--tracks", help="audio track index range, e.g. 5-18")
    a = ap.parse_args()
    d = json.load(open(a.path))
    d = d.get("data", d)
    rng = None
    if a.tracks:
        lo, hi = [int(v) for v in a.tracks.split("-")]
        rng = range(lo, hi + 1)

    def show(c):
        return a.t0 is None or (c["endSeconds"] > a.t0 and c["startSeconds"] < (a.t1 if a.t1 is not None else 1e9))

    print(f"{d.get('name')}  {d.get('width')}x{d.get('height')}  {d.get('durationSeconds')}s")
    for t in d.get("videoTracks", []):
        cs = [c for c in t["clips"] if show(c)]
        if cs:
            print(f" V{t['index']} {t['name']}: " + " | ".join(f"{c['startSeconds']:.2f}-{c['endSeconds']:.2f} {c['name'][:28]}" for c in cs))
    for t in d.get("audioTracks", []):
        if rng and t["index"] not in rng:
            continue
        cs = [c for c in t["clips"] if show(c)]
        if cs:
            print(f" A{t['index']} {t['name']}{' (muted)' if t.get('isMuted') else ''}: " + " | ".join(
                f"{c['startSeconds']:.2f}-{c['endSeconds']:.2f} in{c.get('inPointSeconds', 0):.2f} {c['name'][:30]} [{c.get('nodeId', '')}]" for c in cs))


if __name__ == "__main__":
    main()
