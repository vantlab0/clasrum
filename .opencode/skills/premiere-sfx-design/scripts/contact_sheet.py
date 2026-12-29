"""Contact sheet of consecutive video frames, each labelled with its timeline time.

Look at the sheet to verify an animation (or to find the exact frame an element appears on) instead of
trusting layer in-points: things usually become visible 2-3 frames after the layer starts.

usage: contact_sheet.py <video> <out.png> <start_s> <end_s> [--offset S] [--cols 6] [--step 1] [--width 320]
  --offset  timeline time where the video starts (labels show timeline time = offset + video time)
  --step    take every Nth frame (use 2-3 for long ranges)
needs: ffmpeg/ffprobe, numpy, pillow
"""
import argparse, subprocess
import numpy as np
from PIL import Image, ImageDraw, ImageFont


def fps_of(video):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=r_frame_rate",
                        "-of", "csv=p=0", video], capture_output=True, text=True).stdout.strip()
    a, b = r.split("/")
    return float(a) / float(b)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("video"); ap.add_argument("out"); ap.add_argument("start", type=float); ap.add_argument("end", type=float)
    ap.add_argument("--offset", type=float, default=0.0); ap.add_argument("--cols", type=int, default=6)
    ap.add_argument("--step", type=int, default=1); ap.add_argument("--width", type=int, default=320)
    a = ap.parse_args()
    fps = fps_of(a.video)
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                            "-of", "csv=p=0", a.video], capture_output=True, text=True).stdout.strip().split(",")
    W = a.width; H = int(round(W * int(probe[1]) / int(probe[0]) / 2)) * 2
    fa = int(round((a.start - a.offset) * fps)); fb = int(round((a.end - a.offset) * fps))
    raw = subprocess.run(["ffmpeg", "-v", "quiet", "-ss", f"{fa / fps:.5f}", "-i", a.video, "-frames:v", str(fb - fa + 1),
                          "-vf", f"scale={W}:{H}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"], capture_output=True).stdout
    fr = np.frombuffer(raw, np.uint8).reshape(-1, H, W, 3)
    idx = list(range(0, len(fr), a.step))
    rows = (len(idx) + a.cols - 1) // a.cols
    sheet = Image.new("RGB", (a.cols * (W + 2), rows * (H + 2)), (0, 0, 0))
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", max(14, W // 15))
    except OSError:
        font = ImageFont.load_default()
    for k, i in enumerate(idx):
        im = Image.fromarray(fr[i]); d = ImageDraw.Draw(im)
        t = a.offset + (fa + i) / fps
        d.rectangle([0, 0, W // 3.5, W // 14 + 6], fill=(0, 0, 0))
        d.text((5, 3), f"{t:.3f}", fill=(255, 230, 0), font=font)
        sheet.paste(im, ((k % a.cols) * (W + 2), (k // a.cols) * (H + 2)))
    sheet.save(a.out)
    print(a.out, len(idx), "frames @", round(fps, 3), "fps")


if __name__ == "__main__":
    main()
