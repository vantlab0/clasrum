// ignore: avoid_web_libraries_in_flutter
import 'dart:async';
import 'dart:js_interop';
import 'dart:math' as math;
import 'dart:typed_data';

import 'pcm_resampler.dart';

@JS()
extension type _AudioContextOptions._(JSObject _) implements JSObject {
  external factory _AudioContextOptions({int sampleRate});
}

@JS('AudioContext')
extension type _AudioContext._(JSObject _) implements JSObject {
  external factory _AudioContext([_AudioContextOptions? options]);
  external JSPromise<JSAny?> resume();
  external String get state;
  external double get currentTime;
  external double get sampleRate;
  external _AudioBuffer createBuffer(
    int numberOfChannels,
    int length,
    double sampleRate,
  );
  external _BufferSource createBufferSource();
  external JSObject get destination;
  external _GainNode createGain();
  external JSPromise<JSAny?> close();
}

@JS()
extension type _AudioParam._(JSObject _) implements JSObject {
  external void setTargetAtTime(
      double target, double startTime, double timeConstant);
  external void cancelScheduledValues(double startTime);
}

@JS()
extension type _GainNode._(JSObject _) implements JSObject {
  external _AudioParam get gain;
  external void connect(JSObject destination);
}

@JS()
extension type _AudioBuffer._(JSObject _) implements JSObject {
  // Typed data cannot appear directly in an external interop signature under
  // dart2js; pass it across the boundary as JSAny via `toJS`.
  external void copyToChannel(JSAny? source, int channelNumber);
}

@JS()
extension type _BufferSource._(JSObject _) implements JSObject {
  external set buffer(_AudioBuffer? value);
  external void connect(JSObject destination);
  external void start(double when);
  external void stop();
  external set onended(JSFunction? handler);
}

/// Web PCM playback backed by the platform Web Audio API.
///
/// The previous implementation reached Web Audio through `dart:js_util`, which
/// is no longer part of the Dart SDK. The typed `dart:js_interop` bindings keep
/// the same queueing behaviour without adding a package dependency.
class AiPcmPlayer {
  _AudioContext? _ctx;
  _GainNode? _gain;
  bool _gainFaded = false;
  bool _setup = false;
  int _sampleRate = 24000;
  int _feedThresholdFrames = 2400;
  void Function(int remainingFrames)? _feedCallback;
  Timer? _monitor;
  Timer? _stopTimer;
  double _nextPlayTime = 0;
  final List<_BufferSource> _activeSources = <_BufferSource>[];

  /// Bumped by every setup/stop/release. A feed that started before a
  /// barge-in stop must never create or start sources afterwards (the
  /// tutor audio would survive the interruption and leak into the mic).
  int _epoch = 0;
  Future<void> _feedTail = Future<void>.value();

  /// Continuous resampler used only when the AudioContext runs at a rate
  /// different from the PCM (browser ignored the native-rate request).
  PcmResampler? _resampler;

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
      await release();
    }
    if (epoch != _epoch) return;
    _sampleRate = sampleRate;
    _feedThresholdFrames = feedThresholdFrames;
    _AudioContext ctx;
    try {
      // Run the context at the PCM's native rate when the browser allows it:
      // no per-buffer resampling means chunk boundaries are sample-continuous
      // (resampling each buffer independently was a source of crackle).
      try {
        ctx = _AudioContext(_AudioContextOptions(sampleRate: _sampleRate));
      } catch (_) {
        ctx = _AudioContext();
      }
      await ctx.resume().toDart;
    } catch (_) {
      _ctx = null;
      _setup = false;
      return;
    }
    if (epoch != _epoch) {
      try {
        await ctx.close().toDart;
      } catch (_) {}
      return;
    }
    _ctx = ctx;
    final contextRate = ctx.sampleRate.round();
    _resampler = contextRate == _sampleRate
        ? null
        : PcmResampler(sourceRate: _sampleRate, targetRate: contextRate);
    try {
      // All sources route through one gain node so stop() can fade out
      // (~40ms) instead ofsample-abrupt source.stop() clicks/pops.
      final gain = ctx.createGain();
      gain.connect(ctx.destination);
      _gain = gain;
      _gainFaded = false;
    } catch (_) {
      _gain = null;
    }
    _nextPlayTime = ctx.currentTime;
    _setup = true;
    _startMonitor();
  }

  void setFeedCallback(void Function(int remainingFrames)? callback) {
    _feedCallback = callback;
  }

  /// Feeds are serialized so concurrent callers cannot schedule two
  /// buffers from the same playhead time.
  Future<void> feed(Int16List samples) {
    final task = _feedTail.then((_) => _feedNow(samples));
    _feedTail = task.catchError((_) {});
    return task;
  }

  Future<void> _feedNow(Int16List samples) async {
    final epoch = _epoch;
    final ctx = _ctx;
    if (!_setup || ctx == null || samples.isEmpty) return;
    // resume() per slice stalls the serialized feed chain on some browsers;
    // only await it when the context is not already running.
    try {
      if (ctx.state != 'running') await ctx.resume().toDart;
    } catch (_) {}
    // A stop/release/setup landed while suspended: drop this feed.
    if (epoch != _epoch || !_setup || !identical(ctx, _ctx)) return;
    // Fade back in after a faded stop (or a fresh setup).
    final gain = _gain;
    if (gain != null && _gainFaded) {
      try {
        gain.gain.setTargetAtTime(1.0, ctx.currentTime, 0.008);
      } catch (_) {}
      _gainFaded = false;
    }

    final input = Float32List(samples.length);
    for (var i = 0; i < samples.length; i++) {
      input[i] = samples[i] / 32768.0;
    }
    // Feed the context at its own rate. When the browser ignored the
    // native-rate request, resampling must be continuous across chunks or
    // every buffer boundary becomes a click.
    final resampler = _resampler;
    final floatData = resampler == null ? input : resampler.process(input);
    final bufferRate = resampler == null ? _sampleRate : resampler.targetRate;
    if (floatData.isEmpty) return;

    // Underrun: the playhead passed the scheduled end (slow network / late
    // chunk). Restart with a small cushion and fade in the first few ms so
    // the waveform does not start mid-cycle with an audible click.
    final now = ctx.currentTime;
    var fadeInSamples = 0;
    if (_nextPlayTime < now) {
      _nextPlayTime = now + 0.05;
      fadeInSamples =
          math.min(floatData.length, (bufferRate * 0.006).round());
      for (var i = 0; i < fadeInSamples; i++) {
        floatData[i] = floatData[i] * (i / fadeInSamples);
      }
    }

    final buffer =
        ctx.createBuffer(1, floatData.length, bufferRate.toDouble());
    buffer.copyToChannel(floatData.toJS, 0);

    final source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(_gain ?? ctx.destination);

    source.start(_nextPlayTime);
    _nextPlayTime += samples.length / _sampleRate;

    _activeSources.add(source);
    source.onended = ((JSAny? _) {
      _activeSources.remove(source);
      source.onended = null;
    }).toJS;

    if (_monitor == null) _startMonitor();
    _emitFeedState();
  }

  void _startMonitor() {
    _monitor?.cancel();
    _monitor = Timer.periodic(const Duration(milliseconds: 60), (_) {
      _emitFeedState();
    });
  }

  void _emitFeedState() {
    final ctx = _ctx;
    if (!_setup || ctx == null) return;
    final remainingSeconds =
        (_nextPlayTime - ctx.currentTime).clamp(0.0, 3600.0);
    final remainingFrames = (remainingSeconds * _sampleRate).round();
    if (remainingFrames <= _feedThresholdFrames) {
      _feedCallback?.call(remainingFrames);
    }
  }

  /// Stops all scheduled audio and invalidates in-flight feeds. The feed
  /// callback is KEPT (the controller reuses this player for the next
  /// response); only the monitor timer is cancelled so no spurious
  /// remaining=0 callbacks fire after a barge-in stop.
  Future<void> stop() async {
    _epoch++;
    _resampler?.reset();
    _monitor?.cancel();
    _monitor = null;
    final ctx = _ctx;
    final gain = _gain;
    if (ctx != null && gain != null && _activeSources.isNotEmpty) {
      // Fade out over ~40ms before stopping sources: an immediate
      // source.stop() mid-waveform produces an audible click/pop, which
      // barge-in-heavy lessons hit constantly.
      try {
        final now = ctx.currentTime;
        gain.gain.cancelScheduledValues(now);
        gain.gain.setTargetAtTime(0.0, now, 0.012);
        _gainFaded = true;
        _stopTimer?.cancel();
        _stopTimer = Timer(const Duration(milliseconds: 64), _stopSources);
        try {
          _nextPlayTime = now + 0.07;
        } catch (_) {}
        return;
      } catch (_) {
        _stopSources();
      }
    } else {
      _stopSources();
    }
    if (ctx != null) {
      try {
        _nextPlayTime = ctx.currentTime;
      } catch (_) {}
    }
  }

  Future<void> release() async {
    _epoch++;
    _resampler = null;
    _monitor?.cancel();
    _monitor = null;
    _stopTimer?.cancel();
    _stopTimer = null;
    _feedCallback = null;
    _gain = null;
    _gainFaded = false;
    _stopSources();
    final ctx = _ctx;
    _ctx = null;
    _setup = false;
    if (ctx != null) {
      try {
        await ctx.close().toDart;
      } catch (_) {}
    }
  }

  void _stopSources() {
    for (final source in List<_BufferSource>.from(_activeSources)) {
      try {
        source.stop();
      } catch (_) {}
      source.onended = null;
    }
    _activeSources.clear();
  }
}
