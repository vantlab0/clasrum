# Android / iOS device test matrix

Status: **physical-device verification NOT performed.** No Android or iOS
device/emulator was attached to this environment (only Linux desktop/web test
targets), so nothing here is claimed as device-verified. The automated coverage
below is the substitute; the manual checklist is what a device tester runs.

## Automated coverage

```bash
cd app && flutter analyze && flutter test
cd backend && .venv/bin/python -m pytest -q
```

| concern | automated test |
|---|---|
| Continuous world growth, fixed vertical height | `app/test/board_world_continuous_test.dart` |
| Legacy page → world migration, y folding | `app/test/board_world_layout_test.dart`, `app/test/board_world_continuous_test.dart` |
| Horizontal camera, zero vertical movement, drag directions | `app/test/board_viewport_controller_test.dart`, `app/test/board_world_continuous_test.dart` |
| Auto-follow vs manual exploration | `app/test/board_viewport_controller_test.dart` |
| Viewport culling on a long lesson | `app/test/board_world_continuous_test.dart`, `app/test/board_layer_render_cache_test.dart` |
| Rendering across device sizes | `app/test/board_device_matrix_test.dart`, `app/test/blackboard_mobile_screen_test.dart` |
| Text wrapping / measured bounds | `app/test/board_metrics_test.dart`, `app/test/blackboard_duplicate_render_test.dart` |
| SVG illustration placement/rendering | `app/test/board_world_continuous_test.dart`, `app/test/svg_illustration_test.dart` |
| LaTeX/table rendering | `app/test/board_latex_render_test.dart`, `app/test/board_table_test.dart` |
| Event ordering, gaps, backfill | `app/test/board_event_queue_test.dart` |
| PCM playback, interruption, lifecycle | `app/test/ai_audio_playback_drain_test.dart`, `app/test/ai_pcm_player_lifecycle_test.dart`, `app/test/playback_clock_test.dart` |
| Mic gating / push-to-talk fallback | `app/test/mic_capture_gate_test.dart`, `app/test/push_to_talk_test.dart`, `app/test/live_mic_lifecycle_test.dart` |
| Grok adapter handshake/audio/tools/reconnect | `backend/tests/test_grok_adapter.py` |
| WRITE/DRAW validation + world placement | `backend/tests/test_board_tools.py`, `backend/tests/test_world_layout.py` |
| SVG sanitizer | `backend/tests/test_svg_sanitizer_security.py` |
| Drawing service (Qwen Flash) | `backend/tests/test_svg_drawing.py` |
| Contract parity (both languages) | `backend/tests/test_contract_parity.py`, `app/test/contract_parity_test.dart` |
| Ownership/auth/persistence | `backend/tests/test_ownership.py`, `test_auth.py`, `test_lesson_board.py` |

## Android manual checklist

Build a release/profile APK against a staging backend with real provider keys.

- [ ] Fresh install; microphone permission prompt appears; denial is explained.
- [ ] Audio route: speaker, wired headset, Bluetooth headset.
- [ ] Tutor speech plays at 24 kHz PCM16 with no pitch/speed distortion.
- [ ] Tutor starts speaking without a push-to-talk press (hands-free).
- [ ] Board text, LaTeX, tables and SVG appear while speech continues.
- [ ] Barge-in by speaking: playback stops immediately, Grok stops, then answers.
- [ ] Rapid 3× interruptions: no overlapping audio, no stale board content.
- [ ] Board fills the vertical column: new content opens a region to the right
      and the camera animates smoothly to it.
- [ ] Drag right: earlier content is visible; the tutor keeps writing meanwhile.
- [ ] "Back to live" returns to the newest content.
- [ ] No vertical board movement in any gesture.
- [ ] Background the app during speech, return: audio and socket recover.
- [ ] Airplane mode mid-lesson: reconnect banner, then board backfill on return.
- [ ] Long lesson (10+ min): no memory growth/OOM, no drifting audio.
- [ ] Large SVG illustration and a wide LaTeX table render legibly.
- [ ] Exit lesson: microphone released (no recording indicator), resources freed.

## iOS manual checklist

- [ ] Mic permission prompt and Settings → Privacy → Microphone state.
- [ ] Audio session category (`playback`) behaves with the silent switch.
- [ ] Tutor PCM16 playback; no echo from the speaker into the mic.
- [ ] Barge-in and playback truncation.
- [ ] Horizontal board drag and return-to-live while AI is writing.
- [ ] Backgrounding/foregrounding mid-lesson.
- [ ] Screen lock/unlock during a lesson.

## Web checklist (Chrome/Safari)

- [ ] Mic capture starts only after the one-time enable tap.
- [ ] AudioContext resumes after the gesture; tutor audio is audible.
- [ ] Horizontal drag (mouse/touch); no page scrolling of the board.
- [ ] Supabase login → live lesson → board events render.
- [ ] Base href `/clasrum/` assets load (manifest, bootstrap, canvaskit).
