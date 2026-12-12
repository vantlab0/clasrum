/// Pure actual-playback progress clock for tutor audio.
///
/// The native players expose no playback-position API:
/// * IO (`flutter_pcm_sound`) only reports *remaining frames* in its feed
///   callback, and only once the native buffer falls below the feed
///   threshold.
/// * Web (Web Audio) can report remaining time from `AudioContext` time.
///
/// This clock therefore reconstructs "how many samples have actually been
/// played" from the three signals that do exist:
/// 1. samples handed to the player (fed),
/// 2. native remaining-frames reports (authoritative corrections), and
/// 3. wall-clock advance while playing (extrapolation between reports,
///    frozen while paused, clamped to what has been fed so an underrun can
///    never report progress past audible audio).
///
/// Accuracy: web ~one monitor tick (60 ms); IO ~one feed slice (300 ms).
/// That is phrase-level accuracy, which is what board synchronization needs.
/// This class is pure Dart (injectable clock) so it is unit-testable without
/// any platform player.
library;

/// Immutable snapshot of actual playback progress for one tutor response.
class PlaybackSnapshot {
  const PlaybackSnapshot({
    required this.responseId,
    required this.playedSamples,
    required this.fedSamples,
    required this.enqueuedSamples,
    required this.totalSamples,
    required this.sampleRate,
    required this.isPlaying,
    required this.isPaused,
    required this.isDone,
    this.nativeDrained = false,
  });

  final String? responseId;

  /// Samples actually played (estimated from native reports + clock).
  final int playedSamples;

  /// Samples handed to the native player.
  final int fedSamples;

  /// Samples received from the network.
  final int enqueuedSamples;

  /// Total samples for the response once `audio.done` is known, else null.
  final int? totalSamples;

  final int sampleRate;
  final bool isPlaying;
  final bool isPaused;

  /// True once the response total is known and fully played.
  final bool isDone;

  /// The native player has reported an empty buffer. Unlike [isDone] (which
  /// can be true from an extrapolated playhead) this is direct playback
  /// evidence, used to release the final queued board event.
  final bool nativeDrained;

  double get playedFraction {
    final total = totalSamples;
    if (total == null || total <= 0) return 0;
    return (playedSamples / total).clamp(0.0, 1.0);
  }

  static const PlaybackSnapshot empty = PlaybackSnapshot(
    responseId: null,
    playedSamples: 0,
    fedSamples: 0,
    enqueuedSamples: 0,
    totalSamples: null,
    sampleRate: 24000,
    isPlaying: false,
    isPaused: false,
    isDone: false,
    nativeDrained: true,
  );
}

/// Tracks actual playback position across tutor responses on ONE stream.
///
/// Responses play sequentially through a single native player, so the clock
/// keeps one global played/fed timeline and per-response windows into it
/// (a response's played count is the global played count minus the global
/// fed count recorded before its first fed slice).
class PlaybackClock {
  PlaybackClock({
    required int Function() nowMicros,
    this.sampleRate = 24000,
  }) : _nowMicros = nowMicros;

  final int Function() _nowMicros;
  int sampleRate;

  final Map<String, int> _enqueued = <String, int>{};
  final Map<String, int> _fed = <String, int>{};
  final Map<String, int> _total = <String, int>{};
  final Map<String, int> _startFedOffset = <String, int>{};
  final Set<String> _doneResponses = <String>{};

  int _fedTotal = 0;
  int _playedTotal = 0;
  int _baseMicros = -1; // -1 = unset (0 is a valid timestamp)
  bool _advancing = false;
  bool _drained = true;
  String? _activeResponseId;

  String? get activeResponseId => _activeResponseId;

  void setSampleRate(int rate) {
    if (rate > 0) sampleRate = rate;
  }

  void noteActiveResponse(String? responseId) {
    _activeResponseId = responseId;
  }

  /// A network audio frame arrived (not yet audible).
  void noteEnqueued(String? responseId, int samples) {
    if (responseId == null || responseId.isEmpty || samples <= 0) return;
    _enqueued[responseId] = (_enqueued[responseId] ?? 0) + samples;
    _activeResponseId ??= responseId;
  }

  /// Slices were handed to the native player, in playback order.
  void noteFed(Map<String, int> samplesByResponse) {
    // If extrapolation had already caught up with everything fed so far,
    // the player was starved (underrun): materialize and rebase so the new
    // slice advances from *now*, not from the pre-starvation base.
    final starvedPlayed = _playedTotalNow();
    final wasStarved = _advancing && _fedTotal > 0 && starvedPlayed >= _fedTotal;
    var resumedFromDrain = false;
    for (final entry in samplesByResponse.entries) {
      final id = entry.key;
      final count = entry.value;
      if (id.isEmpty || count <= 0) continue;
      _startFedOffset.putIfAbsent(id, () => _fedTotal);
      _fed[id] = (_fed[id] ?? 0) + count;
      _fedTotal += count;
      _activeResponseId ??= id;
    }
    if (_drained && _fedTotal > 0) {
      // Newly fed audio after an underrun/drain: resume extrapolation from
      // the current played position instead of jumping.
      _drained = false;
      resumedFromDrain = true;
    }
    if (wasStarved) {
      _playedTotal = starvedPlayed;
      _baseMicros = _nowMicros();
    } else if (resumedFromDrain && _advancing) {
      _baseMicros = _nowMicros();
    }
  }

  /// Native player reported its remaining buffered frames.
  void noteRemainingFrames(int remainingFrames) {
    if (remainingFrames < 0) return;
    final nativePlayed = (_fedTotal - remainingFrames).clamp(0, _fedTotal);
    _playedTotal = nativePlayed;
    _baseMicros = _nowMicros();
    _drained = remainingFrames == 0;
  }

  /// Playback started/stopped advancing (playing vs paused/idle/drained).
  void setAdvancing(bool advancing) {
    if (advancing == _advancing) return;
    _playedTotal = _playedTotalNow();
    _advancing = advancing;
    _baseMicros = _nowMicros();
  }

  /// `audio.done` for a response: its total sample count is now known.
  /// [totalSamples] (e.g. from the server manifest) wins over the
  /// enqueue/fed counts, which may lag behind network arrival.
  void markDone(String? responseId, {int? totalSamples}) {
    if (responseId == null || responseId.isEmpty) return;
    _total[responseId] =
        totalSamples ?? _enqueued[responseId] ?? _fed[responseId] ?? 0;
    _doneResponses.add(responseId);
  }

  /// Records a known response total (manifest) without implying the audio
  /// has been received, fed, or heard.
  void setTotal(String? responseId, int totalSamples) {
    if (responseId == null || responseId.isEmpty || totalSamples < 0) return;
    _total.putIfAbsent(responseId, () => totalSamples);
  }

  /// Whether `audio.done` (or an equivalent total) was recorded.
  bool isDoneKnown(String? responseId) =>
      responseId != null && _doneResponses.contains(responseId);

  /// Frees per-response windows that have fully played and are not in
  /// [keep]. Lifecycle-aware: a response whose fed audio has not drained
  /// yet is never pruned, so consecutive responses keep their clocks.
  void pruneFinished(Set<String> keep) {
    if (_enqueued.isEmpty && _fed.isEmpty && _total.isEmpty) return;
    final playedNow = _playedTotalNow();
    final ids = <String>{
      ..._enqueued.keys,
      ..._fed.keys,
      ..._total.keys,
    };
    for (final id in ids) {
      if (keep.contains(id)) continue;
      final fed = _fed[id] ?? 0;
      final start = _startFedOffset[id] ?? _fedTotal;
      var played = playedNow - start;
      if (played < 0) played = 0;
      if (played > fed) played = fed;
      final total = _total[id];
      final finished = fed == 0 ||
          played >= fed ||
          (total != null && total > 0 && played >= total);
      if (!finished) continue;
      _enqueued.remove(id);
      _fed.remove(id);
      _total.remove(id);
      _startFedOffset.remove(id);
      _doneResponses.remove(id);
    }
  }

  /// An interrupted response will never play its remaining fed samples:
  /// skip its tail in the global timeline and forget its window.
  void interruptResponse(String? responseId) {
    _playedTotal = _fedTotal;
    _baseMicros = _nowMicros();
    _drained = true;
    _advancing = false;
    if (responseId != null && responseId.isNotEmpty) {
      _enqueued.remove(responseId);
      _fed.remove(responseId);
      _total.remove(responseId);
      _startFedOffset.remove(responseId);
      _doneResponses.remove(responseId);
      if (_activeResponseId == responseId) _activeResponseId = null;
    }
  }

  void reset() {
    _enqueued.clear();
    _fed.clear();
    _total.clear();
    _startFedOffset.clear();
    _doneResponses.clear();
    _fedTotal = 0;
    _playedTotal = 0;
    _baseMicros = -1;
    _advancing = false;
    _drained = true;
    _activeResponseId = null;
  }

  int _playedTotalNow() {
    var played = _playedTotal;
    if (_advancing && !_drained && _baseMicros >= 0 && sampleRate > 0) {
      final elapsed = _nowMicros() - _baseMicros;
      if (elapsed > 0) {
        played += (elapsed * sampleRate) ~/ 1000000;
      }
    }
    if (played > _fedTotal) played = _fedTotal;
    if (played < 0) played = 0;
    return played;
  }

  /// Snapshot for [responseId] (defaults to the active response).
  PlaybackSnapshot snapshotFor(
    String? responseId, {
    required bool isPaused,
  }) {
    final rid = responseId ?? _activeResponseId;
    if (rid == null || rid.isEmpty) {
      return PlaybackSnapshot(
        responseId: null,
        playedSamples: 0,
        fedSamples: 0,
        enqueuedSamples: 0,
        totalSamples: null,
        sampleRate: sampleRate,
        isPlaying: false,
        isPaused: isPaused,
        isDone: false,
      );
    }
    final fed = _fed[rid] ?? 0;
    final start = _startFedOffset[rid] ?? _fedTotal;
    var played = _playedTotalNow() - start;
    if (played < 0) played = 0;
    if (played > fed) played = fed;
    final total = _total[rid];
    final isDone = total != null && (total == 0 || played >= total);
    final nativeDrained =
        _drained && fed > 0 && played >= fed && (total == null || played >= total || _doneResponses.contains(rid));
    return PlaybackSnapshot(
      responseId: rid,
      playedSamples: played,
      fedSamples: fed,
      enqueuedSamples: _enqueued[rid] ?? 0,
      totalSamples: total,
      sampleRate: sampleRate,
      isPlaying: _advancing && !isDone,
      isPaused: isPaused,
      isDone: isDone,
      nativeDrained: nativeDrained,
    );
  }
}
