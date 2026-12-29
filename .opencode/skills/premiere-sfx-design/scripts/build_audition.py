"""Build the SFX audition page: for every slot and candidate, a short clip of the real picture + VO/music bed +
the candidate sound at its event times. Claude can't hear; the user picks by ear here.

usage: build_audition.py audition_config.json [slot ...]   (slots given: rebuild only those, keep the rest)

audition_config.json:
{
  "video": "/abs/render.mov", "video_offset": 0,          # timeline second where the video starts
  "total": 40,                                          # timeline length to build the bed for
  "bed": [ {"path": "/abs/vo.mp4", "start": 0, "in": 0, "dur": 8.03, "gain": 0},
           {"path": "/abs/music.mp3", "start": 0, "in": 0, "dur": 8.8, "gain": -11.2, "fade_out": 0.4} ],
       # rebuild VO + music from the timeline (timeline_summary.py + get_clip_volume); no SFX in the bed
  "candidates": "candidates.json",                      # from audition_pick.py (slot -> candidates)
  "context": {"window": [{"path": "/abs/user_click.wav", "t": 15.79, "gain": 0}]},   # fixed sounds per slot
  "out_dir": "/abs/project/sfx_audition",
  "slots": [
    {"key": "pop", "title": "2. Cards and chips", "desc": "what happens, with times",
     "events": [10.0, 10.75, 10.875], "window": [9.6, 11.7], "target": -32, "align": "onset", "max_len": 0.6},
    {"key": "whoosh", "events": [11.86], "window": [11.2, 12.55], "target": -25, "align": "peak", "max_len": 2.2,
     "title": "...", "desc": "..."},
    {"key": "typing", "typing": true, "events": [[18.45, 0.4], [19.25, 0.35]], "window": [18.2, 22.0],
     "target": -32, "title": "...", "desc": "..."}                          # typing: [start, dur] segments
  ]
}
- "pool": use another slot's candidate list; a candidate with "rotate": [...] cycles files per event, "label" names it.
- align "onset" for hits/pops/clicks, "peak" for whooshes and fly-bys.
- target = L100 (loudest 100 ms RMS, dBFS) each candidate is normalised to; calibrate from the user's own SFX levels.
Output: out_dir/index.html + clips/. Serve it (python3 -m http.server --directory out_dir) and open it in the
browser: file:// pages may not play video. The user's picks are in localStorage key "sfx_pick" and in
window.__sfxPick after they press the button; read them with the browser's JS tool, or they paste the copied text.
"""
import html, json, os, subprocess, sys, time
import numpy as np

SR = 48000


def decode(path, ss=None, dur=None, ch=2):
    cmd = ["ffmpeg", "-v", "quiet"]
    if ss is not None:
        cmd += ["-ss", f"{ss:.4f}"]
    cmd += ["-i", path]
    if dur is not None:
        cmd += ["-t", f"{dur:.4f}"]
    cmd += ["-vn", "-f", "f32le", "-ac", str(ch), "-ar", str(SR), "-"]
    x = np.frombuffer(subprocess.run(cmd, capture_output=True).stdout, np.float32)
    return x.reshape(-1, ch).copy()


def l100(x):
    m = x.mean(1) if x.ndim == 2 else x
    w = SR // 10
    if len(m) < w:
        m = np.pad(m, (0, w - len(m)))
    c = np.convolve(m ** 2, np.ones(w) / w, "valid")
    return 10 * np.log10(c.max() + 1e-12)


def db(g):
    return 10 ** (g / 20)


def build_bed(clips, total):
    bed = np.zeros((int(total * SR) + SR, 2), np.float32)
    for c in clips:
        x = decode(c["path"], c["in"], c["dur"]) * db(c.get("gain", 0))
        fo = c.get("fade_out")
        if fo:
            n = int(fo * SR)
            x[-n:] *= np.linspace(1, 0, n)[:, None]
        i = int(c["start"] * SR)
        bed[i:i + len(x)] += x[: len(bed) - i]
    return bed


def fade(x, ms=8):
    n = min(int(SR * ms / 1000), len(x) // 2)
    if n > 0:
        x[:n] *= np.linspace(0, 1, n)[:, None]
        x[-n:] *= np.linspace(1, 0, n)[:, None]
    return x


def dense_start(x, seg_len):
    """Start of the busiest stretch (for typing loops)."""
    m = np.abs(x.mean(1))
    w = int(seg_len * SR)
    if len(m) <= w:
        return 0
    c = np.convolve(m, np.ones(w), "valid")
    return int(np.argmax(c[: len(c)]))


def place_candidate(bed_seg, t0, cand, slot, gain_db):
    x = decode(cand["path"])
    out = bed_seg.copy()
    if slot.get("typing"):
        segs = slot["events"]  # [[start, dur], ...]
        total = sum(d for _, d in segs)
        pos = dense_start(x, min(total, len(x) / SR - 0.05))
        for s, d in segs:
            n = int(d * SR)
            chunk = x[pos:pos + n]
            if len(chunk) < n:
                pos = 0
                chunk = x[:n]
            pos += n
            chunk = fade(chunk.copy()) * db(gain_db)
            i = int((s - t0) * SR)
            out[i:i + len(chunk)] += chunk[: max(0, len(out) - i)]
        return out
    # a candidate may rotate through several files (one per event) so rapid repeats don't sound identical
    variants = []
    for r in cand.get("rotate") or [cand]:
        xr = x if r is cand else decode(r["path"])
        g = gain_db if r is cand else slot["target"] - l100(xr)
        yr = xr * db(g)
        if slot.get("max_len"):
            yr = fade(yr[: int(slot["max_len"] * SR)].copy(), 30)
        variants.append((yr, r["peak_t"] if slot.get("align") == "peak" else r["onset"]))
    for k, ev in enumerate(slot["events"]):
        y, align = variants[k % len(variants)]
        start = ev - align
        i = int((start - t0) * SR)
        yy = y
        if i < 0:
            yy = y[-i:]
            i = 0
        out[i:i + len(yy)] += yy[: max(0, len(out) - i)]
    return out


def main(cfg_path, only=None):
    cfg = json.load(open(cfg_path))
    out = cfg["out_dir"]
    os.makedirs(out + "/clips", exist_ok=True)
    cands = json.load(open(cfg["candidates"]))
    bed = build_bed(cfg["bed"], cfg["total"])
    old = {}
    if only and os.path.exists(out + "/audition.json"):
        old = {s["key"]: s for s in json.load(open(out + "/audition.json"))}
    page = []
    for slot in cfg["slots"]:
        key = slot["key"]
        if only and key not in only and key in old:
            page.append(old[key])
            continue
        t0, t1 = slot["window"]
        vseg = f"{out}/clips/{key}_video.mp4"
        if not os.path.exists(vseg):
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{t0 - cfg['video_offset']:.3f}", "-i", cfg["video"],
                            "-t", f"{t1 - t0:.3f}", "-an", "-vf", "scale=960:-2", "-c:v", "libx264", "-preset", "veryfast",
                            "-crf", "24", "-pix_fmt", "yuv420p", vseg], check=True)
        bseg = bed[int(t0 * SR): int(t1 * SR)].copy()
        # fixed context sounds (e.g. the user's own click) so the candidate is heard in place
        for cx in cfg.get("context", {}).get(key, []):
            y = decode(cx["path"]) * db(cx.get("gain", 0))
            env = np.abs(y).max(1)
            on = int(np.argmax(env > env.max() * 0.1))
            i = int((cx["t"] - t0) * SR) - on
            bseg[max(0, i):i + len(y)] += y[max(0, -i): len(bseg) - i]
        items = []
        clist = cands[slot.get("pool", key)]["candidates"] + slot.get("extra", [])
        for n, c in enumerate(clist):
            x = decode(c["path"])
            if slot.get("typing"):
                seglen = min(1.0, len(x) / SR)
                p = dense_start(x, seglen)
                lvl = l100(x[p:p + int(seglen * SR)])
            else:
                lvl = l100(x)
            gain = slot["target"] - lvl
            mix = place_candidate(bseg, t0, c, slot, gain)
            wav = f"{out}/clips/{key}_{n}.wav"
            mp4 = f"{out}/clips/{key}_{n}.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-",
                            wav], input=mix.astype(np.float32).tobytes(), check=True)
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", vseg, "-i", wav, "-c:v", "copy", "-c:a", "aac",
                            "-b:a", "192k", "-shortest", mp4], check=True)
            os.remove(wav)
            items.append({"n": n, "file": c.get("label") or os.path.basename(c["path"]), "path": c["path"],
                          "rotate": [r["path"] for r in c.get("rotate", [])], "gain": round(gain, 1),
                          "current": bool(c.get("current")), "clip": f"clips/{key}_{n}.mp4"})
        page.append({"key": key, "title": slot["title"], "desc": slot["desc"], "items": items})
        print(key, len(items), "clips")
        sys.stdout.flush()
    json.dump(page, open(out + "/audition.json", "w"), indent=1, ensure_ascii=False)
    write_html(out, page)


def write_html(out, page):
    cards = []
    for s in page:
        opts = []
        for it in s["items"]:
            name = html.escape(os.path.splitext(it["file"])[0])
            tag = ' <span class="tag">было</span>' if it["current"] else ""
            opts.append(f'''<label class="cand"><video src="{it['clip']}?v={int(time.time())}" controls preload="metadata" playsinline></video>
<span class="row"><input type="radio" name="{s['key']}" value="{it['n']}"> <b>{it['n'] + 1}</b> {name}{tag}</span></label>''')
        opts.append(f'''<label class="cand none"><span class="row"><input type="radio" name="{s['key']}" value="none"> Звук не нужен</span></label>''')
        cards.append(f'''<section id="{s['key']}"><h2>{html.escape(s['title'])}</h2><p>{html.escape(s['desc'])}</p>
<div class="grid">{''.join(opts)}</div>
<div class="lvl">Громкость: <label><input type="radio" name="{s['key']}_lvl" value="-4"> тише</label>
<label><input type="radio" name="{s['key']}_lvl" value="0" checked> как в клипе</label>
<label><input type="radio" name="{s['key']}_lvl" value="4"> громче</label></div></section>''')
    doc = f'''<!doctype html><html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>SFX Audition</title><style>
:root{{--bg:#f6f7f8;--card:#fff;--ink:#16181b;--mut:#6b7178;--acc:#1aa6b0;--line:#e3e6e9}}
@media (prefers-color-scheme:dark){{:root{{--bg:#111315;--card:#1b1e21;--ink:#eef1f3;--mut:#9aa1a8;--acc:#8be7ee;--line:#2a2e33}}}}
body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.45 -apple-system,system-ui,sans-serif}}
main{{max-width:1180px;margin:0 auto;padding:24px 16px 120px}}
h1{{font-size:22px;margin:0 0 4px}} .sub{{color:var(--mut);margin:0 0 24px}}
section{{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:16px;margin:0 0 18px}}
h2{{font-size:17px;margin:0 0 2px}} section>p{{color:var(--mut);margin:0 0 12px}}
.grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:12px}}
.cand{{display:flex;flex-direction:column;gap:6px;border:1px solid var(--line);border-radius:10px;padding:8px;cursor:pointer}}
.cand:has(input:checked){{border-color:var(--acc);box-shadow:0 0 0 2px var(--acc) inset}}
.cand video{{width:100%;border-radius:6px;background:#000}} .none{{justify-content:center;min-height:60px}}
.row{{font-size:13px;word-break:break-word}} .tag{{font-size:11px;color:var(--mut);border:1px solid var(--line);border-radius:6px;padding:0 5px}}
.lvl{{margin-top:10px;color:var(--mut);font-size:13px;display:flex;gap:14px;flex-wrap:wrap}}
.bar{{position:fixed;left:0;right:0;bottom:0;background:var(--card);border-top:1px solid var(--line);padding:10px 16px;display:flex;gap:12px;align-items:center;justify-content:center}}
button{{font:inherit;background:var(--acc);color:#001a1c;border:0;border-radius:9px;padding:9px 16px;cursor:pointer}}
#st{{color:var(--mut);font-size:13px}}
</style></head><body><main><h1>Звуки: выбор на слух</h1>
<p class="sub">В каждом блоке один и тот же кусок ролика, меняется только звук. Выбери вариант (или «не нужен») и громкость. Потом нажми «Готово».</p>
{''.join(cards)}</main>
<div class="bar"><span id="st"></span><button id="done">Готово: скопировать выбор</button></div>
<script>
const keys={json.dumps([s['key'] for s in page])};
document.querySelectorAll('video').forEach(v=>v.addEventListener('play',()=>document.querySelectorAll('video').forEach(o=>{{if(o!==v)o.pause()}})));
function sel(){{const r={{}};keys.forEach(k=>{{const c=document.querySelector(`input[name="${{k}}"]:checked`);const l=document.querySelector(`input[name="${{k}}_lvl"]:checked`);r[k]={{pick:c?c.value:null,lvl:l?+l.value:0}}}});return r}}
function upd(){{const s=sel();const n=keys.filter(k=>s[k].pick!==null).length;document.getElementById('st').textContent=`выбрано ${{n}} из ${{keys.length}}`;try{{localStorage.setItem('sfx_pick',JSON.stringify(s))}}catch(e){{}}}}
try{{const s=JSON.parse(localStorage.getItem('sfx_pick')||'{{}}');Object.entries(s).forEach(([k,v])=>{{if(v.pick!==null){{const i=document.querySelector(`input[name="${{k}}"][value="${{v.pick}}"]`);if(i)i.checked=true}}const l=document.querySelector(`input[name="${{k}}_lvl"][value="${{v.lvl}}"]`);if(l)l.checked=true}})}}catch(e){{}}
document.addEventListener('change',upd);upd();
document.getElementById('done').onclick=async()=>{{const t='SFX PICK '+JSON.stringify(sel());window.__sfxPick=t;try{{await navigator.clipboard.writeText(t);document.getElementById('st').textContent='Скопировано. Вставь в чат (или просто напиши «готово»).'}}catch(e){{document.getElementById('st').textContent='Напиши в чат «готово», я заберу выбор со страницы.'}}}};
</script></body></html>'''
    open(out + "/index.html", "w").write(doc)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:] or None)
