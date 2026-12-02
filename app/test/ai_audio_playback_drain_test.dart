import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/features/live/ai_audio_playback.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  setUp(() {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(
      const MethodChannel('flutter_pcm_sound/methods'),
      (call) async => null,
    );
  });

  test('not active/drained initially', () {
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);
    expect(c.isPlaying, isFalse);
    expect(c.hasBufferedAudio, isFalse);
    expect(c.state, AiPlaybackState.idle);
  });

  test('interrupt clears buffered tutor audio (no tutor frames re-transmitted)', () async {
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);
    await c.interrupt(keepNewer: true);
    expect(c.state, AiPlaybackState.interrupted);
    expect(c.hasBufferedAudio, isFalse);
  });

  test('reset drops all buffered audio', () async {
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);
    await c.reset(endState: AiPlaybackState.idle);
    expect(c.hasBufferedAudio, isFalse);
    expect(c.isPlaying, isFalse);
  });

  test('a buffer gap is not completion of the teaching turn', () async {
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);
    c.markDone(responseId: 'r1');
    await c.resume();
    expect(
      c.state,
      isNot(AiPlaybackState.completed),
      reason: 'empty queue between chunks must not end the whole turn',
    );
  });

  test('sequence tracking is scoped to each Qwen response', () async {
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);
    await c.pause(); // keep frames queued so sequence dedupe can be asserted
    final pcm = base64Encode(Uint8List(4));
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r1', sequence: 0);
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r1', sequence: 1);
    // Qwen restarts sequences at 0 for every response; r2:0 must not be
    // treated as a stale duplicate of r1:1.
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r2', sequence: 0);
    expect(
      c.debugBufferedCount,
      3,
      reason: 'each response owns its own sequence space',
    );
    // A duplicate within the same response is still rejected.
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r2', sequence: 0);
    expect(c.debugBufferedCount, 3);
  });

  test('a buffer gap does not toggle playback through idle', () async {
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);
    final states = <AiPlaybackState>[];
    c.addListener(() => states.add(c.state));
    await c.pause();
    final pcm = base64Encode(Uint8List(4));
    await c.enqueueDelta(
      base64Pcm16: pcm,
      responseId: 'r_stream',
      sequence: 0,
    );
    await c.resume(); // simulating the next chunk arriving after a gap
    expect(
      states.contains(AiPlaybackState.idle),
      isFalse,
      reason: 'gap between chunks must not start/drain the tutor again',
    );
  });
}
