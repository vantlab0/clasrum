import 'dart:math' as math;
import 'dart:typed_data';

import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/features/live/pcm_resampler.dart';

Float32List _constant(int length, double value) =>
    Float32List.fromList(List<double>.filled(length, value));

void main() {
  test('constant signal stays constant across chunk boundaries', () {
    final resampler = PcmResampler(sourceRate: 24000, targetRate: 48000);
    final first = resampler.process(_constant(240, 0.5));
    final second = resampler.process(_constant(240, 0.5));
    expect(first, isNotEmpty);
    expect(second, isNotEmpty);
    for (final value in first) {
      expect(value, closeTo(0.5, 1e-6));
    }
    for (final value in second) {
      expect(value, closeTo(0.5, 1e-6));
    }
  });

  test('output length follows the rate ratio', () {
    final resampler = PcmResampler(sourceRate: 24000, targetRate: 48000);
    var produced = 0;
    for (var i = 0; i < 10; i++) {
      produced += resampler.process(_constant(120, 0.0)).length;
    }
    // 1200 source samples at 2x, minus at most one deferred sample per chunk.
    expect(produced, closeTo(2400, 20));
  });

  test('downsampling keeps the phase across chunks', () {
    final resampler = PcmResampler(sourceRate: 48000, targetRate: 24000);
    var produced = 0;
    for (var i = 0; i < 10; i++) {
      produced += resampler.process(_constant(480, 0.25)).length;
    }
    expect(produced, closeTo(2400, 20));
  });

  test('chunk boundaries are as smooth as the waveform interior', () {
    final resampler = PcmResampler(sourceRate: 24000, targetRate: 44100);
    const frequency = 440.0;
    const sourceRate = 24000;
    var phase = 0;
    final chunks = <Float32List>[];
    for (var c = 0; c < 8; c++) {
      final chunk = Float32List(200);
      for (var i = 0; i < chunk.length; i++) {
        chunk[i] =
            math.sin(2 * math.pi * frequency * (phase + i) / sourceRate);
      }
      phase += chunk.length;
      chunks.add(resampler.process(chunk));
    }

    final all = <double>[];
    final boundaries = <int>{};
    for (final chunk in chunks) {
      boundaries.add(all.length);
      all.addAll(chunk);
    }

    var interiorMax = 0.0;
    for (var i = 1; i < all.length; i++) {
      if (boundaries.contains(i)) continue;
      final delta = (all[i] - all[i - 1]).abs();
      if (delta > interiorMax) interiorMax = delta;
    }
    expect(interiorMax, greaterThan(0));
    for (final boundary in boundaries.skip(1)) {
      if (boundary <= 0 || boundary >= all.length) continue;
      final delta = (all[boundary] - all[boundary - 1]).abs();
      expect(
        delta,
        lessThanOrEqualTo(interiorMax * 1.5 + 1e-6),
        reason: 'boundary at $boundary must not restart the interpolation phase',
      );
    }
  });
}
