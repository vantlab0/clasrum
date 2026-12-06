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

test('consecutive responses are appended, not dropped or replaced', () async {
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);
    await c.pause(); // keep frames queued for assertion
    final pcm = base64Encode(Uint8List(4));
    // response 1
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r1', sequence: 0);
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r1', sequence: 1);
    c.markDone(responseId: 'r1');
    // response 2 arrives consecutively on the same shared queue
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r2', sequence: 0);
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r2', sequence: 1);
    c.markDone(responseId: 'r2');
    // no audio discarded or replaced; per-response sequence spaces preserved
    expect(c.debugBufferedCount, 4);
    expect(c.activeResponseId, 'r2');
    expect(c.debugQueueState(), contains('queue=4'));
  });

  test('playbackLevel follows fed audio, not enqueued audio, and resets on interrupt', () async {
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);

    // Loud PCM: every sample at half scale.
    final bytes = Uint8List(4 * 2);
    final bd = bytes.buffer.asByteData();
    for (var i = 0; i < 4; i++) {
      bd.setInt16(i * 2, 16000, Endian.little);
    }
    final loudPcm = base64Encode(bytes);

    await c.enqueueDelta(base64Pcm16: loudPcm, responseId: 'r_loud', sequence: 0);
    // Enqueued but not yet fed (prebuffer): lip-sync must stay idle.
    expect(c.playbackLevel, 0.0);

    c.markDone(responseId: 'r_loud');
    // Feed is async; let it run.
    for (var i = 0; i < 20 && c.playbackLevel == 0.0; i++) {
      await Future<void>.delayed(const Duration(milliseconds: 10));
    }
    expect(c.playbackLevel, greaterThan(0.5));

    await c.interrupt(keepNewer: false);
    expect(c.playbackLevel, 0.0);
  });

  test('stale audio.done for an older response does not clear active response', () async {
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);
    await c.pause();
    final pcm = base64Encode(Uint8List(4));
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r2', sequence: 0);
    // stale done for older response r1 must be ignored
    c.markDone(responseId: 'r1');
    expect(c.activeResponseId, 'r2');
  });
}
