# Android / iOS device test matrix

Status: **physical-device verification NOT performed.** No Android or iOS
device/emulator was attached to this environment (only a Linux desktop target),
so nothing here is claimed as device-verified. Automated coverage and the manual
matrix below are the substitute.

## Automated coverage (run on the VM / desktop)

```bash
cd app && flutter test --no-pub
cd backend && .venv/bin/python -m pytest -q
```

| concern | automated test |
|---|---|
| PCM16 playback, chunk ordering, buffering | `ai_audio_playback_drain_test.dart`, `ai_pcm_player_lifecycle_test.dart` |
| Platform audio channel contract (setup args, threshold, feed bytes, release) | `ai_pcm_player_lifecycle_test.dart` |
| Interruption / queue flushing / rapid repeated interruptions | `ai_audio_playback_drain_test.dart` (consecutive interruptions, stale deltas) |
| Playback clock, pause/resume, per-response windows | `playback_clock_test.dart` |
| Speech-synchronized reveal, cancellation, fallback | `board_reveal_coordinator_test.dart` |
| SVG rendering | `svg_illustration_test.dart`, `board_table_test.dart` |
| LaTeX rendering (including long formulas) | `board_latex_render_test.dart`, `board_table_test.dart` |
| Long board content, scrolling, world overflow | `board_virtual_scroll_test.dart`, `board_pages_test.dart`, `board_world_layout_test.dart`, `board_fullness_detector_test.dart` |
| Continuous world composition, backwards navigation | `board_world_layout_test.dart`, `board_canvas_test.dart`, `board_viewport_controller_test.dart` |
| Visible-region rendering / hit testing | `board_spatial_index_test.dart`, `board_layer_render_cache_test.dart` |
| Landscape-first phones, rotate fallback, tablet reflow | `device_orientation_test.dart`, `board_vertical_layout_test.dart` |
| Simultaneous speech + board operations | `backend/tests/test_session_orchestrator.py` |
| Reconnect / recovery | `backend/tests/test_session_orchestrator.py`, `realtime_client_test.dart` |
| Slow Whisper transcription does not wedge the tutor | `backend/tests/test_session_orchestrator.py::test_slow_transcription_keeps_tutor_silent_but_session_responsive` |
| Large SVG / table complexity | `backend/tests/test_svg_sanitizer_security.py`, `board_table_test.dart` |

## Android manual checklist

Build a release/profile APK against a staging backend with
`TEACHING_ENGINE=segment`.

- [ ] Fresh install; microphone permission prompt appears; denial is explained.
- [ ] Audio route: speaker, wired headset, Bluetooth headset.
- [ ] Tutor speech plays at 24 kHz PCM16 with no pitch/speed distortion.
- [ ] Board text/SVG/LaTeX appears while speech continues (no audio stall).
- [ ] Barge-in by speaking: playback stops immediately, tutor goes silent.
- [ ] Submitted question is transcribed locally on the server, then answered.
- [ ] Rapid 3× interruptions: no overlapping audio, no stale board content.
- [ ] Background the app during speech, return: audio and socket recover.
- [ ] Airplane mode mid-lesson: reconnect banner, then board backfill on return.
- [ ] Long lesson (10+ min): no memory growth/OOM, no drifting audio.
- [ ] Board scroll, workspace extension and history panning (no page switch).
- [ ] Phone held in portrait: rotate-device screen; rotating to landscape resumes the board.
- [ ] Browser/Android navigation bar show/hide does not crop the board.
- [ ] Pinch zoom and mouse/trackpad wheel zoom stay anchored while panning.
- [ ] Large SVG illustration and a wide LaTeX table render legibly.
- [ ] Screen lock/unlock during a lesson.
- [ ] Exit lesson: microphone released (no recording indicator), resources freed.

## iOS manual checklist

- [ ] Mic permission prompt and Settings → Privacy → Microphone state.
- [ ] Audio session category (`playback`) behaves with the silent switch.
- [ ] Tutor PCM16 playback; no echo from the speaker into the mic.
- [ ] Barge-in stops playback immediately; mic keeps capturing.
- [ ] Incoming phone call / Siri interruption: lesson pauses, resumes cleanly.
- [ ] Bluetooth/AirPods route change during speech.
- [ ] Background/foreground during speech (see `iosAllowBackgroundAudio`).
- [ ] Rapid interruptions; no duplicate/stale audio.
- [ ] Network loss and reconnect; board restoration.
- [ ] Long lesson and large board objects; memory warning behaviour.
- [ ] Exit lesson: microphone and audio session released.

## Device matrix template

| date | platform | device | OS | build | result | notes |
|---|---|---|---|---|---|---|
| — | Android | — | — | — | NOT RUN | no device attached |
| — | iOS | — | — | — | NOT RUN | no device attached |

## Known platform risks to verify on hardware

1. Android echo cancellation/AEC with speaker playback and simultaneous mic
   capture (barge-in while the tutor speaks).
2. iOS audio session interruption handling (calls, Siri) and route changes.
3. Sustained long-lesson playback drift and memory on low-end devices.
4. Large SVG decode time on older GPUs.
5. Background/resume behaviour differs by OS policy and must be confirmed.
