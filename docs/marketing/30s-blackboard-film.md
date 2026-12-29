# MingBai — 30-second blackboard film (marketing short)

**Promise (one sentence):** One click, and a quiet phone becomes a live classroom
where an AI tutor teaches you — and up to 39 classmates — on the same blackboard.

**Last frame first:** crimson “Start learning” pill centred on black, chalk
underline drawn, cursor resting on the button, URL beneath. Everything cuts to
prove *that* frame.

**Visual restriction:** crimson `#B42332` (your `AppColors.primary`) is the only
warm colour in the film. Everything else is board-black / chalk-white / light
glass UI. Crimson = action + tutor voice only. If it’s red, it’s the thing to do next.

**Music / beat grid:** 120 BPM electronic pulse (beat = 0.50 s, 60 beats).
Every big change lands on a beat. Deliverables from one master comp:
1920×1080 25 fps (web/YouTube hero) + 1080×1920 crop (Reels/Shorts/TikTok).

---

## The script (30.0 s, time-coded)

| TC | Picture | Camera / motion | Kinetic type (how it moves) | Sound / VO |
|---|---|---|---|---|
| 0.00–2.50 HOOK | Black. Chalk dust. | Static. | **“Stuck?”** letters pop in staggered (0.13 s apart, ease-out-back, overshoot 12%). “?” bounces once. At 1.9 s a *short justified shake* (6 px, 0.4 s decay) — frustration. | Kick in. VO: “Stuck on homework?” |
| 2.50–6.00 YOUR UI | Phone mock rises from bottom, lands with a small squash (anticipation → overshoot → settle). Home screen: topic field, “+”, crimson **Start** pill (132×52 capsule, true to `_StartButton`). | Slow push-in 1.00→1.08. | Topic **types itself**: “Fractions: 1/2 + 1/3”. Cursor glides in late (ease-in-out, slight arc) and *hovers* over Start. | Typing ticks soft. VO ends. Music builds. |
| 6.00–7.50 THE CLICK | Cursor pulls back 12 px (anticipation, 0.1 s), clicks: Start scales 1→0.965 (your real 140 ms press curve), ripple rings bloom, click-pop SFX on the beat. | **Zoom:** punch 1.0→1.9 toward the button (origin = button centre), ease-in-out, crossfade through the zoom into the board. This is the signature move — do not cut, *dive*. | — | Click-pop + whoosh. Half-beat of near-silence, then music drops. |
| 7.50–16.00 SOLO BOARD (hero) | Full live blackboard. Tutor waveform (5 crimson bars — the only red besides the equation answer) pulses while “speaking”. Board writes: “Same-size pieces first” → `1/2 + 1/3 = 3/6 + 2/6 = 5/6`. Pie diagram draws itself (Trim Paths). | Slow pan right following new content (your infinite board), ease-in-out. | Equation tokens **pop** one per beat. Final `= 5/6` underlines crimson left→right. Student mic pill pops muted→on at 14.5 s; a student tick draws itself. | VO: “Now watch. MingBai doesn’t chat — it teaches. It speaks, writes and draws on a living blackboard.” |
| 16.00–23.00 ROOM → 39 | Board shrinks left, still live. Right side fills with student tiles (initials), popping in with soft blips. Counter climbs 1…39, lands: **“You + 39 students”** (bounce-pop, tiny shake). At 22.5 s every tile flashes the *same* equation border — proof of sync, one beat. | Board scale 1→0.62; grid layer pops with stagger 0.12 s/tile (ease-out-back). No camera move — the *pop* is the energy. | Counter is a machine readout (linear allowed here only). Landing text overshoots 15%. | Pops ride the beat grid. VO: “Bring your whole class. One host. Thirty-nine students. One board — live for everyone.” |
| 23.00–27.00 FEELING | Board back to hero size-ish. Crimson underline re-sweeps under `5/6`. Six reaction ticks pop (restraint: six, not forty). | Gentle push 1.0→1.06. | Words pop per beat: “Ask out loud. Get unstuck — live.” One word per beat, ease-out-back. | Music lifts. VO: “Ask out loud. Get unstuck.” |
| 27.00–30.00 END CARD | Black. **MingBai** wordmark letters pop, chalk underline draws, crimson “Start learning” pill pops with twin ripple rings. Cursor glides in and rests on the pill. URL fades under. | Static. Hold ≥1.5 s. | Logo letters stagger-pop; pill overshoot 18%. | VO: “Start learning.” Final hit + resolve. ⏸ freeze on CTA. |

**VO total:** ~38 spoken words in 30 s — deliberately airy. The board is the actor;
the voice never talks over the click or the room-landing beat.

---

## Voiceover (record exactly this)

> “Stuck on homework?” *(beat)* “Now watch. MingBai doesn’t chat — it teaches.
> It speaks, writes, and draws on a living blackboard.” *(room landing)*
> “One host. Thirty-nine students. One board, live for everyone.”
> *(end card)* “Ask out loud. Get unstuck. Start learning.”

On-screen captions carry the same lines (the film must work muted — most social
feeds start muted).

## Motion rules baked into this film

- Entrances ease-out-back (pop/bounce), exits ease-in, camera moves ease-in-out.
  Linear only for the student counter (machine readout).
- Stagger everything that arrives together: hook letters, equation tokens, tiles.
- Anticipation before the click (cursor pull-back) and follow-through after
  (ripple + zoom overshoot). The click is the trailer’s “title moment”.
- Shake is used **once**, justified (frustration at 1.9 s) and once tiny (counter
  landing). No decorative wiggle everywhere.
- Weight by duration: pops 250–350 ms (light), camera dives 1.3 s (heavy),
  end-card hold 1.5 s (heaviest — the CTA).

## AE build notes (native build)

- Comp `MingBai_30s_Master` 1920×1080, 25 fps, 30 s. Scenes as precomps:
  `HOOK`, `HOME_UI`, `BOARD_SOLO`, `ROOM_39`, `END_CARD`, under a 2D camera rig
  (anchor on follow target, scale = zoom). Background solid black in every comp.
- Markers = this beat sheet, named `sfx: click | Start button` etc. for the
  sound pass.
- Keyframes for intent, expressions for physics: spring-between-keyframes for
  pops/bounce; `seedRandom(index,true)` + decayed sine for the two shakes;
  Trim Paths on pie/tick/underline; text animator (per-character, stagger)
  for the hook and equation tokens.
- Cursor = shape layer (arrow path) parented to a null; path keyframes with
  arc via position keys, scale key at click. Button press uses your real
  curve: scale→0.965 in 140 ms, release 260 ms.
- Motion blur on moving layers, shutter 180°, for the zoom dive.
- Render: draft review first (check stills at 0.5 / 6.1 / 13.5 / 22.5 / 29.0 s),
  then final H.264. Mix music −16 LUFS integrated; click-pop on -1.5 dB headroom.

## What’s best to do (recommendations)

1. **Ship the 9:16 crop as the primary social cut.** Phone-first audience:
   the cursor + Start click reads biggest in vertical. Keep 16:9 for the
   website hero. Same comp, safe-area reframe — do not rebuild.
2. **Recreate the UI cleanly, then crossfade to the real board capture at
   7.5 s.** A rebuilt phone keeps the click pixel-perfect; the real capture
   that follows is the credibility beat. Never show a blurry screen-recording
   of the click itself.
3. **Claim check — done:** room capacity was capped at 30. Bumped to
   **40 total (host + 39 students)** in `CreateRoomRequest` Literal and the
   capacity picker, so “39 students” is now true. Don’t publish the claim
   until that build is live (it is, same deploy as this preview).
4. **One CTA only.** End card = Start learning + URL. No pricing, no feature
   list — the film *shows* the features.
5. **A/B the hook:** version B opens on the dive-click (0 s → click at 3 s)
   for cold audiences. Keep the board/room/end beats identical.
6. **Captions burned in** (muted autoplay). VO is enhancement, not load-bearing.

## Files

- Script/this sheet: `docs/marketing/30s-blackboard-film.md`
- Deterministic preview source (any frame from *t*, like an AE comp):
  `docs/marketing/motion-preview.html`
- Frame renderer (Playwright, 25 fps): `e2e/render_marketing_preview.mjs`
- Beat/SFX synth (120 BPM + click + pops): `docs/marketing/make_beat.py`
- Preview MP4 (1280×720 animatic): `docs/marketing/mingbai-30s-motion-preview.mp4`
  (regenerate with the two scripts above; not committed — hosted on /reports)
