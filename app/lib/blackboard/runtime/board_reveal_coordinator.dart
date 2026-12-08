import '../model/board_event.dart';

/// Sink that hands a releasable board event to the blackboard controller.
typedef BoardRevealSink = void Function(BoardEvent event);

/// Sink that advances the controller past dropped (cancelled) sequences.
typedef BoardSequenceSkipSink = void Function(int sequence);

/// Actual-playback progress for one tutor response, as consumed by the
/// reveal coordinator. Mapped from `PlaybackSnapshot` by the live screen so
/// this runtime layer does not depend on the audio feature.
class BoardPlaybackProgress {
  const BoardPlaybackProgress({
    required this.responseId,
    required this.playedSamples,
    required this.fedSamples,
    this.enqueuedSamples = 0,
    this.totalSamples,
    this.sampleRate = 24000,
    this.isPlaying = false,
    this.isPaused = false,
  });

  final String? responseId;
  final int playedSamples;
  final int fedSamples;
  final int enqueuedSamples;

  /// Response total once `audio.done`/manifest is known, else null.
  final int? totalSamples;
  final int sampleRate;
  final bool isPlaying;
  final bool isPaused;

  bool get isDone =>
      totalSamples != null &&
      totalSamples! > 0 &&
      playedSamples >= totalSamples!;
}

class _PendingEvent {
  _PendingEvent({
    required this.event,
    required this.passthrough,
    required this.ordinal,
  }) : responseId = event.syncResponseId;

  final BoardEvent event;
  final bool passthrough;

  /// Per-response arrival ordinal (0-based) for sequential fallback.
  final int ordinal;

  /// Owning (speaking) response. Mutable: board events are produced by
  /// silent tool-only responses, while the manifest arrives under the
  /// continuation response that actually speaks them — the coordinator
  /// re-associates the event to the manifest's response on receipt.
  String? responseId;
  bool cancelled = false;
}

class _ResponseState {
  /// Normalized tutor transcript words accumulated from deltas; replaced by
  /// the final transcript when the done event arrives.
  List<String> transcriptWords = <String>[];
  bool transcriptDone = false;
  bool manifestSeen = false;
  bool audioDone = false;
  bool cancelled = false;

  /// True once this response's audio has fully played (or it provably never
  /// will: superseded by a newer response without completing).
  bool playbackCompleted = false;

  int? totalSamples;
  int manifestTotalWords = 0;
  int manifestEventCount = 0;

  /// Reveal samples from the server `board.sync` manifest, by event id.
  /// A present key with a null value means "no audio-based offset".
  final Map<String, int?> manifestRevealSample = <String, int?>{};

  int nextOrdinal = 0;

  // Latest playback progress for this response.
  bool progressSeen = false;
  int playedSamples = 0;
  int fedSamples = 0;
  int receivedMicros = 0;
  bool playing = false;
}

/// Speech-synchronized blackboard reveal coordinator (phrase-level).
///
/// Board events that carry speech-sync metadata (`sync.response_id` +
/// `anchor_phrase`) are **held** when they arrive from the network and are
/// released to [BoardRevealSink] only when the corresponding spoken phrase
/// is actually reached in audio playback:
///
/// * If the server manifest (`board.sync`) supplied a reveal sample, the
///   event releases when `playedSamples >= revealSample`.
/// * Otherwise the anchor phrase is located in the accumulated tutor
///   transcript for that response and mapped proportionally over the
///   response's total samples (`anchorWord/totalWords * totalSamples`).
/// * If the anchor never resolves (missing transcript), the event falls
///   back to a proportional sequential position across the response audio.
/// * If a response completes playback (or has no audio), its remaining
///   held events flush in order. If a response is cancelled/interrupted,
///   its held events are dropped and the board sequence watermark is
///   advanced via [BoardSequenceSkipSink] so the stream never gaps.
///
/// Events without sync metadata (snapshot replay, backfill, system events)
/// pass through immediately, preserving existing behaviour. Release order
/// is strict board-sequence order; the existing chalk animation scheduler
/// then paces the visual reveal inside each released event.
///
/// Accuracy is phrase-level, not word-level: Qwen exposes transcript
/// deltas/done and sequenced audio but no word timestamps, and native
/// players expose remaining-frames rather than an exact playhead.
class BoardRevealCoordinator {
  BoardRevealCoordinator({
    required BoardRevealSink onRelease,
    required BoardSequenceSkipSink onSkipSequences,
    this.enabled = true,
    int Function()? nowMicros,
  })  : _onRelease = onRelease,
        _onSkipSequences = onSkipSequences,
        _nowMicros = nowMicros ?? _defaultNowMicros;

  static int _defaultNowMicros() => _stopwatch.elapsedMicroseconds;
  static final Stopwatch _stopwatch = Stopwatch()..start();

  final BoardRevealSink _onRelease;
  final BoardSequenceSkipSink _onSkipSequences;

  /// Master switch: when false every event passes through immediately
  /// (pre-sync behaviour, useful for debugging/rollback).
  final bool enabled;

  final int Function() _nowMicros;

  final List<_PendingEvent> _pending = <_PendingEvent>[];
  final Set<String> _seenEventIds = <String>{};
  final Map<String, _ResponseState> _responses = <String, _ResponseState>{};
  final Set<int> _droppedSequences = <int>{};

  /// Manifest reveal offsets by event id, across responses (the speaking
  /// response that owns the manifest may differ from the silent tool
  /// response that produced the event).
  final Map<String, int?> _manifestRevealByEventId = <String, int?>{};
  final Map<String, String> _manifestOwnerByEventId = <String, String>{};

  /// Highest board sequence contiguously released or skipped.
  int? _through;
  String? _progressResponseId;
  int _sampleRate = 24000;
  bool _disposed = false;

  int get pendingCount => _pending.length;
  List<int> get pendingSequences =>
      List<int>.unmodifiable(_pending.map((p) => p.event.sequence));
  bool get isDisposed => _disposed;

  _ResponseState _stateFor(String responseId) =>
      _responses.putIfAbsent(responseId, _ResponseState.new);

  // ------------------------------------------------------------------------
  // Intake
  // ------------------------------------------------------------------------

  /// Offers one live board event. Held events release via the sink later;
  /// immediate events may release synchronously.
  void enqueue(BoardEvent event) {
    if (_disposed) return;
    if (_seenEventIds.contains(event.eventId)) return;
    _seenEventIds.add(event.eventId);
    _through ??= event.sequence - 1;
    if (event.sequence <= _through!) return;

    // A manifest may already have re-associated this event to the speaking
    // response (late arrival after the manifest): prefer its owner.
    final responseId =
        _manifestOwnerByEventId[event.eventId] ?? event.syncResponseId;
    final passthrough = !enabled ||
        responseId == null ||
        responseId.isEmpty ||
        _isManagementEvent(event);
    var ordinal = 0;
    _ResponseState? state;
    if (!passthrough) {
      state = _stateFor(responseId);
      ordinal = state.nextOrdinal++;
    }
    final item = _PendingEvent(
      event: event,
      passthrough: passthrough,
      ordinal: ordinal,
    );
    final producingState =
        event.syncResponseId == null ? null : _responses[event.syncResponseId];
    if ((state != null && state.cancelled) ||
        (producingState != null && producingState.cancelled)) {
      item.cancelled = true;
    }
    _insertPending(item);
    _pump();
  }

  /// Offers replay/backfill events (history): released immediately in
  /// sequence order, flushing any held older events first so ordering and
  /// the sequence watermark stay truthful.
  void enqueueBackfill(Iterable<BoardEvent> events) {
    if (_disposed) return;
    final sorted = events.toList(growable: false)
      ..sort((a, b) => a.sequence.compareTo(b.sequence));
    for (final event in sorted) {
      _through ??= event.sequence - 1;
      _flushPendingBelow(event.sequence);
      if (_seenEventIds.contains(event.eventId) &&
          !_pending.any((p) => p.event.eventId == event.eventId)) {
        continue; // already released/skipped duplicate
      }
      _seenEventIds.add(event.eventId);
      if (event.sequence <= _through!) continue;
      _pending.removeWhere((p) => p.event.eventId == event.eventId);
      _onRelease(event);
      _advanceThrough(event.sequence);
    }
    _pump();
  }

  /// Snapshot restore: everything up to [lastSequence] is already applied
  /// by the snapshot, so held events at or below it are forgotten.
  void resetForSnapshot(int lastSequence) {
    if (_disposed) return;
    _through = lastSequence;
    _pending.removeWhere((p) => p.event.sequence <= lastSequence);
    _droppedSequences.removeWhere((s) => s <= lastSequence);
    _pump();
  }

  // ------------------------------------------------------------------------
  // Correlation inputs
  // ------------------------------------------------------------------------

  /// Tutor transcript progression for [responseId]. Deltas append;
  /// a final transcript replaces (it is the full spoken text).
  void onTranscript({
    required String? responseId,
    required String text,
    required bool isFinal,
  }) {
    if (_disposed || responseId == null || responseId.isEmpty) return;
    if (text.trim().isEmpty) return;
    final state = _stateFor(responseId);
    final words = normalizeWords(text);
    if (isFinal) {
      state.transcriptWords = words;
      state.transcriptDone = true;
    } else {
      state.transcriptWords = <String>[...state.transcriptWords, ...words];
    }
    _pump();
  }

  /// Server `board.sync` manifest for one response.
  void onManifest(Map<String, dynamic> payload) {
    if (_disposed || !enabled) return;
    final responseId = payload['response_id']?.toString();
    if (responseId == null || responseId.isEmpty) return;
    final state = _stateFor(responseId);
    state.manifestSeen = true;
    final totalSamples = _asInt(payload['total_samples']);
    if (totalSamples != null) state.totalSamples = totalSamples;
    final totalWords = _asInt(payload['total_words']);
    if (totalWords != null) state.manifestTotalWords = totalWords;
    final events = payload['events'];
    if (events is List) {
      for (final entry in events) {
        if (entry is! Map) continue;
        final eventId = entry['event_id']?.toString();
        if (eventId == null || eventId.isEmpty) continue;
        final revealSample = _asInt(entry['reveal_sample']);
        state.manifestRevealSample[eventId] = revealSample;
        _manifestRevealByEventId[eventId] = revealSample;
        _manifestOwnerByEventId[eventId] = responseId;
        // Re-associate held events produced by the silent tool response to
        // this speaking response, whose playback governs their reveal.
        for (final item in _pending) {
          if (item.event.eventId == eventId) item.responseId = responseId;
        }
      }
      if (events.length > state.manifestEventCount) {
        state.manifestEventCount = events.length;
      }
    }
    _pump();
  }

  /// All audio for the response has been received by the client.
  void onAudioDone(String? responseId) {
    if (_disposed || responseId == null || responseId.isEmpty) return;
    final state = _stateFor(responseId);
    state.audioDone = true;
    state.totalSamples ??= state.fedSamples > 0
        ? null // fed < total while more may still arrive; progress decides
        : 0;
    if ((state.totalSamples ?? 0) == 0 && state.audioDone) {
      // A response with no audio at all: nothing will ever play, so its
      // board content is history as soon as the response completes.
      state.playbackCompleted = true;
    }
    _pump();
  }

  /// Actual playback progress (played/fed samples from the audio clock).
  void onPlaybackProgress(BoardPlaybackProgress progress) {
    if (_disposed) return;
    if (progress.sampleRate > 0) _sampleRate = progress.sampleRate;
    final responseId = progress.responseId;
    if (responseId == null || responseId.isEmpty) return;

    // Safety net for tool-only (zero-audio) manifests from a backend that
    // did not defer them to the speaking continuation: once a different
    // response is playing, such states will never sound under their own id,
    // so flush them as history instead of wedging the queue head.
    for (final entry in _responses.entries) {
      if (entry.key == responseId || entry.value.cancelled) continue;
      if (entry.value.manifestSeen && (entry.value.totalSamples ?? 1) == 0) {
        entry.value.playbackCompleted = true;
      }
    }

    // A newer response owning the player means the previous response will
    // never play again. If it was not cancelled, flush it as history
    // instead of wedging the head of the queue forever (e.g. a silently
    // discarded gate that never produced audio).
    final previousId = _progressResponseId;
    if (previousId != null && previousId != responseId) {
      final previous = _responses[previousId];
      if (previous != null && !previous.cancelled) {
        previous.playbackCompleted = true;
      }
    }
    _progressResponseId = responseId;

    final state = _stateFor(responseId);
    state.progressSeen = true;
    state.playedSamples = progress.playedSamples;
    state.fedSamples = progress.fedSamples;
    state.playing = progress.isPlaying && !progress.isPaused;
    state.receivedMicros = _nowMicros();
    if (progress.totalSamples != null) {
      state.totalSamples = progress.totalSamples;
    }
    if (progress.isDone ||
        progress.isPaused == false &&
            state.totalSamples != null &&
            state.totalSamples! > 0 &&
            progress.playedSamples >= state.totalSamples!) {
      state.playbackCompleted = true;
    }
    _pump();
  }

  // ------------------------------------------------------------------------
  // Cancellation / lifecycle
  // ------------------------------------------------------------------------

  /// Drops every held event of [responseId] (barge-in, response.cancelled,
  /// audio.truncated). Already-released content is untouched.
  void cancelResponse(String? responseId) {
    if (_disposed || responseId == null || responseId.isEmpty) return;
    final state = _responses[responseId];
    if (state != null) state.cancelled = true;
    for (final item in _pending) {
      // Match both the current (possibly re-associated speaking) owner and
      // the producing tool response recorded on the event itself.
      if (item.responseId == responseId ||
          item.event.syncResponseId == responseId) {
        item.cancelled = true;
      }
    }
    _pump();
  }

  /// Drops ALL held events (session interrupted / disconnect).
  void cancelAllPending() {
    if (_disposed) return;
    for (final state in _responses.values) {
      state.cancelled = true;
    }
    for (final item in _pending) {
      item.cancelled = true;
    }
    _pump();
  }

  void dispose() {
    _disposed = true;
    _pending.clear();
    _responses.clear();
    _seenEventIds.clear();
    _droppedSequences.clear();
  }

  // ------------------------------------------------------------------------
  // Release engine
  // ------------------------------------------------------------------------

  bool _isManagementEvent(BoardEvent event) =>
      event.kind == BoardEventType.clear ||
      event.kind == BoardEventType.erase ||
      event.kind == BoardEventType.eraseElement ||
      event.kind == BoardEventType.viewportFocus;

  void _insertPending(_PendingEvent item) {
    final sequence = item.event.sequence;
    var index = _pending.length;
    while (index > 0 && _pending[index - 1].event.sequence > sequence) {
      index--;
    }
    _pending.insert(index, item);
  }

  void _pump() {
    if (_disposed) return;
    while (_pending.isNotEmpty) {
      final head = _pending.first;
      if (head.cancelled) {
        _pending.removeAt(0);
        _dropSequence(head.event.sequence);
        continue;
      }
      if (!_isReleasable(head)) return;
      _pending.removeAt(0);
      _onRelease(head.event);
      _advanceThrough(head.event.sequence);
    }
  }

  void _flushPendingBelow(int sequence) {
    while (_pending.isNotEmpty && _pending.first.event.sequence < sequence) {
      final head = _pending.removeAt(0);
      if (head.cancelled) {
        _dropSequence(head.event.sequence);
        continue;
      }
      _onRelease(head.event);
      _advanceThrough(head.event.sequence);
    }
  }

  bool _isReleasable(_PendingEvent item) {
    if (!enabled || item.passthrough) return true;
    final responseId = item.responseId;
    if (responseId == null) return true;
    final state = _responses[responseId];
    if (state == null || state.cancelled) return item.cancelled;
    if (state.playbackCompleted) return true;

    final revealSample = _revealSampleFor(item, state);
    if (revealSample != null) {
      final played = _playedSamplesFor(state);
      return played != null && played >= revealSample;
    }
    // No computable offset yet. A no-audio response completes via
    // onAudioDone; anything else must wait for transcript/manifest/
    // playback totals rather than dumping early.
    return false;
  }

  int? _revealSampleFor(_PendingEvent item, _ResponseState state) {
    final eventId = item.event.eventId;
    if (_manifestRevealByEventId.containsKey(eventId)) {
      // Speaking-response manifest wins regardless of producing response.
      // A null value (no-audio response) defers to completion flushing,
      // unless the manifest totals show audio existed for this response.
      final fromManifest = _manifestRevealByEventId[eventId];
      if (fromManifest != null) return fromManifest;
      if ((state.totalSamples ?? 0) > 0) {
        // fall through to local resolution against the speaking response
      } else {
        return null;
      }
    } else if (state.manifestRevealSample.containsKey(eventId)) {
      final fromManifest = state.manifestRevealSample[eventId];
      if (fromManifest != null) return fromManifest;
      // Null manifest offset (no-audio response): completion flush governs.
      return null;
    }

    final totalSamples = state.totalSamples;
    if (totalSamples == null || totalSamples <= 0) return null;

    final anchorIndex =
        findPhraseWordIndex(state.transcriptWords, item.event.syncAnchorPhrase);
    if (anchorIndex != null) {
      final totalWords = state.transcriptWords.length > state.manifestTotalWords
          ? state.transcriptWords.length
          : state.manifestTotalWords;
      if (totalWords > 0) {
        return (anchorIndex / totalWords * totalSamples).round();
      }
    }

    // Anchor unresolved. Only fall back once the transcript picture is
    // settled (final transcript, manifest, or audio fully received);
    // before that the anchor may still resolve and early sequential
    // placement would be a guess.
    if (!state.transcriptDone && !state.manifestSeen && !state.audioDone) {
      return null;
    }
    final count = state.manifestEventCount > state.nextOrdinal
        ? state.manifestEventCount
        : state.nextOrdinal;
    if (count <= 0) return null;
    final fraction = (item.ordinal + 1) / (count + 1);
    final sample = (fraction * totalSamples).round();
    return sample.clamp(0, totalSamples);
  }

  /// Extrapolated played samples for [state] at call time. Between native
  /// progress reports the position is advanced by wall clock only while
  /// playing, and clamped to what has actually been fed (underrun-safe)
  /// and to the response total when known.
  int? _playedSamplesFor(_ResponseState state) {
    if (!state.progressSeen) return null;
    var played = state.playedSamples;
    if (state.playing && _sampleRate > 0) {
      final elapsed = _nowMicros() - state.receivedMicros;
      if (elapsed > 0) {
        played += (elapsed * _sampleRate) ~/ 1000000;
      }
    }
    if (played > state.fedSamples) played = state.fedSamples;
    final total = state.totalSamples;
    if (total != null && played > total) played = total;
    if (played < 0) played = 0;
    return played;
  }

  void _advanceThrough(int sequence) {
    if (_through == null || sequence > _through!) {
      _through = sequence;
    }
    _advanceSkips();
  }

  void _dropSequence(int sequence) {
    _droppedSequences.add(sequence);
    _advanceSkips();
  }

  void _advanceSkips() {
    final through = _through;
    if (through == null) return;
    var current = through;
    var advanced = false;
    while (_droppedSequences.contains(current + 1)) {
      _droppedSequences.remove(current + 1);
      current++;
      advanced = true;
    }
    if (advanced) {
      _through = current;
      _onSkipSequences(current);
    }
  }
}

/// Lowercase word tokens of [text] with punctuation removed, mirroring the
/// backend trigger normalization (`normalize_to_words`).
List<String> normalizeWords(String text) {
  final cleaned = text.toLowerCase().replaceAll(RegExp(r'[^a-z0-9\s]'), ' ');
  return cleaned
      .split(RegExp(r'\s+'))
      .where((w) => w.isNotEmpty)
      .toList(growable: false);
}

/// First whole-word index of [anchorPhrase] in [transcriptWords], or null.
int? findPhraseWordIndex(List<String> transcriptWords, String? anchorPhrase) {
  if (anchorPhrase == null) return null;
  var phraseWords = normalizeWords(anchorPhrase);
  if (phraseWords.isEmpty) return null;
  if (phraseWords.length > 12) phraseWords = phraseWords.sublist(0, 12);
  final n = phraseWords.length;
  if (n > transcriptWords.length) return null;
  for (var i = 0; i <= transcriptWords.length - n; i++) {
    var matches = true;
    for (var j = 0; j < n; j++) {
      if (transcriptWords[i + j] != phraseWords[j]) {
        matches = false;
        break;
      }
    }
    if (matches) return i;
  }
  return null;
}

int? _asInt(Object? value) {
  if (value is int) return value;
  if (value is num) return value.toInt();
  if (value is String) return int.tryParse(value);
  return null;
}
