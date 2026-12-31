import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/features/live/ai_audio_playback.dart';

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

  test('interrupt clears buffered tutor audio (no tutor frames re-transmitted)',
      () async {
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

  test(
      'playbackLevel follows fed audio, not enqueued audio, and resets on interrupt',
      () async {
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);

    // Loud PCM: every sample at half scale.
    final bytes = Uint8List(4 * 2);
    final bd = bytes.buffer.asByteData();
    for (var i = 0; i < 4; i++) {
      bd.setInt16(i * 2, 16000, Endian.little);
    }
    final loudPcm = base64Encode(bytes);

    await c.enqueueDelta(
        base64Pcm16: loudPcm, responseId: 'r_loud', sequence: 0);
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

  test('late deltas for an interrupted response are dropped, newer accepted',
      () async {
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);
    await c.pause();
    final pcm = base64Encode(Uint8List(4));
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r_old', sequence: 0);
    await c.interrupt(interruptedResponseId: 'r_old', keepNewer: true);
    // In-flight delta for the barged-in response arrives after the flush.
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r_old', sequence: 1);
    expect(c.debugBufferedCount, 0,
        reason: 'cancelled speech must not resurrect');
    // The student-answer response (new id) plays normally, sequences restart.
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r_new', sequence: 0);
    expect(c.debugBufferedCount, 1);
    expect(c.activeResponseId, 'r_new');
  });

  test(
      'feeding is paced by native buffer instead of feeding everything at once',
      () async {
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);
    // 100 chunks x 10ms @ 24kHz = 1s of audio arriving in a burst. The mock
    // native player never fires feed callbacks, so after the first slice(s)
    // the pacing gate must hold the rest app-side (lip-sync follows playback
    // progress, not enqueue time).
    final chunk = base64Encode(Uint8List(240 * 2));
    for (var i = 0; i < 100; i++) {
      await c.enqueueDelta(
        base64Pcm16: chunk,
        responseId: 'r_pace',
        sequence: i,
      );
    }
    // Let any in-flight first feed settle.
    for (var i = 0; i < 20; i++) {
      await Future<void>.delayed(const Duration(milliseconds: 5));
    }
    expect(c.debugBufferedCount, greaterThan(0),
        reason: 'burst audio must stay queued until the native buffer drains');
    expect(c.debugBufferedCount, lessThan(100));
  });

  test('speech-started interruption drops every queued response (keepNewer:false)',
      () async {
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);
    await c.pause();
    final pcm = base64Encode(Uint8List(4));
    // Tutor tail queued across two responses when the student barges in.
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r_tail', sequence: 0);
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r_active', sequence: 0);
    expect(c.debugBufferedCount, 2);
    await c.interrupt(interruptedResponseId: 'r_active', keepNewer: false);
    expect(c.debugBufferedCount, 0,
        reason: 'pre-interruption tutor speech must never resume after the student');
    expect(c.state, AiPlaybackState.interrupted);
    // Late in-flight delta for the interrupted response is dropped...
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r_active', sequence: 1);
    expect(c.debugBufferedCount, 0);
    // ...while the student's answer response (new id) plays normally.
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r_answer', sequence: 0);
    expect(c.debugBufferedCount, 1);
    expect(c.activeResponseId, 'r_answer');
  });

  test('consecutive interruptions each drop only their own response', () async {
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);
    await c.pause();
    final pcm = base64Encode(Uint8List(4));
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r_one', sequence: 0);
    await c.interrupt(interruptedResponseId: 'r_one', keepNewer: false);
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r_two', sequence: 0);
    expect(c.debugBufferedCount, 1);
    await c.interrupt(interruptedResponseId: 'r_two', keepNewer: false);
    expect(c.debugBufferedCount, 0);
    // Late deltas for BOTH cancelled responses stay dropped.
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r_one', sequence: 1);
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r_two', sequence: 1);
    expect(c.debugBufferedCount, 0);
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r_three', sequence: 0);
    expect(c.debugBufferedCount, 1);
    expect(c.activeResponseId, 'r_three');
  });

  test('stale audio.done for an older response does not clear active response',
      () async {
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);
    await c.pause();
    final pcm = base64Encode(Uint8List(4));
    await c.enqueueDelta(base64Pcm16: pcm, responseId: 'r2', sequence: 0);
    // stale done for older response r1 must be ignored
    c.markDone(responseId: 'r1');
    expect(c.activeResponseId, 'r2');
  });

  test('interrupt of a never-fed response does not stop the shared player',
      () async {
    final calls = <String>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(
      const MethodChannel('flutter_pcm_sound/methods'),
      (call) async {
        calls.add(call.method);
        return null;
      },
    );
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);
    // Below the 240 ms prebuffer: queued but never fed to the player.
    final pcm = base64Encode(Uint8List(200));
    await c.enqueueDelta(
        base64Pcm16: pcm,
        sampleRate: 24000,
        responseId: 'r_unfed',
        sequence: 0);
    await Future<void>.delayed(const Duration(milliseconds: 150));
    expect(c.debugBufferedCount, 1);
    calls.clear();

    await c.interrupt(interruptedResponseId: 'r_unfed', keepNewer: true);
    // No release/setup: neighbouring responses' fed audio is untouched.
    expect(calls, isNot(contains('release')));
    expect(c.debugBufferedCount, 0);
  });

  test('interrupt of a fed response still stops the shared player', () async {
    final calls = <String>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(
      const MethodChannel('flutter_pcm_sound/methods'),
      (call) async {
        calls.add(call.method);
        return null;
      },
    );
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);
    // Above the prebuffer (1s of 24kHz PCM16): fed to the player on enqueue.
    final pcm = base64Encode(Uint8List(48000));
    await c.enqueueDelta(
        base64Pcm16: pcm,
        sampleRate: 24000,
        responseId: 'r_fed',
        sequence: 0);
    await Future<void>.delayed(const Duration(milliseconds: 150));
    expect(calls, contains('feed'));
    calls.clear();

    await c.interrupt(interruptedResponseId: 'r_fed', keepNewer: true);
    expect(calls, contains('release'));
  });
}
