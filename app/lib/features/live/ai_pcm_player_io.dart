import 'dart:typed_data';

import 'package:flutter_pcm_sound/flutter_pcm_sound.dart';

class AiPcmPlayer {
  bool _setup = false;
  int _sampleRate = 24000;
  int _feedThresholdFrames = 7200; // 300 ms at 24 kHz
  void Function(int remainingFrames)? _feedCallback;

  int get sampleRate => _sampleRate;
  bool get isSetup => _setup;

  Future<void> setup({
    required int sampleRate,
    required int feedThresholdFrames,
  }) async {
    if (_setup) {
      await release();
    }
    _sampleRate = sampleRate;
    _feedThresholdFrames = feedThresholdFrames;
    await FlutterPcmSound.setup(sampleRate: _sampleRate, channelCount: 1);
    await FlutterPcmSound.setFeedThreshold(feedThresholdFrames);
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
    await FlutterPcmSound.feed(PcmArrayInt16.fromList(samples));
  }

  Future<void> stop() async {
    // flutter_pcm_sound has no flush primitive. Releasing and re-setting the
    // native player is the only way to drain already-fed samples, otherwise a
    // barge-in keeps playing the old response for a second or two.
    if (!_setup) return;
    await release();
    await setup(
      sampleRate: _sampleRate,
      feedThresholdFrames: _feedThresholdFrames,
    );
  }

  Future<void> release() async {
    if (!_setup) return;
    FlutterPcmSound.setFeedCallback(null);
    await FlutterPcmSound.release();
    _setup = false;
  }
}
