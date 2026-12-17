import 'dart:async';
import 'dart:convert';
import 'dart:math' as math;
import 'dart:typed_data';
import 'dart:ui';

import 'package:camera/camera.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart' hide ConnectionState;
import 'package:record/record.dart';

import '../../blackboard/blackboard_view.dart';
import '../../blackboard/model/board_document.dart';
import '../../blackboard/model/board_element.dart';
import '../../blackboard/model/board_event.dart';
import '../../blackboard/model/board_geometry.dart';
import '../../blackboard/runtime/blackboard_controller.dart';
import '../../blackboard/runtime/board_reveal_coordinator.dart';
import '../../blackboard/runtime/speech_word_highlight.dart';
import '../../blackboard/runtime/board_fullness_detector.dart';
import '../../blackboard/runtime/board_viewport_controller.dart';
import '../../blackboard/runtime/board_vertical_layout.dart';
import '../../core/theme.dart';
import '../../core/widgets/pwony_icons.dart';
import '../../core/widgets/glass_widgets.dart';
import '../../services/realtime_client.dart';
import '../subscription/subscription_screen.dart';
import 'ai_audio_playback.dart';
import 'widgets/tutor_avatar_overlay.dart';
import 'mic_capture_gate.dart';
import 'push_to_talk.dart';

/// Live classroom screen: immersive full-screen blackboard experience.
class LiveScreen extends StatefulWidget {
  const LiveScreen({super.key, required this.client});

  final RealtimeClient client;

  @override
  State<LiveScreen> createState() => _LiveScreenState();
}

enum _MicPhase { idle, starting, listening, submitting }

class _LiveScreenState extends State<LiveScreen>
    with WidgetsBindingObserver, TickerProviderStateMixin {
  String? _lessonId;
  bool _connecting = false;
  String? _error;
  String _connectionStatus = 'Connecting to Qwen model...';
  String _connectionDetail = 'Starting realtime classroom session...';
  double? _connectionProgress;
  bool _waitingForTutor = false;

  /// The connecting loader stays up until the first AI response (tutor
  /// audio or a live board event) actually arrives — session.ready alone
  /// is only the transport handshake, not the tutor responding.
  bool _loaderActive = true;
  bool _firstAiResponseReceived = false;
  bool _receivedTeachingContent = false;
  bool _receivedBoardContent = false;
  bool _tutorAudioStarted = false;
  String _startupStatusMessage = 'Preparing your first lesson...';
  Timer? _tutorStartTimer;
  Timer? _connectProgressTimer;

  final AudioRecorder _recorder = AudioRecorder();
  StreamSubscription<Uint8List>? _audioStreamSub;

  /// Recorder stream started synchronously inside the mic-enable tap
  /// (browser gesture credit). Consumed by the next _startListening; if
  /// that flow aborts first, _discardGestureStream releases the device.
  Future<Stream<Uint8List>>? _gestureStreamFuture;

  /// Serializes every mic start/stop behind one chain. Concurrent
  /// unawaited stop calls (error handler, lifecycle, dispose, submit)
  /// previously raced the recorder: double stop() reaches the browser
  /// worklet twice and throws uncaught flush errors. [_micGeneration]
  /// invalidates stream/amplitude callbacks the moment a stop begins,
  /// so no callback can fire into a torn-down session.
  Future<void> _micOpChain = Future<void>.value();
  int _micGeneration = 0;

  Future<void> _enqueueMicOp(Future<void> Function() op) {
    final run = _micOpChain.then((_) => op()).catchError(
      (Object error, StackTrace stack) {
        debugPrint('[LiveScreen] mic lifecycle op failed: $error\n$stack');
      },
    );
    _micOpChain = run;
    return run;
  }

  StreamSubscription<Amplitude>? _amplitudeSub;
  bool _speechDetected = false;
  // Manual-turn mic: an answer window opens when the backend sends mic.unlock
  // after an explicit, answer-requiring teacher question. Outside that
  // window the student may still press the mic at any time to barge in; that
  // mints a local barge-in turn (_micBargeInTurn) with its own request id.
  bool _micContinuous = false;
  bool _micUnlockedForQuestion = false;
  bool _micBargeInTurn = false;

  /// Provider semantic VAD negotiated for this session (session.ready /
  /// mic.unlock turn_detection). Local silence detection remains the
  /// fallback when the provider does not end the turn first.
  bool _serverVadEnabled = false;

  /// Hands-free mode: the microphone is always open and turns are opened
  /// automatically, so there is no on-screen mic button.
  bool _autoMicEnabled = true;

  /// Browsers require a real user gesture before audio capture can start.
  /// One tap enables the always-on mic; after that there is no mic button.
  bool _micGestureEnabled = false;
  bool _showMicEnableModal = false;
  bool _endingSession = false;
  Completer<void>? _sessionEndCompleter;
  // Subscription billing: latest tick values + one-shot alert guard.
  bool _billingAlertShowing = false;
  String? _billingReason;
  String? _billingPeriodEnd;
  bool _micFirstFrameReported = false;
  DateTime? _lastMicDiagAt;
  Timer? _autoMicRestartTimer;
  int _autoBargeSpeechWindows = 0;
  DateTime? _lastAutoBargeInAt;
  String? _activeMicRequestId;
  double _noiseFloorDb = -70.0;
  bool _submittingTurn = false;
  DateTime? _speechStartedAt;
  DateTime? _lastVoiceAt;
  Timer? _vadTimer;
  // Anti-self-listening: capture is suspended while tutor speaks / during the
  // post-playback echo-decay transition; frames during transition are dropped.
  bool _micCaptureSuspended = false;
  // (suspend serialization lives in _micOpChain; see _suspendMicCapture)
  DateTime? _micResumeAt;
  int _consecutiveSpeechWindows = 0;
  bool _tutorPlayingLogged = false;

  /// Portable push-to-talk guards: one commit per press, no stale audio.
  final PushToTalkController _ptt = PushToTalkController();

  /// Avelut-style anti-echo / anti-self-listen gate (shared pure logic).
  final MicCaptureGate _micGate = MicCaptureGate();
  final List<double> _waveLevels = List<double>.filled(18, 0.08);
  double _tutorAudioLevel = 0.0;

  _MicPhase _micPhase = _MicPhase.idle;

  bool _cameraOpening = false;
  bool _cameraActive = false;
  bool _imageSubmitting = false;
  CameraController? _cameraController;
  String? _cameraError;

  late final BlackboardController _boardController;
  late final BoardViewportController _viewportController;
  BoardFullnessSnapshot? _lastBoardFullness;
  String? _lastFullnessKey;
  int _reportedFullSequence = -1;
  int _reportedFullExtentMillis = -1;
  late final AnimationController _pulseController;
  late final AiAudioPlaybackController _audioPlayback;

  /// Speech-synchronized board reveal: live board events are held here and
  /// released to [_boardController] only when actual audio playback reaches
  /// their spoken anchor phrase.
  late final BoardRevealCoordinator _boardSync;

  /// Automatic fresh-board shift: when the visible board fills (text reaches
  /// the bottom of the viewport), the board slides left off-screen while the
  /// server-owned clear (board.clear) produces a blank board.
  late final AnimationController _boardShiftController;
  bool _shiftingBoard = false;
  bool _boardShiftClearApplied = false;
  Timer? _boardShiftTimeoutTimer;

  /// Frozen snapshot of the outgoing page, rendered sliding left during a
  /// page transition while the fresh page slides in from the right.
  BlackboardController? _transitionOldPageController;

  /// Blank controller rendered on the right until the transition lands.
  late final BlackboardController _blankTransitionController;

  /// Client-initiated page-transition handshake state (idempotent id).
  String? _pendingTransitionId;
  int _pendingTransitionAtSequence = -1;
  bool _pendingTransitionClientInitiated = false;
  int _transitionRetryCount = 0;
  int _transitionExpectedToPage = -1;
  final Set<String> _ackedTransitionIds = <String>{};

  Size? _lastViewportSize;
  BoardRect? _avatarExclusionRect;
  bool _boundsSyncScheduled = false;
  bool _boundsSyncFollow = false;
  double _gestureBaseScale = 1.0;
  bool _isScaling = false;

  StreamSubscription<ConnectionState>? _connSub;
  StreamSubscription<String>? _errSub;
  StreamSubscription<RealtimeMessage>? _msgSub;

  static const Duration _silenceThreshold = Duration(milliseconds: 1400);
  static const Duration _maxListeningDuration = Duration(seconds: 20);
  static const double _speechDbThreshold = -52; // sensitive to quiet voices
  /// Acoustic echo-decay after native output drains before mic re-opens.
  /// Keep this generous to prevent tutor speaker audio from being picked up.
  static const Duration defaultEchoDecay = Duration(milliseconds: 1200);

  /// Short residual decay after an explicit barge-in: playback was stopped
  /// (not drained naturally), so only the room tail remains. Frames are
  /// gated (not forwarded) during it while the recorder is already running.
  static const Duration bargeInEchoDecay = Duration(milliseconds: 300);

  /// Configurable acoustic echo-decay period (Dart API; not user UI).
  Duration echoDecay = defaultEchoDecay;

  /// Consecutive speech windows required before "student speech confirmed"
  /// (a single loud spike is never sufficient).
  static const int _minSpeechWindows = 3;

  /// Extra confidence margin above the noise floor for genuine speech.
  static const double _speechConfidenceMarginDb = 6.0;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _boardController = BlackboardController();
    _boardController.addListener(_syncCanvasViewport);
    _blankTransitionController = BlackboardController();
    _viewportController = BoardViewportController(tickerProvider: this);
    _viewportController.addListener(_onCanvasViewportChanged);
    // Track board content bounds so the viewport can clamp panning.
    _boardController.addListener(() {
      if (!mounted) return;
      _maybeFinishBoardShiftAfterClear();
      _syncBoardViewportBounds();
      // Measured bounds are written during paint; check after that frame.
      _scheduleBoardBoundsSync(follow: true);
    });
    _boardController.renderCache.bounds.onChanged = _handleRenderBoundsChanged;
    _viewportController.addListener(_recheckBoardFullness);
    _boardController.onBackfillRequested = (afterSequence) {
      unawaited(widget.client.backfill(afterSequence: afterSequence));
    };
    _pulseController = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 1200),
    )..repeat(reverse: true);
    _boardShiftController = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 450),
    )..addStatusListener(_onBoardShiftStatus);
    _audioPlayback = AiAudioPlaybackController();
    _audioPlayback.addListener(_onPlaybackChanged);
    _boardSync = BoardRevealCoordinator(
      onRelease: _releaseBoardEventToController,
      onSkipSequences: _boardController.skipSequencesUpTo,
    );
    _audioPlayback.onPlaybackProgress = (snapshot) {
      _boardSync.onPlaybackProgress(
        BoardPlaybackProgress(
          responseId: snapshot.responseId,
          playedSamples: snapshot.playedSamples,
          fedSamples: snapshot.fedSamples,
          enqueuedSamples: snapshot.enqueuedSamples,
          totalSamples: snapshot.totalSamples,
          sampleRate: snapshot.sampleRate,
          isPlaying: snapshot.isPlaying,
          isPaused: snapshot.isPaused,
          nativeDrained: snapshot.nativeDrained,
          doneReceived: snapshot.responseId != null &&
              _audioPlayback.debugIsDoneKnown(snapshot.responseId!),
        ),
      );
    };
    _lessonId = widget.client.lessonId;
    _connecting = widget.client.state == ConnectionState.connecting;
    _syncConnectionUi(widget.client.state);

    _connSub = widget.client.connectionState.listen((state) {
      if (!mounted) return;
      if (state == ConnectionState.disconnected ||
          state == ConnectionState.error ||
          state == ConnectionState.connecting ||
          state == ConnectionState.interrupted) {
        _boardSync.cancelAllPending();
        if (_shiftingBoard) _finishBoardShift(clearApplied: false);
        _boardController.setPreviewDocument(null);
        unawaited(_audioPlayback.reset(endState: AiPlaybackState.interrupted));
      }
      setState(() {
        _lessonId ??= widget.client.lessonId;
        _syncConnectionUi(state);
        switch (state) {
          case ConnectionState.connected:
            _error = null;
            // The microphone stays locked until a direct teacher question
            // arrives as mic.unlock.
            break;
          case ConnectionState.connecting:
            break;
          case ConnectionState.interrupted:
            _error = 'Another device took over this lesson.';
          case ConnectionState.error:
          case ConnectionState.disconnected:
            break;
        }
      });
    });
    _errSub = widget.client.errors.listen((message) {
      if (!mounted) return;
      final lower = message.toLowerCase();
      final isStartupDelay = lower.contains('not started drawing yet') ||
          lower.contains('tutor_start_delayed') ||
          lower.contains('first board visual is still being prepared');
      if (isStartupDelay && !_receivedBoardContent) {
        setState(() {
          _startupStatusMessage = _tutorAudioStarted
              ? 'Writing the first board text...'
              : 'Preparing your first lesson...';
          _waitingForTutor = true;
          // Do not show a scary centered error for startup delays.
          _error = null;
        });
        return;
      }
      setState(() => _error = message);
    });
    _msgSub = widget.client.messages.listen(_handleMessage);
    // Restore any previously saved board for this lesson/topic. The server
    // persists board events + snapshots; explicitly request the snapshot so a
    // session.ready emitted before this listener attached is not lost.
    unawaited(widget.client.requestSnapshot());
  }

  @override
  void dispose() {
    WidgetsBinding.instance.removeObserver(this);
    _vadTimer?.cancel();
    _autoMicRestartTimer?.cancel();
    if (_sessionEndCompleter != null && !_sessionEndCompleter!.isCompleted) {
      _sessionEndCompleter!.complete();
    }
    _connectProgressTimer?.cancel();
    _tutorStartTimer?.cancel();
    _boardShiftTimeoutTimer?.cancel();
    unawaited(_connSub?.cancel());
    unawaited(_errSub?.cancel());
    unawaited(_msgSub?.cancel());
    _micContinuous = false;
    _ptt.lock();
    _micGeneration++;
    unawaited(_stopMic(discard: true, silent: true, notifyServer: false));
    unawaited(_recorder.dispose());
    unawaited(_disposeCamera());
    unawaited(_audioPlayback.reset(endState: AiPlaybackState.idle));
    _audioPlayback.removeListener(_onPlaybackChanged);
    _audioPlayback.dispose();
    _boardSync.dispose();
    _pulseController.dispose();
    _boardShiftController.dispose();
    _transitionOldPageController?.dispose();
    _blankTransitionController.dispose();
    _viewportController.removeListener(_recheckBoardFullness);
    _boardController.renderCache.bounds.onChanged = null;
    _boardController.removeListener(_syncCanvasViewport);
    _boardController.dispose();
    _viewportController.removeListener(_onCanvasViewportChanged);
    _viewportController.dispose();
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.paused ||
        state == AppLifecycleState.inactive ||
        state == AppLifecycleState.detached) {
      // Keep session/board intact; stop mic capture to avoid leaving it active.
      if (_micPhase == _MicPhase.listening) {
        _micContinuous = false;
        unawaited(_stopMic(discard: true, silent: true, notifyServer: false));
      }
    }
  }

  bool get _canRetryConnection {
    final lessonId = _lessonId ?? widget.client.lessonId;
    return lessonId != null;
  }

  Future<void> _retryConnection() async {
    final lessonId = _lessonId ?? widget.client.lessonId;
    if (lessonId == null) return;
    setState(() {
      _error = null;
    });
    try {
      await widget.client.disconnect();
    } catch (_) {}
    await widget.client.connect(lessonId: lessonId);
  }

  /// Subscription gate ended the lesson (no entitlement, or the monthly
  /// usage spent): stop audio/mic locally, disconnect intentionally so
  /// the client never auto-reconnects against the gate, then show the
  /// alert. Its Subscribe button opens the subscription sheet; either
  /// way the live screen exits afterwards because the server ended it.
  Future<void> _showSubscriptionModal() async {
    if (_billingAlertShowing || !mounted) return;
    _billingAlertShowing = true;
    _micContinuous = false;
    unawaited(_stopMic(discard: true, silent: true, notifyServer: false));
    unawaited(_audioPlayback.reset(endState: AiPlaybackState.interrupted));
    try {
      await widget.client.disconnect();
    } catch (_) {
      // Socket may already be closed by the server after billing.exhausted.
    }
    if (!mounted) return;
    final subscribe = await showSubscriptionRequiredDialog(
      context,
      reason: _billingReason ?? '',
      periodEnd: _billingPeriodEnd,
    );
    if (!mounted) return;
    if (subscribe) {
      await showSubscriptionBottomSheet(
        context,
        config: widget.client.config,
        storage: widget.client.storage,
      );
    }
    if (mounted) {
      Navigator.of(context).pop();
    }
  }

  void _startTutorWaitTimer() {
    _tutorStartTimer?.cancel();
    _receivedTeachingContent = false;
    _receivedBoardContent = false;
    _tutorAudioStarted = false;
    _waitingForTutor = false;
    _tutorStartTimer = Timer(const Duration(seconds: 8), () {
      if (!mounted || _receivedBoardContent) return;
      setState(() {
        _waitingForTutor = true;
        if (_tutorAudioStarted) {
          _startupStatusMessage = 'Writing the first board text...';
        } else if (_receivedTeachingContent) {
          _startupStatusMessage = 'Preparing your first lesson...';
        } else {
          _startupStatusMessage = 'Waiting for tutor response...';
        }
      });
    });
  }

  void _markTeachingContentReceived({bool triggerSetState = true}) {
    final wasWaiting = _waitingForTutor;
    final oldMsg = _startupStatusMessage;
    _receivedTeachingContent = true;
    if (_receivedBoardContent) {
      _waitingForTutor = false;
      _tutorStartTimer?.cancel();
      _tutorStartTimer = null;
    } else {
      _waitingForTutor = true;
      if (_tutorAudioStarted) {
        _startupStatusMessage = 'Writing the first board text...';
      } else {
        _startupStatusMessage = 'Preparing your first lesson...';
      }
    }
    final changed =
        wasWaiting != _waitingForTutor || oldMsg != _startupStatusMessage;
    if (triggerSetState && mounted && changed) setState(() {});
  }

  void _markBoardContentReceived({bool triggerSetState = true}) {
    if (_receivedBoardContent) return;
    _receivedBoardContent = true;
    _receivedTeachingContent = true;
    _waitingForTutor = false;
    _tutorStartTimer?.cancel();
    _tutorStartTimer = null;
    if (triggerSetState && mounted) setState(() {});
  }

  /// First real AI output arrived (tutor audio delta or live board
  /// event): the connecting loader may finally clear.
  void _markFirstAiResponse() {
    if (_firstAiResponseReceived) return;
    _firstAiResponseReceived = true;
    _loaderActive = false;
    if (mounted) setState(() {});
  }

  void _syncConnectionUi(ConnectionState state) {
    switch (state) {
      case ConnectionState.connecting:
        _connecting = true;
        _loaderActive = true;
        _firstAiResponseReceived = false;
        _connectionStatus = 'Connecting to Qwen...';
        _connectionDetail = 'Establishing realtime session...';
        _connectionProgress = null; // indeterminate - no fake progress
        _connectProgressTimer?.cancel();
        _connectProgressTimer = null;
        break;
      case ConnectionState.connected:
        _connecting = false;
        // Transport is up, but the loader stays until the first AI
        // response arrives (see _markFirstAiResponse).
        if (!_firstAiResponseReceived) {
          _loaderActive = true;
          _connectionStatus = 'Connecting to Qwen...';
          _connectionDetail = _startupStatusMessage;
        }
        _connectionProgress = 1.0;
        _connectProgressTimer?.cancel();
        _connectProgressTimer = null;
        break;
      case ConnectionState.interrupted:
        _connecting = false;
        _loaderActive = false;
        _connectProgressTimer?.cancel();
        _connectProgressTimer = null;
        _connectionProgress = null;
        _tutorStartTimer?.cancel();
        _waitingForTutor = false;
        break;
      case ConnectionState.error:
      case ConnectionState.disconnected:
        _connecting = false;
        _loaderActive = false;
        _connectProgressTimer?.cancel();
        _connectProgressTimer = null;
        _connectionProgress = null;
        _tutorStartTimer?.cancel();
        _waitingForTutor = false;
        break;
    }
  }

  /// Recomputes the viewport extent from raw (unclamped) measured bounds.
  /// Clamping here would make content below the current extent invisible to
  /// the extent calculation, so auto-follow could never scroll down to it.
  void _syncBoardViewportBounds() {
    if (!mounted) return;
    final extent = _viewportController.contentExtent;
    final bounds = _boardController.measuredContentBounds(
      verticalExtent: extent,
      clampToExtent: false,
    );
    _viewportController.onContentBoundsChanged(bounds);
  }

  void _handleRenderBoundsChanged() => _scheduleBoardBoundsSync();

  void _scheduleBoardBoundsSync({bool follow = false}) {
    _boundsSyncFollow = _boundsSyncFollow || follow;
    if (_boundsSyncScheduled) return;
    _boundsSyncScheduled = true;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      _boundsSyncScheduled = false;
      final shouldFollow = _boundsSyncFollow;
      _boundsSyncFollow = false;
      if (!mounted) return;
      _syncBoardViewportBounds();
      _recheckBoardFullness();
      if (shouldFollow &&
          !_boardController.isPreviewingPage &&
          _viewportController.followLatest &&
          !_viewportController.isManuallyInteracting) {
        unawaited(
          _viewportController.followLatestContent(
            contentBounds: _viewportController.contentBounds,
            animate: true,
          ),
        );
      }
    });
  }

  /// Uses the renderer's measured bounds to decide whether the student's
  /// visible board screen is full. A report is sent at most once per sequence;
  /// the server owns the actual wipe.
  void _recheckBoardFullness() {
    if (!mounted ||
        _connecting ||
        _shiftingBoard ||
        _boardController.isPreviewingPage ||
        _boardController.isAnimating ||
        _viewportController.isManuallyInteracting) {
      return;
    }
    final document = _boardController.document;
    if (document.visibleElements.isEmpty) {
      _lastBoardFullness = null;
      _lastFullnessKey = null;
      return;
    }
    // Memoize on everything the coverage computation depends on: unchanged
    // document + measured bounds + viewport geometry means the previous
    // snapshot still holds, skipping the O(n) box collection and the
    // coverage subdivision entirely on repeat notifications.
    final extentNow = _viewportController.contentExtent;
    final rectNow = _viewportController.visibleRect;
    final fullnessKey = <Object?>[
      document.revision,
      _boardController.appliedSequence,
      _boardController.renderCache.bounds.version,
      (extentNow * 1000).round(),
      (rectNow.x * 1000).round(),
      (rectNow.y * 1000).round(),
      (rectNow.w * 1000).round(),
      (rectNow.h * 1000).round(),
      (_viewportController.scale * 1000).round(),
      (_viewportController.offset.dx * 1000).round(),
      (_viewportController.offset.dy * 1000).round(),
    ].join('|');
    if (fullnessKey == _lastFullnessKey && _lastBoardFullness != null) {
      return;
    }
    _lastFullnessKey = fullnessKey;
    final aliveIds = document.visibleElements.map((e) => e.elementId).toSet();
    _boardController.renderCache.bounds.retainOnly(aliveIds);
    final extent = _viewportController.contentExtent;
    final boxes = <BoardRect>[];
    for (final id in aliveIds) {
      final measured = _boardController.renderCache.bounds[id] ??
          document.boundsOf(<String>[id], verticalExtent: extent);
      if (measured != null && !measured.isEmpty) boxes.add(measured);
    }
    if (boxes.isEmpty) return;
    final snapshot = BoardFullnessDetector.snapshot(
      visibleRect: _viewportController.visibleRect,
      elementBounds: boxes,
      sequence: _boardController.appliedSequence,
      wasFull: _lastBoardFullness?.isFull ?? false,
      contentExtent: extent,
    );
    _lastBoardFullness = snapshot;
    if (!shouldReportViewportFull(
      snapshot,
      reportedSequence: _reportedFullSequence,
      reportedExtentMillis: _reportedFullExtentMillis,
    )) {
      return;
    }
    _reportedFullSequence = snapshot.sequence;
    _reportedFullExtentMillis = (extent * 1000).round();
    final narrow = BoardVerticalLayout.isNarrow(
      MediaQuery.sizeOf(context),
    );
    unawaited(widget.client.reportViewportFull(
      sequence: snapshot.sequence,
      coverage: snapshot.coverage,
      visibleRect: snapshot.visibleRect,
      scale: _viewportController.scale,
      offset: _viewportController.offset,
      narrow: narrow,
      contentExtent: extent,
      reason: 'scroll_bottom',
    ));
    // Automatic fresh board: ask the server (owner of the persisted page
    // state) for a fresh page. The transition event it commits drives the
    // two-page slide; nothing is cleared locally on a guess. Keyed by a
    // stable transition id so a retry never allocates a second page.
    _requestFreshPage(snapshot.sequence);
  }

  void _requestFreshPage(int sequence) {
    if (!mounted || _shiftingBoard) return;
    final live = _boardController.liveDocument;
    final transitionId = _pendingTransitionId ??
        'pt_${live.activePage}_${sequence}_${DateTime.now().microsecondsSinceEpoch}';
    final isNew = _pendingTransitionId == null;
    _pendingTransitionId = transitionId;
    _pendingTransitionAtSequence = sequence;
    _pendingTransitionClientInitiated = true;
    if (isNew) _transitionRetryCount = 0;
    debugPrint(
        '[LiveScreen] board full: requesting fresh page id=$transitionId seq=$sequence');
    unawaited(widget.client.requestPageTransition(
      transitionId: transitionId,
      atSequence: sequence,
      currentPage: live.activePage,
    ));
  }

  bool _isPageTransitionEvent(BoardEvent event) =>
      event.kind == BoardEventType.clear &&
      event.payload['page_transition'] == true;

  /// Begin the two-page slide for a committed server transition: freeze
  /// the outgoing page, slide it left while the fresh page (applied by
  /// the caller right after this) slides in from the right.
  void _beginBoardPageShift(BoardEvent event) {
    if (!mounted) return;
    final toPage = (event.payload['to_page'] as num?)?.round();
    if (!_shiftingBoard) {
      _shiftingBoard = true;
      _transitionRetryCount = 0;
      final live = _boardController.liveDocument;
      _transitionOldPageController?.dispose();
      _transitionOldPageController = BlackboardController(
        initialDocument: live.documentForPage(live.activePage),
      );
      _boardShiftController.forward(from: 0);
      debugPrint(
          '[LiveScreen] page transition slide start toPage=$toPage seq=${event.sequence}');
    }
    _boardShiftClearApplied = false;
    _transitionExpectedToPage = toPage ?? _transitionExpectedToPage;
    final transitionId = event.payload['transition_id']?.toString();
    if (transitionId != null && transitionId.isNotEmpty) {
      _pendingTransitionId = transitionId;
    }
    _boardShiftTimeoutTimer?.cancel();
  }

  void _onBoardShiftStatus(AnimationStatus status) {
    if (status != AnimationStatus.completed) return;
    if (!_shiftingBoard) return;
    if (_boardShiftClearApplied) {
      _finishBoardShift(clearApplied: true);
      return;
    }
    // Slide finished but the transition event has not applied yet (can
    // only happen for a client-requested transition still in flight):
    // hold, retry the same idempotent request, then roll back visibly
    // instead of hiding the board forever.
    _boardShiftTimeoutTimer?.cancel();
    _boardShiftTimeoutTimer = Timer(
      const Duration(milliseconds: 1500),
      () {
        if (!mounted || !_shiftingBoard || _boardShiftClearApplied) return;
        if (_pendingTransitionClientInitiated &&
            _pendingTransitionId != null &&
            _transitionRetryCount < 2) {
          _transitionRetryCount++;
          debugPrint(
              '[LiveScreen] page transition retry $_transitionRetryCount id=$_pendingTransitionId');
          unawaited(widget.client.requestPageTransition(
            transitionId: _pendingTransitionId!,
            atSequence: _pendingTransitionAtSequence,
            currentPage: _boardController.liveDocument.activePage,
          ));
          _onBoardShiftStatus(AnimationStatus.completed);
          return;
        }
        debugPrint(
            '[LiveScreen] page transition timed out; revealing current board');
        _finishBoardShift(clearApplied: false);
      },
    );
  }

  /// Called when a transition event recycles the viewport, and from the
  /// board listener whenever the document changes.
  void _maybeFinishBoardShiftAfterClear() {
    if (!_shiftingBoard || !_boardShiftClearApplied || !mounted) return;
    final active = _boardController.liveDocument.activePage;
    if (_transitionExpectedToPage >= 0 && active < _transitionExpectedToPage) {
      return;
    }
    // The transition is genuinely applied now: complete the protocol.
    final transitionId = _pendingTransitionId;
    if (transitionId != null &&
        transitionId.isNotEmpty &&
        _ackedTransitionIds.add(transitionId)) {
      while (_ackedTransitionIds.length > 32) {
        _ackedTransitionIds.remove(_ackedTransitionIds.first);
      }
      unawaited(widget.client.ackPageTransition(
        transitionId: transitionId,
        sequence: _boardController.liveDocument.lastSequence,
      ));
    }
    _finishBoardShift(clearApplied: true);
  }

  void _finishBoardShift({required bool clearApplied}) {
    _boardShiftTimeoutTimer?.cancel();
    _boardShiftTimeoutTimer = null;
    _shiftingBoard = false;
    _boardShiftClearApplied = clearApplied;
    _transitionExpectedToPage = -1;
    if (clearApplied) {
      _pendingTransitionId = null;
      _pendingTransitionClientInitiated = false;
      _transitionRetryCount = 0;
    }
    if (_boardShiftController.value != 0) {
      _boardShiftController.reset();
    }
    _transitionOldPageController?.dispose();
    _transitionOldPageController = null;
  }

  void _handleMessage(RealtimeMessage message) {
    if (!mounted) return;
    setState(() {
      _lessonId ??= widget.client.lessonId ?? message.lessonId;
    });
    switch (message.type) {
      case RealtimeMessageType.connected:
        if (mounted && _connecting) {
          setState(() {
            _connectionStatus = 'Connecting to Qwen...';
            _connectionDetail = 'Establishing realtime session...';
          });
        }
        break;
      case RealtimeMessageType.sessionReady:
        _applySessionReady(message.payload);
        _startTutorWaitTimer();
        break;
      case RealtimeMessageType.boardSnapshot:
        _applyBoardSnapshot(message.payload);
        if (_boardController.document.elements.isNotEmpty) {
          _markBoardContentReceived();
        }
        break;
      case RealtimeMessageType.boardEvent:
        _markFirstAiResponse();
        _applyBoardEvent(message.payload);
        _markBoardContentReceived();
        break;
      case RealtimeMessageType.boardEvents:
        _applyBoardEvents(message.payload);
        _markBoardContentReceived();
        break;
      case RealtimeMessageType.boardSync:
        _boardSync.onManifest(message.payload);
        final syncRid = message.payload['response_id']?.toString();
        final syncTotal = message.payload['total_samples'];
        if (syncRid != null && syncRid.isNotEmpty && syncTotal is int) {
          _audioPlayback.noteManifestTotal(syncRid, syncTotal);
        }
        break;
      case RealtimeMessageType.transcriptEntry:
        _applyTranscriptEntry(message.payload);
        break;
      case RealtimeMessageType.lessonState:
        // Lesson metadata updates are ignored by the minimal classroom UI.
        break;
      case RealtimeMessageType.teacherState:
        // Teacher state is reflected implicitly by streamed audio/playback.
        break;
      case RealtimeMessageType.audioDelta:
        _tutorAudioStarted = true;
        _markFirstAiResponse();
        _handleAudioDelta(message);
        _markTeachingContentReceived();
        break;
      case RealtimeMessageType.audioDone:
        final audioDoneResponseId = message.responseId;
        debugPrint('[LiveScreen] audio.done response=$audioDoneResponseId');
        _audioPlayback.markDone(responseId: audioDoneResponseId);
        _boardSync.onAudioDone(audioDoneResponseId);
        break;
      case RealtimeMessageType.audioTruncated:
        _boardSync.cancelResponse(_responseIdFromPayload(message.payload));
        unawaited(_audioPlayback.interrupt(
          interruptedResponseId: _responseIdFromPayload(message.payload),
          keepNewer: true,
        ));
        break;
      case RealtimeMessageType.userSpeechStarted:
        // Provider semantic VAD heard the student. When the backend flags
        // this as an interruption (a tutor response was active), flush
        // tutor playback IMMEDIATELY and drop every queued/pending chunk
        // and board reveal for the interrupted speech: the student is
        // speaking NOW over the tail, and the tail must never resume after
        // their utterance. The microphone stream is deliberately NOT
        // touched (no stop/restart, no barge-in audio.start): capture
        // stays continuous and the frames already flowing to Qwen are the
        // student's utterance. Repeated events are idempotent --
        // interrupt() re-marks the same response stale and keepNewer:false
        // only discards pre-interruption audio.
        final interruptedId = _responseIdFromPayload(message.payload);
        final isInterrupt = message.payload['interrupt'] == true;
        debugPrint(
          '[LiveScreen] user.speech_started interrupt=$isInterrupt '
          'response=$interruptedId item=${message.payload['item_id']}',
        );
        if (isInterrupt) {
          for (final snap in _audioPlayback.snapshotsForQueuedResponses()) {
            _boardSync.cancelResponse(snap.responseId);
          }
          _boardSync.cancelResponse(interruptedId);
          unawaited(_audioPlayback.interrupt(
            interruptedResponseId: interruptedId,
            keepNewer: false,
          ));
        }
        break;
      case RealtimeMessageType.drawingLifecycle:
        _applyDrawingLifecycle(message.payload);
        break;
      case RealtimeMessageType.teachingEvent:
        _handleTeachingEvent(message);
        break;
      case RealtimeMessageType.micUnlock:
        if (message.micRequiresAnswer) {
          unawaited(_unlockMicForQuestion(
            requestId: message.micRequestId ?? '',
            reason: message.micReason,
            serverVad: message.micServerVadEnabled,
          ));
        }
        break;
      case RealtimeMessageType.micLock:
        if (_autoMicEnabled &&
            _serverVadEnabled &&
            _micGestureEnabled &&
            !_endingSession &&
            _micPhase == _MicPhase.listening) {
          // Continuous capture: keep the recorder running and reopen the
          // backend turn immediately (no stop/startStream deaf gap).
          unawaited(_reopenPassiveListenNow());
        } else {
          unawaited(_lockMicLocally());
        }
        break;
      case RealtimeMessageType.billingTick:
        setState(() {
          _billingReason = message.billingReason ?? _billingReason;
          _billingPeriodEnd = message.billingPeriodEnd ?? _billingPeriodEnd;
        });
        break;
      case RealtimeMessageType.billingExhausted:
        // No entitlement / today's minutes spent: the server has ended
        // the lesson and is closing the socket (4021, no auto-reconnect).
        setState(() {
          _billingReason = message.billingReason ?? _billingReason;
          _billingPeriodEnd = message.billingPeriodEnd ?? _billingPeriodEnd;
        });
        unawaited(_showSubscriptionModal());
        break;
      case RealtimeMessageType.sessionEnded:
        if (_sessionEndCompleter != null &&
            !_sessionEndCompleter!.isCompleted) {
          _sessionEndCompleter!.complete();
        }
        unawaited(_audioPlayback.reset(endState: AiPlaybackState.completed));
        setState(() {
          _error = 'Lesson ended.';
        });
        break;
      case RealtimeMessageType.viewportFocus:
        _applyViewportFocus(message.payload);
        break;
      case RealtimeMessageType.startupStatus:
        final msg = message.payload['message']?.toString();
        final phase = message.payload['phase']?.toString();
        if (msg != null && msg.isNotEmpty) {
          setState(() {
            _startupStatusMessage = msg;
            if (_loaderActive) _connectionDetail = msg;
            if (!_receivedBoardContent) _waitingForTutor = true;
            if (phase == 'audio_started' || phase == 'recovering') {
              _receivedTeachingContent = true;
            }
          });
          if (phase == 'board_event_persisted' || phase == 'ready') {
            _markBoardContentReceived(triggerSetState: true);
          }
        }
        break;
      case RealtimeMessageType.sessionInterrupted:
        _boardSync.cancelAllPending();
        unawaited(_audioPlayback.reset(endState: AiPlaybackState.interrupted));
        _micContinuous = false;
        _micGate.lock();
        _ptt.lock();
        _micUnlockedForQuestion = false;
        _micBargeInTurn = false;
        _pendingSubmitOnListening = false;
        _activeMicRequestId = null;
        unawaited(_stopMic(discard: true, silent: true, notifyServer: false));
        break;
      default:
        break;
    }
  }

  /// Teaching envelopes from the segment engine. Board mutations still arrive
  /// as ordinary `board.event` messages; these events only drive playback,
  /// drawing indicators and interruption state.
  void _handleTeachingEvent(RealtimeMessage message) {
    final type = message.teachingEventType;
    final payload = message.teachingEventPayload;
    final operationId = message.teachingOperationId;
    switch (type) {
      case 'speech.cancelled':
      case 'tutor.interrupted':
        final utterance = payload['utterance_id']?.toString() ??
            message.teachingSegmentId;
        if (utterance != null && utterance.isNotEmpty) {
          _boardSync.cancelResponse(utterance);
          unawaited(_audioPlayback.interrupt(
            interruptedResponseId: utterance,
            keepNewer: false,
          ));
        }
        break;
      case 'board.operation.pending':
        if (payload['tool'] == 'draw') {
          _boardController.notifyDrawingRequested(
            requestId: operationId,
            region: BoardRect.tryParse(payload['region']),
          );
        }
        break;
      case 'board.operation.failed':
        _boardController.notifyDrawingFailed(requestId: operationId);
        break;
      case 'board.operation.completed':
        _boardController.notifyDrawingCancelled(requestId: operationId);
        break;
      default:
        // lesson.segment.*, board.write/svg.ready, speech.*, tutor.resumed,
        // session.recovering/restored: the board and audio streams already
        // carry the visible effects; no extra UI mutation is needed.
        break;
    }
  }

  /// Transient progressive-drawing lifecycle (never a persisted board event).
  void _applyDrawingLifecycle(Map<String, dynamic> payload) {
    final event = payload['event'] is Map
        ? Map<String, dynamic>.from(payload['event'] as Map)
        : payload;
    final type = event['type']?.toString();
    final body = event['payload'] is Map
        ? Map<String, dynamic>.from(event['payload'] as Map)
        : event;
    final requestId = body['request_id']?.toString();
    switch (type) {
      case 'drawing_requested':
        final notice = body['message']?.toString();
        if (notice != null && notice.isNotEmpty) {
          debugPrint('[LiveScreen] $notice');
        }
        final region = BoardRect.tryParse(body['region']);
        _boardController.notifyDrawingRequested(
          requestId: requestId,
          region: region,
        );
        break;
      case 'drawing_failed':
        _boardController.notifyDrawingFailed(requestId: requestId);
        break;
      case 'drawing_cancelled':
        _boardController.notifyDrawingCancelled(requestId: requestId);
        break;
      default:
        break;
    }
  }

  void _applySessionReady(Map<String, dynamic> payload) {
    final exclusion = _avatarExclusionRect;
    if (exclusion != null) {
      unawaited(widget.client.sendLayoutContext(avatarRect: exclusion));
    }
    final audio = payload['audio'];
    if (audio is Map) {
      final td = audio['turn_detection']?.toString();
      _serverVadEnabled = td != null && td.isNotEmpty && td != 'manual';
      // Manual turn detection is push-to-talk: never auto-open the mic or
      // auto-barge-in on local speech. The PTT button drives capture.
      _autoMicEnabled = _serverVadEnabled;
    }
    final board = payload['board'];
    if (board is Map<String, dynamic>) {
      _applyBoardEnvelope(board);
    } else if (board is Map) {
      _applyBoardEnvelope(Map<String, dynamic>.from(board));
    }
    if (_boardController.document.elements.isNotEmpty) {
      _markTeachingContentReceived();
    }
    // The realtime socket is now connected. Show the one-time microphone
    // modal immediately. Do NOT open the recorder here: browsers keep the
    // audio context suspended until a real user gesture, so background
    // startStream() silently yields zero frames. The modal tap starts it.
    if (mounted) setState(() => _showMicEnableModal = true);
  }

  void _applyBoardSnapshot(Map<String, dynamic> payload) {
    final board = payload['board'] ?? payload;
    if (board is Map<String, dynamic>) {
      _applyBoardEnvelope(board);
    } else if (board is Map) {
      _applyBoardEnvelope(Map<String, dynamic>.from(board));
    }
  }

  void _applyBoardEnvelope(Map<String, dynamic> envelope) {
    try {
      final doc = BoardDocument.fromSnapshotEnvelope(envelope);
      _boardSync.resetForSnapshot(doc.lastSequence);
      _boardController.loadSnapshot(doc);
      // A restored snapshot replaces element revisions at the same ids. Drop
      // the old pan/zoom and stale measurements so the restored board starts
      // from a truthful full view.
      _recycleViewportAfterClear();
      _syncCanvasViewport(jump: true);
    } catch (e) {
      // Keep board stable on malformed snapshots, but surface the actual error.
      if (!mounted) return;
      setState(() {
        _error = 'Board update failed: $e';
      });
    }
  }

  /// Coordinator sink: a synchronized reveal has reached its spoken anchor
  /// (or the event needs no synchronization). Only now does the event enter
  /// the blackboard controller's ordered queue and chalk animation.
  void _releaseBoardEventToController(BoardEvent event) {
    final isTransition = _isPageTransitionEvent(event);
    _boardController.enqueue(event);
    // Segment-engine operations are acknowledged only after the event has
    // entered the ordered board queue (never before rendering can happen).
    final operationId = event.payload['operation_id']?.toString();
    if (operationId != null && operationId.isNotEmpty) {
      unawaited(widget.client.ackBoardOperation(
        operationId: operationId,
        eventId: event.eventId,
        sequence: event.sequence,
      ));
    }
    if (isTransition) _onCanvasPageTransition(event);
    if (_isFullBoardClear(event)) _recycleViewportAfterClear();
  }

  /// A committed fresh-page transition in the horizontal canvas: acknowledge
  /// the protocol and scroll the viewport to the newly appended page. Older
  /// pages stay in place to the left.
  void _onCanvasPageTransition(BoardEvent event) {
    final transitionId = event.payload['transition_id']?.toString();
    final toPage = (event.payload['to_page'] as num?)?.round();
    if (transitionId != null &&
        transitionId.isNotEmpty &&
        _ackedTransitionIds.add(transitionId)) {
      while (_ackedTransitionIds.length > 32) {
        _ackedTransitionIds.remove(_ackedTransitionIds.first);
      }
      unawaited(widget.client.ackPageTransition(
        transitionId: transitionId,
        sequence: event.sequence,
      ));
    }
    if (toPage != null) {
      _viewportController.setHorizontalExtent(
        math.max(toPage + 1, _boardController.liveDocument.pageCount).toDouble(),
      );
      unawaited(_viewportController.animateToPage(toPage));
    }
  }

  /// While the student reads an older page, do not yank the canvas back to the
  /// live page when new content arrives; resume following once they return.
  void _onCanvasViewportChanged() {
    final active = _boardController.liveDocument.activePage;
    final viewing = _viewportController.offset.dx.round();
    if (viewing < active) {
      if (_viewportController.followLatest) _viewportController.suspendFollow();
    } else if (viewing >= active && !_viewportController.followLatest) {
      _viewportController.resumeFollow();
    }
  }

  /// Keep the horizontal canvas extent in sync with the preserved page count.
  void _syncCanvasViewport({bool jump = false}) {    final document = _boardController.liveDocument;
    final pages = math.max(1, document.pageCount).toDouble();
    if ((_viewportController.horizontalExtent - pages).abs() > 1e-6) {
      _viewportController.setHorizontalExtent(pages);
    }
    if (jump) {
      _viewportController.setViewport(
        Offset(document.activePage.toDouble(), _viewportController.offset.dy),
        _viewportController.scale,
      );
    }
  }

  final SpeechWordHighlighter _speechHighlighter = SpeechWordHighlighter();

  /// Recently written board elements eligible for live speech highlighting
  /// (newest writes first; the tutor talks about recent lines, not history).
  List<BoardElement> _recentWrittenElements() {
    final els = _boardController.document.visibleElements.where((e) {
      return e.kind == BoardEventType.writeText ||
          e.kind == BoardEventType.writeHeading ||
          e.kind == BoardEventType.writeDefinition ||
          e.kind == BoardEventType.writeBulletList ||
          e.kind == BoardEventType.updateText ||
          e.kind == BoardEventType.writeEquation ||
          e.kind == BoardEventType.updateEquation ||
          e.isLatex;
    }).toList()
      ..sort((a, b) => b.createdSequence.compareTo(a.createdSequence));
    return els.take(8).toList(growable: false);
  }

  /// Tutor transcript progression feeds the reveal coordinator's local
  /// phrase resolution (fallback when no server manifest offset exists) and
  /// the live word highlighter (spoken words light up on the board).
  void _applyTranscriptEntry(Map<String, dynamic> payload) {
    final raw = payload['entry'];
    if (raw is! Map) return;
    final entry = Map<String, dynamic>.from(raw);
    if (entry['speaker']?.toString() != 'tutor') return;
    final responseId =
        entry['response_id']?.toString() ?? _responseIdFromPayload(payload);
    final text = entry['text']?.toString() ?? '';
    final isFinal = entry['is_final'] == true;
    _boardSync.onTranscript(
      responseId: responseId,
      text: text,
      isFinal: isFinal,
    );
    final highlights = _speechHighlighter.update(
      responseId: responseId,
      text: text,
      isFinal: isFinal,
      candidateElements: _recentWrittenElements(),
    );
    _boardController.setSpeechTokenHighlights(highlights);
  }

  void _applyBoardEvent(Map<String, dynamic> payload) {
    final raw = payload['event'] ?? payload;
    if (raw is! Map) return;
    try {
      final event = BoardEvent.fromJson(Map<String, dynamic>.from(raw));
      debugPrint(
          '[LiveScreen] board event received type=${event.type} seq=${event.sequence} id=${event.eventId}');
      _boardSync.enqueue(event);
      debugPrint('[LiveScreen] board event synced/held seq=${event.sequence}');
    } catch (e, st) {
      debugPrint('[LiveScreen] Failed to apply board event: $e\n$st');
    }
  }

  void _applyBoardEvents(Map<String, dynamic> payload) {
    final raw = payload['events'] ?? payload['board_events'];
    if (raw is! List) return;
    final events = <BoardEvent>[];
    for (final item in raw) {
      if (item is! Map) continue;
      try {
        events.add(BoardEvent.fromJson(Map<String, dynamic>.from(item)));
      } catch (e, st) {
        debugPrint(
            '[LiveScreen] Failed to parse board event in batch: $e\n$st');
      }
    }
    if (events.isNotEmpty) {
      // Replay/backfill batches are history: reveal coordinator passes them
      // through immediately (through its release sink, so clears recycle).
      _boardSync.enqueueBackfill(events);
    }
  }

  bool _isFullBoardClear(BoardEvent event) {
    if (event.type == BoardEventType.clear.wireName) {
      // A fresh-page transition does not remove anything: it appends a page to
      // the right of the preserved canvas.
      return event.payload['page_transition'] != true;
    }
    if (event.type != BoardEventType.erase.wireName) return false;
    final raw = event.payload['scope'] ?? event.payloadParsed.raw['scope'];
    return raw?.toString().toLowerCase() == 'all';
  }

  /// Reuse the same visible board screen after a persisted wipe: drop stale
  /// measurements and return from a zoomed/panned window to the full board.
  void _recycleViewportAfterClear() {
    _lastBoardFullness = null;
    _reportedFullSequence = -1;
    _reportedFullExtentMillis = -1;
    _boardController.renderCache.resetForSnapshot();
    _viewportController.onContentBoundsChanged(null);
    _viewportController.setViewport(Offset.zero, 1.0);
    _viewportController.resumeFollow();
    if (_shiftingBoard) {
      _boardShiftClearApplied = true;
      _maybeFinishBoardShiftAfterClear();
    }
  }

  void _applyViewportFocus(Map<String, dynamic> payload) {
    final targetIds = <String>[];
    final rawTargetId = payload['target_id'];
    if (rawTargetId != null) targetIds.add(rawTargetId.toString());
    final rawTargetIds = payload['target_ids'];
    if (rawTargetIds is List) {
      for (final id in rawTargetIds) {
        if (id != null) targetIds.add(id.toString());
      }
    }

    BoardRect? region;
    final rawRegion = payload['region'];
    if (rawRegion is Map) {
      region = BoardRect.tryParse(rawRegion);
    }

    final position = BoardPoint.tryParse(payload['position'] ?? payload['at']);
    final scale = payload['scale'] is num
        ? (payload['scale'] as num).toDouble()
        : (payload['scale'] is String
            ? double.tryParse(payload['scale'].toString())
            : null);
    final animate = payload['animate'] != false;

    if (targetIds.isNotEmpty) {
      unawaited(_viewportController.focusOnElements(
        targetIds,
        document: _boardController.document,
        measuredBounds: Map<String, BoardRect>.fromEntries(
          _boardController.renderCache.bounds.entries,
        ),
        animate: animate,
      ));
    } else if (region != null) {
      unawaited(_viewportController.focusOnRect(
        region,
        animate: animate,
      ));
    } else if (position != null) {
      // Focus on a point: create a small rect around it.
      final pointRect = BoardRect(
        position.x - 0.02,
        position.y - 0.02,
        0.04,
        0.04,
      ).clampToExtent(_viewportController.contentExtent);
      unawaited(_viewportController.focusOnRect(
        pointRect,
        animate: animate,
      ));
    }
    if (scale != null && scale > 0) {
      // Apply requested scale after any pan.
      _viewportController.setViewport(
        _viewportController.offset,
        scale.clamp(0.5, 2.0),
      );
    }
  }

  bool get _isAiPlaybackActive =>
      _audioPlayback.state == AiPlaybackState.playing ||
      _audioPlayback.state == AiPlaybackState.buffering;

  Future<void> _waitForAiPlaybackIdle({
    Duration timeout = const Duration(seconds: 8),
  }) async {
    final deadline = DateTime.now().add(timeout);
    // Wait until native audio output has genuinely drained AND nothing is
    // still buffered, not merely until a `done` event arrives.
    while (mounted &&
        _micUnlockedForQuestion &&
        (_isAiPlaybackActive || _audioPlayback.hasBufferedAudio) &&
        DateTime.now().isBefore(deadline)) {
      await Future<void>.delayed(const Duration(milliseconds: 60));
    }
  }

  void _handleAudioDelta(RealtimeMessage message) {
    // A new tutor response starts: in manual mode suspend mic capture +
    // forwarding so an open answer window cannot transmit tutor audio back
    // to Qwen. In provider-VAD mode the recorder must stay LIVE: suspending
    // here killed capture ~0.8s after opening (only ~20 frames reached
    // Qwen) and made interruptions impossible. The echo classifier +
    // provider semantic VAD handle tutor bleed instead.
    if (_micPhase == _MicPhase.listening && !_serverVadEnabled) {
      unawaited(_suspendMicCapture('tutor_response_started'));
    }
    // While submitting, the recorder is already stopping and the capture
    // gate blocks forwarding, so tutor audio (e.g. a semantic-VAD reply that
    // started before our release landed) must still be enqueued -- dropping
    // it would clip the start of the tutor's answer.
    unawaited(_enqueueAudioDelta(message));
  }

  final Set<String> _loggedAudioResponseIds = <String>{};

  Future<void> _enqueueAudioDelta(RealtimeMessage message) async {
    final data = message.audioData;
    if (data == null || data.isEmpty) return;
    final responseId = message.responseId;
    final isNewResponseLog =
        responseId != null && _loggedAudioResponseIds.add(responseId);
    if (isNewResponseLog) {
      while (_loggedAudioResponseIds.length > 64) {
        _loggedAudioResponseIds.remove(_loggedAudioResponseIds.first);
      }
    }
    if (isNewResponseLog) {
      debugPrint(
        '[LiveScreen] audio.delta response=$responseId sequence=${message.audioSequence} bytes=${data.length}',
      );
    }
    // Avatar lip-sync level comes from AiAudioPlaybackController at feed
    // time (audio actually being played), not from incoming chunks here.
    try {
      await _audioPlayback.enqueueDelta(
        base64Pcm16: data,
        sampleRate: message.audioSampleRate,
        sequence: message.audioSequence,
        responseId: _responseIdFromPayload(message.payload),
      );
    } catch (e, st) {
      debugPrint('[LiveScreen] Audio frame/playback error: $e\n$st');
    }
  }

  /// Sync avatar level from the playback controller (feed-time RMS of audio
  /// actually handed to the player). No timers: level is 0 whenever playback
  /// is idle/paused/interrupted/completed, so the avatar returns to idle.
  void _syncTutorAudioLevelFromPlayback() {
    if (!mounted) return;
    final level = _audioPlayback.playbackLevel;
    if ((level - _tutorAudioLevel).abs() < 0.02) return;
    setState(() => _tutorAudioLevel = level);
  }

  String? _responseIdFromPayload(Map<String, dynamic> payload) {
    final value = payload['response_id'] ?? payload['responseId'];
    if (value == null) return null;
    // Qwen uses ids like "resp_abc123". int.tryParse always returned null,
    // making stale-response filtering inert. Keep them as opaque strings.
    return value.toString();
  }

  Future<void> _confirmExit() async {
    final shouldLeave = await showDialog<bool>(
      context: context,
      barrierColor: Colors.black.withValues(alpha: 0.55),
      builder: (context) => GlassModal(
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            const Text(
              'Leave classroom?',
              style: TextStyle(
                color: AppColors.white,
                fontSize: 18,
                fontWeight: FontWeight.w600,
              ),
            ),
            const SizedBox(height: 10),
            const Text(
              'You can return to this lesson later. Your board and session state stay intact.',
              style:
                  TextStyle(color: AppColors.muted, fontSize: 14, height: 1.4),
            ),
            const SizedBox(height: 18),
            Row(
              children: <Widget>[
                Expanded(
                  child: SecondaryActionButton(
                    onPressed: () => Navigator.of(context).pop(false),
                    label: 'Stay',
                    compact: true,
                  ),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: PrimaryActionButton(
                    onPressed: () => Navigator.of(context).pop(true),
                    label: 'Leave',
                    compact: true,
                  ),
                ),
              ],
            ),
          ],
        ),
      ),
    );
    if (shouldLeave == true && mounted) {
      setState(() => _endingSession = true);
      _sessionEndCompleter = Completer<void>();
      unawaited(widget.client.endSession(reason: 'student'));
      await _sessionEndCompleter!.future.timeout(
        const Duration(seconds: 4),
        onTimeout: () {},
      );
      if (!mounted) return;
      setState(() => _endingSession = false);
      _micContinuous = false;
      await _stopMic(discard: true, silent: true, notifyServer: false);
      await _audioPlayback.reset(endState: AiPlaybackState.completed);
      await widget.client.disconnect();
      if (mounted) Navigator.of(context).maybePop(true);
    }
  }

  // --- Push-to-talk press/release -------------------------------------------
  // Press down starts capture immediately (barge-in if the tutor is speaking);
  // releasing after a genuine hold submits. A quick tap from idle toggles
  // listening on (hands-free answer), and the next quick tap submits — so
  // both hold-to-talk and tap-to-talk work on the same button.
  DateTime? _micPressDownAt;
  bool _micPressStartedCapture = false;

  /// A genuine hold released while capture was still starting: submit as
  /// soon as listening lands instead of leaving hands-free capture running.
  bool _pendingSubmitOnListening = false;

  void _onMicPressDown() {
    _micPressDownAt = DateTime.now();
    _micPressStartedCapture = false;
    // The mic is available whenever the session is connected: inside an
    // answer window it answers the question; outside it barges in.
    if (_connecting || _submittingTurn) return;
    if (_micPhase == _MicPhase.idle) {
      _micPressStartedCapture = true;
      unawaited(_activateMic());
    }
  }

  void _onMicPressUp() {
    final downAt = _micPressDownAt;
    final startedByPress = _micPressStartedCapture;
    _micPressDownAt = null;
    _micPressStartedCapture = false;
    if (downAt == null) return;
    if (_micPhase == _MicPhase.starting) {
      final held = DateTime.now().difference(downAt);
      if (startedByPress && held >= const Duration(milliseconds: 500)) {
        // Held, then released before capture landed: submit on landing.
        _pendingSubmitOnListening = true;
      }
      // Quick tap: capture is still starting; let it land in listening
      // (tap-to-talk toggle-on) instead of submitting an empty press.
      return;
    }
    if (_micPhase != _MicPhase.listening) return;
    final held = DateTime.now().difference(downAt);
    if (startedByPress && held < const Duration(milliseconds: 500)) {
      // Quick tap from idle: toggle listening on, keep capturing hands-free.
      return;
    }
    // Hold-to-talk release, or tap while already listening: submit now.
    unawaited(_finishListening(manualStop: true));
  }

  void _onMicPressCancel() {
    // Gesture cancelled (e.g. pointer left the button): never submit a
    // partial capture; if this press started capture, keep toggle-listening.
    _micPressDownAt = null;
    _micPressStartedCapture = false;
    _pendingSubmitOnListening = false;
  }

  /// Student pressed the mic: barge in immediately and open a fresh turn.
  ///
  /// Complete lifecycle, in order: mint a barge-in turn locally when no
  /// answer window is open -> verify camera/permission BEFORE interrupting
  /// the tutor -> stop local playback (awaited) -> tell the server to cancel
  /// tutor generation (awaited) -> open capture gated by echo decay, with
  /// audio.start(reason: barge_in|answer) preceding the first frame. Release
  /// submits through _finishListening.
  Future<void> _activateMic({bool passive = false}) async {
    if (!_micUnlockedForQuestion || _activeMicRequestId == null) {
      final bargeId = 'barge_${DateTime.now().microsecondsSinceEpoch}';
      _ptt.unlockForBargeIn(bargeId);
      _micBargeInTurn = true;
      _micUnlockedForQuestion = true;
      _activeMicRequestId = bargeId;
      _micGate.unlock();
      _micGate.echoDecay = bargeInEchoDecay;
    }
    var activation = _ptt.activate();
    if (activation == null) {
      // Recovery: a previous _startListening attempt may have aborted after
      // _ptt.activate() succeeded (permission denied, playback still active,
      // camera open, ...), leaving the controller stuck in `active` while
      // the UI is idle. Without this reset every later tap silently returns
      // null here and the button looks dead. cancelTurn keeps the turn
      // window (request id) open for a fresh press.
      if (_micPhase == _MicPhase.idle) {
        _ptt.cancelTurn();
        activation = _ptt.activate();
      }
      if (activation == null) return;
    }
    if (_cameraActive || _cameraOpening) {
      _ptt.cancelTurn();
      await _discardGestureStream();
      _pendingSubmitOnListening = false;
      if (mounted) {
        setState(() => _error = 'Close the camera to use the microphone.');
      }
      return;
    }
    // Permission first: a denied mic must not cancel a healthy tutor turn.
    bool hasPermission;
    try {
      hasPermission = await _recorder.hasPermission();
    } catch (_) {
      hasPermission = false;
    }
    if (!mounted || !_ptt.isCurrent(activation.generation)) return;
    if (!hasPermission) {
      // Keep the window open for a retry once permission is granted; only
      // reset the stuck push-to-talk activation. Release any gesture-started
      // stream so a later retry starts capture fresh inside its own tap.
      await _discardGestureStream();
      _ptt.cancelTurn();
      _pendingSubmitOnListening = false;
      setState(() {
        _micPhase = _MicPhase.idle;
        _error = 'Microphone permission is required to speak.';
      });
      return;
    }
    _logMic('Push-to-talk pressed', extra: activation.requestId);
    if (!passive) {
      // Barge-in: stop tutor speech locally and cancel the server response,
      // keeping the student turn window open for capture. Pending synchronized
      // board reveals for the interrupted response are dropped with it.
      // Passive listening skips this: opening the mic must never cancel a
      // tutor reply the student has not heard yet.
      for (final snap in _audioPlayback.snapshotsForQueuedResponses()) {
        _boardSync.cancelResponse(snap.responseId);
      }
      _boardSync.cancelResponse(_audioPlayback.activeResponseId);
      await _audioPlayback.interrupt(keepNewer: false);
      await widget.client.interrupt(keepMicUnlocked: true);
    }
    await _startListening(
      turnGeneration: activation.generation,
      permissionVerified: true,
      passive: passive,
    );
  }

  /// One-time user gesture that unlocks browser audio capture. The mic then
  /// stays on for the whole lesson; no persistent mic control is shown.
  Future<void> _enableMicFromGesture() async {
    _diag('gesture');
    _micGestureEnabled = true;
    _showMicEnableModal = false;
    // A background attempt may have left the state "listening" with a dead
    // stream (browser audio context suspended). Reset it and open a fresh
    // capture synchronously inside this user gesture.
    _ptt.cancelTurn();
    _micUnlockedForQuestion = false;
    _activeMicRequestId = null;
    _micBargeInTurn = false;
    _micFirstFrameReported = false;
    if (mounted) {
      setState(() => _micPhase = _MicPhase.idle);
    }
    if (!_serverVadEnabled) {
      // Push-to-talk: the red mic button starts capture inside its own
      // gesture. Do not pre-open a continuous stream.
      if (mounted) setState(() {});
      return;
    }
  }

  RecordConfig _micRecordConfig() => RecordConfig(
        encoder: AudioEncoder.pcm16bits,
        sampleRate: 16000,
        numChannels: 1,
        autoGain: true,
        echoCancel: true, // platform/hardware AEC where available
        noiseSuppress: true,
        // Prefer platform/hardware acoustic echo cancellation on Android.
        androidConfig: const AndroidRecordConfig(
          audioSource: AndroidAudioSource.voiceCommunication,
          audioManagerMode: AudioManagerMode.modeInCommunication,
        ),
      );

  /// Discards a gesture-started recorder stream that flow aborted before
  /// listening began, ensuring its future errors are handled and the
  /// device is released.
  Future<void> _discardGestureStream() async {
    final pending = _gestureStreamFuture;
    _gestureStreamFuture = null;
    if (pending == null) return;
    try {
      await pending;
    } catch (_) {}
    try {
      await _recorder.stop();
    } catch (_) {}
  }

  /// Open the very first hands-free turn right after the session is ready.
  Future<void> _startAlwaysOnMic() async {
    if (_endingSession) return;
    if (!_autoMicEnabled || _connecting || _submittingTurn) return;
    if (_micPhase != _MicPhase.idle) return;
    // In provider-VAD mode open passively: the tutor keeps speaking and the
    // provider hears any interruption itself. Manual/image lessons still
    // need the interrupting open so frames are not gated off.
    await _activateMic(passive: _serverVadEnabled);
  }

  /// Provider-VAD mode: loud local speech while the tutor is playing stops
  /// tutor audio IMMEDIATELY (like a person falling silent), without
  /// touching the microphone stream. Background: provider semantic VAD
  /// deliberately ignores filler/backchannels ("hmm", "uhm") and sometimes
  /// misses short onsets entirely (live logs 2026-12-12), so the tutor
  /// talked over the student for seconds. Frames keep flowing to Qwen
  /// continuously, so the provider still segments/answers the utterance;
  /// stopping the speaker also removes bleed from the mic. Late deltas of
  /// the flushed response are dropped by the playback stale-mark. This is
  /// deliberately NOT _autoBargeIn: no stop/startStream, no barge_in
  /// audio.start, so no student audio is discarded in a restart gap.
  Future<void> _flushPlaybackForLocalSpeech() async {
    _diag('local_barge_flush');
    debugPrint(
      '[LiveScreen] local loud speech while tutor playing: flushing '
      'playback immediately (mic untouched)',
    );
    for (final snap in _audioPlayback.snapshotsForQueuedResponses()) {
      _boardSync.cancelResponse(snap.responseId);
    }
    _boardSync.cancelResponse(_audioPlayback.activeResponseId);
    await _audioPlayback.interrupt(keepNewer: false);
    // Tell the backend too: cancel tutor generation server-side and arm
    // its fallback commit for the buffered utterance. The provider often
    // never segments audio recorded over tutor bleed, so without this the
    // student's words stop the tutor locally but never reach Qwen as a
    // turn (live 2026-12-12 18:10). The mic stream is not restarted; the
    // passive listen reopen only re-arms the backend turn (frames keep
    // flowing, provider buffer is preserved).
    await widget.client.interrupt(keepMicUnlocked: true);
    await _reopenPassiveListenNow();
  }

  /// Speech detected while the tutor is speaking: act like an automatic
  /// button press. Cancel playback/server response, mint a fresh turn, then
  /// keep capturing hands-free.
  Future<void> _autoBargeIn() async {
    _diag('auto_barge_in');
    if (!_autoMicEnabled || _connecting) return;
    _autoMicRestartTimer?.cancel();
    _autoMicRestartTimer = null;
    _ptt.cancelTurn();
    _micUnlockedForQuestion = false;
    _activeMicRequestId = null;
    _micBargeInTurn = false;
    if (mounted) setState(() => _micPhase = _MicPhase.idle);
    // Stop the old stream first so startStream cannot collide with it.
    await _stopMic(discard: true, silent: true, notifyServer: false);
    // Detected speech is a real interruption: cancel playback/generation now
    // (the manual-mode fallback path; provider VAD normally wins the race).
    await _activateMic();
  }

  Future<void> _cancelListening() async {
    if (_micPhase != _MicPhase.listening) return;
    // Clear the uncommitted audio, but keep the answer window unlocked so the
    // student can retry the same teacher question.
    _ptt.cancelTurn();
    await _stopMic(discard: true, silent: true);
    if (!mounted) return;
    setState(() => _micPhase = _MicPhase.idle);
  }

  /// Open the microphone for the answer window granted by `mic.unlock`.
  Future<void> _unlockMicForQuestion({
    required String requestId,
    String? reason,
    bool? serverVad,
  }) async {
    if (!mounted || requestId.isEmpty) return;
    if (_connecting || _submittingTurn || _lessonId == null) return;
    if (_micPhase == _MicPhase.listening ||
        _micPhase == _MicPhase.submitting ||
        _micPhase == _MicPhase.starting) {
      return;
    }
    if (serverVad != null) _serverVadEnabled = serverVad;
    _micUnlockedForQuestion = true;
    _micBargeInTurn = false;
    _activeMicRequestId = requestId;
    _ptt.unlock(requestId);
    _micGate.unlock();
    _micGate.echoDecay = echoDecay;
    _logMic('Microphone unlocked', extra: reason);
    if (mounted) {
      setState(() {
        _error = null;
        _waitingForTutor = false;
        if (reason != null && reason.isNotEmpty) {
          _startupStatusMessage = reason;
        }
      });
    }
    // Natural turn flow: auto-start listening once the tutor finishes speaking.
    final activation = _ptt.activate();
    if (activation == null) return;
    await _startListening(turnGeneration: activation.generation);
  }

  /// Continuous hands-free reopen: the recorder stream keeps running across
  /// provider turn boundaries; only the backend turn is reopened. This
  /// removes the 2–4 s deaf gap caused by stop/startStream per turn.
  Future<void> _reopenPassiveListenNow() async {
    if (_endingSession || !_micGestureEnabled || _connecting) return;
    if (_micPhase != _MicPhase.listening) return;
    final id = 'barge_${DateTime.now().microsecondsSinceEpoch}';
    _ptt.unlockForBargeIn(id);
    _ptt.activate();
    _micUnlockedForQuestion = true;
    _micBargeInTurn = true;
    _activeMicRequestId = id;
    _micGate.unlock();
    _micGate.resumeCapture();
    _micGate.resumeAt = null;
    _micResumeAt = null;
    _micCaptureSuspended = false;
    _resetVadState();
    _speechStartedAt = DateTime.now();
    _lastVoiceAt = null;
    if (mounted) setState(() => _micPhase = _MicPhase.listening);
    _diag('reopen_listen', {'request': id});
    await widget.client.audioStart(requestId: id, reason: 'listen');
  }

  Future<void> _lockMicLocally() async {
    _ptt.lock();
    _micGate.lock();
    _micUnlockedForQuestion = false;
    _micBargeInTurn = false;
    _pendingSubmitOnListening = false;
    _activeMicRequestId = null;
    _micContinuous = false;
    _micCaptureSuspended = false;
    _resetVadState();
    _logMic('Microphone locked');
    await _stopMic(discard: true, silent: true, notifyServer: false);
  }

  Future<void> _startListening({
    int? turnGeneration,
    bool permissionVerified = false,
    bool passive = false,
  }) {
    return _enqueueMicOp(
      () => _startListeningNow(
        turnGeneration: turnGeneration,
        permissionVerified: permissionVerified,
        passive: passive,
      ),
    );
  }

  Future<void> _startListeningNow({
    int? turnGeneration,
    bool permissionVerified = false,
    bool passive = false,
  }) async {
    final micGen = ++_micGeneration;
    final requestId = _activeMicRequestId;
    final generation = turnGeneration ?? _ptt.generation;
    if (_lessonId == null ||
        !_micUnlockedForQuestion ||
        requestId == null ||
        requestId.isEmpty ||
        _micPhase != _MicPhase.idle ||
        _submittingTurn ||
        !_ptt.isActive ||
        !_ptt.isCurrent(generation)) {
      return;
    }
    if (_cameraActive || _cameraOpening) {
      // Do not leave _ptt stuck in `active` (see _activateMic recovery).
      _ptt.cancelTurn();
      return;
    }

    // Reflect the tap immediately: capture is starting (permission, playback
    // drain and echo decay pending). This is not "listening" yet; the UI
    // switches to listening only when _startListening commits below, and
    // falls back to idle if startup aborts.
    if (mounted) setState(() => _micPhase = _MicPhase.starting);

    try {
      if (!permissionVerified) {
        final hasPermission = await _recorder.hasPermission();
        if (!hasPermission) {
          // Keep the turn window open for a retry once permission is
          // granted; only reset the stuck push-to-talk activation.
          _ptt.cancelTurn();
          _pendingSubmitOnListening = false;
          if (!mounted) return;
          setState(() {
            _micPhase = _MicPhase.idle;
            _error = 'Microphone permission is required to answer.';
          });
          return;
        }
      }

      // --- Anti-self-listening gate ---------------------------------------
      // Never open the mic while the tutor is speaking; wait until native
      // audio output has genuinely drained. (For barge-in, _activateMic
      // already awaited the playback interrupt, so this returns at once;
      // for an automatic answer window it lets the question finish.)
      // Passive hands-free listening deliberately opens during tutor speech.
      if (!passive) await _waitForAiPlaybackIdle();
      if (!mounted ||
          !_micUnlockedForQuestion ||
          _activeMicRequestId != requestId ||
          _micPhase != _MicPhase.starting ||
          _submittingTurn ||
          !_ptt.isActive ||
          !_ptt.isCurrent(generation) ||
          (_isAiPlaybackActive && !passive)) {
        _ptt.cancelTurn();
        _pendingSubmitOnListening = false;
        if (mounted && _micPhase == _MicPhase.starting) {
          setState(() => _micPhase = _MicPhase.idle);
        }
        return;
      }

      // Start the recorder now and gate (drop) frames during the echo
      // decay instead of delaying capture: hardware warm-up overlaps the
      // decay, and no tutor tail can be forwarded. Barge-in interrupted
      // playback keeps only a short residual decay; a naturally drained
      // tutor turn keeps the generous decay.
      final effectiveDecay = passive
          ? const Duration(milliseconds: 100)
          : (_micBargeInTurn ? bargeInEchoDecay : echoDecay);
      _micCaptureSuspended = false;
      _micResumeAt = DateTime.now().add(effectiveDecay);
      _micGate.echoDecay = effectiveDecay;
      _micGate.resumeAt = _micResumeAt;
      _resetVadState();

      setState(() {
        _micPhase = _MicPhase.listening;
        _micContinuous = true;
        _noiseFloorDb = -70.0;
        _speechDetected = false;
        _speechStartedAt = DateTime.now();
        _lastVoiceAt = null;
        _error = null;
        for (var i = 0; i < _waveLevels.length; i++) {
          _waveLevels[i] = 0.08;
        }
      });

      await widget.client.audioStart(
        requestId: requestId,
        reason: passive ? 'listen' : (_micBargeInTurn ? 'barge_in' : 'answer'),
      );
      _diag('audio_start_sent', {'request': requestId});
      Stream<Uint8List> stream;
      try {
        final pendingStream = _gestureStreamFuture;
        _gestureStreamFuture = null;
        stream =
            await (pendingStream ?? _recorder.startStream(_micRecordConfig()));
      } catch (error, stack) {
        // Recorder failed to start (permission revoked, device busy,
        // worklet error): tear the half-open turn down cleanly instead
        // of escaping as an uncaught async error, and let the student
        // retry. The server was told audio.start, so close that turn.
        debugPrint('[LiveScreen] microphone start failed: $error\n$stack');
        _diag('mic_start_failed', {'error': '$error'});
        _ptt.cancelTurn();
        _pendingSubmitOnListening = false;
        await _stopMicNow(discard: true, silent: true);
        if (mounted) {
          setState(() {
            _micPhase = _MicPhase.idle;
            _error = 'Microphone could not start. Tap the mic to retry.';
          });
        }
        return;
      }
      _logMic('Microphone capture started');

      _audioStreamSub = stream.listen(
        (chunk) {
          if (!mounted ||
              micGen != _micGeneration ||
              _micPhase != _MicPhase.listening) {
            return;
          }
          if (!_micFirstFrameReported) {
            _micFirstFrameReported = true;
            _diag('first_frame');
          }
          // PCM16 frames must be even-length; drop a stray trailing byte
          // from worklet chunking instead of forwarding a corrupt frame.
          if (chunk.isEmpty) return;
          if (chunk.length.isOdd) {
            chunk = Uint8List.sublistView(chunk, 0, chunk.length - 1);
          }
          // Avelut policy: single gate decides whether frames reach Qwen.
          final now = DateTime.now();
          final tutorActive = _isAiPlaybackActive ||
              _audioPlayback.isPlaying ||
              _audioPlayback.hasBufferedAudio;
          _micGate.micUnlocked = _micUnlockedForQuestion;
          // In semantic-VAD mode the mic stays open during tutor speech so
          // the provider can hear an interruption (it has interrupt_response
          // enabled). The echo classifier still drops speaker bleed.
          _micGate.captureSuspended =
              _micCaptureSuspended || (!_serverVadEnabled && tutorActive);
          _micGate.tutorPlaying = tutorActive;
          _micGate.resumeAt = _micResumeAt;
          final mayForward = _serverVadEnabled
              ? _micGate.shouldForwardFrameContinuous()
              : (!tutorActive && _micGate.shouldForwardFrame(now));
          if (!mayForward) {
            _logMic('Rejected suspected echo');
            _diag('frame_dropped', {
              'tutor': tutorActive,
              'echo': _micGate.isLikelySpeakerEcho(now),
              'resume': _micResumeAt != null && now.isBefore(_micResumeAt!),
            });
            return;
          }
          _ptt.registerBytes(chunk.length);
          widget.client.sendAudioFrame(Uint8List.fromList(chunk));
          _updateWaveformFromPcm(chunk);
        },
        onError: (_) {
          if (micGen != _micGeneration) return; // stale session error
          _micContinuous = false;
          // Keep the answer window open for a retry: only reset the stuck
          // push-to-talk activation. Destroying the window here left the
          // button permanently dead after one transient capture failure.
          _ptt.cancelTurn();
          if (!mounted) return;
          unawaited(_stopMic(
            discard: true,
            silent: false,
            notifyServer: false,
          ));
          setState(() =>
              _error = 'Microphone capture failed. Tap the mic to retry.');
        },
        cancelOnError: true,
      );

      _amplitudeSub = _recorder
          .onAmplitudeChanged(const Duration(milliseconds: 120))
          .listen((amp) {
        if (!mounted ||
            micGen != _micGeneration ||
            _micPhase != _MicPhase.listening) {
          return;
        }
        final now = DateTime.now();
        _micGate.micUnlocked = _micUnlockedForQuestion;
        _micGate.captureSuspended = _micCaptureSuspended;
        _micGate.tutorPlaying = _isAiPlaybackActive;
        _micGate.resumeAt = _micResumeAt;
        // Manual mode has no server VAD: local amplitude + duration decides.
        final db = amp.current;
        if (db < _noiseFloorDb) {
          _noiseFloorDb = db;
        } else {
          _noiseFloorDb =
              math.min(_noiseFloorDb + 0.12, _speechDbThreshold - 5);
        }
        final speaking = db >
            math.max(
                _speechDbThreshold, _noiseFloorDb + _speechConfidenceMarginDb);
        // Map dBFS roughly into 0..1 peak for Avelut echo classification.
        final peak01 = ((db + 60) / 60).clamp(0.0, 1.0);
        if (speaking) _diag('amp_speech', {'db': db.round(), 'peak': peak01});
        _micGate.registerPeakLevel(peak01, now);
        // Hands-free barge-in: sustained loud speech while the tutor is
        // playing interrupts immediately. Manual mode opens a fresh turn
        // (_autoBargeIn); provider-VAD mode only flushes local playback
        // (_flushPlaybackForLocalSpeech) because continuous frames already
        // reach Qwen and provider semantic VAD may ignore filler onsets
        // ("hmm"/"uhm") that a human conversational partner would yield to.
        // This is also the fallback for image lessons forced into manual VAD.
        final tutorActiveForBarge = _isAiPlaybackActive ||
            _audioPlayback.isPlaying ||
            _audioPlayback.hasBufferedAudio;
        // VAD-mode local flush runs hotter than the manual barge-in: the
        // provider already gates real speech at -0.3 sensitivity, so the
        // local trigger only needs to catch clear near-mic vocalizations
        // the provider semantics ignore. Small room noise / speaker bleed
        // (peak01 ~0.2-0.35) must never stop the tutor by itself.
        final bargePeakThreshold = _serverVadEnabled ? 0.4 : 0.18;
        final bargeWindowsNeeded = _serverVadEnabled ? 3 : 2;
        if (_autoMicEnabled &&
            tutorActiveForBarge &&
            peak01 >= bargePeakThreshold &&
            !_micGate.isLikelySpeakerEcho(now)) {
          _autoBargeSpeechWindows++;
          final last = _lastAutoBargeInAt;
          if (_autoBargeSpeechWindows >= bargeWindowsNeeded &&
              (last == null ||
                  now.difference(last) > const Duration(seconds: 2))) {
            _autoBargeSpeechWindows = 0;
            _lastAutoBargeInAt = now;
            unawaited(_serverVadEnabled
                ? _flushPlaybackForLocalSpeech()
                : _autoBargeIn());
          }
        } else {
          _autoBargeSpeechWindows = 0;
        }
        if (_micGate.isLikelySpeakerEcho(now) ||
            _micCaptureSuspended ||
            _isAiPlaybackActive) {
          _consecutiveSpeechWindows = 0;
          return;
        }
        final resumeAt = _micResumeAt;
        if (resumeAt != null && now.isBefore(resumeAt)) return;
        if (speaking) {
          _consecutiveSpeechWindows++;
          _lastVoiceAt = now;
        } else {
          _consecutiveSpeechWindows = 0;
        }
        // Genuine student speech requires sustained duration + confidence,
        // never a single loud amplitude spike.
        final confirmed = _micGate.registerSpeechWindow(
          speaking,
          peak01: peak01,
          now: now,
        );
        if (!_speechDetected && confirmed) {
          _speechDetected = true;
          _logMic('Student speech confirmed');
        }
        _evaluateVad(now);
      });

      _vadTimer?.cancel();
      _vadTimer = Timer.periodic(const Duration(milliseconds: 200), (_) {
        if (!mounted || _micPhase != _MicPhase.listening) return;
        if (_micCaptureSuspended || _isAiPlaybackActive) return;
        _evaluateVad(DateTime.now());
      });

      if (_pendingSubmitOnListening) {
        // The student held and released while startup was in flight:
        // submit (or safely discard if nothing was captured) now.
        _pendingSubmitOnListening = false;
        unawaited(_finishListening(manualStop: true));
      }
    } catch (e, st) {
      debugPrint('[LiveScreen] Microphone start failed: $e\n$st');
      _micContinuous = false;
      // Keep the answer window open for a retry (see stream onError): only
      // the push-to-talk activation is reset, never the backend window.
      _ptt.cancelTurn();
      _pendingSubmitOnListening = false;
      _micCaptureSuspended = false;
      await _stopMic(discard: true, silent: true, notifyServer: false);
      if (!mounted) return;
      setState(() {
        _micPhase = _MicPhase.idle;
        _error = 'Microphone access failed. Tap the mic to retry.';
      });
    }
  }

  void _diag(String event, [Map<String, dynamic> extra = const {}]) {
    final now = DateTime.now();
    final last = _lastMicDiagAt;
    if (last != null && now.difference(last) < const Duration(seconds: 1))
      return;
    _lastMicDiagAt = now;
    widget.client.sendMicDiagnostic(event, {
      'phase': _micPhase.name,
      'vad': _serverVadEnabled,
      'playback': _isAiPlaybackActive,
      ...extra,
    });
  }

  void _logMic(String event, {String? extra}) {
    // Diagnostic only: never logs audio or conversation content.
    // Structured playback-queue state appended for response-lifecycle tracing.
    final playback = _audioPlayback.debugQueueState();
    debugPrint('[mic] $event${extra != null ? ' ($extra)' : ''} [$playback]');
  }

  bool _tutorSpeakingUi = false;

  void _onPlaybackChanged() {
    // Force a rebuild when speaking flips even if the level delta is tiny,
    // so the avatar never keeps a stale "speaking" state after drainage.
    final speakingNow = _isAiPlaybackActive;
    if (speakingNow != _tutorSpeakingUi) {
      _tutorSpeakingUi = speakingNow;
      if (mounted) {
        setState(() => _tutorAudioLevel = _audioPlayback.playbackLevel);
      }
    }
    _syncTutorAudioLevelFromPlayback();
    final active = _isAiPlaybackActive;
    if (active && !_tutorPlayingLogged) {
      _tutorPlayingLogged = true;
      _logMic('Tutor playback started');
      if (_serverVadEnabled) {
        // Keep the recorder live: semantic VAD with interrupt_response can
        // hear a student barge in over tutor audio. Quiet echo is still
        // dropped by the gate's echo classifier.
        _micGate.tutorPlaying = true;
      } else {
        unawaited(_suspendMicCapture('tutor_playback_started'));
      }
    } else if (!active && _tutorPlayingLogged) {
      _tutorPlayingLogged = false;
      _logMic('Tutor playback fully drained');
      _micGate.onTutorDrained(DateTime.now());
      if (_serverVadEnabled) {
        _micGate.resumeCapture();
        unawaited(_startAlwaysOnMic());
      } else {
        unawaited(_resumeMicAfterTutor());
      }
    }
  }

  void _resetVadState() {
    _speechDetected = false;
    _lastVoiceAt = null;
    _consecutiveSpeechWindows = 0;
  }

  /// Suspends capture safely (tutor speaking / new response). Keeps the answer
  /// window; frames are not transmitted while suspended. Clears pending VAD.
  ///
  /// Runs through the same serialized mic-op chain as start/stop, and the
  /// generation is invalidated synchronously so in-flight browser-worklet
  /// callbacks can never write into the recorder being torn down (the
  /// record_web flush-after-stop race). A second suspend while one is
  /// queued is a harmless idempotent teardown, not a silent skip.
  Future<void> _suspendMicCapture(String reason) {
    _micGeneration++;
    return _enqueueMicOp(() async {
      _micCaptureSuspended = true;
      _micGate.suspend(reason: reason);
      _vadTimer?.cancel();
      _vadTimer = null;
      _resetVadState();
      await _audioStreamSub?.cancel();
      _audioStreamSub = null;
      await _amplitudeSub?.cancel();
      _amplitudeSub = null;
      try {
        if (await _recorder.isRecording()) {
          await _recorder.stop();
        }
      } catch (e, st) {
        debugPrint('[LiveScreen] Failed to suspend recorder: $e\n$st');
      }
      _logMic('Microphone locked', extra: reason);
    });
  }

  /// After tutor playback drains + echo-decay, re-open capture if still unlocked.
  Future<void> _resumeMicAfterTutor() async {
    if (!_micUnlockedForQuestion || _micPhase != _MicPhase.listening) {
      _micCaptureSuspended =
          _micUnlockedForQuestion ? _micCaptureSuspended : false;
      return;
    }
    if (!_micCaptureSuspended) return;
    if (_isAiPlaybackActive || _audioPlayback.isPlaying) {
      // Tutor is still speaking; wait for next drain.
      return;
    }
    // Re-arm through the gated start path (drain + echo-decay + discard).
    _micPhase = _MicPhase.idle;
    _micCaptureSuspended = false;
    await _startListening();
  }

  void _updateWaveformFromPcm(Uint8List chunk) {
    if (chunk.length < 2) return;
    var sumSq = 0.0;
    var count = 0;
    final byteData = chunk.buffer.asByteData();
    for (var i = 0; i + 1 < chunk.length; i += 2) {
      final sample = byteData.getInt16(i, Endian.little);
      final norm = sample / 32768.0;
      sumSq += norm * norm;
      count++;
      if (count > 512) break;
    }
    if (count == 0) return;
    final rms = math.sqrt(sumSq / count);
    final noiseRms = math.pow(10.0, _noiseFloorDb / 20.0).toDouble();
    final level = ((rms - noiseRms) * 6).clamp(0.08, 1.0);
    if (!mounted || _micPhase != _MicPhase.listening) return;
    setState(() {
      _waveLevels.removeAt(0);
      _waveLevels.add(level);
    });
  }

  void _evaluateVad(DateTime now) {
    if (_micPhase != _MicPhase.listening || _submittingTurn) return;
    if (_serverVadEnabled && _micGestureEnabled) {
      // Continuous provider-VAD mode: the provider segments speech and its
      // speech_stopped drives turn boundaries (mic.lock -> reopen). Local
      // silence finish would stop the recorder and recreate deaf gaps.
      return;
    }
    final started = _speechStartedAt;
    if (started == null) return;

    if (now.difference(started) >= _maxListeningDuration) {
      // Provider VAD owns segmentation: never cut ongoing speech at the
      // local cap while the provider is still hearing voice.
      final lastVoice = _lastVoiceAt;
      final activelySpeaking = _serverVadEnabled &&
          lastVoice != null &&
          now.difference(lastVoice) < const Duration(seconds: 2);
      if (!activelySpeaking) {
        unawaited(_finishListening());
      }
      return;
    }
    if (!_speechDetected) return;
    final last = _lastVoiceAt;
    if (last == null) return;
    // With provider semantic VAD the server ends the turn first (mic.lock);
    // local silence detection is the fallback, so give the provider room.
    // Without it, local silence is the primary turn-completion signal.
    final silence = _serverVadEnabled
        ? const Duration(milliseconds: 2000)
        : _silenceThreshold;
    if (now.difference(last) >= silence) {
      unawaited(_finishListening());
    }
  }

  Future<void> _finishListening({bool manualStop = false}) async {
    if (_micPhase != _MicPhase.listening || _submittingTurn) return;
    // Portable guard: exactly one commit per press, no empty submissions and
    // no overlapping answers.
    final action = _ptt.release(manual: manualStop);
    if (action == PttReleaseAction.none) return;
    if (action == PttReleaseAction.discard) {
      _ptt.cancelTurn();
      _logMic('Empty press discarded');
      await _stopMic(discard: true, silent: true);
      if (mounted) setState(() => _micPhase = _MicPhase.idle);
      return;
    }
    if (!_speechDetected && _micGate.peakLevel < 0.08) {
      // Nothing speech-like was captured (silent hold / no voice): committing
      // a silent buffer makes Qwen's Semantic VAD reject it with an error.
      // Discard instead -- the backend resumes teaching (barge-in) or keeps
      // the question window open (answer) for a retry.
      _ptt.cancelTurn();
      _logMic('Silent release discarded');
      await _stopMic(discard: true, silent: true);
      if (mounted) setState(() => _micPhase = _MicPhase.idle);
      return;
    }
    _submittingTurn = true;
    _ptt.markCommitted();
    _logMic('Push-to-talk released, committing audio');
    if (mounted) {
      setState(() => _micPhase = _MicPhase.submitting);
    }
    try {
      await _stopMic(discard: false, silent: true);
      _ptt.complete();
      _micUnlockedForQuestion = false;
      _micBargeInTurn = false;
      _activeMicRequestId = null;
      if (mounted) {
        setState(() {
          _micPhase = _MicPhase.idle;
          _micContinuous = false;
        });
      }
    } finally {
      _submittingTurn = false;
      if (_autoMicEnabled && !_connecting && !_endingSession) {
        _autoMicRestartTimer?.cancel();
        _autoMicRestartTimer = Timer(
          const Duration(milliseconds: 300),
          () {
            if (mounted) unawaited(_startAlwaysOnMic());
          },
        );
      }
    }
  }

  Future<void> _stopMic({
    required bool discard,
    required bool silent,
    bool notifyServer = true,
  }) {
    // Invalidate callbacks synchronously, then run the teardown inside
    // the serialized mic queue so recorder stop() can never race a
    // concurrent start/stop (the browser worklet flush failure).
    _micGeneration++;
    return _enqueueMicOp(
      () => _stopMicNow(
        discard: discard,
        silent: silent,
        notifyServer: notifyServer,
      ),
    );
  }

  Future<void> _stopMicNow({
    required bool discard,
    required bool silent,
    bool notifyServer = true,
  }) async {
    // Release a gesture-started stream this flow never consumed (aborted
    // before listening) so the mic device is not left open with no frames.
    await _discardGestureStream();
    _vadTimer?.cancel();
    _vadTimer = null;
    await _audioStreamSub?.cancel();
    _audioStreamSub = null;
    await _amplitudeSub?.cancel();
    _amplitudeSub = null;
    try {
      if (await _recorder.isRecording()) {
        await _recorder.stop();
      }
    } catch (e, st) {
      debugPrint('[LiveScreen] Failed to stop recorder: $e\n$st');
    }
    _micCaptureSuspended = false;

    if (notifyServer &&
        (_micPhase == _MicPhase.listening ||
            _micPhase == _MicPhase.submitting)) {
      await widget.client.audioStop(
        submitted: !discard,
        requestId: _activeMicRequestId,
      );
    }

    if (mounted && !silent) {
      setState(() {
        if (_micPhase != _MicPhase.submitting) {
          _micPhase = _MicPhase.idle;
        }
        _speechDetected = false;
        _speechStartedAt = null;
        _lastVoiceAt = null;
      });
    } else {
      _speechDetected = false;
      _speechStartedAt = null;
      _lastVoiceAt = null;
      if (mounted && discard && _micPhase == _MicPhase.listening) {
        setState(() => _micPhase = _MicPhase.idle);
      }
    }
  }

  Future<void> _openCamera() async {
    if (_cameraOpening || _cameraActive || _imageSubmitting) return;
    if (_micPhase == _MicPhase.listening) {
      if (!_micContinuous) return;
      // Camera capture and the always-on mic must not fight over the device.
      _micContinuous = false;
      await _stopMic(discard: true, silent: true, notifyServer: false);
    }
    setState(() {
      _cameraOpening = true;
      _cameraError = null;
    });
    try {
      final cameras = await availableCameras();
      if (cameras.isEmpty) {
        throw StateError('No camera available on this device.');
      }
      final camera = cameras.firstWhere(
        (c) => c.lensDirection == CameraLensDirection.back,
        orElse: () => cameras.first,
      );
      final controller = CameraController(
        camera,
        ResolutionPreset.medium,
        enableAudio: false,
        imageFormatGroup: ImageFormatGroup.jpeg,
      );
      await controller.initialize();
      if (!mounted) {
        await controller.dispose();
        return;
      }
      setState(() {
        _cameraController = controller;
        _cameraOpening = false;
        _cameraActive = true;
      });
    } catch (e, st) {
      debugPrint('[LiveScreen] Camera open failed: $e\n$st');
      await _disposeCamera();
      if (!mounted) return;
      setState(() {
        _cameraOpening = false;
        _cameraActive = false;
        _cameraError = 'Camera is unavailable: $e';
      });
    }
  }

  Future<void> _disposeCamera() async {
    final controller = _cameraController;
    _cameraController = null;
    if (controller != null) {
      try {
        await controller.dispose();
      } catch (e, st) {
        debugPrint('[LiveScreen] Camera dispose failed: $e\n$st');
      }
    }
  }

  Future<void> _closeCamera() async {
    if (_imageSubmitting) return;
    await _disposeCamera();
    if (!mounted) return;
    setState(() {
      _cameraActive = false;
      _cameraOpening = false;
      _cameraError = null;
    });
  }

  Future<void> _captureImage() async {
    final controller = _cameraController;
    if (controller == null ||
        !controller.value.isInitialized ||
        _imageSubmitting) {
      return;
    }
    try {
      await controller.takePicture();
      if (!mounted) return;
      setState(() {
        _imageSubmitting = true;
      });
      // No existing app/realtime image-input mechanism is available in this build.
      await Future<void>.delayed(const Duration(milliseconds: 350));
      if (!mounted) return;
      setState(() => _imageSubmitting = false);
      await _closeCamera();
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(
          behavior: SnackBarBehavior.floating,
          backgroundColor: AppColors.surfaceHigh,
          content: const Text(
            'Photo captured. Image sharing is not supported by the current lesson session.',
            style: TextStyle(color: AppColors.white),
          ),
        ),
      );
    } catch (e, st) {
      debugPrint('[LiveScreen] Image capture failed: $e\n$st');
      if (!mounted) return;
      setState(() {
        _imageSubmitting = false;
        _cameraError = 'Could not capture image: $e';
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    // Report viewport size to the controller for mobile-first auto-pan decisions.
    final viewportSize = MediaQuery.of(context).size;
    final avatarExclusion = BoardVerticalLayout.avatarExclusionFor(
      screenSize: viewportSize,
      bottomPadding: MediaQuery.of(context).padding.bottom,
    );
    _avatarExclusionRect = avatarExclusion;
    if (_lastViewportSize != viewportSize) {
      _lastViewportSize = viewportSize;
      _viewportController.onViewportSizeChanged(viewportSize);
      _scheduleBoardBoundsSync();
      unawaited(widget.client.sendLayoutContext(avatarRect: avatarExclusion));
    }

    return Scaffold(
      backgroundColor: AppColors.background,
      body: Stack(
        fit: StackFit.expand,
        children: <Widget>[
          // Blackboard remains mounted at all times.
          const Positioned.fill(child: ColoredBox(color: Color(0xFF000000))),

          Positioned.fill(
            child: AnimatedBuilder(
              animation: _boardShiftController,
              child: GestureDetector(
                onPanStart: (_) =>
                    _viewportController.onManualInteractionStart(),
                onPanUpdate: (details) {
                  if (_isScaling) return;
                  final dxNorm = details.delta.dx / viewportSize.width;
                  final dyNorm = details.delta.dy / viewportSize.height;
                  _viewportController.setViewport(
                    _viewportController.offset + Offset(dxNorm, dyNorm),
                    _viewportController.scale,
                  );
                },
                onPanEnd: (_) => _viewportController.onManualInteractionEnd(),
                onScaleStart: (_) {
                  _isScaling = true;
                  _gestureBaseScale = _viewportController.scale;
                  _viewportController.onManualInteractionStart();
                },
                onScaleUpdate: (details) {
                  // details.scale is cumulative from scale start. Multiplying it
                  // by the live scale on every update compounds zoom.
                  _viewportController.setViewport(
                    _viewportController.offset,
                    (_gestureBaseScale * details.scale).clamp(0.5, 2.0),
                  );
                },
                onScaleEnd: (_) {
                  _isScaling = false;
                  _viewportController.onManualInteractionEnd();
                },
                child: BlackboardView(
                  controller: _boardController,
                  viewportController: _viewportController,
                  avatarExclusion: avatarExclusion,
                  canvasMode: true,
                ),
              ),
              builder: (context, child) {
                final oldPage = _transitionOldPageController;
                if (!_shiftingBoard || oldPage == null) return child!;
                final v = _boardShiftController.value;
                final eased = (1 - math.pow(1 - v, 3)).toDouble();
                final w = viewportSize.width;
                // Two-page slide: the frozen outgoing page exits left
                // while the fresh page (blank until the transition
                // lands, then the live board) enters from the right.
                return Stack(
                  fit: StackFit.expand,
                  children: <Widget>[
                    Positioned.fill(
                      child: Transform.translate(
                        offset: Offset(-w * eased, 0),
                        child: BlackboardView(
                          controller: oldPage,
                          avatarExclusion: avatarExclusion,
                        ),
                      ),
                    ),
                    Positioned.fill(
                      child: Transform.translate(
                        offset: Offset(w * (1 - eased), 0),
                        child: _boardShiftClearApplied
                            ? child!
                            : BlackboardView(
                                controller: _blankTransitionController,
                              ),
                      ),
                    ),
                  ],
                );
              },
            ),
          ),

          Positioned(
            top: MediaQuery.of(context).padding.top + 12,
            right: 12,
            child: ListenableBuilder(
              listenable:
                  Listenable.merge(<Listenable>[_boardController, _viewportController]),
              builder: (context, _) {
                final live = _boardController.liveDocument;
                if (live.pageCount <= 1) return const SizedBox.shrink();
                final viewing = _viewportController.offset.dx
                    .round()
                    .clamp(0, live.pageCount - 1);
                final livePage = live.activePage;
                return Container(
                  padding:
                      const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                  decoration: BoxDecoration(
                    color: AppColors.surface.withValues(alpha: 0.55),
                    borderRadius: BorderRadius.circular(999),
                    border: Border.all(
                      color: AppColors.border.withValues(alpha: 0.6),
                    ),
                  ),
                  child: Row(
                    mainAxisSize: MainAxisSize.min,
                    children: <Widget>[
                      IconButton(
                        visualDensity: VisualDensity.compact,
                        padding: EdgeInsets.zero,
                        constraints:
                            const BoxConstraints(minWidth: 28, minHeight: 28),
                        icon: const Icon(Icons.chevron_left,
                            size: 18, color: AppColors.white),
                        tooltip: 'Previous board page',
                        onPressed: viewing > 0
                            ? () => unawaited(
                                  _viewportController.animateToPage(viewing - 1))
                            : null,
                      ),
                      Text(
                        viewing == livePage
                            ? 'Page ${viewing + 1}/${live.pageCount}'
                            : 'Page ${viewing + 1}/${live.pageCount} · history',
                        style: const TextStyle(
                          fontSize: 11,
                          color: AppColors.white,
                        ),
                      ),
                      IconButton(
                        visualDensity: VisualDensity.compact,
                        padding: EdgeInsets.zero,
                        constraints:
                            const BoxConstraints(minWidth: 28, minHeight: 28),
                        icon: const Icon(Icons.chevron_right,
                            size: 18, color: AppColors.white),
                        tooltip: viewing < livePage
                            ? 'Next board page'
                            : 'Current page',
                        onPressed: viewing < livePage
                            ? () => unawaited(
                                  _viewportController.animateToPage(viewing + 1))
                            : null,
                      ),
                    ],
                  ),
                );
              },
            ),
          ),

          if (_error != null && !_connecting)
            Center(
              child: Padding(
                padding: const EdgeInsets.symmetric(horizontal: 24),
                child: _InlineErrorStatus(
                  message: _error!,
                  onDismiss: () => setState(() => _error = null),
                  onRetry: _canRetryConnection ? _retryConnection : null,
                ),
              ),
            ),

          Positioned(
            top: MediaQuery.of(context).padding.top + 12,
            left: 12,
            child: _FloatingCircleButton(
              tooltip: 'Exit classroom',
              onPressed: _confirmExit,
              background: AppColors.surface.withValues(alpha: 0.45),
              borderColor: AppColors.border.withValues(alpha: 0.55),
              child: const PwonyIcon(
                PwonyIconKind.close,
                size: 18,
                color: AppColors.white,
              ),
            ),
          ),

          if (_loaderActive && _error == null)
            Center(
              child: IgnorePointer(
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  children: <Widget>[
                    Text(
                      _connectionStatus,
                      style: TextStyle(
                        fontSize: 14,
                        fontWeight: FontWeight.w500,
                        color: AppColors.white.withValues(alpha: 0.92),
                        letterSpacing: 0.2,
                      ),
                    ),
                    const SizedBox(height: 14),
                    SizedBox(
                      width: 220,
                      child: ClipRRect(
                        borderRadius: BorderRadius.circular(999),
                        child: LinearProgressIndicator(
                          value: _connectionProgress,
                          minHeight: 2,
                          backgroundColor:
                              AppColors.glassTint.withValues(alpha: 0.12),
                          valueColor: const AlwaysStoppedAnimation<Color>(
                              AppColors.white),
                        ),
                      ),
                    ),
                    const SizedBox(height: 10),
                    Text(
                      _connectionDetail,
                      textAlign: TextAlign.center,
                      style: TextStyle(
                        fontSize: 12,
                        color: AppColors.white.withValues(alpha: 0.58),
                        height: 1.3,
                      ),
                    ),
                  ],
                ),
              ),
            ),

          if (!_loaderActive && _error == null && _waitingForTutor)
            Positioned(
              left: 24,
              right: 24,
              bottom: MediaQuery.of(context).padding.bottom + 88,
              child: IgnorePointer(
                child: Text(
                  _startupStatusMessage,
                  textAlign: TextAlign.center,
                  style: TextStyle(
                    fontSize: 12,
                    color: AppColors.white.withValues(alpha: 0.62),
                    height: 1.3,
                  ),
                ),
              ),
            ),

          Positioned(
            left: 4,
            bottom: MediaQuery.of(context).padding.bottom + 48,
            child: IgnorePointer(
              ignoring: true,
              child: TutorAvatarOverlay(
                level: _tutorAudioLevel,
                speaking: _isAiPlaybackActive,
                size: 172,
              ),
            ),
          ),

          if (_micGestureEnabled && !_loaderActive && _error == null)
            Positioned(
              right: 20,
              bottom: MediaQuery.of(context).padding.bottom + 28,
              child: _PushToTalkButton(
                phase: _micPhase,
                waveLevels: _waveLevels,
                pulse: _pulseController,
                onTapDown: _onMicPressDown,
                onTapUp: _onMicPressUp,
                onTapCancel: _onMicPressCancel,
                onLongPress: _cancelListening,
              ),
            ),

          // Centered one-time microphone modal. Placed last so it draws on
          // top of the blackboard and avatar. It appears as soon as the
          // realtime socket reports session.ready.
          if (_showMicEnableModal && !_micGestureEnabled)
            Positioned.fill(
              child: Container(
                color: const Color(0xB3000000),
                child: Center(
                  child: ConstrainedBox(
                    constraints: const BoxConstraints(maxWidth: 340),
                    child: ClipRRect(
                      borderRadius: BorderRadius.circular(24),
                      child: BackdropFilter(
                        filter: ImageFilter.blur(sigmaX: 18, sigmaY: 18),
                        child: Container(
                          padding: const EdgeInsets.fromLTRB(24, 28, 24, 22),
                          decoration: BoxDecoration(
                            color:
                                AppColors.surfaceHigh.withValues(alpha: 0.94),
                            borderRadius: BorderRadius.circular(24),
                            border: Border.all(
                              color:
                                  AppColors.pureWhite.withValues(alpha: 0.35),
                            ),
                            boxShadow: AppShadows.floatingDock,
                          ),
                          child: Column(
                            mainAxisSize: MainAxisSize.min,
                            children: <Widget>[
                              Container(
                                width: 64,
                                height: 64,
                                decoration: const BoxDecoration(
                                  shape: BoxShape.circle,
                                  color: Color(0xFF2B3E5C),
                                ),
                                child: const Icon(
                                  Icons.mic,
                                  size: 30,
                                  color: AppColors.pureWhite,
                                ),
                              ),
                              const SizedBox(height: 18),
                              const Text(
                                'You’re connected',
                                textAlign: TextAlign.center,
                                style: TextStyle(
                                  color: AppColors.pureWhite,
                                  fontSize: 20,
                                  fontWeight: FontWeight.w700,
                                ),
                              ),
                              const SizedBox(height: 8),
                              Text(
                                _serverVadEnabled
                                    ? 'Tap once to turn on your microphone. After that you can just talk - interrupt the tutor anytime, and it will listen and reply naturally.'
                                    : 'Tap once to unlock your microphone. Then use the red mic button to speak: tap to start, tap again (or pause) to send.',
                                textAlign: TextAlign.center,
                                style: const TextStyle(
                                  color: Color(0xD9FFFFFF),
                                  fontSize: 14,
                                  height: 1.4,
                                ),
                              ),
                              const SizedBox(height: 22),
                              SizedBox(
                                width: double.infinity,
                                child: ElevatedButton(
                                  style: ElevatedButton.styleFrom(
                                    backgroundColor: AppColors.primary,
                                    foregroundColor: AppColors.pureWhite,
                                    padding: const EdgeInsets.symmetric(
                                        vertical: 14),
                                    shape: RoundedRectangleBorder(
                                      borderRadius: BorderRadius.circular(14),
                                    ),
                                  ),
                                  onPressed: _enableMicFromGesture,
                                  child: const Text(
                                    'Enable microphone',
                                    style:
                                        TextStyle(fontWeight: FontWeight.w700),
                                  ),
                                ),
                              ),
                            ],
                          ),
                        ),
                      ),
                    ),
                  ),
                ),
              ),
            ),

          if (_endingSession)
            Positioned.fill(
              child: Container(
                color: const Color(0xE6000000),
                child: const Center(
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    children: <Widget>[
                      CircularProgressIndicator(color: AppColors.pureWhite),
                      SizedBox(height: 18),
                      Text(
                        'Ending session…',
                        style: TextStyle(
                          color: AppColors.pureWhite,
                          fontSize: 16,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                    ],
                  ),
                ),
              ),
            ),
        ],
      ),
    );
  }
}

class _InlineErrorStatus extends StatelessWidget {
  const _InlineErrorStatus({
    required this.message,
    required this.onDismiss,
    this.onRetry,
  });

  final String message;
  final VoidCallback onDismiss;
  final VoidCallback? onRetry;

  @override
  Widget build(BuildContext context) {
    return ConstrainedBox(
      constraints: const BoxConstraints(maxWidth: 520),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          Text(
            message,
            textAlign: TextAlign.center,
            style: TextStyle(
              color: AppColors.white.withValues(alpha: 0.92),
              fontSize: 13,
              height: 1.4,
              fontWeight: FontWeight.w500,
            ),
          ),
          const SizedBox(height: 10),
          Row(
            mainAxisSize: MainAxisSize.min,
            children: <Widget>[
              if (onRetry != null)
                TextButton(
                  onPressed: onRetry,
                  style: TextButton.styleFrom(
                    foregroundColor: AppColors.white,
                    padding:
                        const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                  ),
                  child: const Text('Retry'),
                ),
              TextButton(
                onPressed: onDismiss,
                style: TextButton.styleFrom(
                  foregroundColor: AppColors.white.withValues(alpha: 0.72),
                  padding:
                      const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                ),
                child: const Text('Dismiss'),
              ),
            ],
          ),
        ],
      ),
    );
  }
}

class _FloatingCircleButton extends StatelessWidget {
  const _FloatingCircleButton({
    required this.child,
    required this.onPressed,
    required this.tooltip,
    required this.background,
    required this.borderColor,
    this.size = 40,
  });

  final Widget child;
  final VoidCallback? onPressed;
  final String tooltip;
  final Color background;
  final Color borderColor;
  final double size;

  @override
  Widget build(BuildContext context) {
    return Tooltip(
      message: tooltip,
      child: ClipOval(
        child: BackdropFilter(
          filter: ImageFilter.blur(sigmaX: 22, sigmaY: 22),
          child: Material(
            color: Colors.transparent,
            child: InkWell(
              onTap: onPressed,
              customBorder: const CircleBorder(),
              child: Container(
                width: size,
                height: size,
                decoration: BoxDecoration(
                  color: background,
                  shape: BoxShape.circle,
                  border: Border.all(color: borderColor),
                ),
                alignment: Alignment.center,
                child: child,
              ),
            ),
          ),
        ),
      ),
    );
  }
}

class _BottomControls extends StatelessWidget {
  const _BottomControls({
    required this.micPhase,
    required this.micUnlocked,
    required this.connecting,
    required this.onMicPressDown,
    required this.onMicPressUp,
    required this.onMicPressCancel,
    required this.onMicCancel,
    required this.onCameraPressed,
    required this.pulse,
    required this.waveLevels,
  });

  final _MicPhase micPhase;
  final bool micUnlocked;
  final bool connecting;
  final VoidCallback onMicPressDown;
  final VoidCallback onMicPressUp;
  final VoidCallback onMicPressCancel;
  final VoidCallback onMicCancel;
  final VoidCallback onCameraPressed;
  final Animation<double> pulse;
  final List<double> waveLevels;

  @override
  Widget build(BuildContext context) {
    return Row(
      mainAxisSize: MainAxisSize.min,
      children: <Widget>[
        _MicControl(
          phase: micPhase,
          // Available whenever connected: an answer is requested inside the
          // mic.unlock window; otherwise the press barges in on the tutor.
          enabled: !connecting,
          answerRequested: micUnlocked,
          onPressDown: onMicPressDown,
          onPressUp: onMicPressUp,
          onPressCancel: onMicPressCancel,
          onCancel: onMicCancel,
          pulse: pulse,
          waveLevels: waveLevels,
        ),
        const SizedBox(width: 12),
        _CircleControl(
          tooltip: 'Camera',
          onPressed: micPhase == _MicPhase.listening ? null : onCameraPressed,
          background: AppColors.surface.withValues(alpha: 0.45),
          borderColor: AppColors.border.withValues(alpha: 0.55),
          child: const PwonyIcon(
            PwonyIconKind.camera,
            size: 20,
            color: AppColors.white,
          ),
        ),
      ],
    );
  }
}

class _CircleControl extends StatelessWidget {
  const _CircleControl({
    required this.tooltip,
    required this.onPressed,
    required this.child,
    required this.background,
    required this.borderColor,
  });

  final String tooltip;
  final VoidCallback? onPressed;
  final Widget child;
  final Color background;
  final Color borderColor;

  @override
  Widget build(BuildContext context) {
    final disabled = onPressed == null;
    return Semantics(
      button: true,
      label: tooltip,
      child: Tooltip(
        message: tooltip,
        child: ClipOval(
          child: BackdropFilter(
            filter: ImageFilter.blur(sigmaX: 22, sigmaY: 22),
            child: AnimatedContainer(
              duration: const Duration(milliseconds: 220),
              curve: Curves.easeOutCubic,
              width: 52,
              height: 52,
              decoration: BoxDecoration(
                color: background,
                shape: BoxShape.circle,
                border: Border.all(color: borderColor),
              ),
              child: Material(
                color: Colors.transparent,
                child: InkWell(
                  onTap: onPressed,
                  customBorder: const CircleBorder(),
                  child: Center(
                    child: Opacity(opacity: disabled ? 0.45 : 1, child: child),
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

class _MicControl extends StatelessWidget {
  const _MicControl({
    required this.phase,
    required this.enabled,
    required this.answerRequested,
    required this.onPressDown,
    required this.onPressUp,
    required this.onPressCancel,
    required this.onCancel,
    required this.pulse,
    required this.waveLevels,
  });

  final _MicPhase phase;
  final bool enabled;

  /// True inside a mic.unlock answer window; false means a press barges in.
  final bool answerRequested;
  final VoidCallback onPressDown;
  final VoidCallback onPressUp;
  final VoidCallback onPressCancel;
  final VoidCallback onCancel;
  final Animation<double> pulse;
  final List<double> waveLevels;

  @override
  Widget build(BuildContext context) {
    final listening = phase == _MicPhase.listening;
    final submitting = phase == _MicPhase.submitting;
    final starting = phase == _MicPhase.starting;
    final locked = !enabled && !listening && !submitting && !starting;
    // Wave bars only while actually listening. When locked/idle (including
    // an open answer window or barge-in availability before capture starts)
    // the button shows the plain mic icon instead of a fake waveform.
    final showingWave = listening;
    final bg = locked
        ? AppColors.surface.withValues(alpha: 0.55)
        : listening
            ? AppColors.accent
            : submitting || starting
                ? AppColors.accent.withValues(alpha: 0.72)
                : AppColors.accent.withValues(alpha: 0.9);

    return Semantics(
      button: true,
      label: listening
          ? 'Answering, tap to send'
          : starting
              ? 'Starting microphone'
              : submitting
                  ? 'Sending answer'
                  : enabled
                      ? answerRequested
                          ? 'Tap to answer'
                          : 'Tap or hold to interrupt and speak'
                      : 'Microphone locked',
      child: Tooltip(
        message: listening
            ? 'Listening for your answer… tap to send, long press to cancel'
            : starting
                ? 'Opening the microphone…'
                : submitting
                    ? 'Sending your answer…'
                    : enabled
                        ? answerRequested
                            ? 'Your answer is requested — tap to speak'
                            : 'Tap or hold to interrupt the tutor and speak'
                        : 'The microphone opens when the tutor asks for an answer, or tap to interrupt',
        child: ClipRRect(
          borderRadius: BorderRadius.circular(999),
          child: BackdropFilter(
            filter: ImageFilter.blur(sigmaX: 22, sigmaY: 22),
            child: AnimatedContainer(
              duration: const Duration(milliseconds: 220),
              curve: Curves.easeOutCubic,
              width: 132,
              height: 52,
              decoration: BoxDecoration(
                color: bg,
                borderRadius: BorderRadius.circular(999),
                border: Border.all(
                  color:
                      AppColors.white.withValues(alpha: listening ? 0.3 : 0.18),
                ),
              ),
              child: Material(
                color: Colors.transparent,
                // Real press-and-hold push-to-talk (down=start, up=submit)
                // plus tap-to-toggle; long-press cancels the answer.
                child: GestureDetector(
                  behavior: HitTestBehavior.opaque,
                  onTapDown: enabled ? (_) => onPressDown() : null,
                  onTapUp: enabled ? (_) => onPressUp() : null,
                  onTapCancel: enabled ? onPressCancel : null,
                  onLongPress: enabled && listening ? onCancel : null,
                  child: Center(
                    child: AnimatedSwitcher(
                      duration: const Duration(milliseconds: 180),
                      switchInCurve: Curves.easeOutCubic,
                      switchOutCurve: Curves.easeInCubic,
                      child: showingWave
                          ? _Waveform(
                              key: const ValueKey<String>('wave'),
                              levels: waveLevels,
                              pulse: pulse,
                            )
                          : submitting || starting
                              ? SizedBox(
                                  key: ValueKey<String>(
                                      starting ? 'starting' : 'submitting'),
                                  width: 18,
                                  height: 18,
                                  child: CircularProgressIndicator(
                                    strokeWidth: 2,
                                    color:
                                        AppColors.white.withValues(alpha: 0.95),
                                  ),
                                )
                              : PwonyIcon(
                                  key: const ValueKey<String>('mic'),
                                  PwonyIconKind.microphone,
                                  size: 22,
                                  color: locked
                                      ? AppColors.white.withValues(alpha: 0.45)
                                      : AppColors.white,
                                ),
                    ),
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

class _Waveform extends StatelessWidget {
  const _Waveform({super.key, required this.levels, required this.pulse});

  final List<double> levels;
  final Animation<double> pulse;

  @override
  Widget build(BuildContext context) {
    return AnimatedBuilder(
      animation: pulse,
      builder: (context, _) {
        return SizedBox(
          width: 84,
          height: 22,
          child: Row(
            mainAxisAlignment: MainAxisAlignment.center,
            crossAxisAlignment: CrossAxisAlignment.center,
            children: List<Widget>.generate(levels.length, (i) {
              final base = levels[i];
              final wobble = 0.92 + (pulse.value * 0.16);
              final h = (4 + (18 * base * wobble)).clamp(4.0, 22.0);
              return Padding(
                padding: const EdgeInsets.symmetric(horizontal: 1.4),
                child: AnimatedContainer(
                  duration: const Duration(milliseconds: 90),
                  curve: Curves.easeOut,
                  width: 2.6,
                  height: h,
                  decoration: BoxDecoration(
                    color: AppColors.white.withValues(alpha: 0.92),
                    borderRadius: BorderRadius.circular(99),
                  ),
                ),
              );
            }),
          ),
        );
      },
    );
  }
}

/// Red circular push-to-talk control: mic icon when idle, live waveform while
/// capturing. Tap starts capture; tap again (or a pause) submits. Long press
/// cancels an in-flight capture. Manual/PTT mode only - the legacy VAD engine
/// keeps its hands-free control.
class _PushToTalkButton extends StatelessWidget {
  const _PushToTalkButton({
    required this.phase,
    required this.waveLevels,
    required this.pulse,
    required this.onTapDown,
    required this.onTapUp,
    required this.onTapCancel,
    required this.onLongPress,
  });

  final _MicPhase phase;
  final List<double> waveLevels;
  final Animation<double> pulse;
  final VoidCallback onTapDown;
  final VoidCallback onTapUp;
  final VoidCallback onTapCancel;
  final VoidCallback onLongPress;

  static const Color _red = Color(0xFFE5484D);

  @override
  Widget build(BuildContext context) {
    final listening = phase == _MicPhase.listening;
    final busy = phase == _MicPhase.starting || phase == _MicPhase.submitting;
    return Semantics(
      button: true,
      label: listening ? 'Listening. Tap to send' : 'Push to talk',
      child: GestureDetector(
        behavior: HitTestBehavior.opaque,
        onTapDown: (_) => onTapDown(),
        onTapUp: (_) => onTapUp(),
        onTapCancel: onTapCancel,
        onLongPress: listening ? onLongPress : null,
        child: AnimatedContainer(
          duration: const Duration(milliseconds: 220),
          curve: Curves.easeOutCubic,
          width: listening ? 156 : 64,
          height: 64,
          decoration: BoxDecoration(
            color: _red.withValues(alpha: busy ? 0.75 : 1.0),
            borderRadius: BorderRadius.circular(999),
            border: Border.all(color: Colors.white.withValues(alpha: 0.22)),
            boxShadow: <BoxShadow>[
              BoxShadow(
                color: _red.withValues(alpha: 0.35),
                blurRadius: 18,
                offset: const Offset(0, 6),
              ),
            ],
          ),
          child: Center(
            child: AnimatedSwitcher(
              duration: const Duration(milliseconds: 180),
              child: listening
                  ? _Waveform(
                      key: const ValueKey<String>('ptt-wave'),
                      levels: waveLevels,
                      pulse: pulse,
                    )
                  : busy
                      ? const SizedBox(
                          key: ValueKey<String>('ptt-busy'),
                          width: 20,
                          height: 20,
                          child: CircularProgressIndicator(
                            strokeWidth: 2,
                            color: AppColors.white,
                          ),
                        )
                      : const Icon(
                          Icons.mic,
                          key: ValueKey<String>('ptt-mic'),
                          color: AppColors.white,
                          size: 28,
                        ),
            ),
          ),
        ),
      ),
    );
  }
}

class _CameraOverlay extends StatelessWidget {
  const _CameraOverlay({
    required this.controller,
    required this.opening,
    required this.submitting,
    required this.error,
    required this.onClose,
    required this.onCapture,
  });

  final CameraController? controller;
  final bool opening;
  final bool submitting;
  final String? error;
  final VoidCallback onClose;
  final VoidCallback onCapture;

  @override
  Widget build(BuildContext context) {
    final media = MediaQuery.of(context);
    final bottomInset = media.padding.bottom;
    final panelHeight =
        (media.size.height * 0.52).clamp(320.0, media.size.height * 0.7);

    return Stack(
      children: <Widget>[
        Positioned.fill(
          child: GestureDetector(
            onTap: submitting ? null : onClose,
            behavior: HitTestBehavior.opaque,
            child: Container(color: Colors.black.withValues(alpha: 0.28)),
          ),
        ),
        AnimatedPositioned(
          duration: const Duration(milliseconds: 320),
          curve: Curves.easeOutCubic,
          left: 0,
          right: 0,
          bottom: 0,
          height: panelHeight,
          child: ClipRRect(
            borderRadius: const BorderRadius.vertical(top: Radius.circular(28)),
            child: BackdropFilter(
              filter: ImageFilter.blur(sigmaX: 24, sigmaY: 24),
              child: Container(
                decoration: BoxDecoration(
                  color: AppColors.surface.withValues(alpha: 0.58),
                  borderRadius:
                      const BorderRadius.vertical(top: Radius.circular(28)),
                  border: Border.all(
                    color: AppColors.glassTint.withValues(alpha: 0.4),
                  ),
                ),
                child: SafeArea(
                  top: false,
                  child: Padding(
                    padding:
                        EdgeInsets.fromLTRB(16, 12, 16, 12 + bottomInset * 0.2),
                    child: Column(
                      children: <Widget>[
                        Container(
                          width: 36,
                          height: 4,
                          decoration: BoxDecoration(
                            color: AppColors.border.withValues(alpha: 0.7),
                            borderRadius: BorderRadius.circular(99),
                          ),
                        ),
                        const SizedBox(height: 10),
                        Row(
                          children: <Widget>[
                            const Expanded(
                              child: Text(
                                'Camera',
                                style: TextStyle(
                                  color: AppColors.white,
                                  fontSize: 15,
                                  fontWeight: FontWeight.w600,
                                ),
                              ),
                            ),
                            _FloatingCircleButton(
                              tooltip: 'Close camera',
                              onPressed: submitting ? null : onClose,
                              size: 34,
                              background:
                                  AppColors.surface.withValues(alpha: 0.55),
                              borderColor:
                                  AppColors.border.withValues(alpha: 0.55),
                              child: const PwonyIcon(
                                PwonyIconKind.close,
                                size: 16,
                                color: AppColors.white,
                              ),
                            ),
                          ],
                        ),
                        const SizedBox(height: 12),
                        Expanded(
                          child: ClipRRect(
                            borderRadius: BorderRadius.circular(18),
                            child: Container(
                              color: Colors.black,
                              child: _buildPreview(),
                            ),
                          ),
                        ),
                        const SizedBox(height: 14),
                        if (error != null)
                          Padding(
                            padding: const EdgeInsets.only(bottom: 8),
                            child: Text(
                              error!,
                              style: const TextStyle(
                                color: AppColors.muted,
                                fontSize: 12,
                              ),
                            ),
                          ),
                        SizedBox(
                          height: 64,
                          child: Center(
                            child: GestureDetector(
                              onTap: submitting || opening || controller == null
                                  ? null
                                  : onCapture,
                              child: AnimatedContainer(
                                duration: const Duration(milliseconds: 180),
                                width: 64,
                                height: 64,
                                decoration: BoxDecoration(
                                  shape: BoxShape.circle,
                                  color: AppColors.white,
                                  border: Border.all(
                                    color:
                                        AppColors.white.withValues(alpha: 0.35),
                                    width: 4,
                                  ),
                                ),
                                child: submitting
                                    ? const Padding(
                                        padding: EdgeInsets.all(18),
                                        child: CircularProgressIndicator(
                                          strokeWidth: 2.4,
                                          color: AppColors.background,
                                        ),
                                      )
                                    : const SizedBox.shrink(),
                              ),
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
              ),
            ),
          ),
        ),
      ],
    );
  }

  Widget _buildPreview() {
    if (opening) {
      return const Center(
        child:
            CircularProgressIndicator(strokeWidth: 2, color: AppColors.white),
      );
    }
    final c = controller;
    if (c == null || !c.value.isInitialized) {
      return const Center(
        child: Text(
          'Camera preview unavailable',
          style: TextStyle(color: AppColors.muted),
        ),
      );
    }
    final preview = CameraPreview(c);
    if (submitting) {
      return Stack(
        fit: StackFit.expand,
        children: <Widget>[
          preview,
          Container(color: Colors.black.withValues(alpha: 0.25)),
          const Center(
            child: Text(
              'Processing…',
              style: TextStyle(color: AppColors.white, fontSize: 13),
            ),
          ),
        ],
      );
    }
    return preview;
  }
}
