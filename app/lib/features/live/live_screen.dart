import 'dart:async';
import 'dart:convert';
import 'dart:ui' as ui;
import 'dart:math' as math;
import 'dart:typed_data';
import 'dart:ui';

import 'package:camera/camera.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart' hide ConnectionState;
import 'package:flutter/rendering.dart';
import 'package:record/record.dart';

import '../../blackboard/blackboard_view.dart';
import '../../blackboard/model/board_document.dart';
import '../../blackboard/model/board_element.dart';
import '../../blackboard/model/board_event.dart';
import '../../blackboard/model/board_geometry.dart';
import '../../blackboard/model/board_profile.dart';
import '../../blackboard/model/board_transform.dart';
import '../../blackboard/model/board_world.dart';
import '../../blackboard/runtime/blackboard_controller.dart';
import '../../blackboard/runtime/board_reveal_coordinator.dart';
import '../../blackboard/runtime/speech_word_highlight.dart';
import '../../blackboard/runtime/board_viewport_controller.dart';
import '../../core/theme.dart';
import '../../core/widgets/pwony_icons.dart';
import '../../core/widgets/glass_widgets.dart';
import '../../services/realtime_client.dart';
import '../subscription/subscription_screen.dart';
import 'ai_audio_playback.dart';
import 'device_orientation.dart';
import 'widgets/tutor_avatar_overlay.dart';
import 'mic_capture_gate.dart';
import 'push_to_talk.dart';
import 'student_board_controller.dart';
import 'student_toolbar.dart';

/// Live classroom screen: immersive full-screen blackboard experience.
class LiveScreen extends StatefulWidget {
  const LiveScreen({super.key, required this.client});

  final RealtimeClient client;

  @override
  State<LiveScreen> createState() => _LiveScreenState();
}

/// Physical microphone state, kept truthful independently of the user's
/// mute intention (`_micMuted`): the UI must never show "listening" (or an
/// unmuted mic) when the recorder has actually stopped.
enum _MicPhase {
  /// Muted by the user, or never started.
  idle,

  /// Start in flight (permission / recorder warm-up).
  starting,

  /// Recorder is physically capturing right now.
  listening,

  /// PTT/manual release committing the buffered turn.
  submitting,

  /// OS/stream interruption while the user is still unmuted; recovery is
  /// pending or running. The recorder is NOT capturing in this phase.
  interrupted,

  /// Capture failed (permission, device, repeated stream termination).
  /// `_micMuted` is set true alongside, so the UI shows muted.
  failed,
}

class _LiveScreenState extends State<LiveScreen>
    with WidgetsBindingObserver, TickerProviderStateMixin {
  String? _lessonId;
  bool _connecting = false;
  String? _error;
  String _connectionStatus = 'Connecting to your tutor...';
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
  bool _micPassiveListen = false;
  bool _micMuted = true;
  bool _micToggleBusy = false;

  /// Provider VAD negotiated for this session (session.ready /
  /// mic.unlock turn_detection). Grok's official automatic mode is
  /// `server_vad`: the provider segments speech and owns turn boundaries,
  /// so Flutter keeps the recorder running and never stops it for tutor
  /// playback. Local silence detection remains the fallback only for
  /// genuinely manual sessions.
  bool _serverVadEnabled = false;

  /// Hands-free mode: the microphone is always open and turns are opened
  /// automatically, so there is no on-screen mic button.
  bool _autoMicEnabled = true;
  // Locked by default so the board can be panned/zoomed without accidental drawing.
  bool _drawingToolbarUnlocked = false;

  /// Browsers require a real user gesture before audio capture can start.
  /// One tap enables the always-on mic; after that there is no mic button.
  bool _micGestureEnabled = false;
  bool _showMicEnableModal = false;

  /// Server mic.unlock received before the one-time browser audio gesture.
  (String, String?, bool?)? _pendingMicUnlock;
  bool _endingSession = false;
  Completer<void>? _sessionEndCompleter;
  // Subscription billing: latest tick values + one-shot alert guard.
  bool _billingAlertShowing = false;
  String? _billingReason;
  String? _billingPeriodEnd;
  bool _micFirstFrameReported = false;
  DateTime? _lastMicDiagAt;

  /// Single-flight guard for event-driven mic recovery (stream ended /
  /// lifecycle resume / reconnect). Recovery is never periodic: it runs
  /// only after an actual interruption, once, and cannot overlap itself
  /// or a healthy listening stream, so exactly one recorder instance is
  /// active per lesson.
  bool _micRecoveryInProgress = false;

  /// Consecutive stream terminations without a healthy frame in between.
  /// Caps recovery attempts so a permanently dead device settles into
  /// `_MicPhase.failed` (muted UI) instead of looping start/stop.
  int _consecutiveMicRecoveries = 0;
  int _autoBargeSpeechWindows = 0;
  DateTime? _lastAutoBargeInAt;
  String? _activeMicRequestId;
  double _noiseFloorDb = -70.0;
  bool _submittingTurn = false;
  DateTime? _speechStartedAt;
  DateTime? _lastVoiceAt;
  Timer? _vadTimer;
  // Transmission gate only (never a hardware stop): while the tutor speaks /
  // during the post-playback echo-decay transition, frames are not forwarded
  // in manual mode. The recorder itself keeps capturing for the whole
  // unmuted session; `_micCaptureSuspended` is never set true by tutor
  // playback — suspending hardware for playback was the always-on bug.
  bool _micCaptureSuspended = false;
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
  late final StudentBoardController _studentBoard;
  bool _pendingBoardSubmission = false;
  bool _submittingBoard = false;
  String? _roomSpeakingLeaseId;
  Completer<bool>? _roomSpeakingLeaseCompleter;
  Timer? _roomSpeakingLeaseRenewTimer;
  final GlobalKey _boardCaptureKey = GlobalKey();
  late final AnimationController _pulseController;
  late final AiAudioPlaybackController _audioPlayback;

  /// Speech-synchronized board reveal: live board events are held here and
  /// released to [_boardController] only when actual audio playback reaches
  /// their spoken anchor phrase.
  late final BoardRevealCoordinator _boardSync;

  Size? _lastViewportSize;
  BoardRect? _avatarExclusionRect;
  int? _remainingTutoringSeconds;
  int? _subscriptionSecondsLeft;
  int? _prepaidSecondsLeft;
  int? _lastBillingWarnSeconds;
  double _playbackFraction = 1.0;
  DateTime? _lastHighlightRefresh;
  List<BoardElement>? _highlightCandidates;
  int _highlightCandidatesRevision = -1;
  bool _orientationRequested = false;
  bool _boundsSyncScheduled = false;
  bool _boundsSyncFollow = false;
  bool _viewportRestored = false;
  DateTime? _lastBoundsReportAt;
  final Map<String, BoardRect> _reportedBounds = <String, BoardRect>{};

  /// True while board-driven extent/bounds updates are being applied. Those
  /// updates notify the viewport listener too, but they are not the student
  /// exploring: they must never disable following.
  bool _syncingBoardLayout = false;

  StreamSubscription<ConnectionState>? _connSub;
  StreamSubscription<String>? _errSub;
  StreamSubscription<RealtimeMessage>? _msgSub;

  static const Duration _silenceThreshold = Duration(milliseconds: 1800);
  static const Duration _maxListeningDuration = Duration(seconds: 20);
  static const double _speechDbThreshold = -48; // earpiece-friendly, still above noise floor
  /// Acoustic echo-decay after native output drains before mic re-opens.
  /// Keep this generous to prevent tutor speaker audio from being picked up.
  static const Duration defaultEchoDecay = Duration(milliseconds: 1200);

  /// Short residual decay after an explicit barge-in: playback was stopped
  /// (not drained naturally), so only the room tail remains. Frames are
  /// gated (not forwarded) during it while the recorder is already running.
  static const Duration bargeInEchoDecay = Duration(milliseconds: 500);

  /// Configurable acoustic echo-decay period (Dart API; not user UI).
  Duration echoDecay = defaultEchoDecay;

  /// Consecutive speech windows required before "student speech confirmed"
  /// (a single loud spike is never sufficient).
  static const int _minSpeechWindows = 3;

  /// Extra confidence margin above the noise floor for genuine speech.
  static const double _speechConfidenceMarginDb = 8.0;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addObserver(this);
    _boardController = BlackboardController();
    _boardController.addListener(_handleBoardChanged);
    // The live classroom is a continuous world on every device class; the
    // camera follows the tutor horizontally and never moves vertically.
    _viewportController = BoardViewportController(tickerProvider: this);
    _viewportController.addListener(_onCanvasViewportChanged);
    _studentBoard = StudentBoardController(
      sendOp: (operation) => widget.client.sendStudentOp(operation),
      document: () => _boardController.document,
    );
    _boardController.renderCache.bounds.onChanged = _handleRenderBoundsChanged;
    _boardController.onBackfillRequested = (afterSequence) {
      unawaited(widget.client.backfill(afterSequence: afterSequence));
    };
    _pulseController = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 1200),
    )..repeat(reverse: true);
    _audioPlayback = AiAudioPlaybackController();
    _audioPlayback.addListener(_onPlaybackChanged);
    _boardSync = BoardRevealCoordinator(
      onRelease: _releaseBoardEventToController,
      onSkipSequences: _boardController.skipSequencesUpTo,
      // Even when the model writes a whole solution in one burst, the board
      // shows it one line at a time instead of dumping every step at once.
      minReleaseGap: const Duration(milliseconds: 800),
    );
    _audioPlayback.onPlaybackProgress = (snapshot) {
      final enqueued = snapshot.enqueuedSamples;
      _refreshSpeechHighlights(
        enqueued > 0
            ? (snapshot.playedSamples / enqueued).clamp(0.0, 1.0)
            : 1.0,
      );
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
    // If the socket opened before this screen existed, session.ready (and the
    // board snapshot it carries) may already be gone. Recover the board from
    // the authoritative log instead of showing an empty blackboard.
    Future<void>.delayed(const Duration(seconds: 3), () {
      if (!mounted) return;
      if (_boardController.document.elements.isNotEmpty) return;
      if (widget.client.state != ConnectionState.connected) return;
      unawaited(widget.client.requestSnapshot());
      unawaited(widget.client.backfill(afterSequence: 0));
    });
    _connecting = widget.client.state == ConnectionState.connecting;
    _syncConnectionUi(widget.client.state);

    _connSub = widget.client.connectionState.listen((state) {
      if (!mounted) return;
      if (state == ConnectionState.disconnected ||
          state == ConnectionState.error ||
          state == ConnectionState.connecting ||
          state == ConnectionState.interrupted) {
        _boardSync.cancelAllPending();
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
            _error = null;
            _waitingForTutor = false;
            _showToast('Connection interrupted. Reconnecting...');
            break;
          case ConnectionState.error:
          case ConnectionState.disconnected:
            // Keep board visible; show a small toast instead of blocking retry UI.
            _error = null;
            if (state == ConnectionState.error || state == ConnectionState.disconnected) {
              _showToast('Connection issue. Reconnecting...');
            }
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
      final isReconnectish = lower.contains('reconnect') ||
          lower.contains('interrupted') ||
          lower.contains('connection') ||
          lower.contains('temporar') ||
          lower.contains('timed out');
      final isBenignTutor = lower.contains('no active response') ||
          lower.contains('cancellation failed');
      if (isReconnectish) {
        _showToast(message.isNotEmpty ? message : 'Connection interrupted. Reconnecting...');
        setState(() {
          _error = null;
          _waitingForTutor = false;
        });
        return;
      }
      if (isBenignTutor) {
        // Benign race (e.g. cancel when no active response). Keep UI smooth.
        debugPrint('[LiveScreen] benign tutor error suppressed: $message');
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
    _roomSpeakingLeaseRenewTimer?.cancel();
    if (_sessionEndCompleter != null && !_sessionEndCompleter!.isCompleted) {
      _sessionEndCompleter!.complete();
    }
    _connectProgressTimer?.cancel();
    _tutorStartTimer?.cancel();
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
    _viewportController.removeListener(_onCanvasViewportChanged);
    _boardController.renderCache.bounds.onChanged = null;
    _boardController.removeListener(_syncCanvasViewport);
    _boardController.dispose();
    _studentBoard.dispose();
    _viewportController.removeListener(_onCanvasViewportChanged);
    final lessonKey = _lessonId;
    if (lessonKey != null) _viewportController.saveViewport(lessonKey);
    _viewportController.dispose();
    unawaited(DeviceOrientationPolicy.restore());
    super.dispose();
  }

  @override
  void didChangeAppLifecycleState(AppLifecycleState state) {
    if (state == AppLifecycleState.paused ||
        state == AppLifecycleState.inactive ||
        state == AppLifecycleState.detached) {
      // The OS may suspend/kill capture in the background, so release the
      // recorder — but keep the user's unmuted intention (`_micMuted`) and
      // surface the honest `interrupted` phase instead of pretending to
      // listen. Recovery runs once, on return to the foreground.
      if (_micPhase == _MicPhase.listening ||
          _micPhase == _MicPhase.starting) {
        _micContinuous = false;
        if (mounted && !_micMuted) {
          setState(() => _micPhase = _MicPhase.interrupted);
        }
        unawaited(_stopMic(discard: true, silent: true, notifyServer: false));
      }
      if ((state == AppLifecycleState.paused ||
              state == AppLifecycleState.detached) &&
          widget.client.state == ConnectionState.connected) {
        // Explicit pause policy: background time is not billable.
        unawaited(widget.client.pauseSession());
      }
    } else if (state == AppLifecycleState.resumed &&
        widget.client.state == ConnectionState.connected) {
      unawaited(widget.client.resumeSession());
      // Backgrounding interrupted capture: recover the still-unmuted mic
      // exactly once (single-flight; no-op while already listening).
      if (!_micMuted && _micGestureEnabled && !_endingSession) {
        unawaited(_recoverInterruptedMic());
      }
    }
  }

  /// Browser resize, mobile navigation bars and rotation all arrive as
  /// metrics changes. Re-clamp the world viewport against the new size on the
  /// next frame so the board never renders into a stale viewport.
  @override
  void didChangeMetrics() {
    if (!mounted) return;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      final size = MediaQuery.sizeOf(context);
      _lastViewportSize = size;
      _viewportController.onViewportSizeChanged(size);
      _scheduleBoardBoundsSync(follow: true);
    });
  }

  void _showToast(String message) {
    if (!mounted) return;
    final messenger = ScaffoldMessenger.maybeOf(context);
    messenger?.hideCurrentSnackBar();
    messenger?.showSnackBar(
      SnackBar(
        content: Text(message),
        duration: const Duration(seconds: 2),
        behavior: SnackBarBehavior.floating,
        margin: const EdgeInsets.fromLTRB(16, 0, 16, 24),
      ),
    );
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
        _connectionStatus = 'Connecting to your tutor...';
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
          _connectionStatus = 'Connecting to your tutor...';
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

  /// One board change = one layout sync: world extent first, then content
  /// bounds. Both notify the viewport, so they run under
  /// [_syncingBoardLayout]: those notifications are not the student exploring
  /// and must never disable following.
  void _handleBoardChanged() {
    if (!mounted) return;
    _syncingBoardLayout = true;
    try {
      _syncCanvasViewport();
      _syncBoardViewportBounds();
    } finally {
      _syncingBoardLayout = false;
    }
    // Measured bounds are written during paint; check after that frame.
    _scheduleBoardBoundsSync(follow: true);
  }

  /// Recomputes the viewport extent from raw (unclamped) measured bounds.
  /// Clamping here would make content below the current extent invisible to
  /// the extent calculation, so auto-follow could never scroll down to it.
  void _syncBoardViewportBounds() {
    if (!mounted) return;
    final bounds = _boardController.measuredContentBounds(clampToExtent: false);
    _viewportController.onContentBoundsChanged(bounds);
  }

  // Bounds are written during paint. A new measurement is the first moment
  // follow can actually target the new content, so treat it as a follow
  // opportunity (followLatestContent no-ops when already visible).
  void _handleRenderBoundsChanged() => _scheduleBoardBoundsSync(follow: true);

  /// Send newly measured world bounds (debounced, bounded) so the backend can
  /// trim the empty band under a block that rendered shorter than reserved.
  void _reportMeasuredBounds() {
    if (!mounted) return;
    final now = DateTime.now();
    final last = _lastBoundsReportAt;
    if (last != null && now.difference(last).inMilliseconds < 900) return;
    final changed = <String, BoardRect>{};
    for (final entry in _boardController.renderCache.bounds.entries) {
      if (entry.key.isEmpty || entry.value.isEmpty) continue;
      if (_reportedBounds[entry.key] == entry.value) continue;
      changed[entry.key] = entry.value;
      if (changed.length >= 40) break;
    }
    if (changed.isEmpty) return;
    _lastBoundsReportAt = now;
    _reportedBounds.addAll(changed);
    if (_reportedBounds.length > 400) {
      final keep = _reportedBounds.entries.toList(growable: false).sublist(200);
      _reportedBounds
        ..clear()
        ..addEntries(keep);
    }
    unawaited(widget.client.reportBoardBounds(changed));
  }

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
      if (!_viewportRestored && _viewportController.contentBounds != null) {
        _viewportRestored = true;
        final lessonKey = _lessonId;
        if (lessonKey != null &&
            _viewportController.hasSavedViewport(lessonKey)) {
          // Reconnecting to a lesson returns the student to where they were
          // reading; following stays suspended until "Back to live".
          _viewportController.restoreViewport(lessonKey);
        }
      }
      _reportMeasuredBounds();
      if (shouldFollow &&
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

  void _handleMessage(RealtimeMessage message) {
    if (!mounted) return;
    setState(() {
      _lessonId ??= widget.client.lessonId ?? message.lessonId;
    });
    switch (message.type) {
      case RealtimeMessageType.connected:
        if (mounted && _connecting) {
          setState(() {
            _connectionStatus = 'Connecting to your tutor...';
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
        // stays continuous and the frames already flowing to Grok are the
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
      case RealtimeMessageType.micUnlock:
        if (message.micRequiresAnswer || message.micServerVadEnabled) {
          final requestId = message.micRequestId ?? '';
          // Open mic naturally when tutor asks a question / unlocks turn.
          _micGestureEnabled = true;
          _autoMicEnabled = true;
          if (message.micServerVadEnabled) _serverVadEnabled = true;
          unawaited(_unlockMicForQuestion(
            requestId: requestId,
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
      case RealtimeMessageType.roomSpeakingGranted:
        _roomSpeakingLeaseId = message.payload['lease_id'] as String? ?? _roomSpeakingLeaseId;
        _roomSpeakingLeaseCompleter?.complete(true);
        _roomSpeakingLeaseCompleter = null;
        _startRoomLeaseRenewal();
        break;
      case RealtimeMessageType.roomSpeakingDenied:
        _roomSpeakingLeaseCompleter?.complete(false);
        _roomSpeakingLeaseCompleter = null;
        _roomSpeakingLeaseId = null;
        if (mounted) {
          final msg = message.payload['message'] as String? ?? 'Microphone is currently unavailable.';
          ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(msg)));
        }
        break;
      case RealtimeMessageType.roomSpeakingState:
        // Informational; UI can stay simple.
        break;
      case RealtimeMessageType.billingTick:
        final remaining = message.billingRemainingSeconds;
        final warn = message.billingWarnSeconds;
        setState(() {
          if (remaining != null) _remainingTutoringSeconds = remaining;
          _subscriptionSecondsLeft =
              message.billingSubscriptionSeconds ?? _subscriptionSecondsLeft;
          _prepaidSecondsLeft =
              message.billingPrepaidSeconds ?? _prepaidSecondsLeft;
          _billingReason = message.billingReason ?? _billingReason;
          _billingPeriodEnd = message.billingPeriodEnd ?? _billingPeriodEnd;
        });
        // Time-left warnings intentionally not shown on the board UI.
        break;
      case RealtimeMessageType.billingExhausted:
        // Tutoring time is spent: the server paused the lesson and closed
        // the socket (4021). The board/history stay; buy more time to resume.
        setState(() {
          _remainingTutoringSeconds = 0;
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
        // Superseded/ended lesson: capture is over. Show muted+failed so
        // the UI can never claim an unmuted mic on a dead recorder.
        _micMuted = true;
        if (mounted) setState(() => _micPhase = _MicPhase.failed);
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


  /// Progressive drawing lifecycle (region reserved / failed / cancelled).
  void _applyDrawingLifecycle(Map<String, dynamic> payload) {
    final raw = payload['event'] is Map
        ? Map<String, dynamic>.from(payload['event'] as Map)
        : payload;
    final body = raw['payload'] is Map
        ? Map<String, dynamic>.from(raw['payload'] as Map)
        : raw;
    final type = raw['type']?.toString();
    final requestId = body['request_id']?.toString() ??
        body['drawing_id']?.toString() ??
        body['operation_id']?.toString();
    switch (type) {
      case 'drawing_requested':
        final region = BoardRect.tryParse(body['region']);
        _boardController.notifyDrawingRequested(
          requestId: requestId,
          region: region,
        );
        if (region != null) {
          unawaited(_viewportController.focusOnRect(region, animate: true));
        }
        break;
      case 'drawing_stream':
        final region = BoardRect.tryParse(body['region']);
        final svgPartial = body['svg_partial']?.toString();
        _boardController.notifyDrawingStream(
          requestId: requestId,
          svgPartial: svgPartial,
          region: region,
        );
        if (region != null) {
          unawaited(_viewportController.focusOnRect(region, animate: true));
        }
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
      final viewport = _lastViewportSize;
      unawaited(widget.client.sendLayoutContext(
        avatarRect: exclusion,
        viewportWidth: viewport?.width,
        viewportHeight: viewport?.height,
        profile: viewport == null ? null : BoardProfile.forViewport(viewport).name,
      ));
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
    // Self-healing sync: session.ready can race the screen mount, and a
    // broadcast frame that arrived before this screen subscribed is gone.
    // The event log is authoritative, so ask for anything after what we have.
    unawaited(widget.client.backfill(
      afterSequence: _boardController.appliedSequence,
    ));
    // The realtime socket is now connected. Show the one-time microphone
    // modal immediately. Do NOT open the recorder here: browsers keep the
    // audio context suspended until a real user gesture, so background
    // startStream() silently yields zero frames. The modal tap starts it.
    // On reconnect, keep teaching continuity (no modal/reset flash).
    final isReconnectReady = _receivedTeachingContent || _receivedBoardContent || _firstAiResponseReceived;
    if (mounted && !isReconnectReady) {
      setState(() => _showMicEnableModal = true);
    } else if (mounted && isReconnectReady) {
      // Quiet background recovery: keep board as-is and continue.
      _showToast('Reconnected. Continuing lesson...');
      setState(() {
        _waitingForTutor = false;
        _error = null;
      });
      // Reconnect must not duplicate the recorder: recovery is a no-op
      // while listening and only restarts after a genuine interruption.
      if (!_micMuted &&
          _micGestureEnabled &&
          (_micPhase == _MicPhase.interrupted ||
              _micPhase == _MicPhase.idle)) {
        unawaited(_recoverInterruptedMic());
      }
    }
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
    _studentBoard.onBoardEvent(event);
    _boardController.enqueue(event);
    // A highlight is an instruction to look at something: bring its targets
    // into the comfortable viewing area (no-op when already visible).
    if (event.kind == BoardEventType.highlight ||
        event.kind == BoardEventType.highlightEquation) {
      _focusOnEventTargets(event);
    }
    if (_isFullBoardClear(event)) _recycleViewportAfterClear();
  }

  void _focusOnEventTargets(BoardEvent event) {
    final targetIds = <String>[];
    final rawTargetIds = event.payload['target_ids'];
    if (rawTargetIds is List) {
      for (final id in rawTargetIds) {
        if (id != null) targetIds.add(id.toString());
      }
    }
    final single = event.payload['target_id'];
    if (single != null) targetIds.add(single.toString());
    if (targetIds.isEmpty) return;
    unawaited(_viewportController.focusOnElements(
      targetIds,
      document: _boardController.document,
      measuredBounds: Map<String, BoardRect>.fromEntries(
        _boardController.renderCache.bounds.entries,
      ),
      priority: 'high',
    ));
  }

  /// While the student explores older material, do not yank the canvas back
  /// to the live teaching position; following resumes when they return.
  void _onCanvasViewportChanged() {
    // Board-driven extent/bounds updates and programmatic follow animations
    // pass through intermediate offsets that are still far from the latest
    // content. Suspending follow on those frames would cancel the very
    // animation bringing the viewport there.
    if (_syncingBoardLayout || _viewportController.isAnimating) return;
    final visible = _viewportController.visibleRect;
    final latest = _boardController.document.worldExtent;
    final nearLatest = visible.right >= latest - visible.w * 0.35;
    if (!nearLatest) {
      if (_viewportController.followLatest) _viewportController.suspendFollow();
    } else if (!_viewportController.followLatest &&
        !_viewportController.isManuallyInteracting) {
      _viewportController.resumeFollow();
    }
  }

  /// Keep the continuous world extent in sync with all preserved content.
  /// No page index is involved: the extent is the right edge of the world.
  void _syncCanvasViewport({bool jump = false}) {
    final document = _boardController.document;
    if (jump) {
      final bounds = BoardWorldLayout.worldBounds(
        document.elements.values.where((element) => element.isVisible),
        origins: document.worldOrigins,
      );
      final visibleWidth = _viewportController.visibleRect.w;
      final target = bounds == null || bounds.isEmpty
          ? 0.0
          : math.max(0.0, bounds.right - visibleWidth + 0.08);
      _viewportController.setCameraX(target);
    }
  }

  final SpeechWordHighlighter _speechHighlighter = SpeechWordHighlighter();

  /// Recently written board elements eligible for live speech highlighting
  /// (newest writes first; the tutor talks about recent lines, not history).
  List<BoardElement> _recentWrittenElements() {
    if (_highlightCandidatesRevision == _boardController.document.revision &&
        _highlightCandidates != null) {
      return _highlightCandidates!;
    }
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
    final result = els.take(8).toList(growable: false);
    _highlightCandidates = result;
    _highlightCandidatesRevision = _boardController.document.revision;
    return result;
  }

  /// Projects spoken words onto the audio fraction that has actually played.
  ///
  /// Grok only sends coarse transcript deltas (no word timestamps), so this is
  /// a playback-paced estimate: it never shows words before their audio.
  void _refreshSpeechHighlights([double? fraction]) {
    if (fraction != null) _playbackFraction = fraction;
    final now = DateTime.now();
    if (fraction != null &&
        fraction > 0 &&
        fraction < 1 &&
        _lastHighlightRefresh != null &&
        now.difference(_lastHighlightRefresh!).inMilliseconds < 90) {
      return;
    }
    _lastHighlightRefresh = now;
    final highlights = _speechHighlighter.highlightsFor(
      fraction: _playbackFraction,
      candidateElements: _recentWrittenElements(),
    );
    _boardController.setSpeechTokenHighlights(highlights);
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
    _speechHighlighter.update(
      responseId: responseId,
      text: text,
      isFinal: isFinal,
      candidateElements: _recentWrittenElements(),
    );
    _refreshSpeechHighlights();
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
    _boardController.renderCache.resetForSnapshot();
    _viewportController.onContentBoundsChanged(null);
    _viewportController.setCameraX(0.0);
    _viewportController.resumeFollow();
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
      ).clampToExtent(1.0, horizontalExtent: position.x + 0.1);
      unawaited(_viewportController.focusOnRect(
        pointRect,
        animate: animate,
      ));
    }
    // Scale hints are ignored: the board has no zoom, only horizontal camera.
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
    // A new tutor response NEVER touches the recorder: capture and
    // transmission are separate. The recorder keeps running for the whole
    // unmuted session; in manual mode the frame gate simply stops
    // forwarding while the tutor plays (echo classifier + provider VAD
    // handle bleed), and in provider-VAD mode frames keep flowing so the
    // provider can hear a genuine barge-in.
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
    // Grok uses ids like "resp_abc123". int.tryParse always returned null,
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

  /// A genuine hold released while capture was still starting: submit as
  /// soon as listening lands instead of leaving hands-free capture running.
  bool _pendingSubmitOnListening = false;

  /// Student pressed the mic: barge in immediately and open a fresh turn.
  ///
  /// Complete lifecycle, in order: mint a barge-in turn locally when no
  /// answer window is open -> verify camera/permission BEFORE interrupting
  /// the tutor -> stop local playback (awaited) -> tell the server to cancel
  /// tutor generation (awaited) -> open capture gated by echo decay, with
  /// audio.start(reason: barge_in|answer) preceding the first frame. Release
  /// submits through _finishListening.
  Future<void> _toggleMicMute() async {
    if (_micToggleBusy) return;
    _micToggleBusy = true;
    try {
      final next = !_micMuted;
      if (mounted) setState(() => _micMuted = next);
      if (next) {
        _logMic('Mic muted by user');
        _consecutiveMicRecoveries = 0;
        _ptt.cancelTurn();
        _micUnlockedForQuestion = false;
        _activeMicRequestId = null;
        _micBargeInTurn = false;
        _micContinuous = false;
        await _stopMic(discard: true, silent: true, notifyServer: false);
        if (mounted) setState(() => _micPhase = _MicPhase.idle);
        return;
      }
      _logMic('Mic unmuted by user');
      _micContinuous = true;
      _micGestureEnabled = true;
      _autoMicEnabled = true;
      // User gesture: start mic capture now. Keep passive so we don't
      // interrupt/cut AI playback; VAD/turn handling decides when to submit.
      if (_micPhase == _MicPhase.idle && !_submittingTurn) {
        unawaited(_activateMic(passive: true));
      }
    } finally {
      _micToggleBusy = false;
    }
  }

  Future<void> _activateMic({bool passive = false}) async {
    if (_micMuted) return;
    if (!_micUnlockedForQuestion || _activeMicRequestId == null) {
      final bargeId = 'barge_${DateTime.now().microsecondsSinceEpoch}';
      _ptt.unlockForBargeIn(bargeId);
      _micBargeInTurn = !passive;
      _micUnlockedForQuestion = true;
      _activeMicRequestId = bargeId;
      _micGate.unlock();
      _micGate.echoDecay = passive ? echoDecay : bargeInEchoDecay;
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
        _micPhase = _MicPhase.failed;
        _micMuted = true;
        _error = 'Microphone permission is required. Tap mic to unmute and retry.';
      });
      return;
    }
    _logMic('Push-to-talk pressed', extra: activation.requestId);
    if (!passive) {
      // Barge-in: only interrupt when tutor is actually speaking/thinking.
      // Sending interrupt with no active response causes Grok cancel errors.
      final activeRid = _audioPlayback.activeResponseId;
      final hasActiveTutor = activeRid != null && activeRid.isNotEmpty;
      if (hasActiveTutor) {
        for (final snap in _audioPlayback.snapshotsForQueuedResponses()) {
          _boardSync.cancelResponse(snap.responseId);
        }
        _boardSync.cancelResponse(activeRid);
        await _audioPlayback.interrupt(keepNewer: false);
        await widget.client.interrupt(keepMicUnlocked: true);
      } else {
        debugPrint('[LiveScreen] mic tap: no active tutor response; skipping interrupt');
      }
    }
    await _startListening(
      turnGeneration: activation.generation,
      permissionVerified: true,
      passive: passive,
    );
  }

  /// One-time user gesture that unlocks browser audio capture. The mic then
  /// stays on for the whole lesson; no persistent mic control is shown.
  Future<bool> _acquireRoomSpeakingLease() async {
    _roomSpeakingLeaseCompleter?.complete(false);
    _roomSpeakingLeaseCompleter = Completer<bool>();
    try {
      await widget.client.sendSpeakingRequest();
    } catch (_) {
      _roomSpeakingLeaseCompleter?.complete(false);
      _roomSpeakingLeaseCompleter = null;
      return false;
    }
    try {
      return await _roomSpeakingLeaseCompleter!.future.timeout(const Duration(seconds: 5));
    } catch (_) {
      return false;
    } finally {
      if (_roomSpeakingLeaseCompleter != null && !_roomSpeakingLeaseCompleter!.isCompleted) {
        _roomSpeakingLeaseCompleter!.complete(false);
      }
      _roomSpeakingLeaseCompleter = null;
    }
  }

  void _startRoomLeaseRenewal() {
    _roomSpeakingLeaseRenewTimer?.cancel();
    final leaseId = _roomSpeakingLeaseId;
    if (leaseId == null || leaseId.isEmpty) return;
    _roomSpeakingLeaseRenewTimer = Timer.periodic(const Duration(seconds: 8), (_) async {
      final id = _roomSpeakingLeaseId;
      if (id == null || id.isEmpty) return;
      try {
        await widget.client.sendSpeakingRenew(leaseId: id);
      } catch (_) {}
    });
  }

  Future<void> _releaseRoomSpeakingLease() async {
    _roomSpeakingLeaseRenewTimer?.cancel();
    _roomSpeakingLeaseRenewTimer = null;
    final leaseId = _roomSpeakingLeaseId;
    _roomSpeakingLeaseId = null;
    if (leaseId == null || leaseId.isEmpty) return;
    try {
      await widget.client.sendSpeakingRelease(leaseId: leaseId);
    } catch (_) {}
  }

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
    final pending = _pendingMicUnlock;
    _pendingMicUnlock = null;
    if (pending != null && pending.$1.isNotEmpty) {
      await _unlockMicForQuestion(
        requestId: pending.$1,
        reason: pending.$2,
        serverVad: pending.$3,
      );
    } else {
      await _startAlwaysOnMic();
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
        // Keep MODE_NORMAL and force the loudspeaker: MODE_IN_COMMUNICATION
        // routed the tutor's playback to the earpiece (the "call" speaker),
        // so the AI sounded muted even while it was still speaking.
        androidConfig: const AndroidRecordConfig(
          audioSource: AndroidAudioSource.voiceCommunication,
          speakerphone: true,
          audioManagerMode: AudioManagerMode.modeNormal,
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
    if (_micMuted) return;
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
  /// talked over the student for seconds. Frames keep flowing to Grok
  /// continuously, so the provider still segments/answers the utterance;
  /// stopping the speaker also removes bleed from the mic. Late deltas of
  /// the flushed response are dropped by the playback stale-mark. This is
  /// deliberately NOT _autoBargeIn: no stop/startStream, no barge_in
  /// audio.start, so no student audio is discarded in a restart gap.
  Future<void> _flushPlaybackForLocalSpeech({
    double? peak,
    double? tutorLevel,
  }) async {
    _diag('local_barge_flush', {
      if (peak != null) 'peak': peak,
      if (tutorLevel != null) 'tutor': tutorLevel,
    });
    debugPrint(
      '[LiveScreen] local loud speech while tutor playing: flushing '
      'playback immediately (mic untouched)',
    );
    for (final snap in _audioPlayback.snapshotsForQueuedResponses()) {
      _boardSync.cancelResponse(snap.responseId);
    }
    _boardSync.cancelResponse(_audioPlayback.activeResponseId);
    await _audioPlayback.interrupt(keepNewer: false);
    // Tell the backend too: cancel tutor generation server-side. The
    // student's frames are already flowing continuously, so the provider
    // segments the utterance itself (server_vad); the reopen below only
    // rebinds the backend turn on the SAME recorder stream — no
    // stop/startStream, no deaf gap.
    await widget.client.interrupt(keepMicUnlocked: true);
    if (_micPhase == _MicPhase.listening) {
      await _reopenPassiveListenNow();
    } else {
      await _activateMic(passive: true);
    }
  }

  /// Speech detected while the tutor is speaking (manual-mode fallback):
  /// cancel playback/server response and rebind a fresh backend turn on
  /// the SAME continuous recorder stream. The recorder is never stopped
  /// or restarted here — capture and transmission stay independent.
  Future<void> _autoBargeIn() async {
    _diag('auto_barge_in');
    if (!_autoMicEnabled || _connecting) {
      _logMic(
        'Automatic barge-in ignored',
        extra: !_autoMicEnabled ? 'auto mic disabled' : 'connecting',
      );
      return;
    }
    _logMic('Automatic barge-in accepted');
    _autoBargeSpeechWindows = 0;
    await _flushPlaybackForLocalSpeech();
  }

  /// Open the microphone for the answer window granted by `mic.unlock`.
  Future<void> _unlockMicForQuestion({
    required String requestId,
    String? reason,
    bool? serverVad,
  }) async {
    if (!mounted || requestId.isEmpty) return;
    if (_connecting || _submittingTurn || _lessonId == null) return;
    if (serverVad != null) _serverVadEnabled = serverVad;
    if (_micMuted) return;
    if (_micPhase == _MicPhase.listening ||
        _micPhase == _MicPhase.starting) {
      // Already capturing (often a passive/barge-in listen). Upgrade the
      // current listen to this question-answer window so the teacher's
      // question turn is bound to the expected request id.
      _micUnlockedForQuestion = true;
      _micBargeInTurn = false;
      _activeMicRequestId = requestId;
      _ptt.unlock(requestId);
      _ptt.activate();
      _micGate.unlock();
      _logMic('Microphone question window updated', extra: reason);
      if (mounted) {
        setState(() {
          _error = null;
          _waitingForTutor = false;
          if (reason != null && reason.isNotEmpty) {
            _startupStatusMessage = reason;
          }
        });
      }
      // Rebind backend turn to this question request without restarting audio.
      unawaited(
        widget.client.audioStart(requestId: requestId, reason: reason ?? 'question'),
      );
      return;
    }
    if (_micPhase == _MicPhase.submitting) {
      return;
    }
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
    if (_endingSession || !_micGestureEnabled || _connecting || _micMuted) return;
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
    // Server lock (disconnect): recorder stops, so reflect reality —
    // muted + failed, never an unmuted mic over a stopped recorder.
    if (mounted) {
      setState(() {
        _micMuted = true;
        _micPhase = _MicPhase.failed;
      });
    }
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
            _micPhase = _MicPhase.failed;
            _micMuted = true;
            _error = 'Microphone permission is required. Tap mic to unmute and retry.';
          });
          return;
        }
      }

      // Acquire room speaking lease (no-op for normal lessons; server grants).
      final leaseOk = await _acquireRoomSpeakingLease();
      if (!leaseOk) {
        _ptt.cancelTurn();
        _pendingSubmitOnListening = false;
        _micContinuous = false;
        if (mounted) setState(() { _micPhase = _MicPhase.failed; _micMuted = true; });
        return;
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
        _micContinuous = false;
        if (mounted && _micPhase == _MicPhase.starting) {
          setState(() { _micPhase = _MicPhase.failed; _micMuted = true; });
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
      _micPassiveListen = passive;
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
        _micContinuous = false;
        await _stopMicNow(discard: true, silent: true);
        if (mounted) {
          setState(() {
            _micPhase = _MicPhase.failed;
            _micMuted = true; // reflect reality; user can unmute to retry
            _error = 'Microphone could not start. Tap the mic to unmute and retry.';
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
            // A healthy frame proves capture is real again: reset the
            // consecutive-termination counter used to cap recovery.
            _consecutiveMicRecoveries = 0;
            _diag('first_frame');
          }
          // PCM16 frames must be even-length; drop a stray trailing byte
          // from worklet chunking instead of forwarding a corrupt frame.
          if (chunk.isEmpty) return;
          if (chunk.length.isOdd) {
            chunk = Uint8List.sublistView(chunk, 0, chunk.length - 1);
          }
          // Avelut policy: single gate decides whether frames reach Grok.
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
        onError: (Object error, StackTrace stack) {
          if (micGen != _micGeneration) return; // stale session error
          debugPrint('[LiveScreen] microphone stream error: $error\n$stack');
          unawaited(_handleMicStreamEnded(micGen, error: '$error'));
        },
        // Stream completion is an interruption too (Android may end the
        // stream on permission revocation / device loss). Without onDone
        // the screen kept showing "listening" over a dead recorder.
        onDone: () {
          if (micGen != _micGeneration) return; // stale session
          unawaited(_handleMicStreamEnded(micGen));
        },
        cancelOnError: false,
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
        // reach Grok and provider semantic VAD may ignore filler onsets
        // ("hmm"/"uhm") that a human conversational partner would yield to.
        // This is also the fallback for image lessons forced into manual VAD.
        final tutorActiveForBarge = _isAiPlaybackActive ||
            _audioPlayback.isPlaying ||
            _audioPlayback.hasBufferedAudio;
        // VAD-mode local flush runs hotter than the manual barge-in: the
        // provider already gates real speech at -0.3 sensitivity, so the
        // local trigger only needs to catch clear near-mic vocalizations
        // the provider semantics ignore. Small room noise / speaker bleed
        // (peak01 ~0.2-0.35) must never stop the tutor by itself. The floor
        // also follows the tutor's current output level: on a loud phone the
        // tutor's own voice reaches the mic and used to interrupt itself.
        final bargePeakThreshold = _micGate.bargeInPeakThreshold(
          tutorLevel: _tutorAudioLevel,
          serverVad: _serverVadEnabled,
        );
        final bargeWindowsNeeded = _serverVadEnabled ? 4 : 3;
        // Do not locally interrupt AI during passive/unmuted listening; let
        // server VAD handle turn-taking to avoid false echo-triggered cracks.
        if (!_micPassiveListen &&
            _micBargeInTurn &&
            _autoMicEnabled &&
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
                ? _flushPlaybackForLocalSpeech(
                    peak: peak01,
                    tutorLevel: _tutorAudioLevel,
                  )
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
        // Server VAD handles turn end; no manual commit.
        _pendingSubmitOnListening = false;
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
        _micPhase = _MicPhase.failed;
        _micMuted = true;
        _error = 'Microphone access failed. Tap the mic to retry.';
      });
    }
  }

  /// The recorder stream ended or errored while it was supposed to be
  /// capturing (OS interruption, permission revocation, device loss).
  /// Marks the honest `interrupted` phase — never leaves a false
  /// "listening"/unmuted state — preserves the user's unmuted intention,
  /// and attempts one serialized recovery.
  Future<void> _handleMicStreamEnded(int micGen, {String? error}) async {
    if (micGen != _micGeneration || !mounted) return;
    if (_micPhase != _MicPhase.listening) return;
    if (_micMuted || _endingSession) return;
    _logMic(
      'Microphone stream ended unexpectedly',
      extra: error ?? 'onDone',
    );
    _diag('mic_stream_ended', {if (error != null) 'error': error});
    _micContinuous = false;
    _ptt.cancelTurn();
    setState(() {
      _micPhase = _MicPhase.interrupted;
      _error = 'Microphone interrupted. Recovering…';
    });
    await _recoverInterruptedMic();
  }

  /// Event-driven recovery of an interrupted mic whose user is still
  /// unmuted. Single-flight and serialized through the mic-op chain:
  /// stops any stale recorder handle, then starts exactly one fresh
  /// stream. No-op while already listening (reconnects, tutor turns and
  /// lifecycle resumes can never create a second recorder instance),
  /// and gives up into `failed` (muted UI) after repeated terminations
  /// without a healthy frame.
  Future<void> _recoverInterruptedMic() async {
    if (_micRecoveryInProgress) return;
    if (_micMuted || _endingSession || !_micGestureEnabled) return;
    if (_micPhase == _MicPhase.listening ||
        _micPhase == _MicPhase.starting ||
        _micPhase == _MicPhase.submitting) {
      return;
    }
    _micRecoveryInProgress = true;
    try {
      _consecutiveMicRecoveries++;
      if (_consecutiveMicRecoveries > 2) {
        _logMic(
          'Microphone recovery exhausted',
          extra: '$_consecutiveMicRecoveries consecutive terminations',
        );
        if (mounted) {
          setState(() {
            _micPhase = _MicPhase.failed;
            _micMuted = true;
            _error =
                'Microphone capture failed. Tap the mic to unmute and retry.';
          });
        }
        return;
      }
      // Release any stale handle before the fresh start (serialized).
      await _stopMic(discard: true, silent: true, notifyServer: false);
      if (!mounted || _micMuted || _endingSession) return;
      _ptt.cancelTurn();
      _micUnlockedForQuestion = false;
      _activeMicRequestId = null;
      _micBargeInTurn = false;
      _micFirstFrameReported = false;
      if (mounted) setState(() => _micPhase = _MicPhase.idle);
      await _activateMic(passive: _serverVadEnabled);
    } finally {
      _micRecoveryInProgress = false;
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
      // Tutor playback must NEVER stop the recorder. Only the transmission
      // gate changes: provider-VAD mode keeps forwarding (the provider
      // segments speech and hears barge-ins over tutor audio, quiet echo
      // is classifier-dropped); manual mode stops forwarding while the
      // tutor plays but keeps capturing.
      _micGate.tutorPlaying = true;
    } else if (!active && _tutorPlayingLogged) {
      _tutorPlayingLogged = false;
      _logMic('Tutor playback fully drained');
      _micGate.onTutorDrained(DateTime.now());
      _micGate.resumeCapture();
      // Nothing to reopen: the recorder never stopped. If capture was
      // interrupted for an unrelated reason, this is a no-op while
      // listening and a single recovery otherwise.
      if (!_micMuted && _micPhase == _MicPhase.interrupted) {
        unawaited(_recoverInterruptedMic());
      }
    }
  }

  void _resetVadState() {
    _speechDetected = false;
    _lastVoiceAt = null;
    _consecutiveSpeechWindows = 0;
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
    // Always-on mic: while unmuted/continuous, keep capture open.
    // No local silence/max-duration auto-stop or discard/restart cycle.
    if (_micContinuous && !_micMuted) return;
    if (_micPassiveListen) return;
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
    // Continuous provider-VAD mode: a release only closes the backend turn
    // window. The recorder keeps capturing untouched (no stop, no restart
    // timer); a fresh turn is rebound on the same stream immediately.
    if (_serverVadEnabled && !_micMuted && _micGestureEnabled) {
      final silentRelease =
          !_speechDetected && _micGate.peakLevel < 0.08;
      if (action == PttReleaseAction.discard || silentRelease) {
        _ptt.cancelTurn();
        _logMic('Silent release discarded');
        await _reopenPassiveListenNow();
        return;
      }
      _submittingTurn = true;
      _ptt.markCommitted();
      _logMic('Push-to-talk released, committing audio');
      try {
        await widget.client.audioStop(
          submitted: true,
          requestId: _activeMicRequestId,
        );
      } finally {
        _ptt.complete();
        _micUnlockedForQuestion = false;
        _micBargeInTurn = false;
        _activeMicRequestId = null;
        _submittingTurn = false;
      }
      await _reopenPassiveListenNow();
      return;
    }
    if (action == PttReleaseAction.discard) {
      _ptt.cancelTurn();
      _logMic('Empty press discarded');
      await _stopMic(discard: true, silent: true);
      await _releaseRoomSpeakingLease();
      if (mounted) setState(() => _micPhase = _MicPhase.idle);
      return;
    }
    if (!_speechDetected && _micGate.peakLevel < 0.08) {
      // Nothing speech-like was captured (silent hold / no voice): committing
      // a silent buffer makes Grok's Semantic VAD reject it with an error.
      // Discard instead -- the backend resumes teaching (barge-in) or keeps
      // the question window open (answer) for a retry.
      _ptt.cancelTurn();
      _logMic('Silent release discarded');
      await _stopMic(discard: true, silent: true);
      await _releaseRoomSpeakingLease();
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
      await _releaseRoomSpeakingLease();
      if (mounted) {
        setState(() {
          _micPhase = _MicPhase.idle;
          _micContinuous = false;
        });
      }
    } finally {
      _submittingTurn = false;
      // Event-driven only: if the user is still unmuted, reopen capture
      // immediately on the serialized chain. No periodic restart timer.
      if (_autoMicEnabled &&
          !_micMuted &&
          !_connecting &&
          !_endingSession &&
          mounted) {
        unawaited(_startAlwaysOnMic());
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
      // Camera capture and the always-on mic must not fight over the
      // device: release capture, keep the unmuted intention, and show
      // `interrupted` until the camera closes and capture recovers.
      _micContinuous = false;
      if (mounted && !_micMuted) {
        setState(() => _micPhase = _MicPhase.interrupted);
      }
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
    // Opening the camera stopped capture (device conflict); closing it
    // recovers the still-unmuted mic exactly once.
    if (!_micMuted && _micGestureEnabled && !_endingSession) {
      unawaited(_recoverInterruptedMic());
    }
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

  BoardProfile get _boardProfile => BoardProfile.forViewport(
        _lastViewportSize ?? MediaQuery.sizeOf(context),
      );

  String _formatTutoringTime(int seconds) {
    final total = seconds.clamp(0, 864000);
    final hours = total ~/ 3600;
    final minutes = (total % 3600) ~/ 60;
    final secs = total % 60;
    final mm = minutes.toString().padLeft(2, '0');
    final ss = secs.toString().padLeft(2, '0');
    return hours > 0 ? '$hours:$mm:$ss' : '$mm:$ss';
  }

  Offset _worldOf(Offset local) {
    final size = _lastViewportSize ?? MediaQuery.sizeOf(context);
    final transform = BoardTransform.fromSize(
      size,
      cameraX: _viewportController.cameraX,
    );
    final point = transform.toWorld(local);
    return Offset(point.x, point.y);
  }

  Future<void> _promptStudentText(Offset at) async {
    final controller = TextEditingController();
    final text = await showDialog<String>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        backgroundColor: const Color(0xFF16181F),
        title: const Text('Add text', style: TextStyle(color: Colors.white, fontSize: 17)),
        content: TextField(
          controller: controller,
          autofocus: true,
          style: const TextStyle(color: Colors.white),
          decoration: const InputDecoration(
            hintText: 'Write a note or formula',
            hintStyle: TextStyle(color: Colors.white38),
          ),
          onSubmitted: (value) => Navigator.of(dialogContext).pop(value),
        ),
        actions: <Widget>[
          TextButton(
            onPressed: () => Navigator.of(dialogContext).pop(),
            child: const Text('Cancel', style: TextStyle(color: Colors.white70)),
          ),
          FilledButton(
            onPressed: () => Navigator.of(dialogContext).pop(controller.text),
            child: const Text('Add'),
          ),
        ],
      ),
    );
    controller.dispose();
    if (text != null && text.trim().isNotEmpty) {
      _studentBoard.sendText(at, text);
      if (mounted) setState(() => _pendingBoardSubmission = true);
    }
  }


  Future<void> _submitBoardWriting() async {
    if (_submittingBoard || !_pendingBoardSubmission) return;
    if (mounted) setState(() => _submittingBoard = true);
    final ok = await _sendStudentBoardSnapshot();
    if (!mounted) return;
    setState(() {
      _submittingBoard = false;
      if (ok) _pendingBoardSubmission = false;
    });
    if (!ok) {
      ScaffoldMessenger.of(context).showSnackBar(
        const SnackBar(content: Text('Could not submit board writing. Please try again.')),
      );
    }
  }

  Future<bool> _sendStudentBoardSnapshot() async {
    try {
      final boundary = _boardCaptureKey.currentContext?.findRenderObject()
          as RenderRepaintBoundary?;
      if (boundary == null) return false;
      // Small delay so the latest stroke is painted.
      await Future<void>.delayed(const Duration(milliseconds: 120));
      final image = await boundary.toImage(pixelRatio: 1.0);
      final byteData = await image.toByteData(format: ui.ImageByteFormat.png);
      if (byteData == null) return false;
      final bytes = byteData.buffer.asUint8List();
      // Keep payload bounded.
      if (bytes.length > 1500000) return false;
      final b64 = base64Encode(bytes);
      await widget.client.sendStudentBoardSnapshot(b64);
      return true;
    } catch (e) {
      debugPrint('[LiveScreen] board snapshot send failed: $e');
      return false;
    }
  }
  @override
  Widget build(BuildContext context) {
    // Report viewport size to the controller for mobile-first auto-pan decisions.
    final viewportSize = MediaQuery.of(context).size;
    if (!_orientationRequested) {
      _orientationRequested = true;
      unawaited(DeviceOrientationPolicy.enterLandscape(viewport: viewportSize));
    }
    // Landscape-first phones: never let the teaching board collapse into a
    // portrait/vertical layout. If the platform cannot be rotated (browser
    // without the Screen Orientation API, lock ignored), explain instead.
    if (DeviceOrientationPolicy.requiresLandscape(viewportSize)) {
      return Scaffold(
        backgroundColor: const Color(0xFF000000),
        body: SafeArea(
          child: RotateDeviceScreen(
            onRequestLandscape: () => unawaited(
              DeviceOrientationPolicy.enterLandscape(viewport: viewportSize),
            ),
          ),
        ),
      );
    }
    final avatarExclusion = BoardWorldLayout.avatarExclusion(viewportSize);
    _avatarExclusionRect = avatarExclusion;
    if (_lastViewportSize != viewportSize) {
      _lastViewportSize = viewportSize;
      _viewportController.onViewportSizeChanged(viewportSize);
      _scheduleBoardBoundsSync();
      if (avatarExclusion != null) {
        unawaited(widget.client.sendLayoutContext(
          avatarRect: avatarExclusion,
          viewportWidth: viewportSize.width,
          viewportHeight: viewportSize.height,
          profile: BoardProfile.forViewport(viewportSize).name,
        ));
      }
    }

    return Scaffold(
      backgroundColor: AppColors.background,
      body: Stack(
        fit: StackFit.expand,
        children: <Widget>[
          // Blackboard remains mounted at all times.
          const Positioned.fill(child: ColoredBox(color: Color(0xFF000000))),

          Positioned.fill(
            child: GestureDetector(
              // A tap never starts a pan, so the text tool would be dead
              // without this: one tap places the caret for the note editor.
              onTapUp: (details) {
                final drawingLocked = _autoMicEnabled && !_drawingToolbarUnlocked;
                if (drawingLocked || _studentBoard.tool != StudentTool.text) return;
                unawaited(_promptStudentText(
                  _worldOf(details.localPosition),
                ));
              },
              onPanStart: (details) {
                final drawingLocked = _autoMicEnabled && !_drawingToolbarUnlocked;
                if (drawingLocked || _studentBoard.tool == StudentTool.move) {
                  _viewportController.onManualInteractionStart();
                } else {
                  _studentBoard.pointerDown(_worldOf(details.localPosition));
                }
              },
              onPanUpdate: (details) {
                final drawingLocked = _autoMicEnabled && !_drawingToolbarUnlocked;
                if (drawingLocked || _studentBoard.tool == StudentTool.move) {
                  _viewportController.panByPixels(details.delta.dx);
                } else {
                  _studentBoard.pointerMove(_worldOf(details.localPosition));
                }
              },
              onPanEnd: (_) {
                final drawingLocked = _autoMicEnabled && !_drawingToolbarUnlocked;
                if (drawingLocked || _studentBoard.tool == StudentTool.move) {
                  _viewportController.onManualInteractionEnd();
                  return;
                }
                final tool = _studentBoard.tool;
                final at = _studentBoard.pointerUp();
                if (at != null) {
                  unawaited(_promptStudentText(at));
                } else if (tool != StudentTool.text) {
                  if (mounted) setState(() => _pendingBoardSubmission = true);
                }
              },
              onPanCancel: () {
                final drawingLocked = _autoMicEnabled && !_drawingToolbarUnlocked;
                if (drawingLocked || _studentBoard.tool == StudentTool.move) {
                  _viewportController.onManualInteractionEnd();
                } else {
                  _studentBoard.pointerUp();
                }
              },
              child: RepaintBoundary(
                key: _boardCaptureKey,
                child: Stack(
                  fit: StackFit.expand,
                  children: <Widget>[
                    BlackboardView(
                      controller: _boardController,
                      viewportController: _viewportController,
                    ),
                    IgnorePointer(
                      child: CustomPaint(
                        painter: StudentPreviewPainter(
                          controller: _studentBoard,
                          transform: BoardTransform.fromSize(
                            viewportSize,
                            cameraX: _viewportController.cameraX,
                          ),
                        ),
                      ),
                    ),
                    Positioned.fill(
                      child: IgnorePointer(
                        child: AnimatedBuilder(
                          animation: _boardController,
                          builder: (context, _) {
                            final transform = BoardTransform.fromSize(
                              viewportSize,
                              cameraX: _viewportController.cameraX,
                            );
                            final labels = <Widget>[];
                            final seen = <String>{};
                            for (final element in _boardController.document.elements.values) {
                              if (!element.isVisible || !element.isStudentOwned) continue;
                              final name = element.authorDisplayName;
                              final authorId = element.authorId ?? name;
                              if (name == null || name.isEmpty) continue;
                              if (authorId != null && !seen.add(authorId)) continue;
                              final pos = element.position;
                              if (pos == null) continue;
                              final screen = transform.toPixels(pos);
                              final dx = screen.dx.clamp(0.0, viewportSize.width - 90.0);
                              final dy = (screen.dy - 18).clamp(0.0, viewportSize.height - 18.0);
                              labels.add(Positioned(
                                left: dx,
                                top: dy,
                                child: Container(
                                  padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
                                  decoration: BoxDecoration(
                                    color: Colors.black54,
                                    borderRadius: BorderRadius.circular(8),
                                    border: Border.all(color: Colors.white24),
                                  ),
                                  child: Text(
                                    name,
                                    style: const TextStyle(color: Colors.white70, fontSize: 10, fontWeight: FontWeight.w600),
                                  ),
                                ),
                              ));
                            }
                            return Stack(children: labels);
                          },
                        ),
                      ),
                    ),
                  ],
                ),
              ),
            ),
          ),

          // Continuous-canvas navigation: no page numbers, only a way back
          // to the live teaching position while exploring earlier material.
          Positioned(
            top: MediaQuery.of(context).padding.top + 12,
            right: 12,
            child: ListenableBuilder(
              listenable: Listenable.merge(
                  <Listenable>[_boardController, _viewportController]),
              builder: (context, _) {
                if (_viewportController.followLatest) {
                  return const SizedBox.shrink();
                }
                return TextButton.icon(
                  style: TextButton.styleFrom(
                    backgroundColor: AppColors.surface.withValues(alpha: 0.72),
                    foregroundColor: AppColors.white,
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(999),
                      side: BorderSide(
                        color: AppColors.border.withValues(alpha: 0.6),
                      ),
                    ),
                    padding:
                        const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
                  ),
                  onPressed: () {
                    unawaited(_viewportController.returnToLive());
                  },
                  icon: const Icon(Icons.play_arrow_rounded, size: 16),
                  label: const Text(
                    'Back to live',
                    style: TextStyle(fontSize: 11),
                  ),
                );
              },
            ),
          ),


          if (!_loaderActive && _error == null)
            Positioned(
              left: _boardProfile.avatarSizePx + 12,
              right: 12,
              bottom: MediaQuery.of(context).padding.bottom + 10,
              child: StudentToolbar(
                controller: _studentBoard,
                locked: !_drawingToolbarUnlocked,
                onUnlock: () {
                  setState(() => _drawingToolbarUnlocked = true);
                },
                onLock: () {
                  _studentBoard.setTool(StudentTool.move);
                  setState(() => _drawingToolbarUnlocked = false);
                },
                canSubmitBoard: _pendingBoardSubmission,
                submittingBoard: _submittingBoard,
                onSubmitBoard: () => unawaited(_submitBoardWriting()),
                micListening: _micPhase == _MicPhase.listening,
                // Interrupted shows busy (spinner, tap disabled) — never a
                // fake "listening" state while the recorder is stopped.
                micBusy: _micPhase == _MicPhase.starting ||
                    _micPhase == _MicPhase.submitting ||
                    _micPhase == _MicPhase.interrupted,
                micMuted: _micMuted,
                onMuteToggle: () => unawaited(_toggleMicMute()),
                micWaveLevels: _waveLevels,
                micPulse: _pulseController,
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
                size: _boardProfile.avatarSizePx,
              ),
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
                                  color: AppColors.primary,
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
    final interrupted = phase == _MicPhase.interrupted;
    final failed = phase == _MicPhase.failed;
    final locked =
        !enabled && !listening && !submitting && !starting && !interrupted;
    final showingWave = false;
    final bg = locked
        ? AppColors.surface.withValues(alpha: 0.55)
        : const Color(0xFF3A3F46);

    return Semantics(
      button: true,
      label: listening
          ? 'Answering, tap to send'
          : starting
              ? 'Starting microphone'
              : interrupted
                  ? 'Microphone interrupted, recovering'
                  : failed
                      ? 'Microphone failed, tap to retry'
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
                : interrupted
                    ? 'Microphone interrupted — recovering…'
                    : failed
                        ? 'Microphone failed — tap to unmute and retry'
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
