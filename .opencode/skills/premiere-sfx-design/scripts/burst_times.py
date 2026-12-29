"""Find the frames where new things appear in a region of a video (banners, cards, chips, notifications...).

Two detectors over a downscaled grayscale copy:
  --mode bright : growth of bright pixels (> --thr) in the region; good for light UI cards on darker/colour bg
  --mode diff   : mean absolute frame difference in the region; good for anything that moves or pops
A frame is reported when the per-frame change exceeds --min (and is a local peak), and consecutive hits within
--merge seconds are merged into one event (an element fading in over two frames = one event).

usage: burst_times.py <video> <start_s> <end_s> [--offset 0] [--region x0,y0,x1,y1 (0..1 fractions)]
                       [--mode bright|diff] [--thr 215] [--min auto] [--merge 0.05]
prints the timeline times (offset + video time) and the per-frame curve, so check it against a contact sheet:
a transition sweeping over the region (or a fade of the whole frame) can hide the first event.
needs: ffmpeg, numpy
"""
import argparse, subprocess
import numpy as np


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video"); ap.add_argument("start", type=float); ap.add_argument("end", type=float)
    ap.add_argument("--offset", type=float, default=0.0)
    ap.add_argument("--region", default="0,0,1,1")
    ap.add_argument("--mode", default="bright", choices=["bright", "diff"])
    ap.add_argument("--thr", type=int, default=215)
    ap.add_argument("--min", type=float, default=None)
    ap.add_argument("--merge", type=float, default=0.05)
    a = ap.parse_args()
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate",
                        "-of", "csv=p=0", a.video], capture_output=True, text=True).stdout.strip().split("/")
    fps = float(r[0]) / float(r[1])
    W, H = 480, 270
    s = a.start - a.offset
    raw = subprocess.run(["ffmpeg", "-v", "quiet", "-ss", f"{s:.4f}", "-i", a.video, "-t", f"{a.end - a.start:.4f}",
                          "-vf", f"scale={W}:{H},format=gray", "-f", "rawvideo", "-"], capture_output=True).stdout
    fr = np.frombuffer(raw, np.uint8).reshape(-1, H, W).astype(np.float32)
    x0, y0, x1, y1 = [float(v) for v in a.region.split(",")]
    reg = fr[:, int(y0 * H):int(y1 * H), int(x0 * W):int(x1 * W)]
    t = a.start + np.arange(len(fr)) / fps
    if a.mode == "bright":
        v = (reg > a.thr).sum(axis=(1, 2)).astype(float)
        d = np.diff(v, prepend=v[0])
    else:
        d = np.zeros(len(reg)); d[1:] = np.abs(np.diff(reg, axis=0)).mean(axis=(1, 2))
    thr = a.min if a.min is not None else max(1e-6, 0.35 * np.percentile(d[d > 0], 90) if (d > 0).any() else 1)
    hits = [i for i in range(len(d)) if d[i] > thr and (i == 0 or d[i] >= d[i - 1]) and (i == len(d) - 1 or d[i] >= d[i + 1])]
    events = []
    for i in hits:
        if events and t[i] - events[-1] <= a.merge + 1e-6:
            continue
        # an element fading in over two frames: report the first frame where it shows
        j = i - 1 if i > 0 and d[i - 1] > 0.5 * d[i] else i
        events.append(round(float(t[j]), 3))
    for ti, di in zip(t, d):
        print(f"{ti:8.3f}  {di:+10.1f}{'  <' if round(float(ti), 3) in events else ''}")
    print("events:", events)


if __name__ == "__main__":
    main()
