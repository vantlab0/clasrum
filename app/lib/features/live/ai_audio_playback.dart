import 'dart:async';
import 'dart:collection';
import 'dart:convert';
import 'dart:math' as math;
import 'dart:typed_data';

import 'package:flutter/foundation.dart';

import 'ai_pcm_player.dart';
import 'playback_clock.dart';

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

/// One merged slice handed to the native player, with the exact sample
/// count attributed to each response (a slice can span a response tail and
/// the next response's head while the previous turn is still draining).
class _MergedFeed {
  const _MergedFeed({required this.samples, required this.byResponse});

  final Int16List samples;
  final Map<String, int> byResponse;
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
/// - A deeper jitter buffer keeps speech continuous on unstable networks:
///   feeding starts once ~600 ms of audio is queued (120 ms underran on every
///   mobile handover, 240 ms still crackled on slow links) and the native
///   buffer is topped up whenever it falls below 300 ms.
class AiAudioPlaybackController extends ChangeNotifier {
  AiAudioPlaybackController({
    this.defaultSampleRate = 24000,
    this.feedThresholdMs = 300,
    this.prebufferMs = 600,
    this.maxLeadMs = 2000,
  });

  final int defaultSampleRate;
  final int feedThresholdMs;

  /// Minimum buffered audio before first feed starts, to avoid startup underruns.
  final int prebufferMs;

  /// How far ahead of the playhead audio is kept scheduled once playback is
  /// running. Browsers ask us to top up from a plain timer on the UI thread:
  /// a busy board frame can delay that callback for hundreds of ms, so a
  /// 300 ms cushion starves (audible stop/start). Two seconds ride out a
  /// long frame; barge-in still cancels scheduled audio immediately.
  final int maxLeadMs;

  final AiPcmPlayer _player = AiPcmPlayer();

  /// Actual-playback progress (fed samples + native remaining reports +
  /// wall-clock extrapolation). Pure observer: it never gates feeding.
  final Stopwatch _clockStopwatch = Stopwatch()..start();
  late final PlaybackClock _playbackClock =
      PlaybackClock(nowMicros: () => _clockStopwatch.elapsedMicroseconds);

  /// Optional sink for playback-progress snapshots (board synchronization).
  /// Invoked on feed callbacks, feeds, and playback state changes. Never
  /// invoked after dispose. Emissions are deferred to a microtask and sent
  /// for EVERY response that still has audio queued or draining, so an
  /// earlier response keeps receiving playback updates after a newer
  /// response id becomes active, and board work never runs inline in the
  /// native feed callback.
  void Function(PlaybackSnapshot snapshot)? onPlaybackProgress;

  final Set<String> _responseDoneIds = <String>{};
  final Map<String, int> _knownTotals = <String, int>{};
  bool _emitScheduled = false;

  /// Current actual-playback snapshot for the active tutor response.
  PlaybackSnapshot playbackSnapshot() => _playbackClock.snapshotFor(
        _activeResponseId,
        isPaused: _userPaused || _state == AiPlaybackState.paused,
      );

  /// Snapshots for every response that still has queued/draining audio.
  List<PlaybackSnapshot> snapshotsForQueuedResponses() {
    final ids = <String>{};
    for (final chunk in _queue) {
      final rid = chunk.responseId;
      if (rid != null && rid.isNotEmpty) ids.add(rid);
    }
    final active = _activeResponseId;
    if (active != null && active.isNotEmpty) ids.add(active);
    ids.addAll(_responseDoneIds);
    if (ids.isEmpty) return <PlaybackSnapshot>[playbackSnapshot()];
    final paused = _userPaused || _state == AiPlaybackState.paused;
    return <PlaybackSnapshot>[
      for (final id in ids) _playbackClock.snapshotFor(id, isPaused: paused),
    ];
  }

  /// Whether `audio.done` was recorded for [responseId].
  bool debugIsDoneKnown(String responseId) =>
      _responseDoneIds.contains(responseId) ||
      _playbackClock.isDoneKnown(responseId);

  /// Records a server-manifest total for [responseId] without implying the
  /// audio has been received, fed, or heard.
  void noteManifestTotal(String responseId, int totalSamples) {
    if (_disposed || responseId.isEmpty || totalSamples < 0) return;
    _knownTotals[responseId] = totalSamples;
    _playbackClock.setTotal(responseId, totalSamples);
  }

  void _emitPlaybackProgress({String? forceResponseId}) {
    final callback = onPlaybackProgress;
    if (callback == null || _disposed) return;
    if (_emitScheduled && forceResponseId == null) return;
    _emitScheduled = true;
    scheduleMicrotask(() {
      _emitScheduled = false;
      final cb = onPlaybackProgress;
      if (cb == null || _disposed) return;
      if (forceResponseId != null && forceResponseId.isNotEmpty) {
        cb(_playbackClock.snapshotFor(
          forceResponseId,
          isPaused: _userPaused || _state == AiPlaybackState.paused,
        ));
        return;
      }
      for (final snap in snapshotsForQueuedResponses()) {
        cb(snap);
      }
    });
  }

  void _syncClockAdvancing() {
    // The playback clock may only advance while audio is actually
    // playing out of the native player — never while merely buffering
    // (fed slices still sitting in the player buffer are not yet heard,
    // so extrapolating them would reveal board content early).
    _playbackClock.setAdvancing(
      _playbackEnabled &&
          !_userPaused &&
          _feedingStartedForResponse &&
          _state == AiPlaybackState.playing,
    );
  }

  AiPlaybackState _state = AiPlaybackState.idle;
  AiPlaybackState get state => _state;

  int _sampleRate = 24000;
  int get sampleRate => _sampleRate;

  bool _setup = false;
  bool _disposed = false;
  bool _feedInFlight = false;
  bool _feedAgain = false;
  bool _playbackEnabled = true; // tutor audio plays by default
  /// Explicit pause() must hold queued audio; a later enqueue must not
  /// silently re-enable feeding (it used to defeat pause and drain queues).
  bool _userPaused = false;
  bool _responseDone = false;
  bool _feedingStartedForResponse = false;
  String? _activeResponseId;
  int _nextSequence = 0;
  int _lastEnqueuedSequence = -1;
  int _chunksPlayed = 0;

  /// True when the native player buffer is known drained (feed callback 0, or
  /// nothing fed yet). markDone() uses it to complete even when the native
  /// drain callback already fired before audio.done arrived.
  bool _nativeDrained = true;

  /// Last native remaining-frames estimate from the feed callback (+ fed
  /// slices). Pace feeding off it so lip-sync levels follow audio actually
  /// being played instead of the whole queued response fed ahead at once.
  int _lastRemainingFrames = 0;

  /// Response ids cancelled by interrupt(): late in-flight deltas for them
  /// are dropped instead of resurrecting cancelled tutor speech.
  final Set<String> _staleResponseIds = <String>{};

  final Queue<_AudioChunk> _queue = Queue<_AudioChunk>();

  /// Sequences are per tutor response: each response restarts at 0. Tracking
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
      'chunksPlayed=$_chunksPlayed stale=${_staleResponseIds.length} '
      'remaining=$_lastRemainingFrames drained=$_nativeDrained';

  /// Samples actually handed to the native player, per response. Used to
  /// decide whether an interrupt must stop the shared native player at all:
  /// stopping it destroys other responses' already-fed audio.
  final Map<String, int> _fedSamplesByResponse = <String, int>{};

  Future<void>? _initializing;

  /// Ensures the PCM output is configured for [sampleRate]. Reconfigures only
  /// when needed and safe (no buffered/active audio). Concurrent callers
  /// share one in-flight setup instead of racing multiple player setups.
  Future<void> ensureInitialized({int? sampleRate}) {
    final running = _initializing;
    if (running != null) return running;
    late final Future<void> future;
    future = _ensureInitialized(sampleRate: sampleRate).whenComplete(() {
      if (identical(_initializing, future)) _initializing = null;
    });
    _initializing = future;
    return future;
  }

  Future<void> _ensureInitialized({int? sampleRate}) async {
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
      _playbackClock.setSampleRate(_sampleRate);
      _lastError = null;
    } catch (e) {
      _setup = false;
      _setError('Audio playback could not be initialized.');
      debugPrint('[AiAudioPlayback] setup failed: $e');
    }
  }

  Future<void> _ensureAndPump(int? sampleRate) async {
    await ensureInitialized(sampleRate: sampleRate);
    if (_disposed) return;
    await _pumpFeed();
  }

  /// Enqueues an incoming `audio.delta` frame.
  Future<void> enqueueDelta({
    required String base64Pcm16,
    int? sampleRate,
    int? sequence,
    String? responseId,
  }) async {
    if (_disposed) return;
    if (responseId != null &&
        responseId.isNotEmpty &&
        _staleResponseIds.contains(responseId)) {
      // Late in-flight delta for a response the student barged in on.
      debugPrint(
        '[AiAudioPlayback] stale interrupted delta dropped response=$responseId',
      );
      return;
    }
    try {
      // Registration (active response, dedupe, queueing) is deliberately
      // synchronous, BEFORE any await: callers fire enqueues unawaited in
      // arrival order, and an await here let audio.done overtake chunks that
      // were still registering — losing done-credit and stuttering playback.
      // Player setup happens afterwards; queued audio is never dropped just
      // because setup is still in flight.
      // New response after completion/interruption: reset response tracking.
      if (_state == AiPlaybackState.completed ||
          _state == AiPlaybackState.interrupted ||
          _state == AiPlaybackState.error) {
        _responseDone = false;
      }
      // The model response lifecycle is separate from playback: a fresh
      // response id starts a fresh sequence space even if the native player is
      // still draining the previous turn's audio.
      if (responseId != null &&
          responseId.isNotEmpty &&
          responseId != _activeResponseId) {
        debugPrint(
            '[AiAudioPlayback] new response $responseId (previous=$_activeResponseId)');
        _activeResponseId = responseId;
        _playbackClock.noteActiveResponse(responseId);
        _lastEnqueuedSequence = -1;
        _chunksPlayed = 0;
        _responseDone = _responseDoneIds.contains(responseId);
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
      _playbackClock.noteEnqueued(
        responseId ?? _activeResponseId,
        samples.length,
      );

      // Tutor audio auto-plays, but never overrides an explicit pause().
      _playbackEnabled = !_userPaused;
      if (_state != AiPlaybackState.playing) {
        _setState(AiPlaybackState.buffering);
      }
      unawaited(_ensureAndPump(sampleRate));
    } catch (e) {
      debugPrint('[AiAudioPlayback] enqueueDelta failed: $e');
      // Malformed frame must not crash the classroom.
    }
  }

  /// Marks a response's audio as fully received (audio.done).
  ///
  /// Receipt is NOT proof the student heard it: this only records the
  /// known total. Board reveal stays gated on actual played samples.
  /// Completion additionally requires the native buffer to have drained.
  /// A done for an earlier response that is still queued is honoured
  /// per-response instead of being discarded as "stale".
  void markDone({String? responseId, int? totalSamples}) {
    if (_disposed) return;
    final rid = responseId ?? _activeResponseId;
    if (rid != null && rid.isNotEmpty) {
      _responseDoneIds.add(rid);
      final total = totalSamples ?? _knownTotals[rid];
      if (total != null) _knownTotals[rid] = total;
      _playbackClock.markDone(rid, totalSamples: total);
      if (rid == _activeResponseId) _responseDone = true;
    } else {
      _responseDone = true;
      _playbackClock.markDone(_activeResponseId, totalSamples: totalSamples);
    }
    _emitPlaybackProgress();
    if (_playbackEnabled &&
        _queue.isEmpty &&
        _nativeDrained &&
        _activeResponseId != null &&
        _responseDoneIds.contains(_activeResponseId)) {
      _completeIfDrained();
      return;
    }
    if (_playbackEnabled && rid == _activeResponseId) {
      unawaited(_pumpFeed());
    }
  }

  /// Pauses playback, preserving app-side buffered audio for resume.
  Future<void> pause() async {
    if (_disposed) return;
    _userPaused = true;
    _playbackEnabled = false;
    _playbackLevel = 0.0;
    _playbackClock.setAdvancing(false);
    if (_queue.isNotEmpty ||
        _state == AiPlaybackState.playing ||
        _state == AiPlaybackState.buffering) {
      _setState(AiPlaybackState.paused);
    } else {
      _setState(AiPlaybackState.paused);
    }
    _emitPlaybackProgress();
  }

  /// Resumes playback, enabling feed for buffered and future incoming audio.
  Future<void> resume() async {
    if (_disposed) return;
    _userPaused = false;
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
    _syncClockAdvancing();
    _emitPlaybackProgress();
  }

  /// Stops playback for the current (interrupted) response and clears only its
  /// buffered audio. Newer response audio (different response id) is preserved.
  Future<void> interrupt(
      {String? interruptedResponseId, bool keepNewer = true}) async {
    if (_disposed) return;
    // Remember the cancelled response so late in-flight deltas for it are
    // dropped on enqueue instead of re-queued after the flush.
    final staleId = interruptedResponseId ?? _activeResponseId;
    if (staleId != null && staleId.isNotEmpty) {
      _staleResponseIds.add(staleId);
      if (_staleResponseIds.length > 32) {
        _staleResponseIds.remove(_staleResponseIds.first);
      }
    }
    _userPaused = false;
    _playbackEnabled = false;
    _responseDone = false;
    _lastEnqueuedSequence = -1;
    _chunksPlayed = 0;
    _feedingStartedForResponse = false;
    _nativeDrained = true;
    _lastRemainingFrames = 0;
    _feedAgain = false;
    _lastSequenceByResponse.clear();

    if (keepNewer && interruptedResponseId != null) {
      _queue.removeWhere((c) => c.responseId == interruptedResponseId);
    } else if (keepNewer && _activeResponseId != null) {
      _queue.removeWhere((c) => c.responseId == _activeResponseId);
    } else {
      _queue.clear();
    }

    if (staleId != null && staleId.isNotEmpty) {
      _responseDoneIds.remove(staleId);
      _knownTotals.remove(staleId);
    }
    if (!keepNewer) {
      _responseDoneIds.clear();
      _knownTotals.clear();
    }
    _activeResponseId = _queue.isNotEmpty ? _queue.last.responseId : null;
    _playbackClock.interruptResponse(staleId);
    _playbackClock.noteActiveResponse(_activeResponseId);
    _playbackLevel = 0.0;
    // Only touch the shared native player if the interrupted response had
    // actually been fed to it. The server sends audio.truncated for audio
    // it buffered but never released; stopping the player for those destroys
    // neighbouring responses' already-fed audio (audible hole + click).
    final fedForStale =
        staleId == null ? 0 : (_fedSamplesByResponse.remove(staleId) ?? 0);
    if (fedForStale > 0) {
      try {
        await _player.stop();
      } catch (_) {}
    }
    _setState(AiPlaybackState.interrupted);
    // Re-enable so the next tutor response can play automatically.
    _playbackEnabled = true;
  }

  /// Hard reset (e.g. disconnect/end). Drops all buffered audio.
  Future<void> reset({AiPlaybackState endState = AiPlaybackState.idle}) async {
    if (_disposed) return;
    _userPaused = false;
    _playbackEnabled = false;
    _responseDone = false;
    _lastEnqueuedSequence = -1;
    _chunksPlayed = 0;
    _feedingStartedForResponse = false;
    _nativeDrained = true;
    _lastRemainingFrames = 0;
    _feedAgain = false;
    _staleResponseIds.clear();
    _lastSequenceByResponse.clear();
    _fedSamplesByResponse.clear();
    _responseDoneIds.clear();
    _knownTotals.clear();
    _queue.clear();
    _activeResponseId = null;
    _playbackClock.reset();
    _playbackLevel = 0.0;
    try {
      await _player.stop();
    } catch (_) {}
    _setState(endState);
  }

  int get _feedThresholdFrames =>
      (_sampleRate * feedThresholdMs / 1000).round().clamp(256, 48000);

  void _setPlaybackLevel(double level) {
    final v = level.clamp(0.0, 1.0);
    if ((_playbackLevel - v).abs() < 0.001) return;
    _playbackLevel = v;
    if (!_disposed) notifyListeners();
  }

  void _onFeedCallback(int remainingFrames) {
    if (_disposed) return;
    _playbackClock.noteRemainingFrames(remainingFrames);
    _emitPlaybackProgress();
    _lastRemainingFrames = remainingFrames;
    // remainingFrames == 0 means native buffer drained.
    if (remainingFrames == 0) {
      _nativeDrained = true;
      if (_queue.isEmpty && _responseDone && _playbackEnabled) {
        _completeIfDrained();
        return;
      }
      if (_queue.isNotEmpty && _playbackEnabled) {
        _feedingStartedForResponse =
            _feedingStartedForResponse || _responseDone;
        // Native buffer is silent right now until the next slice lands.
        _setPlaybackLevel(0.0);
        unawaited(_pumpFeed());
        return;
      }
      // Gap between chunks: mouth closes while the native buffer is empty.
      _setPlaybackLevel(0.0);
      return;
    }
    _nativeDrained = false;
    // Low-buffer event: top up if playing. This callback is the pace-maker
    // for lip-sync: each top-up feeds one slice whose RMS becomes the level
    // at roughly the moment it becomes audible.
    if (_playbackEnabled) {
      unawaited(_pumpFeed());
    }
  }

  Future<void> _pumpFeed() async {
    if (_disposed || !_setup || !_playbackEnabled) return;
    if (_feedInFlight) {
      // Coalesce lost wakeups (callback fired while a feed await was live).
      _feedAgain = true;
      return;
    }
    if (_queue.isEmpty) {
      if (_responseDone && _nativeDrained && _activeResponseId != null) {
        _completeIfDrained();
      }
      return;
    }

    // Prebuffer before first feed to reduce startup underruns/crackling.
    // Waived while the native player still holds audio (response boundary):
    // re-accumulating a full prebuffer there just opens a gap.
    if (!_feedingStartedForResponse &&
        !_responseDone &&
        _lastRemainingFrames == 0) {
      var bufferedSamples = 0;
      for (final c in _queue) {
        bufferedSamples += c.samples.length;
      }
      final minSamples = (_sampleRate * prebufferMs / 1000).round();
      if (bufferedSamples < minSamples) {
        return;
      }
    } else if (_feedingStartedForResponse &&
        _lastRemainingFrames > _feedThresholdFrames) {
      // Native buffer still holds enough audio; the feed callback (fired
      // when it falls below the threshold) will pace the next slice. This
      // keeps the avatar level tied to playback progress instead of feeding
      // a whole queued response ahead of the speaker.
      return;
    }

    _feedInFlight = true;
    try {
      // Feed one slice; further slices are pumped by the native feed callback
      // as the buffer drains. Keep a deep lead while playing: on web the
      // callback is a timer on the UI thread, so one long board frame can
      // otherwise exhaust a 300 ms cushion (audible stop/start). The first
      // feed still waits for the prebuffer gate above.
      final targetFrames = (_sampleRate * maxLeadMs / 1000).round();
      final sliceSamples = math.max(
        _feedThresholdFrames,
        targetFrames - _lastRemainingFrames,
      );
      final mergedFeed = _takeMergedChunks(maxSamples: sliceSamples);
      if (mergedFeed == null || mergedFeed.samples.isEmpty) return;
      final merged = mergedFeed.samples;
      _feedingStartedForResponse = true;
      // The slice has left the app queue: the native buffer must not read as
      // "drained" while this feed is still in flight, or completion can fire
      // mid-slice and later chunks lose their audio.done credit.
      _nativeDrained = false;
      mergedFeed.byResponse.forEach((rid, count) {
        _fedSamplesByResponse[rid] = (_fedSamplesByResponse[rid] ?? 0) + count;
      });
      await _player.feed(merged);
      if (_disposed) return;
      _playbackClock.noteFed(mergedFeed.byResponse);
      _emitPlaybackProgress();
      _playbackClock.pruneFinished(<String>{
        for (final c in _queue)
          if (c.responseId != null && c.responseId!.isNotEmpty) c.responseId!,
        if (_activeResponseId != null) _activeResponseId!,
      });
      _nativeDrained = false;
      _lastRemainingFrames += merged.length;
      // Lip-sync source: level of audio just handed to the player.
      _setPlaybackLevel(_rmsLevel(merged));
      _chunksPlayed++;
      if (_state != AiPlaybackState.playing && _playbackEnabled) {
        _setState(AiPlaybackState.playing);
      }
      // Completion happens via the drained callback (remainingFrames == 0)
      // or markDone() when the native buffer is already drained.
    } catch (e) {
      debugPrint('[AiAudioPlayback] feed failed: $e');
      _setError('Audio playback failed.');
    } finally {
      _feedInFlight = false;
      if (_feedAgain && !_disposed && _playbackEnabled && _queue.isNotEmpty) {
        _feedAgain = false;
        unawaited(_pumpFeed());
      }
    }
  }

  _MergedFeed? _takeMergedChunks({required int maxSamples}) {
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
    final byResponse = <String, int>{};
    for (final c in taken) {
      final rid = c.responseId ?? _activeResponseId ?? '';
      if (rid.isNotEmpty) {
        byResponse[rid] = (byResponse[rid] ?? 0) + c.samples.length;
      }
    }
    if (taken.length == 1) {
      return _MergedFeed(samples: taken.first.samples, byResponse: byResponse);
    }
    final out = Int16List(total);
    var offset = 0;
    String? previousResponse;
    // A merged slice can cross a response boundary (previous turn still
    // draining). The two PCM streams are not phase-continuous, so a short
    // fade on both sides of the junction removes the click without touching
    // continuous audio inside one response.
    final fade = math.max(1, (_sampleRate * 0.005).round());
    for (final c in taken) {
      out.setRange(offset, offset + c.samples.length, c.samples);
      final boundary = offset;
      offset += c.samples.length;
      final responseId = c.responseId;
      if (previousResponse != null &&
          responseId != null &&
          responseId != previousResponse) {
        _fadeBoundary(out, boundary, fade);
      }
      previousResponse = responseId ?? previousResponse;
    }
    return _MergedFeed(samples: out, byResponse: byResponse);
  }

  /// Short linear fade-out before [boundary] and fade-in after it.
  static void _fadeBoundary(Int16List samples, int boundary, int fade) {
    final before = math.min(fade, boundary);
    final after = math.min(fade, samples.length - boundary);
    for (var i = 0; i < before; i++) {
      final gain = (before - i) / (before + 1);
      final index = boundary - before + i;
      samples[index] = (samples[index] * gain).round();
    }
    for (var i = 0; i < after; i++) {
      final gain = (i + 1) / (after + 1);
      final index = boundary + i;
      samples[index] = (samples[index] * gain).round();
    }
  }

  /// Playback-only completion: the model turn is already finished
  /// (audio.done). This never drives teaching continuation or cancels a
  /// healthy response.
  void _completeIfDrained() {
    if (_disposed) return;
    // A feed in flight has already dequeued its slice; completing now would
    // lose this response's done-credit when the slice lands.
    if (_feedInFlight) return;
    if (_queue.isEmpty && _responseDone && _activeResponseId != null) {
      // This is the whole model response finishing, not a chunk boundary.
      debugPrint(
        '[AiAudioPlayback] response complete response=$_activeResponseId '
        'chunks=$_chunksPlayed',
      );
      _playbackEnabled = true; // ready for next tutor response
      final completingResponseId = _activeResponseId;
      _playbackClock.markDone(
        completingResponseId,
        totalSamples: completingResponseId == null
            ? null
            : _knownTotals[completingResponseId],
      );
      _playbackClock.noteRemainingFrames(0);
      if (completingResponseId != null && completingResponseId.isNotEmpty) {
        _responseDoneIds.remove(completingResponseId);
        _knownTotals.remove(completingResponseId);
        _fedSamplesByResponse.remove(completingResponseId);
        _emitPlaybackProgress(forceResponseId: completingResponseId);
      }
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
    _syncClockAdvancing();
    _emitPlaybackProgress();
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
    onPlaybackProgress = null;
    _playbackEnabled = false;
    _responseDoneIds.clear();
    _knownTotals.clear();
    _queue.clear();
    if (_setup) {
      _player.setFeedCallback(null);
      unawaited(_player.release());
      _setup = false;
    }
    super.dispose();
  }
}
