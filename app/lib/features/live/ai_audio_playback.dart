import 'dart:async';
import 'dart:collection';
import 'dart:convert';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:flutter/foundation.dart';

import 'ai_pcm_player.dart';

/// Playback lifecycle for incoming AI (tutor) audio.
enum AiPlaybackState {
  idle,
  buffering,
  playing,
  paused,
  interrupted,
  completed,
  error,
}

class _AudioChunk {
  const _AudioChunk({
    required this.samples,
    required this.responseId,
    required this.sequence,
  });

  final Int16List samples;
  final String? responseId;
  final int sequence;
}

/// Streams base64 PCM16 mono frames from the realtime client into
/// `flutter_pcm_sound`, with pause/resume, ordering, and interruption handling.
///
/// Notes:
/// - `flutter_pcm_sound` has no native pause primitive; this controller
///   preserves playback position by keeping app-side buffered frames and only
///   feeding while in the [AiPlaybackState.playing] state.
/// - A deeper jitter buffer (300 ms by default) keeps speech continuous on
///   unstable networks; a 120 ms buffer underran on every mobile handover.
class AiAudioPlaybackController extends ChangeNotifier {
  AiAudioPlaybackController({
    this.defaultSampleRate = 24000,
    this.feedThresholdMs = 300,
    this.prebufferMs = 240,
  });

  final int defaultSampleRate;
  final int feedThresholdMs;
  /// Minimum buffered audio before first feed starts, to avoid startup underruns.
  final int prebufferMs;

  final AiPcmPlayer _player = AiPcmPlayer();

  AiPlaybackState _state = AiPlaybackState.idle;
  AiPlaybackState get state => _state;

  int _sampleRate = 24000;
  int get sampleRate => _sampleRate;

  bool _setup = false;
  bool _disposed = false;
  bool _feedInFlight = false;
  bool _playbackEnabled = true; // tutor audio plays by default
  bool _responseDone = false;
  bool _feedingStartedForResponse = false;
  String? _activeResponseId;
  int _nextSequence = 0;
  int _lastEnqueuedSequence = -1;
  int _chunksPlayed = 0;

  final Queue<_AudioChunk> _queue = Queue<_AudioChunk>();
  /// Sequences are per Qwen response: each response restarts at 0. Tracking
  /// them globally used to drop every frame of the next turn.
  final Map<String, int> _lastSequenceByResponse = <String, int>{};
  String? _lastError;
  String? get lastError => _lastError;

  /// RMS level (0..1) of the most recently fed-to-player audio.
  ///
  /// Updated at feed time in [_pumpFeed] (when samples are handed to the
  /// native player for playback), not at enqueue time, so consumers such as
  /// avatar lip-sync follow audio that is actually being played rather than
  /// chunks still buffered in the jitter/prebuffer queue.
  double _playbackLevel = 0.0;
  double get playbackLevel => _playbackLevel;

  bool get isPlaying => _state == AiPlaybackState.playing;
  bool get isPaused => _state == AiPlaybackState.paused;
  bool get hasBufferedAudio => _queue.isNotEmpty;

  /// Test-visible count of queued frames (playback may drain them asynchronously).
  @visibleForTesting
  int get debugBufferedCount => _queue.length;

  /// Active tutor response id currently feeding the shared playback queue.
  String? get activeResponseId => _activeResponseId;

  /// Whether a response has signalled all audio received (audio.done) but the
  /// native buffer may still be draining.
  bool get responseDone => _responseDone;

  /// Compact structured snapshot of playback queue state for diagnostics.
  /// Never includes audio content.
  String debugQueueState() =>
      'state=${_state.name} queue=${_queue.length} active=${_activeResponseId ?? "-"} '
      'responseDone=$_responseDone playbackEnabled=$_playbackEnabled '
      'chunksPlayed=$_chunksPlayed';

  /// Ensures the PCM output is configured for [sampleRate]. Reconfigures only
  /// when needed and safe (no buffered/active audio).
  Future<void> ensureInitialized({int? sampleRate}) async {
    if (_disposed) return;
    final desired = _normalizeSampleRate(sampleRate);
    if (_setup && _sampleRate == desired) return;

    // Re-setup only when idle/empty to avoid corrupting in-flight playback.
    if (_setup && (_queue.isNotEmpty || _state == AiPlaybackState.playing)) {
      return;
    }

    try {
      if (_setup) {
        await _player.release();
        _setup = false;
      }
      _sampleRate = desired;
      final thresholdFrames =
          (_sampleRate * feedThresholdMs / 1000).round().clamp(256, 48000);
      _player.setFeedCallback(_onFeedCallback);
      await _player.setup(
        sampleRate: _sampleRate,
        feedThresholdFrames: thresholdFrames,
      );
      _setup = true;
      _lastError = null;
    } catch (e) {
      _setup = false;
      _setError('Audio playback could not be initialized.');
      debugPrint('[AiAudioPlayback] setup failed: $e');
    }
  }

  /// Enqueues an incoming `audio.delta` frame.
  Future<void> enqueueDelta({
    required String base64Pcm16,
    int? sampleRate,
    int? sequence,
    String? responseId,
  }) async {
    if (_disposed) return;
    try {
      await ensureInitialized(sampleRate: sampleRate);
      if (!_setup) return;

      // New response after completion/interruption: reset response tracking.
      if (_state == AiPlaybackState.completed ||
          _state == AiPlaybackState.interrupted ||
          _state == AiPlaybackState.error) {
        _responseDone = false;
      }
      // The model response lifecycle is separate from playback: a fresh
      // response id starts a fresh sequence space even if the native player is
      // still draining the previous turn's audio.
      if (responseId != null && responseId.isNotEmpty && responseId != _activeResponseId) {
        debugPrint('[AiAudioPlayback] new response $responseId (previous=$_activeResponseId)');
        _activeResponseId = responseId;
        _lastEnqueuedSequence = -1;
        _chunksPlayed = 0;
        _responseDone = false;
        _feedingStartedForResponse = false;
      }

      final bytes = base64Decode(base64Pcm16);
      if (bytes.isEmpty) return;
      final samples = _bytesToInt16Le(bytes);
      if (samples.isEmpty) return;

      final seq = sequence ?? _nextSequence++;
      // The backend already dedups/sorts, but a retransmit over a flaky socket
      // can still deliver a frame twice. Drop duplicates/stale frames so the
      // native player never gets the same PCM twice.
      if (sequence != null) {
        final responseKey = responseId ?? _activeResponseId ?? '';
        final lastForResponse = responseKey.isEmpty
            ? _lastEnqueuedSequence
            : (_lastSequenceByResponse[responseKey] ?? -1);
        if (lastForResponse >= 0 && sequence <= lastForResponse) {
          debugPrint(
            '[AiAudioPlayback] stale audio.delta dropped response=$responseKey '
            'sequence=$sequence last=$lastForResponse',
          );
          return;
        }
        if (responseKey.isEmpty) {
          _lastEnqueuedSequence = sequence;
        } else {
          _lastSequenceByResponse[responseKey] = sequence;
          if (_lastSequenceByResponse.length > 16) {
            _lastSequenceByResponse.remove(_lastSequenceByResponse.keys.first);
          }
        }
        if (sequence >= _nextSequence) _nextSequence = sequence + 1;
      }

      _activeResponseId ??= responseId;
      _queue.add(_AudioChunk(
        samples: samples,
        responseId: responseId ?? _activeResponseId,
        sequence: seq,
      ));

      // Tutor audio should always auto-play (pause button removed).
      _playbackEnabled = true;
      if (_state != AiPlaybackState.playing) {
        _setState(AiPlaybackState.buffering);
      }
      unawaited(_pumpFeed());
    } catch (e) {
      debugPrint('[AiAudioPlayback] enqueueDelta failed: $e');
      // Malformed frame must not crash the classroom.
    }
  }

  /// Marks the current response audio as fully received.
  void markDone({String? responseId}) {
    if (_disposed) return;
    if (responseId != null &&
        _activeResponseId != null &&
        responseId != _activeResponseId) {
      return; // stale done for an older response
    }
    _responseDone = true;
    if (_playbackEnabled) {
      unawaited(_pumpFeed());
    }
  }

  /// Pauses playback, preserving app-side buffered audio for resume.
  Future<void> pause() async {
    if (_disposed) return;
    _playbackEnabled = false;
    _playbackLevel = 0.0;
    if (_queue.isNotEmpty ||
        _state == AiPlaybackState.playing ||
        _state == AiPlaybackState.buffering) {
      _setState(AiPlaybackState.paused);
    } else {
      _setState(AiPlaybackState.paused);
    }
  }

  /// Resumes playback, enabling feed for buffered and future incoming audio.
  Future<void> resume() async {
    if (_disposed) return;
    _playbackEnabled = true;
    _lastError = null;
    if (_queue.isNotEmpty) {
      _setState(AiPlaybackState.buffering);
      await ensureInitialized(sampleRate: _sampleRate);
      await _pumpFeed();
    }
    // An empty queue between chunks is a buffer gap, never a teaching-turn
    // boundary. Keep the current playback state stable across gaps so the UI
    // does not emit a start/drain pair for every incoming chunk. Completion is
    // decided only by audio.done plus native buffer drainage.
  }

  /// Stops playback for the current (interrupted) response and clears only its
  /// buffered audio. Newer response audio (different response id) is preserved.
  Future<void> interrupt(
      {String? interruptedResponseId, bool keepNewer = true}) async {
    if (_disposed) return;
    _playbackEnabled = false;
    _responseDone = false;
    _lastEnqueuedSequence = -1;
    _chunksPlayed = 0;
    _feedingStartedForResponse = false;
    _lastSequenceByResponse.clear();

    if (keepNewer && interruptedResponseId != null) {
      _queue.removeWhere((c) => c.responseId == interruptedResponseId);
    } else if (keepNewer && _activeResponseId != null) {
      _queue.removeWhere((c) => c.responseId == _activeResponseId);
    } else {
      _queue.clear();
    }

    _activeResponseId = _queue.isNotEmpty ? _queue.last.responseId : null;
    _playbackLevel = 0.0;
    try {
      await _player.stop();
    } catch (_) {}
    _setState(AiPlaybackState.interrupted);
    // Re-enable so the next tutor response can play automatically.
    _playbackEnabled = true;
  }

  /// Hard reset (e.g. disconnect/end). Drops all buffered audio.
  Future<void> reset({AiPlaybackState endState = AiPlaybackState.idle}) async {
    if (_disposed) return;
    _playbackEnabled = false;
    _responseDone = false;
    _lastEnqueuedSequence = -1;
    _chunksPlayed = 0;
    _feedingStartedForResponse = false;
    _lastSequenceByResponse.clear();
    _queue.clear();
    _activeResponseId = null;
    _playbackLevel = 0.0;
    try {
      await _player.stop();
    } catch (_) {}
    _setState(endState);
  }

  void _onFeedCallback(int remainingFrames) {
    if (_disposed) return;
    // remainingFrames == 0 means native buffer drained.
    if (remainingFrames == 0) {
      if (_queue.isEmpty && _responseDone && _playbackEnabled) {
        _completeIfDrained();
        return;
      }
      if (_queue.isNotEmpty && _playbackEnabled) {
        _feedingStartedForResponse = _feedingStartedForResponse || _responseDone;
        unawaited(_pumpFeed());
        return;
      }
      return;
    }
    // Low-buffer event: top up if playing.
    if (_playbackEnabled) {
      unawaited(_pumpFeed());
    }
  }

  Future<void> _pumpFeed() async {
    if (_disposed || !_setup || _feedInFlight || !_playbackEnabled) return;
    if (_queue.isEmpty) {
      if (_responseDone) {
        // Wait for native drain via callback (remainingFrames==0).
      }
      return;
    }

    // Prebuffer before first feed to reduce startup underruns/crackling.
    if (!_feedingStartedForResponse && !_responseDone) {
      var bufferedSamples = 0;
      for (final c in _queue) {
        bufferedSamples += c.samples.length;
      }
      final minSamples = (_sampleRate * prebufferMs / 1000).round();
      if (bufferedSamples < minSamples) {
        return;
      }
    }

    _feedInFlight = true;
    try {
      // Merge queued chunks into a single feed to avoid underruns/crackling.
      final merged = _takeMergedChunks(maxSamples: _sampleRate); // up to ~1s
      if (merged == null || merged.isEmpty) return;
      _feedingStartedForResponse = true;
      await _player.feed(merged);
      if (_disposed) return;
      // Lip-sync source: level of audio just handed to the player.
      _playbackLevel = _rmsLevel(merged);
      _chunksPlayed++;
      if (_state != AiPlaybackState.playing && _playbackEnabled) {
        _setState(AiPlaybackState.playing);
      } else if (_state == AiPlaybackState.playing) {
        // State unchanged: still publish the new playback level (lip-sync).
        notifyListeners();
      }
      // Continue feeding while there is buffered audio and we're playing.
      if (_playbackEnabled && _queue.isNotEmpty) {
        unawaited(_pumpFeed());
      } else if (_playbackEnabled && _queue.isEmpty && _responseDone) {
        // completion will be signaled when native buffer drains (callback == 0)
      }
    } catch (e) {
      debugPrint('[AiAudioPlayback] feed failed: $e');
      _setError('Audio playback failed.');
    } finally {
      _feedInFlight = false;
    }
  }

  Int16List? _takeMergedChunks({required int maxSamples}) {
    if (_queue.isEmpty) return null;
    var total = 0;
    final taken = <_AudioChunk>[];
    while (_queue.isNotEmpty && total < maxSamples) {
      final next = _queue.first;
      if (taken.isNotEmpty && (total + next.samples.length) > maxSamples) {
        break;
      }
      taken.add(_queue.removeFirst());
      total += next.samples.length;
    }
    if (taken.isEmpty) return null;
    _activeResponseId ??= taken.first.responseId;
    if (taken.length == 1) return taken.first.samples;
    final out = Int16List(total);
    var offset = 0;
    for (final c in taken) {
      out.setRange(offset, offset + c.samples.length, c.samples);
      offset += c.samples.length;
    }
    return out;
  }

  /// Playback-only completion: the model turn is already finished
  /// (audio.done). This never drives teaching continuation or cancels a
  /// healthy response.
  void _completeIfDrained() {
    if (_disposed) return;
    if (_queue.isEmpty && _responseDone) {
      // This is the whole model response finishing, not a chunk boundary.
      debugPrint(
        '[AiAudioPlayback] response complete response=$_activeResponseId '
        'chunks=$_chunksPlayed',
      );
      _playbackEnabled = true; // ready for next tutor response
      _activeResponseId = null;
      _responseDone = false;
      _chunksPlayed = 0;
      _feedingStartedForResponse = false;
      _playbackLevel = 0.0;
      _setState(AiPlaybackState.completed);
    }
  }

  void _setError(String message) {
    _lastError = message;
    _playbackEnabled = false;
    _setState(AiPlaybackState.error);
  }

  void _setState(AiPlaybackState next) {
    if (_disposed || _state == next) return;
    _state = next;
    notifyListeners();
  }

  /// Normalized RMS level (0..1) of PCM16 samples being played.
  static double _rmsLevel(Int16List samples) {
    if (samples.isEmpty) return 0.0;
    var sumSquares = 0.0;
    for (final v in samples) {
      final n = v / 32768.0;
      sumSquares += n * n;
    }
    final rms = math.sqrt(sumSquares / samples.length);
    return (rms * 3.2).clamp(0.0, 1.0);
  }

  static Int16List _bytesToInt16Le(Uint8List bytes) {
    final length = bytes.lengthInBytes - (bytes.lengthInBytes % 2);
    if (length <= 0) return Int16List(0);
    final bd = bytes.buffer.asByteData(bytes.offsetInBytes, length);
    final out = Int16List(length ~/ 2);
    for (var i = 0, j = 0; i < length; i += 2, j++) {
      out[j] = bd.getInt16(i, Endian.little);
    }
    return out;
  }

  static int _normalizeSampleRate(int? rate) {
    const allowed = <int>{8000, 16000, 22050, 24000, 44100, 48000};
    final r = rate ?? 24000;
    if (allowed.contains(r)) return r;
    if (r >= 40000) return 48000;
    if (r >= 28000) return 44100;
    if (r >= 20000) return 24000;
    if (r >= 18000) return 22050;
    if (r >= 12000) return 16000;
    return 8000;
  }

  @override
  void dispose() {
    _disposed = true;
    _playbackEnabled = false;
    _queue.clear();
    if (_setup) {
      _player.setFeedCallback(null);
      unawaited(_player.release());
      _setup = false;
    }
    super.dispose();
  }
}
