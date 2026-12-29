#!/usr/bin/env python3
"""Synthesize the 30s / 120 BPM music bed + click/pop SFX for the MingBai film."""
import math, random, struct, sys, wave
from pathlib import Path

SR = 44100
DUR = 30.0
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).with_name("mingbai-30s-beat.wav")
random.seed(120)

# stereo float buffers
L = [0.0] * int(SR * DUR)
R = [0.0] * int(SR * DUR)

def add(i, v):
    if 0 <= i < len(L):
        L[i] += v; R[i] += v

def kick(t0, gain=0.55):
    n = int(0.16 * SR)
    for k in range(n):
        tt = k / SR
        f = 130 * math.exp(-tt * 22) + 42
        env = math.exp(-tt * 18)
        add(int(t0 * SR) + k, gain * env * math.sin(2 * math.pi * f * tt))

def hat(t0, gain=0.10):
    n = int(0.045 * SR)
    prev = 0.0
    for k in range(n):
        tt = k / SR
        noise = random.uniform(-1, 1)
        hp = noise - prev; prev = noise
        add(int(t0 * SR) + k, gain * hp * math.exp(-tt * 90))

def tone(t0, dur, freq, gain, attack=0.01, decay=4.0):
    n = int(dur * SR)
    for k in range(n):
        tt = k / SR
        env = min(1.0, tt / attack) * math.exp(-tt * decay) if decay else min(1.0, tt / attack)
        add(int(t0 * SR) + k, gain * env * math.sin(2 * math.pi * freq * tt))

def click_pop(t0):
    # UI click: short high blip + noise transient at the Start click (6.00s)
    tone(t0, 0.07, 1750, 0.35, attack=0.001, decay=60)
    n = int(0.03 * SR)
    for k in range(n):
        tt = k / SR
        add(int(t0 * SR) + k, 0.22 * random.uniform(-1, 1) * math.exp(-tt * 140))

def whoosh(t0):
    n = int(1.1 * SR)
    prev = 0.0
    for k in range(n):
        tt = k / SR
        p = tt / 1.1
        env = math.sin(p * math.pi) ** 2
        noise = random.uniform(-1, 1)
        lp = prev * 0.82 + noise * 0.18; prev = lp
        add(int(t0 * SR) + k, 0.16 * lp * env)

# Chord pad progression Am - F - C - G, 2s each (4 beats)
chords = [
    [110.0, 130.81, 164.81],   # Am
    [87.31, 110.0, 130.81],    # F
    [130.81, 164.81, 196.0],   # C
    [98.0, 123.47, 146.83],    # G
]
for bar in range(15):
    chord = chords[bar % 4]
    for f in chord:
        tone(bar * 2.0, 2.0, f, 0.045, attack=0.35, decay=0.8)

# Music bed enters at 0.3s, builds
for beat in range(60):
    t = 0.5 + beat * 0.5
    if t >= DUR - 0.3:
        break
    build = min(1.0, beat / 14)  # gentle build-in
    kick(t, 0.30 + 0.25 * build)
    hat(t + 0.25, 0.07 + 0.06 * build)
    # bass on beats 0 and 2 of each bar (A minor root movement)
    if beat % 2 == 0:
        roots = [55.0, 43.65, 65.41, 49.0]
        tone(t, 0.45, roots[(beat // 2) % 4], 0.20, attack=0.005, decay=5)

# SFX cues
click_pop(6.0)          # Start button click
whoosh(6.1)             # zoom dive
tone(1.9, 0.12, 180, 0.18, attack=0.002, decay=25)   # hook shake thud
tone(13.5, 0.25, 880, 0.12, attack=0.003, decay=12)  # answer underline ding
# 39 tile pops, staggered on the 0.12s grid from 16.35s
for i in range(39):
    tone(16.35 + i * 0.12, 0.06, 720 - i * 6, 0.07, attack=0.001, decay=45)
tone(22.35, 0.18, 1046, 0.14, attack=0.002, decay=14)  # sync flash
tone(28.25, 0.35, 659, 0.16, attack=0.003, decay=8)    # CTA landing

# master fade in/out + soft normalize
peak = max(max(abs(x) for x in L), 1e-6)
scale = 0.82 / peak
with wave.open(str(OUT), "wb") as w:
    w.setnchannels(2); w.setsampwidth(2); w.setframerate(SR)
    frames = bytearray()
    for i in range(len(L)):
        tt = i / SR
        env = min(1.0, tt / 0.15) * min(1.0, max(0.0, (DUR - tt)) / 0.9)
        for v in (L[i], R[i]):
            s = int(max(-32767, min(32767, v * scale * env)) * 32767)
            frames += struct.pack("<h", s)
    w.writeframes(bytes(frames))
print(f"wrote {OUT} ({DUR:.0f}s, 120 BPM)")
