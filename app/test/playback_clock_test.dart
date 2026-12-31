import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/features/live/playback_clock.dart';

/// Pure playback-clock tests: played position must come from fed samples +
/// native remaining reports + elapsed playing time, frozen while paused and
/// clamped during underruns.
void main() {
  late int nowMicros;
  late PlaybackClock clock;

  setUp(() {
    nowMicros = 0;
    clock = PlaybackClock(nowMicros: () => nowMicros);
  });

  PlaybackSnapshot snap(String? id) =>
      clock.snapshotFor(id, isPaused: false);

  test('advances with wall clock while playing, clamped to fed samples', () {
    clock.noteEnqueued('r1', 48000);
    clock.noteFed({'r1': 24000});
    clock.setAdvancing(true);
    nowMicros += 1000000; // 1s at 24kHz = 24000 samples, but only 24000 fed
    expect(snap('r1').playedSamples, 24000);
    nowMicros += 1000000; // underrun: cannot pass what was fed
    expect(snap('r1').playedSamples, 24000);
    clock.noteFed({'r1': 24000});
    nowMicros += 500000;
    expect(snap('r1').playedSamples, 36000);
  });

  test('native remaining-frames reports correct the estimate', () {
    clock.noteEnqueued('r1', 48000);
    clock.noteFed({'r1': 48000});
    clock.setAdvancing(true);
    nowMicros += 1000000;
    expect(snap('r1').playedSamples, 24000);
    clock.noteRemainingFrames(12000); // native says 36000 actually played
    expect(snap('r1').playedSamples, 36000);
  });

  test('pause freezes the clock; resume continues from the same place', () {
    clock.noteEnqueued('r1', 48000);
    clock.noteFed({'r1': 48000});
    clock.setAdvancing(true);
    nowMicros += 500000;
    clock.setAdvancing(false);
    expect(snap('r1').playedSamples, 12000);
    nowMicros += 5000000; // 5 paused seconds
    expect(snap('r1').playedSamples, 12000);
    clock.setAdvancing(true);
    nowMicros += 500000;
    expect(snap('r1').playedSamples, 24000);
  });

  test('per-response windows: next response starts at zero', () {
    clock.noteEnqueued('r1', 24000);
    clock.noteFed({'r1': 24000});
    clock.setAdvancing(true);
    nowMicros += 1000000;
    expect(snap('r1').playedSamples, 24000);
    clock.noteActiveResponse('r2');
    clock.noteEnqueued('r2', 24000);
    clock.noteFed({'r2': 24000});
    expect(snap('r2').playedSamples, 0);
    nowMicros += 500000;
    expect(snap('r2').playedSamples, 12000);
  });

  test('markDone exposes total and completion', () {
    clock.noteEnqueued('r1', 24000);
    clock.noteFed({'r1': 24000});
    clock.setAdvancing(true);
    expect(snap('r1').totalSamples, isNull);
    expect(snap('r1').isDone, isFalse);
    clock.markDone('r1');
    nowMicros += 1000000;
    final s = snap('r1');
    expect(s.totalSamples, 24000);
    expect(s.isDone, isTrue);
    expect(s.isPlaying, isFalse);
  });

  test('interrupt skips the tail; next response is unaffected', () {
    clock.noteEnqueued('r1', 48000);
    clock.noteFed({'r1': 48000});
    clock.setAdvancing(true);
    nowMicros += 500000; // 12000 played, 36000 tail will never sound
    clock.interruptResponse('r1');
    expect(snap('r1').playedSamples, 0);
    clock.noteActiveResponse('r2');
    clock.noteEnqueued('r2', 24000);
    clock.noteFed({'r2': 24000});
    clock.setAdvancing(true);
    nowMicros += 500000;
    expect(snap('r2').playedSamples, 12000);
  });

  test('reset clears everything', () {
    clock.noteEnqueued('r1', 24000);
    clock.noteFed({'r1': 24000});
    clock.setAdvancing(true);
    clock.reset();
    final s = snap('r1');
    expect(s.playedSamples, 0);
    expect(s.fedSamples, 0);
    expect(s.totalSamples, isNull);
  });

  test('empty snapshot before any audio', () {
    final s = snap(null);
    expect(s.responseId, isNull);
    expect(s.playedSamples, 0);
    expect(s.isDone, isFalse);
  });
}
