import 'dart:async';

import 'package:flutter/foundation.dart';

import '../model/board_collision.dart';
import '../model/board_document.dart';
import '../model/board_event.dart';
import '../model/board_geometry.dart';
import '../render/board_render_cache.dart';
import '../render/svg_picture_cache.dart';
import 'animation_scheduler.dart';
import 'event_queue.dart';

/// State owner for the blackboard (CONTRACTS §10).
///
/// Document state is kept separate from animation state: events are reduced into
/// the immutable [BoardDocument] in strict sequence order as soon as they are
/// applied, while the reveal of each element is driven independently by the
/// single [BoardAnimationScheduler] clock. Listeners are notified when the
/// document changes; painters also listen to [repaint] for animation frames.
class BlackboardController extends ChangeNotifier {
  BlackboardController({
    BoardEventQueue? queue,
    BoardFrameDriverFactory? frameDriverFactory,
    double animationScale = 1.0,
    bool animationsEnabled = true,
    BoardDocument? initialDocument,
  })  : _queue = queue ?? BoardEventQueue(),
        _scheduler = BoardAnimationScheduler(
          driverFactory: frameDriverFactory,
          animationScale: animationScale,
        ),
        _animationsEnabled = animationsEnabled,
        _document = initialDocument ?? BoardDocument.empty() {
    _queue.onBackfillRequest = _handleBackfillRequest;
    _queue.onGapDetected = (expected, received) {
      onGapDetected?.call(expected, received);
    };
    _scheduler.onIdle = _handleSchedulerIdle;
    if (initialDocument != null) {
      _queue.reset(initialDocument.lastSequence);
    }
  }

  final BoardEventQueue _queue;
  final BoardAnimationScheduler _scheduler;
  final Set<String> _instantEventIds = <String>{};

  /// Shared measurement/bounds state survives repaints and animation frames.
  final BoardRenderCache renderCache = BoardRenderCache();

  BoardDocument _document;
  BoardEvent? _currentEvent;
  String? _waitingPenElementId;
  BoardRect? _waitingPenRegion;
  String? _waitingPenRequestId;
  bool _waitingPenFailed = false;

  // Progressive SVG streaming preview: partial SVG assembled from balanced
  // top-level groups as the model streams. Rendered in the reserved region
  // until the final svg_illustration event is committed.
  String? _drawingStreamSvg;
  String? _drawingStreamFallbackSvg;
  String? _drawingStreamRequestId;
  BoardRect? _drawingStreamRegion;

  /// Last-resort guard so a lost lifecycle message can never leave the
  /// waiting shimmer running forever.
  Timer? _waitingPenTimeout;
  String? _writingPenElementId;
  bool _animationsEnabled;
  bool _disposed = false;
  bool _pumping = false;

  /// Set by the transport layer to request `board.backfill` over the WebSocket
  /// (CONTRACTS §6) when a sequence gap is detected.
  BoardBackfillCallback? onBackfillRequested;

  /// Fired once per detected gap; useful for diagnostics/telemetry.
  BoardGapCallback? onGapDetected;

  /// Optional non-fatal warning sink (parse warnings, unknown targets, gaps).
  void Function(String warning)? onWarning;

  final List<String> _warnings = <String>[];

  /// Current immutable board document.
  BoardDocument get document => _document;

  /// Live speech-highlight state: elementId → matched board-token indexes
  /// (see speech_word_highlight.dart). Painters draw those words with a
  /// highlight backdrop while the tutor speaks them.
  Map<String, Set<int>> _speechTokenHighlights = const <String, Set<int>>{};
  Map<String, Set<int>> get speechTokenHighlights => _speechTokenHighlights;

  void setSpeechTokenHighlights(Map<String, Set<int>> next) {
    if (_disposed) return;
    if (_highlightsEqual(_speechTokenHighlights, next)) return;
    _speechTokenHighlights = next;
    notifyListeners();
  }

  static bool _highlightsEqual(
      Map<String, Set<int>> a, Map<String, Set<int>> b) {
    if (a.length != b.length) return false;
    for (final entry in a.entries) {
      final other = b[entry.key];
      if (other == null || other.length != entry.value.length) return false;
      if (!entry.value.every(other.contains)) return false;
    }
    return true;
  }

  /// Union of live element bounds, preferring real TextPainter measurements.
  ///
  /// Used by focus and viewport clamping so wrapped/mobile text is never
  /// treated as its older declared (pre-measurement) box.
  BoardRect? measuredContentBounds({
    double verticalExtent = 1.0,
    bool clampToExtent = true,
  }) {
    final aliveIds = document.visibleElements.map((e) => e.elementId).toSet();
    renderCache.bounds.retainOnly(aliveIds);
    final measured = Map<String, BoardRect>.fromEntries(
      renderCache.bounds.entries,
    );
    // The viewport asks for raw bounds when growing its virtual extent. If we
    // clamp here, content below the old extent can never extend the extent.
    return document.boundsOf(
      aliveIds,
      measuredBounds: measured,
      verticalExtent: verticalExtent,
      clampToExtent: clampToExtent,
    );
  }

  /// Last event sequence reduced into [document].
  int get appliedSequence => _document.lastSequence;

  /// True while a reveal/move animation is in flight.
  bool get isAnimating => _scheduler.isAnimating || _currentEvent != null;

  /// The draw_plan element currently being "drawn into" by the waiting pen,
  /// or null when no progressive illustration is pending.
  String? get waitingPenElementId => _waitingPenElementId;

  /// Reserved region (normalized board rect) for the waiting pen, if any.
  BoardRect? get waitingPenRegion => _waitingPenRegion;

  /// Partial SVG being streamed for the in-progress drawing (null when none).
  String? get drawingStreamSvg => _drawingStreamSvg;
  /// Last decoded partial SVG to keep on screen while a newer partial decodes.
  String? get drawingStreamFallbackSvg => _drawingStreamFallbackSvg;
  BoardRect? get drawingStreamRegion => _drawingStreamRegion ?? _waitingPenRegion;

  /// Whether the waiting pen is in a subtle retry/error state (drawing failed).
  bool get waitingPenFailed => _waitingPenFailed;

  /// Request id correlating the waiting pen with its drawing request, if any.
  String? get waitingPenRequestId => _waitingPenRequestId;

  /// The element id whose reveal the handwriting pen is currently following,
  /// or null when nothing is being written.
  String? get writingPenElementId => _writingPenElementId;

  /// Animation frame notifier for layout layers (one ticker for the whole board).
  Listenable get repaint => _scheduler.repaint;

  /// Ask painters to repaint without changing document state (e.g. when an
  /// asynchronously decoded SVG illustration becomes ready).
  void notifyRepaint() => _scheduler.notifyFrame();

  /// The reveal clock, read by the layer painters for per-element progress.
  BoardAnimationScheduler get animations => _scheduler;

  /// Ordered event queue (gap buffering, dedupe, backfill detection).
  BoardEventQueue get queue => _queue;

  bool get hasGap => _queue.hasGap;

  bool get hasPendingEvents => _queue.pendingCount > 0;

  int get queuedEventCount => _queue.pendingCount;

  /// Whether newly applied events animate (`false` = instant apply, e.g.
  /// reduced-motion or replay).
  bool get animationsEnabled => _animationsEnabled;

  set animationsEnabled(bool value) {
    if (_animationsEnabled == value) return;
    _animationsEnabled = value;
    if (!value) {
      _scheduler.cancelAll();
      // cancelAll drops completion callbacks, so a mid-reveal event would
      // otherwise leave _currentEvent set and stall the queue forever.
      _currentEvent = null;
      _pump();
    }
  }

  /// Recent non-fatal warnings (bounded, newest last).
  List<String> get warnings => List<String>.unmodifiable(_warnings);

  /// Pauses the reveal clock without losing animation state (used while the
  /// app is backgrounded). Animations never block audio.
  void pauseAnimations() {
    if (_disposed) return;
    _scheduler.pause();
  }

  /// Resumes a clock frozen by [pauseAnimations] and drains any queued events.
  void resumeAnimations() {
    if (_disposed) return;
    _scheduler.resume();
    _pump();
  }

  /// Replaces the document with a snapshot (e.g. `session.ready` / REST resume).
  void loadSnapshot(BoardDocument? doc) {
    if (_disposed) return;
    final base = doc ?? BoardDocument.empty();
    _scheduler.cancelAll();
    _scheduler.stopAmbient();
    _currentEvent = null;
    _clearWaitingPen();
    _writingPenElementId = null;
    _document = base;
    _queue.reset(base.lastSequence);
    _instantEventIds.clear();
    // Restored snapshots replace every element revision at the same ids. Old
    // TextPainter measurements must not survive the replacement.
    renderCache.resetForSnapshot();
    // Snapshot replacement must invalidate the painter even when the sequence
    // is unchanged (e.g. a full restore at the same revision).
    _scheduler.notifyFrame();
    _warnForUnrelatedOverlaps(base);
    notifyListeners();
  }

  /// Applies every event in [documents] order into a fresh document without
  /// animation — convenience for replay/restore screens and tests.
  void loadReplay(List<BoardEvent> events) {
    if (_disposed) return;
    final replay =
        BoardDocument.empty(sessionId: _document.sessionId).applyAll(events);
    loadSnapshot(replay);
  }

  /// Starts asynchronous work that the element will need when its turn comes.
  ///
  /// SVG illustrations are decoded off the main render path today only when
  /// they first paint; decoding at enqueue time overlaps the decode with the
  /// reveal queue, so the illustration shows the moment it is reached.
  void _prewarm(BoardEvent event) {
    if (event.kind != BoardEventType.svgIllustration) return;
    final svg = event.payload['svg'];
    if (svg is String && svg.isNotEmpty) {
      SvgPictureCache.instance.request(svg);
    }
  }

  /// Enqueues a live event: ordered, deduplicated, gap-buffered.
  void enqueue(BoardEvent event) {
    if (_disposed || !_acceptsEvent(event)) return;
    final accepted = _queue.enqueue(event);
    if (accepted) {
      _prewarm(event);
      _pump();
    }
  }

  /// Enqueues a batch (`board.events` replay frame).
  void enqueueAll(List<BoardEvent> events) {
    if (_disposed) return;
    for (final event in events) {
      if (!_acceptsEvent(event)) continue;
      _queue.enqueue(event);
      _prewarm(event);
    }
    _pump();
  }

  /// Skips every buffered event up to [sequence] without rendering it.
  ///
  /// Used when speech-synchronized reveals are cancelled (student barge-in /
  /// response cancelled): the held events belong to speech the student will
  /// never hear, so they are dropped, while already-committed board content
  /// is untouched. The queue watermark advances so later sequences stay live.
  void skipSequencesUpTo(int sequence) {
    if (_disposed || sequence <= 0) return;
    if (_queue.discardUpTo(sequence)) {
      _pump();
    }
  }

  /// A foreign-session event is a reducer no-op. Filtering it before the queue
  /// keeps `queue.appliedSequence` in lockstep with the document: otherwise a
  /// valid event sharing its sequence would be rejected forever.
  bool _acceptsEvent(BoardEvent event) {
    if (event.sequence <= appliedSequence) return false;
    return _document.sessionId.isEmpty ||
        event.sessionId.isEmpty ||
        event.sessionId == _document.sessionId;
  }

  /// Applies reconnect backfill events instantly (no reveal animation), as they
  /// are catch-up history rather than live teaching beats (CONTRACTS §6).
  void backfill(List<BoardEvent> events) {
    if (_disposed) return;
    if (_currentEvent != null) {
      // Backfill supersedes every live teaching beat, not just the current one.
      _scheduler.cancelAll();
      _currentEvent = null;
    }
    final sorted = events.toList(growable: false)
      ..sort((a, b) => a.sequence.compareTo(b.sequence));
    for (final event in sorted) {
      if (!_acceptsEvent(event)) continue;
      _instantEventIds.add(event.eventId);
      _queue.enqueue(event);
      _prewarm(event);
    }
    _pump();
  }

  /// Completes when every buffered event has been reduced and all reveals are
  /// finished. An unresolved sequence gap is treated as drained: the transport
  /// has already been asked to backfill it via [onBackfillRequested]. When the
  /// animation clock is paused, reveals cannot advance, so this returns after a
  /// short grace period instead of waiting forever.
  Future<void> waitForIdle() async {
    while (!_disposed) {
      _pump();
      if (!isAnimating) {
        if (!hasPendingEvents ||
            hasGap ||
            _queue.paused ||
            _scheduler.isPaused) {
          return;
        }
        // Dependency holds are released by the queue's grace timer; yield so
        // that timer can make progress without spinning the caller's isolate.
        await Future<void>.delayed(const Duration(milliseconds: 16));
        continue;
      }
      // A paused clock has no ticks to complete the scheduler's idle future.
      // Yield once for a possible immediate resume, then stop waiting instead
      // of stranding callers behind an animation that cannot advance.
      if (_scheduler.isPaused) {
        await Future<void>.delayed(const Duration(milliseconds: 50));
        if (_scheduler.isPaused) return;
        continue;
      }
      await _scheduler.waitForIdle().timeout(
            const Duration(milliseconds: 50),
            onTimeout: () {},
          );
    }
  }

  /// Test/debug helper: advances the animation clock without a real ticker.
  @visibleForTesting
  void debugTick(Duration delta) {
    _scheduler.debugAdvanceClock(delta);
  }

  void _handleBackfillRequest(int afterSequence) {
    _warn('sequence gap after $afterSequence; requested backfill');
    onBackfillRequested?.call(afterSequence);
  }

  void _handleSchedulerIdle() {
    if (_disposed) return;
    _pump();
  }

  /// Core pump: applies contiguous queued events one teaching beat at a time.
  ///
  /// Instant operations (animate:false, backfill, erase/clear, no visual
  /// element) are drained synchronously; the first animated event starts its
  /// reveal and the pump pauses until [BoardAnimationScheduler] completes it.
  void _pump() {
    if (_pumping || _disposed) return;
    _pumping = true;
    var documentChanged = false;
    try {
      while (_currentEvent == null) {
        final event = _queue.peekNext();
        if (event == null) break;
        final before = _document;
        final elementId = event.elementId;
        final beforeElement = elementId == null ? null : before[elementId];
        _queue.markApplied(event);
        final updated = before.apply(event);
        final advanced = updated.lastSequence != before.lastSequence;
        _document = updated;
        if (!advanced) continue;
        documentChanged = true;
        _collectEventWarnings(event);
        _maybeStartWaitingPen(event, updated);
        _currentEvent = event;
        // Consume the instant marker only when the event is actually applied.
        // A backfilled event blocked behind a gap must keep its marker until
        // the missing sequence arrives.
        final instant = _instantEventIds.remove(event.eventId);
        final kind = event.kind;

        if (kind == BoardEventType.clear) {
          _scheduler.cancelAll();
          _currentEvent = null;
          continue;
        }
        if (kind == BoardEventType.erase) {
          _cancelAnimationsRemovedBy(updated, event.sequence);
          _currentEvent = null;
          continue;
        }
        if (kind == BoardEventType.eraseElement) {
          final erased = event.elementId;
          if (erased != null) _scheduler.cancelElement(erased);
          _currentEvent = null;
          continue;
        }

        final targetElementId = _elementIdFor(event, updated);
        final element =
            targetElementId == null ? null : updated[targetElementId];
        final shouldAnimate = _animationsEnabled &&
            event.animate &&
            !instant &&
            element != null &&
            element.isVisible &&
            event.layer > 0;
        if (!shouldAnimate) {
          _currentEvent = null;
          continue;
        }

        var duration = element.requestedDurationMs == null
            ? null
            : Duration(milliseconds: element.requestedDurationMs!);
        // Never let chalk animation fall behind the tutor: when events are
        // already waiting, cap the current reveal so the board catches up
        // (the SVG illustration in particular appears as soon as its
        // preceding beat finishes instead of queueing seconds behind).
        final backlog = _queue.pendingCount;
        if (backlog > 0 && kind != BoardEventType.svgIllustration) {
          final cap = backlog >= 4
              ? const Duration(milliseconds: 220)
              : backlog >= 2
                  ? const Duration(milliseconds: 320)
                  : const Duration(milliseconds: 450);
          final effective = duration ??
              BoardAnimationScheduler.defaultDurationFor(kind);
          if (effective > cap) duration = cap;
        }
        if (kind == BoardEventType.moveElement) {
          final from = beforeElement?.position;
          final to = element.position;
          if (from == null || to == null || from == to) {
            _currentEvent = null;
            continue;
          }
          _scheduler.move(
            elementId: element.elementId,
            level: element.level,
            from: from,
            to: to,
            duration: duration,
            onComplete: () => _handleRevealCompleted(event),
          );
        } else {
          _scheduler.reveal(
            event: event,
            elementId: element.elementId,
            level: element.level,
            duration: duration,
            onComplete: () => _handleRevealCompleted(event),
          );
          // The handwriting pen follows the element actually being revealed.
          if (_isWritingPenKind(kind)) {
            _writingPenElementId = element.elementId;
          }
        }
        // A zero-duration reveal completes synchronously inside the call above;
        // the nested pump is suppressed by _pumping, so continue here instead
        // of leaving the loop waiting for a ticker that will never start.
        if (_currentEvent != null) break;
      }
    } finally {
      _pumping = false;
      if (documentChanged && !_disposed) {
        _scheduler.notifyFrame();
        notifyListeners();
      }
    }
  }

  void _handleRevealCompleted([BoardEvent? completed]) {
    if (_disposed) return;
    if (completed != null && !identical(completed, _currentEvent)) return;
    _currentEvent = null;
    // A draw_plan / svg_illustration reveal completing means real drawing content is visible.
    if (completed != null &&
        (completed.kind == BoardEventType.drawPlan ||
            completed.kind == BoardEventType.svgIllustration) &&
        (_waitingPenElementId == null ||
            _waitingPenElementId == completed.elementId)) {
      // For SVG illustrations, keep the stream preview until the final SVG
      // is decoded and the painter can hand off without a blank frame.
      final keepPreview = completed.kind == BoardEventType.svgIllustration &&
          _drawingStreamSvg != null;
      _clearWaitingPen(keepStreamPreview: keepPreview);
      if (keepPreview) {
        _scheduleStreamPreviewHandoff();
      }
    }
    // The handwriting pen leaves when the followed element finishes revealing.
    if (_writingPenElementId == completed?.elementId) {
      _writingPenElementId = null;
    }
    // Ambient ticking exists only for the waiting pen or optional draw-plan
    // motion; once nothing is revealing and no waiting pen remains, stop it
    // so the ticker can never spin forever.
    if (_waitingPenRegion == null && _drawingStreamSvg == null && !_scheduler.isAnimating) {
      _scheduler.stopAmbient();
    }
    _pump();
  }

  /// Stops the waiting pen as soon as actual drawing content starts.
  void _maybeStartWaitingPen(BoardEvent event, BoardDocument updated) {
    // Real drawing content arriving retires the waiting pen immediately.
    if (event.kind == BoardEventType.drawPlan ||
        event.kind == BoardEventType.svgIllustration) {
      // Keep the streaming preview visible until the final element can be
      // painted reliably (decoded SVG / ready plan). This avoids the
      // preview-vanishes-then-final-appears glitch.
      final finalSvg = event.kind == BoardEventType.svgIllustration
          ? event.payload['svg']?.toString()
          : null;
      if (finalSvg != null && finalSvg.trim().isNotEmpty) {
        final old = _drawingStreamSvg;
        if (old != null && old != finalSvg && SvgPictureCache.instance.get(old) != null) {
          _drawingStreamFallbackSvg = old;
        }
        _drawingStreamSvg = finalSvg;
        _drawingStreamRequestId ??= event.elementId;
        final region = BoardRect.tryParse(event.payload['region']);
        if (region != null) {
          _drawingStreamRegion = region;
          _waitingPenRegion = null;
        }
        _waitingPenTimeout?.cancel();
        _waitingPenTimeout = null;
        _waitingPenFailed = false;
        _waitingPenElementId = event.elementId;
        // Ensure the final SVG is decoding so handoff is seamless.
        SvgPictureCache.instance.request(finalSvg);
        _scheduleStreamPreviewHandoff();
      } else {
        // Non-SVG drawing (plan) or missing svg: drop preview but keep calm.
        _clearWaitingPen(keepStreamPreview: false);
      }

      // A plan with optional subtle motion needs the ambient ticker to keep
      // repainting; static illustrations do not.
      if (event.kind == BoardEventType.drawPlan) {
        final elements = event.payload['elements'];
        if (elements is List &&
            elements.any((item) => item is Map && item['animation'] is Map)) {
          _scheduler.startAmbient();
        }
      }
      return;
    }
  }

  void _clearWaitingPen({bool keepStreamPreview = false}) {
    _waitingPenTimeout?.cancel();
    _waitingPenTimeout = null;
    final had = _waitingPenRegion != null || _waitingPenFailed || _drawingStreamSvg != null;
    _waitingPenRegion = null;
    _waitingPenElementId = null;
    _waitingPenRequestId = null;
    _waitingPenFailed = false;
    if (!keepStreamPreview) {
      _drawingStreamSvg = null;
      _drawingStreamFallbackSvg = null;
      _drawingStreamRequestId = null;
      _drawingStreamRegion = null;
    }
    _scheduler.stopAmbient();
    if (had) notifyListeners();
  }

  /// Clears the streaming preview only after the final SVG is decoded (or after
  /// a bounded fallback) so the board never flashes empty between preview and
  /// the committed svg element.
  void _scheduleStreamPreviewHandoff({int attempt = 0}) {
    final svg = _drawingStreamSvg;
    if (svg == null) return;
    final decoded = SvgPictureCache.instance.get(svg);
    final failed = SvgPictureCache.instance.hasFailed(svg);
    if (decoded != null || failed || attempt >= 40) {
      // Give the painter one frame to show the final element before removing
      // the overlay preview.
      Future<void>.delayed(const Duration(milliseconds: 32), () {
        if (_disposed) return;
        if (_drawingStreamSvg != svg) return;
        _drawingStreamSvg = null;
        _drawingStreamFallbackSvg = null;
        _drawingStreamRequestId = null;
        _drawingStreamRegion = null;
        if (_waitingPenRegion == null && !_scheduler.isAnimating) {
          _scheduler.stopAmbient();
        }
        notifyListeners();
      });
      return;
    }
    Future<void>.delayed(const Duration(milliseconds: 50), () {
      if (_disposed) return;
      if (_drawingStreamSvg != svg) return;
      _scheduleStreamPreviewHandoff(attempt: attempt + 1);
    });
  }

  /// Called by the transport on a transient `drawing_requested` lifecycle
  /// message. Reserves the region immediately and starts the waiting pen.
  void notifyDrawingRequested({String? requestId, BoardRect? region}) {
    if (_disposed) return;
    // A new drawing request supersedes any stale preview from a previous one.
    if (requestId != null && requestId != _drawingStreamRequestId) {
      _drawingStreamSvg = null;
      _drawingStreamFallbackSvg = null;
      _drawingStreamRegion = null;
    }
    _waitingPenRequestId = requestId;
    _waitingPenFailed = false;
    _waitingPenRegion = region ?? _waitingPenRegion;
    _waitingPenTimeout?.cancel();
    _waitingPenTimeout = Timer(const Duration(seconds: 120), () {
      // The SVG event / failed / cancelled message never arrived: retire the
      // indicator instead of shimmering until the app closes.
      _clearWaitingPen();
    });
    _scheduler.startAmbient();
    notifyListeners();
  }

  /// Called on a transient `drawing_failed` lifecycle message. Shows a subtle
  /// retry/error state inside the reserved region without blocking the lesson;
  /// already-committed batches remain visible.
  void notifyDrawingFailed({String? requestId}) {
    if (_disposed) return;
    if (_waitingPenRegion == null) return;
    _waitingPenFailed = true;
    _scheduler.stopAmbient();
    notifyListeners();
  }

  /// Called on a transient `drawing_cancelled` lifecycle message. Removes the
  /// indicator; already-committed batches remain visible.
  void notifyDrawingCancelled({String? requestId}) {
    if (_disposed) return;
    _clearWaitingPen();
  }

  /// Called on a transient `drawing_stream` lifecycle message carrying a
  /// progressively assembled partial SVG (mounted shell + completed <g> groups).
  void notifyDrawingStream({String? requestId, String? svgPartial, BoardRect? region}) {
    if (_disposed) return;
    if (svgPartial == null || svgPartial.trim().isEmpty) return;
    final old = _drawingStreamSvg;
    if (old != null && old != svgPartial && SvgPictureCache.instance.get(old) != null) {
      _drawingStreamFallbackSvg = old;
    }
    _drawingStreamRequestId = requestId ?? _drawingStreamRequestId;
    _drawingStreamSvg = svgPartial;
    if (region != null) {
      _drawingStreamRegion = region;
      _waitingPenRegion ??= region;
    }
    _waitingPenFailed = false;
    // Decode early so the next paint can swap without a blank frame.
    SvgPictureCache.instance.request(svgPartial);
    // Keep ambient scheduler alive so the painter repaints as frames arrive.
    _scheduler.startAmbient();
    notifyListeners();
  }

  /// True for element kinds the handwriting pen follows while they are being
  /// revealed: prose, definitions, bullets, equations and drawn strokes.
  bool _isWritingPenKind(BoardEventType kind) {
    switch (kind) {
      case BoardEventType.writeText:
      case BoardEventType.writeHeading:
      case BoardEventType.writeDefinition:
      case BoardEventType.writeBulletList:
      case BoardEventType.writeEquation:
      case BoardEventType.updateText:
      case BoardEventType.updateEquation:
      case BoardEventType.drawPath:
      case BoardEventType.drawLine:
      case BoardEventType.drawArrow:
      case BoardEventType.drawShape:
      case BoardEventType.drawDiagram:
      case BoardEventType.addGraphLabel:
        return true;
      case BoardEventType.drawPlan:
      case BoardEventType.extendDrawPlan:
      case BoardEventType.createCoordinateSystem:
      case BoardEventType.plotFunction:
      case BoardEventType.plotPoints:
      case BoardEventType.highlight:
      case BoardEventType.highlightEquation:
      case BoardEventType.erase:
      case BoardEventType.eraseElement:
      case BoardEventType.clear:
      case BoardEventType.moveElement:
      case BoardEventType.viewportFocus:
      case BoardEventType.unknown:
      default:
        return false;
    }
  }

  void _cancelAnimationsRemovedBy(BoardDocument updated, int sequence) {
    for (final element in updated.elements.values) {
      if (element.removedAtSequence == sequence) {
        _scheduler.cancelElement(element.elementId);
      }
    }
  }

  /// Resolves the element id created/updated by [event] in [document].
  String? _elementIdFor(BoardEvent event, BoardDocument document) {
    // Annotation events carry an explicit *target* id but create a separate
    // annotation element. Prefer the element created by this sequence so the
    // reveal animates the visible annotation, not the already-painted target.
    for (final element in document.elements.values) {
      if (element.createdSequence == event.sequence) return element.elementId;
    }
    final explicit = event.elementId;
    if (explicit != null && document[explicit] != null) return explicit;
    return explicit;
  }

  void _collectEventWarnings(BoardEvent event) {
    for (final warning in event.warnings) {
      _warn(warning);
    }
    final documentWarnings = _document.warnings;
    if (documentWarnings.isNotEmpty) {
      final latest = documentWarnings.last;
      if (!_warnings.contains(latest)) _warn(latest);
    }
    final queueWarnings = _queue.warnings;
    if (queueWarnings.isNotEmpty) {
      final latest = queueWarnings.last;
      if (!_warnings.contains(latest)) _warn(latest);
    }
  }

  /// Snapshot restore bypasses the reducer, so collision validation is done
  /// explicitly here. Grouped/parented overlaps are intentionally ignored.
  void _warnForUnrelatedOverlaps(BoardDocument document) {
    final overlaps = BoardCollisionDetector.unrelated(document.elements.values);
    if (overlaps.isEmpty) return;
    final sample = overlaps.take(2).map(
          (collision) =>
              '${collision.first.elementId}/${collision.second.elementId}',
        );
    _warn(
      'restored board has ${overlaps.length} unrelated overlap(s): '
      '${sample.join(', ')}',
    );
  }

  void _warn(String message) {
    _warnings.add(message);
    if (_warnings.length > 32) _warnings.removeAt(0);
    onWarning?.call(message);
  }

  @override
  void dispose() {
    _waitingPenTimeout?.cancel();
    if (_disposed) return;
    _disposed = true;
    _scheduler.cancelAll();
    _scheduler.dispose();
    _queue.dispose();
    renderCache.dispose();
    _document = BoardDocument.empty();
    super.dispose();
  }
}

/// Convenience getter for annotation element bounds used by tests/tools.
extension BoardDocumentAnnotationBounds on BoardDocument {
  BoardRect? annotationBounds(String elementId) {
    final element = this[elementId];
    if (element == null) return null;
    final targets = <String>[];
    final raw = element.payload['target_ids'];
    if (raw is List) {
      for (final target in raw) {
        if (target != null) targets.add(target.toString());
      }
    }
    return boundsOf(targets);
  }
}

/// Type re-export used by consumers that configure the queue's backfill hook.
typedef BlackboardBackfillCallback = void Function(int afterSequence);
