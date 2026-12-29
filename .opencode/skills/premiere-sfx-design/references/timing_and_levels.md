# Timing and levels: rules of thumb that held up in review

## Timing (sequence time = what the viewer sees)
- **Appearing elements** (cards, chips, banners, windows, text words): the sound's onset goes on the first frame where the element is clearly visible. That's usually 2–3 frames after the layer's in-point, because it fades or scales from 0. Times taken from AE in-points, keyframes or subtitle timings came out 0.05–0.5 s early, and "a bit early" was the user's first complaint.
- **Clicks**: onset on the frame where the pressed state shows (button darkens or shrinks), about 1 frame before the reaction.
- **Whooshes / fly-bys / wipes**: align the sound's `peak_t` to the frame of maximum motion (a plane crossing centre, a glass band mid-frame). For a hard cut, put the peak on the cut frame.
- **Typing**: run it only while letters are appearing. Split into segments per word group and leave the gaps silent. Typing that starts before a scene cut, or runs on after the text is complete, reads as wrong.
- **Bursts** (14 notifications in 1.4 s): detect each appearance (`burst_times.py`). AE-side timings are often re-timed by the user after you read them.
- **Always from the newest render** on the timeline. Re-check after the user re-renders.

## Levels (calibrate, then offer quieter/louder)
Measure L100 (loudest 100 ms RMS, dBFS) of each file with `sfx_analyze.py`. The level on the timeline is L100 + clip gain.

Measure the user's own placed SFX the same way (L100 + their clip gain): that's the reference. On one real project the user's own choices were:

| Sound | L100 on the timeline, dBFS |
|---|---|
| Their mouse click | ≈ −33 |
| Their whooshes | ≈ −27.5 |
| Kept UI sounds | −31 … −35 |
| Typing they kept | ≈ −31.5 (dense 1 s segment) |
| Bubble pops they approved | ≈ −31 each |

Starting targets from that:

| Category | Target L100 |
|---|---|
| UI pops, chips, window open | −32 … −33 (≈ the user's click) |
| Small UI move whoosh | −30 |
| Scene transition whoosh | −27.5 |
| Big fly-by | −26 |
| Typing bed | −32 |
| Counters / scans | −33 … −35 |
| Repeated notification pops | −31 … −33 each, ±0.8 dB jitter |

A first pass that ignored this sat 3–10 dB too loud (a fly-by at −17 L100 next to the user's whooshes at −27.5).

- **Transient-heavy material** (typing, keyboard, rustles): L100 and RMS lie, because single clicks peak 30+ dB above the average. Level by the 90th percentile of per-keystroke peaks (about −12 dBFS). Pull single spikes down with volume keyframes, or cut around them.
- **VO** around −16 LUFS integrated, true peak ≤ −1.5. Music beds sit about 8–10 LU under the VO.
- **Final check**: the WAV export's true peak should be ≤ −1 dBTP. Overs where VO and music coincide need a limiter on the Mix track (the user adds it); overs caused by an SFX spike are yours to fix.

## Choosing sounds
- "Sweet / cozy / юзерфрендли" means soft, rounded, short tails, low-mid brightness (spectral centroid ~800–2500 Hz for pops). Synthetic "gratonal" tones and harsh digital blips read as strange.
- Real foley-ish UI (a soft mouse click, bubble pops) plus airy designed whooshes worked; the user added those themselves.
- Fewer sounds: one per meaningful interaction. Hover states, micro-toasts and secondary moves are usually better silent.
