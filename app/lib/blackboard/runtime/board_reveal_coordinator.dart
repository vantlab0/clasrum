import 'dart:async';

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
    this.nativeDrained = false,
    this.doneReceived = false,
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

  /// Native player reported an empty buffer for this response.
  final bool nativeDrained;

  /// `audio.done` was received for this response (receipt, not hearing).
  final bool doneReceived;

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
    this.paced = false,
  }) : responseId = event.syncResponseId;

  final BoardEvent event;
  final bool passthrough;

  /// Live teaching content subject to [BoardRevealCoordinator.minReleaseGap].
  /// Backfilled history and board-management events are never paced.
  final bool paced;

  /// Per-response arrival ordinal (0-based) for sequential fallback.
  final int ordinal;

  /// Owning (speaking) response. Mutable: board events are produced by
  /// silent tool-only responses, while the manifest arrives under the
  /// continuation response that actually speaks them — the coordinator
  /// re-associates the event to the manifest's response on receipt.
  String? responseId;
  bool cancelled = false;

  /// True when this event was produced by a silent tool-only response and
  /// re-associated to the speaking response by the manifest (the tutor
  /// wrote it BEFORE speaking about it). Adopted events release as soon
  /// as the owning response is audibly playing — write-before-speak —
  /// while natively-produced events keep strict anchor synchronization.
  bool adopted = false;

  /// Wall-clock enqueue time, for the max-hold failsafe in _isReleasable.
  final DateTime enqueuedAt = DateTime.now();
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
  final Map<String, String> manifestMode = <String, String>{};
  final Map<String, String> manifestConfidence = <String, String>{};
  final Map<String, int?> manifestSegmentEnd = <String, int?>{};

  int nextOrdinal = 0;

  // Latest playback progress for this response. `playedSamples` comes
  // straight from the playback clock (native remaining-frames corrected);
  // the coordinator never extrapolates it a second time.
  bool progressSeen = false;

  /// True once this response's first event used the low-confidence
  /// write-before-speak early release (see _isReleasable).
  bool earlyReleased = false;

  int playedSamples = 0;
  int fedSamples = 0;
  bool playing = false;
  bool nativeDrained = false;
}

/// Speech-synchronized blackboard reveal coordinator (phrase-level).
///
/// Board events that carry speech-sync metadata (`sync.response_id` +
/// `anchor_phrase`) are **held** when they arrive from the network and are
/// released to [BoardRevealSink] only when the corresponding spoken phrase
/// is actually reached in audio playback:
///
/// * If the server manifest (`board.sync`) supplied a reveal sample, the
///   event releases when `playedSamples >= revealSample`. The server
///   derives that sample from causal transcript/audio interleaving
///   (measured segment marks), not from word-count proportions.
/// * Without a manifest sample the event is held until its response
///   finishes playing -- the client never invents a proportional offset
///   from transcript word positions, because a speaking pause would
///   then still reveal future content.
/// * If a response completes playback (or provably has no audio), its
///   remaining held events flush in order. If a response is
///   cancelled/interrupted, its held events are dropped and the board
///   sequence watermark is advanced via [BoardSequenceSkipSink] so the
///   stream never gaps.
///
/// Events without sync metadata (snapshot replay, backfill, system events)
/// pass through immediately, preserving existing behaviour. Release order
/// is strict board-sequence order; the existing chalk animation scheduler
/// then paces the visual reveal inside each released event.
///
/// Write-before-speak (product policy): an ADOPTED event (produced by a
/// silent tool response, re-associated to the speaking continuation by the
/// manifest) is released as soon as the owning response is audibly playing,
/// unless the manifest supplied an explicit reveal sample for it. All other
/// synced events, including text writes, follow their measured playback
/// position so future content never appears before its explanation.
///
/// Accuracy is segment-level, not word-level: The provider exposes transcript
/// deltas/done and sequenced audio but no word timestamps, and native
/// players expose remaining-frames rather than an exact playhead. The
/// server manifest carries measured segment marks (see board_sync.py);
/// without one, holding until completion is the safe fallback.
class BoardRevealCoordinator {
  BoardRevealCoordinator({
    required BoardRevealSink onRelease,
    required BoardSequenceSkipSink onSkipSequences,
    this.enabled = true,
    this.maxHoldDuration = const Duration(seconds: 15),
    this.minReleaseGap = Duration.zero,
  })  : _onRelease = onRelease,
        _onSkipSequences = onSkipSequences;

  /// Minimum spacing between two live teaching reveals.
  ///
  /// Speech-synced events are already seconds apart, but a model that emits a
  /// whole solution as a burst of tool calls would otherwise paint every line
  /// at once. Pacing guarantees the student sees one line appear at a time.
  final Duration minReleaseGap;

  /// Failsafe upper bound on how long an event may stay held once its
  /// response has a manifest or playback progress. Prevents pathological
  /// estimate/playback mismatches from delaying text for a whole response
  /// while keeping normal speech synchronization intact.
  final Duration maxHoldDuration;

  final BoardRevealSink _onRelease;
  final BoardSequenceSkipSink _onSkipSequences;

  /// Master switch: when false every event passes through immediately
  /// (pre-sync behaviour, useful for debugging/rollback).
  final bool enabled;

  final List<_PendingEvent> _pending = <_PendingEvent>[];
  final Set<String> _seenEventIds = <String>{};
  final Map<String, _ResponseState> _responses = <String, _ResponseState>{};
  final Set<int> _droppedSequences = <int>{};

  /// Manifest reveal offsets by event id, across responses (the speaking
  /// response that owns the manifest may differ from the silent tool
  /// response that produced the event).
  final Map<String, int?> _manifestRevealByEventId = <String, int?>{};
  final Map<String, String> _manifestOwnerByEventId = <String, String>{};

  /// Anchor word index per manifest event (null = anchor not found in the
  /// spoken transcript). Strict sync: uncertain placements only release at
  /// their estimate when the anchor was actually found; not-found events
  /// hold to completion rather than appearing ahead of the speech.
  final Map<String, int?> _manifestAnchorIndexByEventId = <String, int?>{};

  /// Highest board sequence contiguously released or skipped.
  int? _through;
  String? _progressResponseId;
  bool _disposed = false;

  /// True while a paced reveal is cooling down; the timer resumes [_pump].
  bool _coolingDown = false;
  Timer? _cooldownTimer;

  int get pendingCount => _pending.length;

  /// Number of per-response states currently retained (bounded by prune).
  int get trackedResponseCount => _responses.length;

  /// Number of remembered event ids (bounded by prune).
  int get trackedEventIdCount => _seenEventIds.length;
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
      paced: !_isManagementEvent(event),
    )
      ..responseId = responseId
      ..adopted = responseId != event.syncResponseId;
    final producingState =
        event.syncResponseId == null ? null : _responses[event.syncResponseId];
    if ((state != null && state.cancelled) ||
        (producingState != null && producingState.cancelled)) {
      item.cancelled = true;
    }
    _insertPending(item);
    _pump();
  }

  /// Offers replay/backfill events. Backfill NEVER force-releases held
  /// events whose speech has not actually played: an event already held
  /// for playback stays held, and a new backfill event is held behind it
  /// in sequence order. Only events whose response is already known to be
  /// finished (or which carry no sync ownership at all) pass through as
  /// history.
  void enqueueBackfill(Iterable<BoardEvent> events) {
    if (_disposed) return;
    final sorted = events.toList(growable: false)
      ..sort((a, b) => a.sequence.compareTo(b.sequence));
    for (final event in sorted) {
      _through ??= event.sequence - 1;
      if (_seenEventIds.contains(event.eventId)) {
        continue; // already released, skipped, or held for playback
      }
      _seenEventIds.add(event.eventId);
      if (event.sequence <= _through!) continue;
      final responseId =
          _manifestOwnerByEventId[event.eventId] ?? event.syncResponseId;
      final state =
          (responseId == null || responseId.isEmpty) ? null : _responses[responseId];
      final passthrough = !enabled ||
          responseId == null ||
          responseId.isEmpty ||
          _isManagementEvent(event) ||
          state == null ||
          state.playbackCompleted;
      final item = _PendingEvent(
        event: event,
        passthrough: passthrough,
        ordinal: 0,
      )
        ..responseId = responseId
        ..adopted = responseId != event.syncResponseId;
      if (state != null && state.cancelled) item.cancelled = true;
      _insertPending(item);
    }
    _pump();
  }

  /// Snapshot restore: everything up to [lastSequence] is already applied
  /// by the snapshot, so held events at or below it are forgotten. Stale
  /// per-response playback/manifest state from the previous connection is
  /// dropped for finished responses; still-active responses keep theirs.
  void resetForSnapshot(int lastSequence) {
    if (_disposed) return;
    _through = lastSequence;
    final removedIds = <String>{
      for (final p in _pending)
        if (p.event.sequence <= lastSequence) p.event.eventId,
    };
    _pending.removeWhere((p) => p.event.sequence <= lastSequence);
    for (final id in removedIds) {
      _manifestRevealByEventId.remove(id);
      _manifestOwnerByEventId.remove(id);
      _manifestAnchorIndexByEventId.remove(id);
    }
    _droppedSequences.removeWhere((s) => s <= lastSequence);
    final pendingOwners = _pending.map((p) => p.responseId).whereType<String>().toSet();
    _responses.removeWhere((id, st) =>
        !pendingOwners.contains(id) && (st.cancelled || st.playbackCompleted));
    _progressResponseId = null;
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
        final mode = entry['synchronization_mode']?.toString();
        if (mode != null && mode.isNotEmpty) state.manifestMode[eventId] = mode;
        final confidence = entry['confidence']?.toString();
        if (confidence != null && confidence.isNotEmpty) {
          state.manifestConfidence[eventId] = confidence;
        }
        state.manifestSegmentEnd[eventId] = _asInt(entry['segment_end_sample']);
        _manifestAnchorIndexByEventId[eventId] = _asInt(entry['anchor_word_index']);
        // Re-associate held events produced by the silent tool response to
        // this speaking response, whose playback governs their reveal.
        for (final item in _pending) {
          if (item.event.eventId == eventId) {
            if (item.responseId != responseId) item.adopted = true;
            item.responseId = responseId;
          }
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
    // Only a *known* zero total completes the response here. An unknown
    // total (manifest/progress not seen yet -- audio.done can be handled
    // before the first audio frame finishes enqueueing) must not flush
    // held events before playback even starts.
    if (state.totalSamples == 0) {
      state.playbackCompleted = true;
    }
    _pump();
  }

  /// Actual playback progress (played/fed samples from the audio clock).
  ///
  /// Progress is tracked independently per response: a newer response
  /// becoming active NEVER completes or cancels an earlier one. Earlier
  /// responses keep receiving their own snapshots until their audio has
  /// actually drained. `audio.done`/receipt/enqueue/feeding alone never
  /// latch completion; only played samples reaching the known total, or
  /// a native drained report after `audio.done`, do.
  void onPlaybackProgress(BoardPlaybackProgress progress) {
    if (_disposed) return;
    final responseId = progress.responseId;
    if (responseId == null || responseId.isEmpty) return;

    // Safety net for tool-only (zero-audio) manifests from a backend that
    // did not defer them to the speaking continuation: once a different
    // response is audibly playing, such states will never sound under
    // their own id, so flush them as history instead of wedging the queue.
    if (progress.playedSamples > 0) {
      for (final entry in _responses.entries) {
        if (entry.key == responseId || entry.value.cancelled) continue;
        if (entry.value.manifestSeen && (entry.value.totalSamples ?? 1) == 0) {
          entry.value.playbackCompleted = true;
        }
      }
    }

    _progressResponseId = responseId;

    final state = _stateFor(responseId);
    state.progressSeen = true;
    state.playedSamples = progress.playedSamples;
    state.fedSamples = progress.fedSamples;
    state.playing = progress.isPlaying && !progress.isPaused;
    state.nativeDrained = progress.nativeDrained;
    if (progress.doneReceived) state.audioDone = true;
    if (progress.totalSamples != null) {
      state.totalSamples = progress.totalSamples;
    }
    final total = state.totalSamples;
    if (!progress.isPaused) {
      if (total != null && total > 0 && progress.playedSamples >= total) {
        // Played samples are clamped to fed by the clock, so reaching the
        // total here means the whole response has actually sounded.
        state.playbackCompleted = true;
      } else if (progress.nativeDrained && state.audioDone) {
        state.playbackCompleted = true;
      }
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
      // Match only the current (possibly re-associated speaking) owner.
      // Cancelling the silent tool response that produced an event must
      // not drop content re-associated to the speaking continuation.
      if (item.responseId == responseId) {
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
    _progressResponseId = null;
    _pump();
  }

  void dispose() {
    _disposed = true;
    _cooldownTimer?.cancel();
    _cooldownTimer = null;
    _coolingDown = false;
    _pending.clear();
    _responses.clear();
    _seenEventIds.clear();
    _droppedSequences.clear();
    _manifestRevealByEventId.clear();
    _manifestOwnerByEventId.clear();
    _manifestAnchorIndexByEventId.clear();
    _progressResponseId = null;
  }

  // ------------------------------------------------------------------------
  // Release engine
  // ------------------------------------------------------------------------

  // Board-management events have no spoken counterpart: they must apply in
  // order and never wait for audio that will not mention them. SVG
  // illustrations are NOT management: when they carry a spoken anchor they
  // are revealed with their explanation (late arrivals flush on completion).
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
      if (_coolingDown && head.paced) return;
      _pending.removeAt(0);
      _onRelease(head.event);
      _advanceThrough(head.event.sequence);
      if (head.paced) _startCooldown();
    }
    _pruneFinishedState();
  }

  /// Holds the next live teaching reveal for [minReleaseGap] so a burst of
  /// board events is shown one line at a time instead of all at once.
  void _startCooldown() {
    if (_disposed || minReleaseGap <= Duration.zero) return;
    _coolingDown = true;
    _cooldownTimer?.cancel();
    _cooldownTimer = Timer(minReleaseGap, () {
      _cooldownTimer = null;
      _coolingDown = false;
      _pump();
    });
  }

  /// Bounds long-lesson state. Only responses that are finished (completed
  /// or cancelled) with no pending events are evicted, together with their
  /// manifest entries; seen-event ids are capped oldest-first, skipping
  /// ids that are still pending. State needed by queued audio or pending
  /// board events is never cleared here.
  void _pruneFinishedState() {
    const maxResponses = 64;
    const maxSeenEventIds = 4096;
    if (_responses.length > maxResponses) {
      final pendingOwners =
          _pending.map((p) => p.responseId).whereType<String>().toSet();
      for (final id in _responses.keys.toList(growable: false)) {
        if (_responses.length <= maxResponses) break;
        if (id == _progressResponseId || pendingOwners.contains(id)) continue;
        final st = _responses[id];
        if (st == null || (!st.playbackCompleted && !st.cancelled)) continue;
        _responses.remove(id);
        final staleIds = <String>{
          for (final e in _manifestOwnerByEventId.entries)
            if (e.value == id) e.key,
        };
        for (final eid in staleIds) {
          _manifestRevealByEventId.remove(eid);
          _manifestOwnerByEventId.remove(eid);
        _manifestAnchorIndexByEventId.remove(eid);
        }
      }
    }
    if (_manifestRevealByEventId.length > maxSeenEventIds) {
      final pendingIds = _pending.map((p) => p.event.eventId).toSet();
      for (final eid in _manifestRevealByEventId.keys.toList(growable: false)) {
        if (_manifestRevealByEventId.length <= maxSeenEventIds) break;
        if (pendingIds.contains(eid)) continue;
        _manifestRevealByEventId.remove(eid);
        _manifestOwnerByEventId.remove(eid);
        _manifestAnchorIndexByEventId.remove(eid);
      }
    }
    if (_seenEventIds.length > maxSeenEventIds) {
      final pendingIds = _pending.map((p) => p.event.eventId).toSet();
      for (final eid in _seenEventIds.toList(growable: false)) {
        if (_seenEventIds.length <= maxSeenEventIds) break;
        if (pendingIds.contains(eid)) continue;
        _seenEventIds.remove(eid);
      }
    }
    if (_droppedSequences.length > maxSeenEventIds) {
      final sorted = _droppedSequences.toList()..sort();
      _droppedSequences.removeWhere(sorted.take(sorted.length - maxSeenEventIds).toSet().contains);
    }
  }

  bool _isReleasable(_PendingEvent item) {
    if (!enabled || item.passthrough) return true;
    final responseId = item.responseId;
    if (responseId == null) return true;
    final state = _responses[responseId];
    if (state == null || state.cancelled) return item.cancelled;
    if (state.playbackCompleted) return true;
    // Max-hold failsafe: once the owning response is manifesting/playing,
    // never let an estimate mismatch stall text for longer than this.
    if ((state.manifestSeen || state.progressSeen || state.audioDone) &&
        DateTime.now().difference(item.enqueuedAt) > maxHoldDuration) {
      return true;
    }

    // Write-before-speak for ADOPTED events only: the tutor wrote this
    // content before speaking about it, so show it as soon as the owning
    // response is audibly playing (played > 0) instead of waiting for a
    // mid-response anchor estimate. When the manifest carries an explicit
    // reveal sample for this event, that measured position wins: never
    // reveal ahead of the speech that belongs to it.
    if (item.adopted && !_manifestRevealByEventId.containsKey(item.event.eventId)) {
      final adoptedPlayed = _playedSamplesFor(state);
      if (adoptedPlayed != null && adoptedPlayed > 0) return true;
    }

    // Write-before-speak for UNRELIABLE placements: when the manifest's
    // placement for this event is only a low-confidence estimate (or
    // carries no confidence/mode at all), its reveal sample is a guess
    // that can sit deep in the response — or, when the anchor was not
    // found, hold the text until the response finishes playing. The
    // student then hears the teacher talk about content that is not on
    // the board yet (live 2026-12-13). Instead, the FIRST such event of a
    // response releases as soon as the response is audibly playing:
    // high/medium-confidence causal anchors keep strict synchronization,
    // and later events in the same response still follow their samples.
    if (!state.earlyReleased && state.manifestSeen) {
      final eventId = item.event.eventId;
      if (_manifestRevealByEventId.containsKey(eventId)) {
        final confidence = state.manifestConfidence[eventId];
        final mode = state.manifestMode[eventId];
        if (confidence == 'low' ||
            mode == 'sequential_fallback' ||
            (confidence == null && mode == null)) {
          final earlyPlayed = _playedSamplesFor(state);
          if (earlyPlayed != null && earlyPlayed > 0) {
            state.earlyReleased = true;
            return true;
          }
        }
      }
    }

    final revealSample = _revealSampleFor(item, state);
    if (revealSample != null) {
      final played = _playedSamplesFor(state);
      // playedSamples == 0 means nothing has been heard yet (e.g. a
      // buffering/enqueue snapshot), even for a reveal sample of 0.
      return played != null && played > 0 && played >= revealSample;
    }
    // No computable offset yet. A no-audio response completes via
    // onAudioDone; anything else must wait for transcript/manifest/
    // playback totals rather than dumping early.
    return false;
  }

  int? _revealSampleFor(_PendingEvent item, _ResponseState state) {
    final eventId = item.event.eventId;
    int? sample;
    String? mode;
    String? confidence;
    int? segmentEnd;
    if (_manifestRevealByEventId.containsKey(eventId)) {
      // Speaking-response manifest wins regardless of producing response.
      // A null value (no-audio response) defers to completion flushing,
      // unless the manifest totals show audio existed for this response.
      sample = _manifestRevealByEventId[eventId];
      mode = state.manifestMode[eventId];
      confidence = state.manifestConfidence[eventId];
      segmentEnd = state.manifestSegmentEnd[eventId];
      if (sample == null && (state.totalSamples ?? 0) <= 0) return null;
    } else if (state.manifestRevealSample.containsKey(eventId)) {
      sample = state.manifestRevealSample[eventId];
      mode = state.manifestMode[eventId];
      confidence = state.manifestConfidence[eventId];
      segmentEnd = state.manifestSegmentEnd[eventId];
      if (sample == null) return null;
    }
    if (sample == null) {
      // No server manifest sample for this event. The client deliberately
      // does NOT invent one from transcript word positions: word-count
      // proportions assume a uniform speaking rate and reveal future
      // content during pauses. The event stays held until the response
      // completes playback, when _isReleasable flushes it in order.
      return null;
    }
    // Strict sync for uncertain alignment: NEVER dump text ahead of the
    // speech that belongs to it. Low-confidence placements release at
    // their estimate ONLY when the anchor phrase was actually found in
    // the transcript (proportional word placement); when the anchor was
    // not found, hold to response completion. Medium-confidence
    // interpolated anchors wait until their measured segment has played.
    if (confidence == 'medium' || mode == 'segment_interpolated') {
      return segmentEnd ?? sample;
    }
    if (confidence == 'low' || mode == 'sequential_fallback') {
      final anchorIndex = _manifestAnchorIndexByEventId[eventId];
      final anchorFound = _manifestAnchorIndexByEventId.containsKey(eventId) &&
          anchorIndex != null;
      if (!anchorFound) return state.totalSamples;
      return sample;
    }
    return sample;
  }

  /// Played samples for [state] from the latest playback-clock snapshot,
  /// clamped to what has actually been fed (underrun-safe) and to the
  /// response total when known. The coordinator never extrapolates a
  /// second time: the clock already applies native remaining-frames
  /// corrections, and while paused its position is frozen.
  int? _playedSamplesFor(_ResponseState state) {
    if (!state.progressSeen) return null;
    var played = state.playedSamples;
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

/// Spoken number words -> digit tokens, mirroring the backend
/// `_NUMBER_WORDS` in board_sync.py, so anchors with digits match their
/// spoken forms. "point"/"minus"/"negative" are dropped (punctuation
/// stripping already removes "." and "-").
const Map<String, String> _numberWords = <String, String>{
  'zero': '0', 'one': '1', 'two': '2', 'three': '3', 'four': '4',
  'five': '5', 'six': '6', 'seven': '7', 'eight': '8', 'nine': '9',
  'ten': '10', 'eleven': '11', 'twelve': '12', 'thirteen': '13',
  'fourteen': '14', 'fifteen': '15', 'sixteen': '16', 'seventeen': '17',
  'eighteen': '18', 'nineteen': '19', 'twenty': '20', 'thirty': '30',
  'forty': '40', 'fifty': '50', 'sixty': '60', 'seventy': '70',
  'eighty': '80', 'ninety': '90', 'hundred': '100', 'thousand': '1000',
  'million': '1000000',
};
const Set<String> _droppedTokens = <String>{'point', 'minus', 'negative'};

/// Lowercase word tokens of [text] with punctuation removed, mirroring the
/// backend normalization (`normalize_to_words` in board_sync.py).
List<String> normalizeWords(String text) {
  final cleaned = text.toLowerCase().replaceAll(RegExp(r'[^a-z0-9\s]'), ' ');
  return cleaned
      .split(RegExp(r'\s+'))
      .where((w) => w.isNotEmpty && !_droppedTokens.contains(w))
      .map((w) => _numberWords[w] ?? w)
      .toList(growable: false);
}

/// First whole-word index of [anchorPhrase] in [transcriptWords] at or
/// after [start], or null. Passing the previous event's resolved index
/// (plus one for a repeated anchor) resolves repeated phrases to their
/// successive spoken occurrences instead of always the first mention.
int? findPhraseWordIndex(List<String> transcriptWords, String? anchorPhrase,
    {int start = 0}) {
  if (anchorPhrase == null) return null;
  var phraseWords = normalizeWords(anchorPhrase);
  if (phraseWords.isEmpty) return null;
  if (phraseWords.length > 12) phraseWords = phraseWords.sublist(0, 12);
  final n = phraseWords.length;
  if (n > transcriptWords.length) return null;
  final from = start < 0 ? 0 : start;
  for (var i = from; i <= transcriptWords.length - n; i++) {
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
