"""Pick audition candidates for each SFX slot from the user's libraries.

usage: audition_pick.py pools.json candidates_out.json
pools.json:
{
  "pop":    {"globs": ["/Volumes/SFX/Botanica/**/Pop*.wav", ...], "keep": 6},
  "whoosh": {"globs": ["..."], "keep": 6, "include": ["/abs/file/the/user/already/likes.wav"]},
  ...
}
- globs are recursive (**), "._*" AppleDouble files are skipped
- "include": files that must be offered (e.g. the user's own picks), listed first
- the rest: near-duplicates removed (same name family + similar spectral centroid), then an even spread over the
  softer 70% of the pool (low centroid first). Taste isn't computable, so this only makes a varied shortlist;
  the user chooses by ear on the audition page.
Library folders often contain emoji or odd characters: copy chosen files to the project with clean ASCII names
before importing into Premiere.
"""
import glob, json, os, re, sys
from sfx_analyze import features


def family(path):
    return re.sub(r"[ _]*\(?\d+\)?\.(wav|mp3|aif|aiff)$", "", os.path.basename(path), flags=re.I)


def pick(slot):
    pool = []
    for g in slot["globs"]:
        pool += [p for p in glob.glob(g, recursive=True)
                 if not os.path.basename(p).startswith("._") and p.lower().endswith((".wav", ".mp3", ".aif", ".aiff"))]
    rows = [r for r in (features(p) for p in sorted(set(pool))) if r and r["end_t"] - r["onset"] > 0.03]
    rows.sort(key=lambda r: r["centroid"])
    uniq = []
    for r in rows:
        f = family(r["path"])
        if any(q["family"] == f and abs(q["centroid"] - r["centroid"]) < 500 for q in uniq):
            continue
        r["family"] = f
        uniq.append(r)
    inc = [dict(features(p), family="INCLUDED", current=True) for p in slot.get("include", [])]
    n = max(0, slot.get("keep", 6) - len(inc))
    soft = uniq[: max(n, int(round(len(uniq) * 0.7)))]
    idx = sorted(set(int(round(i * (len(soft) - 1) / max(n - 1, 1))) for i in range(n))) if soft and n else []
    return {"pool_size": len(rows), "candidates": inc + [soft[i] for i in idx]}


if __name__ == "__main__":
    pools = json.load(open(sys.argv[1]))
    res = {}
    for key, slot in pools.items():
        res[key] = pick(slot)
        print(f"{key:14s} pool {res[key]['pool_size']:4d} -> " + " | ".join(
            os.path.basename(c["path"])[:34] for c in res[key]["candidates"]))
    json.dump(res, open(sys.argv[2], "w"), indent=1, ensure_ascii=False)
