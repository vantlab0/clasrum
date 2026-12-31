import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/blackboard/blackboard.dart';

/// Speech-synchronized reveal coordinator tests (phrase-level sync).
///
/// The sink records released events; playback progress is driven explicitly
/// so "when" an event appears is determined solely by played samples.
void main() {
  late List<BoardEvent> released;
  late List<int> skipped;
  late BoardRevealCoordinator coordinator;

  BoardEvent syncEvent({
    required int sequence,
    required String eventId,
    required String responseId,
    String? anchor,
    String type = 'draw_line',
    Map<String, dynamic> payload = const <String, dynamic>{
      'text': 'Photosynthesis',
      'position': <String, dynamic>{'x': 0.1, 'y': 0.1},
    },
  }) {
    return BoardEvent.fromJson(<String, dynamic>{
      'event_id': eventId,
      'session_id': 'lesson-1',
      'sequence': sequence,
      'type': type,
      'board_revision': sequence,
      'element_id': 'el_$eventId',
      'payload': payload,
      'depends_on': <String>[],
      'animate': true,
      'created_at': '2026-01-01T00:00:00.000Z',
      'sync': <String, dynamic>{
        'response_id': responseId,
        if (anchor != null) 'anchor_phrase': anchor,
        'synchronization_mode': 'phrase_anchor',
        'event_id': eventId,
        'event_sequence': sequence,
      },
    });
  }

  BoardPlaybackProgress progress(
    String responseId, {
    required int played,
    required int fed,
    int? total,
    bool playing = true,
    bool paused = false,
  }) {
    return BoardPlaybackProgress(
      responseId: responseId,
      playedSamples: played,
      fedSamples: fed,
      totalSamples: total,
      isPlaying: playing,
      isPaused: paused,
    );
  }

  void manifest(
    String responseId, {
    required int totalSamples,
    required Map<String, int?> revealByEventId,
    int totalWords = 16,
    String mode = 'phrase_anchor',
    String confidence = 'high',
    Map<String, int?> anchorIndexByEventId = const <String, int?>{},
  }) {
    coordinator.onManifest(<String, dynamic>{
      'response_id': responseId,
      'total_samples': totalSamples,
      'total_words': totalWords,
      'events': <Map<String, dynamic>>[
        for (final entry in revealByEventId.entries)
          <String, dynamic>{
            'event_id': entry.key,
            'reveal_sample': entry.value,
            'synchronization_mode': mode,
            'confidence': confidence,
            'anchor_word_index': anchorIndexByEventId[entry.key],
          },
      ],
    });
  }

  List<int> sequences() => released.map((e) => e.sequence).toList();

  setUp(() {
    released = <BoardEvent>[];
    skipped = <int>[];
    coordinator = BoardRevealCoordinator(
      onRelease: released.add,
      onSkipSequences: skipped.add,
    );
  });

  tearDown(() => coordinator.dispose());

  test('1. keyword appears at its spoken playback position (manifest)', () {
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'photosynthesis'));
    manifest('r1', totalSamples: 48000, revealByEventId: {'e1': 12000});
    coordinator.onPlaybackProgress(progress('r1', played: 6000, fed: 48000, total: 48000));
    expect(released, isEmpty, reason: 'not yet spoken: 6000 < 12000');
    coordinator.onPlaybackProgress(progress('r1', played: 12000, fed: 48000, total: 48000));
    expect(sequences(), [1], reason: 'released exactly at the anchor sample');
  });

  test('2. definition then highlight release in spoken order, not dumped', () {
    coordinator.enqueue(syncEvent(
        sequence: 1, eventId: 'def', responseId: 'r1', anchor: 'photosynthesis is the process'));
    coordinator.enqueue(syncEvent(
        sequence: 2, eventId: 'hl', responseId: 'r1', anchor: 'using sunlight'));
    manifest('r1', totalSamples: 96000, revealByEventId: {'def': 24000, 'hl': 84000});
    coordinator.onPlaybackProgress(progress('r1', played: 48000, fed: 96000, total: 96000));
    expect(sequences(), [1], reason: 'definition released, highlight stillfuture');
    coordinator.onPlaybackProgress(progress('r1', played: 96000, fed: 96000, total: 96000));
    expect(sequences(), [1, 2]);
  });

  test('3. multiple events arriving before playback are all held', () {
    for (var i = 1; i <= 3; i++) {
      coordinator.enqueue(syncEvent(
          sequence: i, eventId: 'e$i', responseId: 'r1', anchor: 'photosynthesis'));
    }
    manifest('r1', totalSamples: 48000, revealByEventId: {'e1': 0, 'e2': 24000, 'e3': 40000});
    expect(released, isEmpty, reason: 'arrival alone must never reveal');
    coordinator.onPlaybackProgress(progress('r1', played: 48000, fed: 48000, total: 48000));
    expect(sequences(), [1, 2, 3], reason: 'released in order as playback passes each anchor');
  });

  test('4. audio arriving before board events: late event releases at once', () {
    coordinator.onPlaybackProgress(progress('r1', played: 30000, fed: 48000, total: 48000));
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'photosynthesis'));
    manifest('r1', totalSamples: 48000, revealByEventId: {'e1': 12000});
    expect(sequences(), [1], reason: 'anchor already passed during playback');
  });

  test('5. delayed transcript without manifest never guesses a proportional offset', () {
    coordinator.enqueue(syncEvent(
        sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'using sunlight'));
    coordinator.onPlaybackProgress(progress('r1', played: 47000, fed: 48000, total: 48000));
    expect(released, isEmpty, reason: 'no transcript yet: totals alone must not dump');
    coordinator.onTranscript(
      responseId: 'r1',
      text: 'Today we study photosynthesis. Photosynthesis is the process by '
          'which green plants manufacture their food using sunlight.',
      isFinal: true,
    );
    // A word-fraction estimate (15/17) would release here, but speaking
    // rate is not uniform: with no measured segment mark the event is
    // held until the response completes instead of being guessed early.
    expect(released, isEmpty,
        reason: 'transcript alone must not invent a proportional reveal sample');
    coordinator.onPlaybackProgress(progress('r1', played: 48000, fed: 48000, total: 48000));
    expect(sequences(), [1], reason: 'completion flushes in order');
  });

  test('5b. delayed transcript + late manifest releases at measured anchor', () {
    coordinator.enqueue(syncEvent(
        sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'using sunlight'));
    coordinator.onTranscript(
      responseId: 'r1',
      text: 'Today we study photosynthesis. Photosynthesis is the process by '
          'which green plants manufacture their food using sunlight.',
      isFinal: true,
    );
    coordinator.onPlaybackProgress(progress('r1', played: 42353, fed: 48000, total: 48000));
    expect(released, isEmpty, reason: 'no measured mark yet');
    manifest('r1', totalSamples: 48000, revealByEventId: {'e1': 42353});
    expect(sequences(), [1],
        reason: 'manifest sample already reached by actual playback');
  });

  test('5c. audio.done with unknown total does not flush before playback', () {
    coordinator.enqueue(syncEvent(
        sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'photosynthesis'));
    manifest('r1', totalSamples: 48000, revealByEventId: {'e1': 24000});
    coordinator.onAudioDone('r1');
    expect(released, isEmpty, reason: 'audio received is not audio played');
    coordinator.onPlaybackProgress(progress('r1', played: 1000, fed: 48000, total: 48000));
    expect(released, isEmpty);
    coordinator.onPlaybackProgress(progress('r1', played: 24000, fed: 48000, total: 48000));
    expect(sequences(), [1]);
  });

  test('6. multiple events sharing one anchor release together in order', () {
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'photosynthesis'));
    coordinator.enqueue(
        syncEvent(sequence: 2, eventId: 'e2', responseId: 'r1', anchor: 'photosynthesis'));
    manifest('r1', totalSamples: 48000, revealByEventId: {'e1': 12000, 'e2': 12000});
    coordinator.onPlaybackProgress(progress('r1', played: 12000, fed: 48000, total: 48000));
    expect(sequences(), [1, 2], reason: 'same spoken moment, sequence order kept');
  });

  test('7. duplicate board events are released once', () {
    final event =
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'photosynthesis');
    coordinator.enqueue(event);
    coordinator.enqueue(event);
    manifest('r1', totalSamples: 48000, revealByEventId: {'e1': 0});
    coordinator.onPlaybackProgress(progress('r1', played: 1000, fed: 48000, total: 48000));
    expect(sequences(), [1]);
    expect(coordinator.pendingCount, 0);
  });

  test('8. student interruption drops pending reveals and skips sequences', () {
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'photosynthesis'));
    coordinator.enqueue(
        syncEvent(sequence: 2, eventId: 'e2', responseId: 'r1', anchor: 'sunlight'));
    manifest('r1', totalSamples: 48000, revealByEventId: {'e1': 0, 'e2': 30000});
    coordinator.onPlaybackProgress(progress('r1', played: 5000, fed: 48000, total: 48000));
    expect(sequences(), [1], reason: 'first item was already heard before barge-in');
    coordinator.cancelResponse('r1');
    expect(sequences(), [1], reason: 'interrupted speech never appears');
    expect(skipped, [2], reason: 'sequence watermark advances past the drop');
    expect(coordinator.pendingCount, 0);
  });

  test('9. response cancellation (audio.truncated path) drops its events', () {
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'photosynthesis'));
    manifest('r1', totalSamples: 48000, revealByEventId: {'e1': 40000});
    coordinator.onPlaybackProgress(progress('r1', played: 10000, fed: 48000, total: 48000));
    coordinator.cancelResponse('r1');
    coordinator.onPlaybackProgress(progress('r1', played: 48000, fed: 48000, total: 48000));
    expect(released, isEmpty);
    expect(skipped, [1]);
  });

  test('10. new response is isolated from a cancelled previous response', () {
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'photosynthesis'));
    coordinator.cancelResponse('r1');
    // Late event from the cancelled response arrives after cancellation.
    coordinator.enqueue(
        syncEvent(sequence: 2, eventId: 'e2', responseId: 'r1', anchor: 'sunlight'));
    coordinator.enqueue(
        syncEvent(sequence: 3, eventId: 'e3', responseId: 'r2', anchor: 'gravity'));
    manifest('r2', totalSamples: 48000, revealByEventId: {'e3': 0});
    coordinator.onPlaybackProgress(progress('r2', played: 100, fed: 48000, total: 48000));
    expect(sequences(), [3], reason: 'r1 never contaminates r2');
    expect(skipped, [1, 2]);
  });

  test('11. pausing playback pauses reveals; resuming resumes them', () {
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'photosynthesis'));
    manifest('r1', totalSamples: 48000, revealByEventId: {'e1': 24000});
    coordinator.onPlaybackProgress(
        progress('r1', played: 10000, fed: 48000, total: 48000, playing: false, paused: true));
    // Wall-clock time passing while paused must not advance reveals.
    coordinator.onTranscript(responseId: 'r1', text: 'photosynthesis today', isFinal: false);
    expect(released, isEmpty, reason: 'paused clock must not advance reveals');
    coordinator.onPlaybackProgress(progress('r1', played: 24000, fed: 48000, total: 48000));
    expect(sequences(), [1]);
  });

  test('12. missing transcript alignment falls back sequentially, then flushes', () {
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'something unspoken'));
    coordinator.enqueue(
        syncEvent(sequence: 2, eventId: 'e2', responseId: 'r1', anchor: 'also unspoken'));
    // Transcript completes without either anchor -> proportional fallback.
    coordinator.onTranscript(responseId: 'r1', text: 'completely different words', isFinal: true);
    coordinator.onPlaybackProgress(progress('r1', played: 1000, fed: 48000, total: 48000));
    expect(released, isEmpty);
    coordinator.onPlaybackProgress(progress('r1', played: 48000, fed: 48000, total: 48000));
    expect(sequences(), [1, 2], reason: 'completion flushes unresolved events in order');
  });

  test('13. late SVG completion follows its spoken explanation', () {
    coordinator.enqueue(syncEvent(
      sequence: 1,
      eventId: 'svg1',
      responseId: 'r1',
      anchor: 'look at this diagram',
      type: 'svg_illustration',
      payload: const <String, dynamic>{
        'svg': '<svg></svg>',
        'position': <String, dynamic>{'x': 0.5, 'y': 0.5},
      },
    ));
    expect(sequences(), isEmpty,
        reason: 'a diagram carrying a spoken anchor waits for it');
    manifest('r1', totalSamples: 48000, revealByEventId: {'svg1': 36000});
    coordinator.onPlaybackProgress(progress('r1', played: 10000, fed: 48000, total: 48000));
    expect(sequences(), isEmpty, reason: 'not yet at the diagram explanation');
    coordinator.onPlaybackProgress(progress('r1', played: 36000, fed: 48000, total: 48000));
    expect(sequences(), [1], reason: 'diagram appears at its spoken segment');
  });

  test('13b. SVG arriving after its response finished playing releases at once', () {
    coordinator.onPlaybackProgress(progress('r1', played: 48000, fed: 48000, total: 48000));
    coordinator.enqueue(syncEvent(
      sequence: 1,
      eventId: 'svg1',
      responseId: 'r1',
      anchor: 'diagram',
      type: 'svg_illustration',
      payload: const <String, dynamic>{'svg': '<svg></svg>'},
    ));
    expect(sequences(), [1]);
  });

  test('14. playback underrun: reveals never pass fed audio', () {
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'photosynthesis'));
    manifest('r1', totalSamples: 48000, revealByEventId: {'e1': 24000});
    // Only 12000 samples fed so far; wall clock runs far past the anchor.
    coordinator.onPlaybackProgress(progress('r1', played: 0, fed: 12000, total: 48000));
    // No fresh playback progress arrives: extrapolation must not invent it.
    coordinator.onTranscript(responseId: 'r1', text: 'photosynthesis', isFinal: false);
    expect(released, isEmpty, reason: 'played is clamped to fed during underrun');
    coordinator.onPlaybackProgress(progress('r1', played: 24000, fed: 48000, total: 48000));
    expect(sequences(), [1]);
  });

  test('15. no premature reveals without any alignment signal', () {
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'photosynthesis'));
    coordinator.onPlaybackProgress(progress('r1', played: 47999, fed: 48000));
    expect(released, isEmpty,
        reason: 'no transcript, no manifest, no total: still held');
    coordinator.onAudioDone('r1');
    coordinator.onPlaybackProgress(progress('r1', played: 48000, fed: 48000, total: 48000));
    expect(sequences(), [1], reason: 'completion releases instead of wedging forever');
  });

  test('16. tool-only producing response re-associates to speaking manifest', () {
    // Board event produced by silent tool response r_tool; the manifest (and
    // all playback) belongs to the speaking continuation r_speech.
    coordinator.enqueue(syncEvent(
        sequence: 1, eventId: 'e1', responseId: 'r_tool', anchor: 'welcome to matrices'));
    coordinator.onPlaybackProgress(progress('r_speech', played: 6000, fed: 48000, total: 48000));
    expect(released, isEmpty, reason: 'no manifest yet: held, not dumped by other audio');
    manifest('r_speech', totalSamples: 48000, revealByEventId: {'e1': 12000});
    // A measured reveal sample for the adopted event wins over the
    // write-before-speak shortcut: it must not appear ahead of its speech.
    expect(released, isEmpty, reason: 'held until the measured anchor');
    coordinator.onPlaybackProgress(progress('r_speech', played: 12000, fed: 48000, total: 48000));
    expect(sequences(), [1], reason: 'released once against the speaking response playback');
  });

  test('17. zero-audio manifest safety: flush once another response plays', () {
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r_tool', anchor: 'title'));
    coordinator.onManifest(<String, dynamic>{
      'response_id': 'r_tool',
      'total_samples': 0,
      'total_words': 0,
      'events': <Map<String, dynamic>>[
        {'event_id': 'e1', 'reveal_sample': null},
      ],
    });
    coordinator.onPlaybackProgress(progress('r_speech', played: 100, fed: 48000, total: 48000));
    expect(sequences(), [1], reason: 'orphaned zero-audio state must not wedge the queue');
  });

  test('events without sync metadata pass through immediately', () {
    coordinator.enqueue(BoardEvent.fromJson(<String, dynamic>{
      'event_id': 'hist1',
      'session_id': 'lesson-1',
      'sequence': 1,
      'type': 'write_text',
      'board_revision': 1,
      'element_id': 'el_hist1',
      'payload': <String, dynamic>{
        'text': 'Old content',
        'position': <String, dynamic>{'x': 0.1, 'y': 0.1},
      },
      'depends_on': <String>[],
      'animate': true,
      'created_at': '2026-01-01T00:00:00.000Z',
    }));
    expect(sequences(), [1]);
  });

  test('backfill never flushes held unspoken events early', () {
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'photosynthesis'));
    expect(released, isEmpty);
    coordinator.enqueueBackfill(<BoardEvent>[
      syncEvent(sequence: 2, eventId: 'e2', responseId: 'r1', anchor: 'photosynthesis'),
    ]);
    expect(released, isEmpty,
        reason: 'backfill is not proof the student heard the speech');
    // Once playback actually completes, both release in order.
    manifest('r1', totalSamples: 48000, revealByEventId: {'e1': 0, 'e2': 1000});
    coordinator.onPlaybackProgress(progress('r1', played: 48000, fed: 48000, total: 48000));
    expect(sequences(), [1, 2]);
  });

  test('snapshot reset forgets held events at or below the snapshot', () {
    coordinator.enqueue(
        syncEvent(sequence: 5, eventId: 'e5', responseId: 'r1', anchor: 'photosynthesis'));
    coordinator.resetForSnapshot(5);
    expect(coordinator.pendingCount, 0);
    coordinator.enqueue(
        syncEvent(sequence: 6, eventId: 'e6', responseId: 'r1', anchor: 'photosynthesis'));
    manifest('r1', totalSamples: 48000, revealByEventId: {'e6': 0});
    coordinator.onPlaybackProgress(progress('r1', played: 10, fed: 48000, total: 48000));
    expect(sequences(), [6]);
  });


  test('18. consecutive response id does not complete or drop earlier response', () {
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'photosynthesis'));
    manifest('r1', totalSamples: 48000, revealByEventId: {'e1': 30000});
    coordinator.onPlaybackProgress(progress('r1', played: 10000, fed: 48000, total: 48000));
    // A newer response becomes active while r1 audio is still draining.
    coordinator.onPlaybackProgress(progress('r2', played: 5000, fed: 48000, total: 48000));
    expect(released, isEmpty, reason: 'newer id must not flush earlier unspoken content');
    expect(skipped, isEmpty, reason: 'newer id must not drop earlier pending events');
    expect(coordinator.pendingCount, 1);
    // Earlier response keeps receiving its own playback updates.
    coordinator.onPlaybackProgress(progress('r1', played: 30000, fed: 48000, total: 48000));
    expect(sequences(), [1], reason: 'earlier anchor released by its own playback');
  });

  test('19. buffering snapshot with zero played never reveals sample zero', () {
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'photosynthesis'));
    manifest('r1', totalSamples: 48000, revealByEventId: {'e1': 0});
    coordinator.onPlaybackProgress(progress('r1', played: 0, fed: 0, playing: false));
    expect(released, isEmpty, reason: 'enqueue/feed is not hearing');
    coordinator.onPlaybackProgress(progress('r1', played: 1, fed: 48000, total: 48000));
    expect(sequences(), [1]);
  });

  test('20. low-confidence first event releases at audible playback (write-before-speak)', () {
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'unmatched words'));
    manifest('r1',
        totalSamples: 48000,
        revealByEventId: {'e1': 1000},
        mode: 'sequential_fallback',
        confidence: 'low',
        anchorIndexByEventId: {'e1': 3});
    coordinator.onPlaybackProgress(progress('r1', played: 0, fed: 48000, total: 48000));
    expect(released, isEmpty, reason: 'nothing heard yet: still held');
    coordinator.onPlaybackProgress(progress('r1', played: 500, fed: 48000, total: 48000));
    expect(sequences(), [1],
        reason: 'unreliable placement shows as soon as speech is audible, '
            'instead of waiting on a guessed estimate');
  });

  test('20b. sequential fallback without anchor releases at audible playback, not completion', () {
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'unmatched words'));
    manifest('r1',
        totalSamples: 48000,
        revealByEventId: {'e1': 1000},
        mode: 'sequential_fallback',
        confidence: 'low');
    coordinator.onPlaybackProgress(progress('r1', played: 20000, fed: 48000, total: 48000));
    expect(sequences(), [1],
        reason: 'anchor-not-found text must not wait for the whole response: '
            'the student hears the teacher talk about invisible content');
  });

  test('20c. only the first low-confidence event releases early; later ones keep their estimate', () {
    coordinator.enqueue(syncEvent(
        sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'first unmatched words'));
    coordinator.enqueue(syncEvent(
        sequence: 2, eventId: 'e2', responseId: 'r1', anchor: 'second unmatched words'));
    manifest('r1',
        totalSamples: 48000,
        revealByEventId: {'e1': 24000, 'e2': 36000},
        mode: 'sequential_fallback',
        confidence: 'low',
        anchorIndexByEventId: {'e1': 2, 'e2': 9});
    coordinator.onPlaybackProgress(progress('r1', played: 1000, fed: 48000, total: 48000));
    expect(sequences(), [1], reason: 'first low-confidence event shows at audible playback');
    coordinator.onPlaybackProgress(progress('r1', played: 20000, fed: 48000, total: 48000));
    expect(sequences(), [1], reason: 'second event still waits for its estimate');
    coordinator.onPlaybackProgress(progress('r1', played: 36000, fed: 48000, total: 48000));
    expect(sequences(), [1, 2]);
  });

  test('24. max-hold failsafe releases long-held text once manifest seen', () async {
    coordinator.dispose();
    coordinator = BoardRevealCoordinator(
      onRelease: released.add,
      onSkipSequences: skipped.add,
      maxHoldDuration: const Duration(milliseconds: 60),
    );
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'photosynthesis'));
    manifest('r1', totalSamples: 48000, revealByEventId: {'e1': 40000});
    coordinator.onPlaybackProgress(progress('r1', played: 100, fed: 48000, total: 48000));
    expect(released, isEmpty, reason: 'held before max-hold');
    await Future<void>.delayed(const Duration(milliseconds: 120));
    coordinator.onPlaybackProgress(progress('r1', played: 200, fed: 48000, total: 48000));
    expect(sequences(), [1], reason: 'failsafe releases instead of stalling for the whole response');
  });

  test('25. audio.done without playback progress still releases after max-hold',
      () async {
    coordinator.dispose();
    coordinator = BoardRevealCoordinator(
      onRelease: released.add,
      onSkipSequences: skipped.add,
      maxHoldDuration: const Duration(milliseconds: 60),
    );
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'photosynthesis'));
    coordinator.onAudioDone('r1');
    expect(released, isEmpty, reason: 'buffering may still start playback');
    await Future<void>.delayed(const Duration(milliseconds: 120));
    coordinator.onAudioDone('r1');
    expect(sequences(), [1],
        reason: 'silent/failed playback must never wedge the board forever');
  });

  test('21. final queued event flushes on native drain after audio.done', () {
    coordinator.enqueue(
        syncEvent(sequence: 1, eventId: 'e1', responseId: 'r1', anchor: 'photosynthesis'));
    manifest('r1', totalSamples: 48000, revealByEventId: {'e1': 40000});
    coordinator.onAudioDone('r1');
    coordinator.onPlaybackProgress(BoardPlaybackProgress(
      responseId: 'r1',
      playedSamples: 48000,
      fedSamples: 48000,
      isPlaying: false,
      nativeDrained: true,
      doneReceived: true,
    ));
    expect(sequences(), [1], reason: 'final event must not be lost at drain');
  });

  test('22. cancelling producing tool response keeps re-associated event', () {
    coordinator.enqueue(syncEvent(
        sequence: 1, eventId: 'e1', responseId: 'r_tool', anchor: 'welcome to matrices'));
    coordinator.onPlaybackProgress(progress('r_speech', played: 6000, fed: 48000, total: 48000));
    manifest('r_speech', totalSamples: 48000, revealByEventId: {'e1': 12000});
    // Measured anchor: held until its spoken position.
    expect(released, isEmpty, reason: 'held until the measured anchor');
    coordinator.onPlaybackProgress(progress('r_speech', played: 12000, fed: 48000, total: 48000));
    expect(sequences(), [1], reason: 'released at its spoken position');
    coordinator.cancelResponse('r_tool');
    expect(coordinator.pendingCount, 0,
        reason: 'speech-owned event survives tool-response cancellation');
    expect(sequences(), [1]);
  });

  test('23. long lesson: finished response state is bounded and pruned', () {
    for (var r = 0; r < 90; r++) {
      final rid = 'resp_$r';
      coordinator.enqueue(syncEvent(
          sequence: r + 1, eventId: 'ev_$r', responseId: rid, anchor: 'term $r'));
      manifest(rid, totalSamples: 48000, revealByEventId: {'ev_$r': 0});
      coordinator.onPlaybackProgress(progress(rid, played: 48000, fed: 48000, total: 48000));
    }
    expect(released.length, 90);
    expect(coordinator.pendingCount, 0);
    expect(coordinator.trackedResponseCount, lessThanOrEqualTo(64),
        reason: 'per-response state must not grow forever');
  });

  test('write_text is revealed at its spoken position, not on arrival', () {
    coordinator.enqueue(syncEvent(
      sequence: 1,
      eventId: 'w1',
      responseId: 'r1',
      anchor: 'photosynthesis is the process',
      type: 'write_text',
    ));
    expect(sequences(), isEmpty,
        reason: 'board content must not appear before its explanation');
    manifest('r1', totalSamples: 48000, revealByEventId: {'w1': 24000});
    coordinator.onPlaybackProgress(progress('r1', played: 12000, fed: 48000, total: 48000));
    expect(sequences(), isEmpty, reason: 'still before the spoken line');
    coordinator.onPlaybackProgress(progress('r1', played: 24000, fed: 48000, total: 48000));
    expect(sequences(), [1], reason: 'released exactly at the spoken anchor');
    coordinator.onPlaybackProgress(progress('r1', played: 48000, fed: 48000, total: 48000));
    expect(sequences(), [1], reason: 'never released twice');
  });

  test('equation and definition writes follow their own anchors in order', () {
    coordinator.enqueue(syncEvent(
      sequence: 1,
      eventId: 'w1',
      responseId: 'r1',
      anchor: 'x squared',
      type: 'write_equation',
      payload: const <String, dynamic>{'latex': 'x^2'},
    ));
    coordinator.enqueue(syncEvent(
      sequence: 2,
      eventId: 'w2',
      responseId: 'r1',
      anchor: 'now the definition',
      type: 'write_definition',
      payload: const <String, dynamic>{'term': 'Fractions', 'text': 'A fraction shows a part of a whole.'},
    ));
    manifest('r1', totalSamples: 48000, revealByEventId: {'w1': 12000, 'w2': 36000});
    coordinator.onPlaybackProgress(progress('r1', played: 12000, fed: 48000, total: 48000));
    expect(sequences(), [1]);
    expect(coordinator.pendingCount, 1);
    coordinator.onPlaybackProgress(progress('r1', played: 36000, fed: 48000, total: 48000));
    expect(sequences(), [1, 2]);
  });

  test('integration: cancelled sequence is skipped in a real controller', () {
    final controller = BlackboardController(animationsEnabled: false);
    addTearDown(controller.dispose);
    final coord = BoardRevealCoordinator(
      onRelease: controller.enqueue,
      onSkipSequences: controller.skipSequencesUpTo,
    );
    addTearDown(coord.dispose);

    BoardEvent textEvent(int seq, String id, String text) =>
        BoardEvent.fromJson(<String, dynamic>{
          'event_id': id,
          'session_id': 'lesson-1',
          'sequence': seq,
          'type': 'write_text',
          'board_revision': seq,
          'element_id': 'el_$id',
          'payload': <String, dynamic>{
            'text': text,
            'position': <String, dynamic>{'x': 0.1, 'y': 0.1 + seq * 0.05},
          },
          'depends_on': <String>[],
          'animate': false,
          'created_at': '2026-01-01T00:00:00.000Z',
          'sync': <String, dynamic>{
            'response_id': 'r1',
            'anchor_phrase': text,
            'synchronization_mode': 'phrase_anchor',
          },
        });

    coord.enqueue(textEvent(1, 'a', 'Alpha'));
    coord.enqueue(textEvent(2, 'b', 'Beta'));
    coord.enqueue(textEvent(3, 'c', 'Gamma'));
    // Speech-synchronized writes: nothing appears before its explanation.
    expect(controller.document.elements.values, isEmpty);
    coord.onManifest(<String, dynamic>{
      'response_id': 'r1',
      'total_samples': 48000,
      'total_words': 3,
      'events': <Map<String, dynamic>>[
        {'event_id': 'a', 'reveal_sample': 0},
        {'event_id': 'b', 'reveal_sample': 24000},
        {'event_id': 'c', 'reveal_sample': 40000},
      ],
    });
    coord.onPlaybackProgress(progress('r1', played: 5000, fed: 48000, total: 48000));
    expect(controller.document.elements.values.map((e) => e.payload['text']),
        ['Alpha']);

    // Barge-in cancels the unspoken speech: Beta/Gamma never appear, while
    // the already-heard line stays on the board.
    coord.cancelResponse('r1');
    expect(controller.document.elements.values.map((e) => e.payload['text']),
        ['Alpha']);
    final delta = BoardEvent.fromJson(<String, dynamic>{
      'event_id': 'd',
      'session_id': 'lesson-1',
      'sequence': 4,
      'type': 'write_text',
      'board_revision': 4,
      'element_id': 'el_d',
      'payload': <String, dynamic>{
        'text': 'Delta',
        'position': <String, dynamic>{'x': 0.1, 'y': 0.4},
      },
      'depends_on': <String>[],
      'animate': false,
      'created_at': '2026-01-01T00:00:00.000Z',
      'sync': <String, dynamic>{
        'response_id': 'r2',
        'anchor_phrase': 'Delta',
        'synchronization_mode': 'phrase_anchor',
      },
    });
    coord.enqueue(delta);
    coord.onManifest(<String, dynamic>{
      'response_id': 'r2',
      'total_samples': 48000,
      'total_words': 1,
      'events': <Map<String, dynamic>>[
        {'event_id': 'd', 'reveal_sample': 0},
      ],
    });
    coord.onPlaybackProgress(progress('r2', played: 10, fed: 48000, total: 48000));
    expect(
      controller.document.elements.values.map((e) => e.payload['text']),
      ['Alpha', 'Delta'],
      reason: 'heard lines stay visible; cancelled ones never appear; stream stays live',
    );
  });

  testWidgets('a burst of live teaching events reveals one line at a time',
      (tester) async {
    final released = <BoardEvent>[];
    final coordinator = BoardRevealCoordinator(
      onRelease: released.add,
      onSkipSequences: (_) {},
      minReleaseGap: const Duration(milliseconds: 800),
    );
    addTearDown(coordinator.dispose);
    for (var i = 1; i <= 4; i++) {
      coordinator.enqueue(BoardEvent.fromJson(<String, dynamic>{
        'event_id': 'burst_$i',
        'session_id': 'lesson-1',
        'sequence': i,
        'type': 'write_equation',
        'board_revision': i,
        'element_id': 'el_$i',
        'payload': <String, dynamic>{
          'latex': 'x = $i',
          'position': <String, dynamic>{'x': 0.1, 'y': 0.1},
          'size': <String, dynamic>{'w': 0.2, 'h': 0.06},
        },
        'depends_on': <String>[],
        'animate': true,
        'created_at': '2026-01-01T00:00:00.000Z',
      }));
    }
    expect(released.length, 1, reason: 'first line shows immediately');
    await tester.pump(const Duration(milliseconds: 800));
    expect(released.length, 2);
    await tester.pump(const Duration(milliseconds: 800));
    expect(released.length, 3);
    await tester.pump(const Duration(milliseconds: 800));
    expect(released.length, 4);
  });
}
