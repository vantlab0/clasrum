import 'dart:typed_data';

import 'package:flutter_pcm_sound/flutter_pcm_sound.dart';

class AiPcmPlayer {
  bool _setup = false;
  int _sampleRate = 24000;
  int _feedThresholdFrames = 7200; // 300 ms at 24 kHz
  void Function(int remainingFrames)? _feedCallback;

  /// Bumped by setup/stop/release so a feed suspended across a barge-in
  /// stop cannot start playback afterwards.
  int _epoch = 0;

  int get sampleRate => _sampleRate;
  bool get isSetup => _setup;
  int get debugEpoch => _epoch;
  bool get hasFeedCallback => _feedCallback != null;

  Future<void> setup({
    required int sampleRate,
    required int feedThresholdFrames,
  }) async {
    final epoch = ++_epoch;
    if (_setup) {
      await _nativeRelease(clearCallback: false);
    }
    if (epoch != _epoch) return;
    _sampleRate = sampleRate;
    _feedThresholdFrames = feedThresholdFrames;
    await FlutterPcmSound.setup(sampleRate: _sampleRate, channelCount: 1);
    if (epoch != _epoch) return;
    await FlutterPcmSound.setFeedThreshold(feedThresholdFrames);
    if (epoch != _epoch) return;
    FlutterPcmSound.setFeedCallback((remaining) {
      _feedCallback?.call(remaining);
    });
    FlutterPcmSound.start();
    _setup = true;
  }

  void setFeedCallback(void Function(int remainingFrames)? callback) {
    _feedCallback = callback;
  }

  Future<void> feed(Int16List samples) async {
    final epoch = _epoch;
    if (!_setup || samples.isEmpty) return;
    await FlutterPcmSound.feed(PcmArrayInt16.fromList(samples));
    if (epoch != _epoch) return;
  }

  Future<void> _nativeRelease({required bool clearCallback}) async {
    if (!_setup) return;
    FlutterPcmSound.setFeedCallback(null);
    await FlutterPcmSound.release();
    _setup = false;
    if (clearCallback) _feedCallback = null;
  }

  Future<void> stop() async {
    // flutter_pcm_sound has no flush primitive. Releasing and re-setting the
    // native player is the only way to drain already-fed samples, otherwise a
    // barge-in keeps playing the old response for a second or two.
    _epoch++;
    if (!_setup) return;
    await _nativeRelease(clearCallback: false);
    await setup(
      sampleRate: _sampleRate,
      feedThresholdFrames: _feedThresholdFrames,
    );
  }

  Future<void> release() async {
    _epoch++;
    await _nativeRelease(clearCallback: true);
  }
}
