import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import 'package:web_socket_channel/web_socket_channel.dart';

import '../core/config.dart';
import '../core/errors.dart';
import '../core/storage.dart';
import '../blackboard/model/board_geometry.dart';

/// Streamed message from the server (CONTRACTS §6 server→client).
enum RealtimeMessageType {
  connected,
  sessionReady,
  boardEvent,
  boardEvents,
  boardSnapshot,
  boardSync,
  drawingLifecycle,
  audioDelta,
  audioDone,
  audioTruncated,
  userSpeechStarted,
  micUnlock,
  micLock,
  teacherState,
  transcriptEntry,
  lessonState,
  sessionInterrupted,
  sessionEnded,
  error,
  pong,
  viewportFocus,
  startupStatus,
  billingTick,
  billingExhausted,
  /// One envelope of the segment-based teaching engine (lesson.segment.ready,
  /// board.svg.ready, tutor.interrupted, ...). The full envelope is available
  /// through [RealtimeMessage.teachingEventEnvelope].
  teachingEvent,
  unknown,
}

/// A normalized message received from the realtime WebSocket.
class RealtimeMessage {
  const RealtimeMessage({
    required this.type,
    required this.payload,
  });

  final RealtimeMessageType type;
  final Map<String, dynamic> payload;

  /// Convenience accessors.
  String? get lessonId => payload['lesson_id'] as String?;
  String? get leaseId => payload['lease_id'] as String?;
  Map<String, dynamic>? get board => payload['board'] is Map
      ? Map<String, dynamic>.from(payload['board'] as Map)
      : null;
  List<dynamic>? get boardEvents => payload['events'] is List
      ? List<dynamic>.from(payload['events'] as List)
      : null;

  /// Speech-sync manifest fields (`board.sync`): per-event reveal samples
  /// estimated by the backend from anchor phrases + response totals.
  int? get syncTotalSamples => payload['total_samples'] is num
      ? (payload['total_samples'] as num).toInt()
      : null;
  int? get syncTotalWords => payload['total_words'] is num
      ? (payload['total_words'] as num).toInt()
      : null;
  String? get audioData => payload['data'] as String?;

  /// Owning Qwen response id for audio frames (scopes sequence tracking).
  String? get responseId =>
      (payload['response_id'] ?? payload['responseId'])?.toString();
  int? get audioSampleRate => payload['sample_rate'] is int
      ? payload['sample_rate'] as int
      : (payload['sample_rate'] is num
          ? (payload['sample_rate'] as num).toInt()
          : null);
  int? get audioSequence => payload['sequence'] is int
      ? payload['sequence'] as int
      : (payload['sequence'] is num
          ? (payload['sequence'] as num).toInt()
          : null);
  bool get teacherSpeaking => payload['speaking'] == true;
  bool get teacherListening => payload['listening'] == true;
  bool get teacherThinking => payload['thinking'] == true;
  String? get micRequestId => payload['request_id'] as String?;
  String? get micReason => payload['reason'] as String?;
  bool get micRequiresAnswer => payload['requires_answer'] != false;

  /// Provider turn detection negotiated for this session (e.g. "semantic_vad"
  /// or "manual"), as reported by session.ready / mic.unlock.
  String? get micTurnDetection => payload['turn_detection']?.toString();
  bool get micServerVadEnabled =>
      micTurnDetection != null &&
      micTurnDetection!.isNotEmpty &&
      micTurnDetection != 'manual';

  /// Subscription billing fields (`billing.tick` / `billing.exhausted`).
  String? get billingReason => payload['reason']?.toString();
  String? get billingSubscriptionStatus =>
      payload['subscription_status']?.toString();
  int? get billingPeriodLimitMinutes {
    final raw = payload['period_limit_minutes'];
    return raw is num ? raw.toInt() : int.tryParse(raw?.toString() ?? '');
  }

  String? get billingPeriodEnd => payload['period_end']?.toString();
  int? get billingMinuteIndex {
    final raw = payload['minute_index'];
    return raw is num ? raw.toInt() : int.tryParse(raw?.toString() ?? '');
  }

  String? get errorCode => payload['code'] as String?;
  String? get errorMessage => payload['message'] as String?;
  bool get errorRetryable => payload['retryable'] == true;
  int? get transcriptCursor => payload['transcript_cursor'] is int
      ? payload['transcript_cursor'] as int
      : (payload['transcript_cursor'] is num
          ? (payload['transcript_cursor'] as num).toInt()
          : null);

  /// Viewport-focus message fields (server→client, Phase 3).
  String? get viewportTargetId => payload['target_id'] as String?;
  double? get viewportScale => payload['scale'] is num
      ? (payload['scale'] as num).toDouble()
      : (payload['scale'] is String
          ? double.tryParse(payload['scale'].toString())
          : null);
  BoardPoint? get viewportPosition =>
      BoardPoint.tryParse(payload['position'] ?? payload['at']);
  BoardRect? get viewportRegion => BoardRect.tryParse(payload['region']);
  bool get viewportAnimate => payload['animate'] != false;
  List<String>? get viewportTargetIds {
    final raw = payload['target_ids'];
    if (raw is List) {
      return raw.whereType<String>().toList(growable: false);
    }
    final id = viewportTargetId;
    return id == null ? null : <String>[id];
  }

  /// Full teaching envelope (`{event_id, schema_version, event_type, ...}`)
  /// for [RealtimeMessageType.teachingEvent] messages.
  Map<String, dynamic>? get teachingEventEnvelope =>
      payload['event'] is Map
          ? Map<String, dynamic>.from(payload['event'] as Map)
          : null;

  String? get teachingEventType {
    final envelope = teachingEventEnvelope;
    return (envelope?['event_type'] ?? payload['event_type'] ?? payload['type'])
        ?.toString();
  }

  String? get teachingEventId {
    final envelope = teachingEventEnvelope;
    return (envelope?['event_id'] ?? payload['event_id'])?.toString();
  }

  int? get teachingEventSequence {
    final envelope = teachingEventEnvelope;
    final raw = envelope?['sequence'] ?? payload['sequence'];
    return raw is num ? raw.toInt() : int.tryParse(raw?.toString() ?? '');
  }

  Map<String, dynamic> get teachingEventPayload {
    final envelope = teachingEventEnvelope;
    final raw = envelope?['payload'] ?? payload['payload'];
    return raw is Map ? Map<String, dynamic>.from(raw) : <String, dynamic>{};
  }

  String? get teachingOperationId {
    final envelope = teachingEventEnvelope;
    return (envelope?['operation_id'] ?? payload['operation_id'])?.toString();
  }

  String? get teachingSegmentId {
    final envelope = teachingEventEnvelope;
    return (envelope?['segment_id'] ?? payload['segment_id'])?.toString();
  }
}

/// Connection state exposed to the UI.
enum ConnectionState {
  disconnected,
  connecting,
  connected,
  interrupted,
  error,
}

/// Client side of the realtime WebSocket protocol (CONTRACTS §6).
///
/// Connects to `GET /api/v1/ws/lessons/{lesson_id}?token=<jwt>`, sends mic PCM16
/// frames + control messages, and exposes broadcast streams for:
/// board events, audio deltas, transcript entries, lesson states, teacher states,
/// connection states.
///
/// Audio and rendering are independent: nothing awaits audio before painting.
class RealtimeClient extends ChangeNotifier {
  RealtimeClient({
    required this.config,
    required this.storage,
    this.httpClient,
  });

  final AppConfig config;
  final AppStorage storage;
  final http.Client? httpClient;

  // ----------------------------------------------------------------- streams --

  final StreamController<RealtimeMessage> _messageController =
      StreamController<RealtimeMessage>.broadcast();
  final StreamController<ConnectionState> _connectionController =
      StreamController<ConnectionState>.broadcast();
  final StreamController<String> _errorController =
      StreamController<String>.broadcast();

  /// All decoded server messages.
  Stream<RealtimeMessage> get messages => _messageController.stream;

  /// Connection lifecycle.
  Stream<ConnectionState> get connectionState => _connectionController.stream;

  /// Friendly error messages surfaced to the UI.
  Stream<String> get errors => _errorController.stream;

  // ------------------------------------------------------------------ state --

  ConnectionState _state = ConnectionState.disconnected;
  ConnectionState get state => _state;

  String? _lessonId;
  String? get lessonId => _lessonId;

  String? _leaseId;
  String? get leaseId => _leaseId;

  /// Responses whose audio may still stream. Consecutive responses can
  /// coexist (an earlier response may still be draining while the next
  /// one starts), so audio is accepted for every known active id and a
  /// new id is admitted instead of dropped. Reset on session boundaries.
  String? _activeResponseId;
  String? get activeResponseId => _activeResponseId;
  final Set<String> _activeResponseIds = <String>{};
  Set<String> get activeResponseIds => Set.unmodifiable(_activeResponseIds);

  String? _lastError;
  String? get lastError => _lastError;

  WebSocketChannel? _channel;
  StreamSubscription<dynamic>? _subscription;
  Timer? _heartbeat;
  Timer? _connectTimeout;
  Timer? _reconnectTimer;
  int _reconnectAttempts = 0;
  bool _intentionallyDisconnected = false;
  bool _disposed = false;

  // ----------------------------------------------------------------- connect --

  /// Open the WebSocket for [lessonId] using the stored JWT.
  ///
  /// Throws [ApiException] on auth/transport failure so callers can show a
  /// friendly message and never leak stack traces.
  Future<void> connect({required String lessonId}) async {
    _disposed = false;
    _intentionallyDisconnected = false;
    _reconnectTimer?.cancel();
    _reconnectTimer = null;
    _lessonId = lessonId;
    _lastError = null;
    final token = storage.token;
    if (token == null) {
      _fail(ConnectionState.disconnected, 'unauthorized',
          'No auth token stored. Sign in first.');
      return;
    }

    _setState(ConnectionState.connecting);

    final uri = config.lessonSocketUri(lessonId, token: token);
    try {
      _channel = WebSocketChannel.connect(uri);
    } catch (e) {
      _fail(ConnectionState.disconnected, 'network_error',
          'Unable to connect. Check your internet connection.');
      return;
    }

    _subscription = _channel!.stream.listen(
      _onData,
      onError: _onError,
      onDone: _onDone,
      cancelOnError: false,
    );

    _startHeartbeat();
    _connectTimeout?.cancel();
    _connectTimeout = Timer(const Duration(seconds: 30), () {
      if (_disposed) return;
      if (_state == ConnectionState.connecting) {
        _fail(ConnectionState.error, 'timeout',
            'The realtime session timed out. Try reconnecting.');
      }
    });
  }

  /// Close the socket cleanly.
  Future<void> disconnect() async {
    _intentionallyDisconnected = true;
    _reconnectTimer?.cancel();
    _reconnectTimer = null;
    _stopHeartbeat();
    _connectTimeout?.cancel();
    _connectTimeout = null;
    await _subscription?.cancel();
    _subscription = null;
    await _channel?.sink.close();
    _channel = null;
    _lessonId = null;
    _leaseId = null;
    if (!_disposed) _setState(ConnectionState.disconnected);
  }

  /// Barge-in: cancel the tutor response and truncate playback.
  ///
  /// When the student presses the mic during an unlocked answer window, the
  /// question must stay open so the answer can still be submitted.
  Future<void> interrupt({bool keepMicUnlocked = false}) async {
    // Barge-in cancels the active tutor response: clear its id locally now so
    // late frames for it cannot be accepted as a new response and the next
    // response is never dropped as a stale/extra id.
    _activeResponseId = null;
    _activeResponseIds.clear();
    await _send(interruptPayload(keepMicUnlocked: keepMicUnlocked));
  }

  @visibleForTesting
  static Map<String, dynamic> interruptPayload({
    bool keepMicUnlocked = false,
  }) =>
      <String, dynamic>{
        'type': 'session.interrupt',
        if (keepMicUnlocked) 'keep_mic_unlocked': true,
      };

  /// End the lesson on the socket.
  Future<void> endSession({String? reason}) async {
    await _send({'type': 'session.end', if (reason != null) 'reason': reason});
  }

  /// Request a full board snapshot from the server.
  Future<void> requestSnapshot() async {
    await _send({'type': 'board.request_snapshot'});
  }

  /// Report that the measured, visible board screen is full.
  ///
  /// The server owns the wipe so snapshots, replay and the tutor's context stay
  /// authoritative; this is only a measurement report, never a local clear.
  Future<void> reportViewportFull({
    required int sequence,
    required double coverage,
    required BoardRect visibleRect,
    required double scale,
    required Offset offset,
    bool narrow = false,
    double contentExtent = 1.0,
    String reason = 'scroll_bottom',
  }) async {
    await _send(viewportFullPayload(
      sequence: sequence,
      coverage: coverage,
      visibleRect: visibleRect,
      scale: scale,
      offset: offset,
      narrow: narrow,
      contentExtent: contentExtent,
      reason: reason,
    ));
  }

  @visibleForTesting
  static Map<String, dynamic> viewportFullPayload({
    required int sequence,
    required double coverage,
    required BoardRect visibleRect,
    required double scale,
    required Offset offset,
    bool narrow = false,
    double contentExtent = 1.0,
    String reason = 'scroll_bottom',
  }) =>
      <String, dynamic>{
        'type': 'board.viewport_full',
        'sequence': sequence < 0 ? 0 : sequence,
        'coverage': coverage.clamp(0.0, 1.0),
        'visible_rect': visibleRect.toJson(),
        'scale': scale.clamp(0.5, 2.0),
        'offset': {'x': offset.dx, 'y': offset.dy},
        'layout_mode': narrow ? 'mobile' : 'desktop',
        'content_extent': contentExtent < 1.0 ? 1.0 : contentExtent,
        'reason': reason,
      };

  /// Ask the server to persist a full-board clear for the student.
  ///
  /// The server broadcasts the resulting `clear` event, which the board applies
  /// through the normal replay path; no local document mutation here.
  Future<void> requestBoardClear({required int sequence}) async {
    await _send(boardClearPayload(sequence: sequence));
  }

  /// Confirm that a segment-engine board operation was rendered locally.
  ///
  /// The backend owns the operation id, board event id and sequence; the
  /// client only reports the outcome (never allocates ids).
  Future<void> ackBoardOperation({
    required String operationId,
    required String eventId,
    required int sequence,
    String status = 'rendered',
    String? error,
  }) async {
    await _send(boardOperationAckPayload(
      operationId: operationId,
      eventId: eventId,
      sequence: sequence,
      status: status,
      error: error,
    ));
  }

  @visibleForTesting
  static Map<String, dynamic> boardOperationAckPayload({
    required String operationId,
    required String eventId,
    required int sequence,
    String status = 'rendered',
    String? error,
  }) =>
      <String, dynamic>{
        'type': 'board.operation.ack',
        'operation_id': operationId,
        'event_id': eventId,
        'sequence': sequence < 0 ? 0 : sequence,
        'status': status,
        if (error != null) 'error': error,
      };

  /// Pause the segment engine (keeps cursor + board, stops the tutor).
  Future<void> pauseTeaching({String reason = 'student'}) async {
    await _send(<String, dynamic>{'type': 'teaching.pause', 'reason': reason});
  }

  /// Resume a paused segment-engine lesson from its persisted cursor.
  Future<void> resumeTeaching() async {
    await _send(<String, dynamic>{'type': 'teaching.resume'});
  }

  @visibleForTesting
  static Map<String, dynamic> boardClearPayload({required int sequence}) =>
      <String, dynamic>{
        'type': 'board.clear',
        'sequence': sequence < 0 ? 0 : sequence,
      };

  /// Ask the server to allocate a fresh board page (old page slides away
  /// and stays in lesson history). Idempotent by [transitionId]: retries
  /// with the same id resend the originally committed transition.
  Future<void> requestPageTransition({
    required String transitionId,
    required int atSequence,
    int? currentPage,
    String reason = 'client_full',
  }) async {
    await _send(pageTransitionRequestPayload(
      transitionId: transitionId,
      atSequence: atSequence,
      currentPage: currentPage,
      reason: reason,
    ));
  }

  @visibleForTesting
  static Map<String, dynamic> pageTransitionRequestPayload({
    required String transitionId,
    required int atSequence,
    int? currentPage,
    String reason = 'client_full',
  }) =>
      <String, dynamic>{
        'type': 'board.page_transition_request',
        'transition_id': transitionId,
        'at_sequence': atSequence < 0 ? 0 : atSequence,
        if (currentPage != null) 'current_page': currentPage,
        'reason': reason,
      };

  /// Confirm a page-transition event was applied locally (completion half
  /// of the transition protocol).
  Future<void> ackPageTransition({
    required String transitionId,
    required int sequence,
  }) async {
    await _send(<String, dynamic>{
      'type': 'board.page_transition_ack',
      'transition_id': transitionId,
      'sequence': sequence,
    });
  }

  /// Report the avatar exclusion rect (normalized board coords) so the
  /// backend layout engine never places content under the tutor avatar.
  Future<void> sendLayoutContext({required BoardRect avatarRect}) async {
    await _send(<String, dynamic>{
      'type': 'board.layout_context',
      'avatar_rect': avatarRect.toJson(),
    });
  }

  /// Request backfill of events after [afterSequence] (used on reconnect/gap).
  Future<void> backfill({required int afterSequence}) async {
    await _send({'type': 'board.backfill', 'after_sequence': afterSequence});
  }

  /// Send a ping for latency/keepalive.
  Future<void> ping() async {
    await _send({'type': 'ping', 't': DateTime.now().millisecondsSinceEpoch});
  }

  // ---------------------------------------------------------- audio stream --

  /// Stream raw PCM16 microphone frames to the backend (16 kHz mono).
  ///
  /// The caller is responsible for opening the mic (package `record`) and feeding
  /// frames here. Nothing awaits audio before board painting.
  void sendAudioFrame(Uint8List pcm16) {
    if (_channel == null || _disposed) return;
    try {
      _channel!.sink.add(pcm16);
    } catch (e) {
      _debug('audio send failed: $e');
    }
  }

  /// Signal that an explicit answer window is starting.
  ///
  /// The backend rejects audio before a `mic.unlock` message and keeps the
  /// wait-for-student pause active until a submitted `audio.stop` arrives.
  Future<void> audioStart({
    required String requestId,
    String reason = 'answer',
  }) async {
    await _send(audioStartPayload(requestId: requestId, reason: reason));
  }

  @visibleForTesting
  static Map<String, dynamic> audioStartPayload({
    required String requestId,
    String reason = 'answer',
  }) =>
      <String, dynamic>{
        'type': 'audio.start',
        'sample_rate': 16000,
        'format': 'pcm16',
        'reason': reason,
        'request_id': requestId,
      };

  /// Finish (or cancel) the explicit answer window.
  Future<void> audioStop({
    required bool submitted,
    String? requestId,
  }) async {
    await _send(audioStopPayload(submitted: submitted, requestId: requestId));
  }

  @visibleForTesting
  static Map<String, dynamic> audioStopPayload({
    required bool submitted,
    String? requestId,
  }) =>
      <String, dynamic>{
        'type': 'audio.stop',
        'submitted': submitted,
        if (requestId != null) 'request_id': requestId,
      };

  // ------------------------------------------------------------------- send --

  /// Lightweight microphone telemetry for diagnosing live audio paths.
  void sendMicDiagnostic(String event,
      [Map<String, dynamic> extra = const {}]) {
    _send(<String, dynamic>{'type': 'mic.diag', 'event': event, ...extra});
  }

  Future<void> _send(Map<String, dynamic> message) async {
    if (_channel == null || _disposed) return;
    try {
      _channel!.sink.add(jsonEncode(message));
    } catch (e) {
      _debug('ws send failed: $e');
      _fail(ConnectionState.error, 'network_error',
          'The classroom connection was lost.');
    }
  }

  // ------------------------------------------------------------ receive --

  void _onData(dynamic data) {
    if (_disposed) return;
    if (data is String) {
      try {
        final decoded = jsonDecode(data) as Map<String, dynamic>;
        _handle(decoded);
      } catch (e) {
        _debug('ws text decode failed: $e');
      }
    } else if (data is Uint8List || data is List<int>) {
      // Binary frames carry audio from the client side only; the server sends
      // JSON text frames. Ignore unexpected binary.
      _debug('ignored binary frame of length ${data.length}');
    }
  }

  void _handle(Map<String, dynamic> decoded) {
    final rawType = decoded['type'] as String?;
    final type = parseType(rawType);
    final message = RealtimeMessage(type: type, payload: decoded);

    switch (type) {
      case RealtimeMessageType.connected:
        _leaseId = decoded['lease_id'] as String? ?? _leaseId;
        _debug(
            'ws connected ack lesson=${decoded['lesson_id']} lease=$_leaseId');
        break;
      case RealtimeMessageType.sessionReady:
        _leaseId = decoded['lease_id'] as String?;
        _reconnectAttempts = 0;
        _reconnectTimer?.cancel();
        _reconnectTimer = null;
        _connectTimeout?.cancel();
        _connectTimeout = null;
        _activeResponseId = null;
        _activeResponseIds.clear(); // fresh session
        if (_state == ConnectionState.connecting) {
          _setState(ConnectionState.connected);
        }
        break;
      case RealtimeMessageType.sessionInterrupted:
        _activeResponseId = null;
        _activeResponseIds.clear(); // interrupted
        _setState(ConnectionState.interrupted);
        break;
      case RealtimeMessageType.sessionEnded:
        _activeResponseId = null;
        _activeResponseIds.clear();
        _setState(ConnectionState.disconnected);
        break;
      case RealtimeMessageType.error:
        final message =
            decoded['message'] as String? ?? 'The classroom reported an error.';
        final code = decoded['code'] as String?;
        final details = decoded['details'];
        final detailText = details is String
            ? details
            : (details is Map && details['error'] is String
                ? details['error'] as String
                : null);
        final parts = <String>[
          message,
          if (code != null && code.isNotEmpty && !message.contains(code))
            '[$code]',
          if (detailText != null &&
              detailText.isNotEmpty &&
              !message.contains(detailText))
            detailText,
        ];
        final full = parts.join(' ').trim();
        _lastError = full;
        _errorController.add(full);
        break;
      case RealtimeMessageType.pong:
        break;
      case RealtimeMessageType.unknown:
        _debug('ignored unknown ws message type=${decoded['type']}');
        break;
      default:
        break;
    }

    // Enforce a single active assistant response. Events carrying a
    // `response_id` are accepted only for the one active response id; frames
    // from duplicate/extra response ids are dropped (not emitted/broadcast).
    if (!_acceptResponseEvent(type, message)) {
      return;
    }

    if (!_disposed) {
      _messageController.add(message);
    }
  }

  bool _acceptResponseEvent(RealtimeMessageType type, RealtimeMessage message) {
    final rid = message.responseId;
    switch (type) {
      case RealtimeMessageType.audioDelta:
        // Consecutive responses coexist in the playback queue: admit a
        // new response id instead of dropping its audio because an
        // earlier response is still draining.
        if (rid != null && rid.isNotEmpty) {
          _activeResponseIds.add(rid);
          if (_activeResponseIds.length > 16) {
            _activeResponseIds.remove(_activeResponseIds.first);
          }
          _activeResponseId = rid;
        }
        return true;
      case RealtimeMessageType.audioDone:
        if (rid != null && rid.isNotEmpty) {
          _activeResponseIds.remove(rid);
          if (_activeResponseId == rid) {
            _activeResponseId =
                _activeResponseIds.isEmpty ? null : _activeResponseIds.last;
          }
        } else {
          _activeResponseId = null;
          _activeResponseIds.clear();
        }
        return true;
      case RealtimeMessageType.audioTruncated:
        if (rid != null && rid.isNotEmpty) {
          _activeResponseIds.remove(rid);
          if (_activeResponseId == rid) {
            _activeResponseId =
                _activeResponseIds.isEmpty ? null : _activeResponseIds.last;
          }
        } else {
          _activeResponseId = null;
          _activeResponseIds.clear();
        }
        return true;
      default:
        return true; // non-audio events are unaffected
    }
  }

  void _onError(Object error, StackTrace? stack) {
    if (_disposed) return;
    _debug('ws error: $error');
    _stopHeartbeat();
    _connectTimeout?.cancel();
    _connectTimeout = null;
    if (_intentionallyDisconnected || _lessonId == null) return;
    _lastError = 'Voice connection interrupted. Reconnecting…';
    _errorController.add(_lastError!);
    _scheduleReconnect();
  }

  void _onDone() {
    if (_disposed) return;
    _stopHeartbeat();
    _connectTimeout?.cancel();
    _connectTimeout = null;
    final wasConnecting = _state == ConnectionState.connecting;
    int? closeCode;
    String? closeReason;
    try {
      final dynamic ch = _channel;
      closeCode = ch?.closeCode as int?;
      closeReason = ch?.closeReason as String?;
    } catch (_) {}
    _channel = null;
    _subscription = null;
    _leaseId = null;
    if (closeCode == 4021) {
      // No subscription entitlement / today's minutes are spent. The
      // billing.exhausted message already triggered the subscription
      // alert; never auto-reconnect (that would loop against the gate).
      _setState(ConnectionState.disconnected);
      return;
    }
    if (wasConnecting) {
      if (_lastError == null) {
        final detail = <String>[
          'The realtime session ended before it was ready. Try reconnecting.',
          if (closeCode != null) 'code=$closeCode',
          if (closeReason != null && closeReason.isNotEmpty) closeReason,
        ].join(' ');
        _lastError = detail;
        _errorController.add(detail);
      }
      _setState(ConnectionState.error);
      return;
    }
    if (_intentionallyDisconnected || _lessonId == null) {
      _setState(ConnectionState.disconnected);
      return;
    }
    // A drop after session.ready used to end audio permanently until the user
    // tapped Retry. Retry automatically with bounded exponential backoff.
    _lastError = 'Voice connection interrupted. Reconnecting…';
    _errorController.add(_lastError!);
    _scheduleReconnect();
  }

  void _scheduleReconnect() {
    if (_disposed || _intentionallyDisconnected || _lessonId == null) return;
    _reconnectTimer?.cancel();
    final attempt = ++_reconnectAttempts;
    final seconds = attempt >= 4 ? 8 : 1 << (attempt - 1);
    final jitterMs = (attempt * 173) % 400;
    final delay = Duration(seconds: seconds, milliseconds: jitterMs);
    _debug('reconnect attempt=$attempt in ${delay.inMilliseconds}ms');
    _reconnectTimer = Timer(delay, () async {
      _reconnectTimer = null;
      if (_disposed || _intentionallyDisconnected) return;
      final lessonId = _lessonId;
      if (lessonId == null) return;
      _setState(ConnectionState.connecting);
      await connect(lessonId: lessonId);
    });
  }

  void _fail(
    ConnectionState next,
    String code,
    String message,
  ) {
    _stopHeartbeat();
    _connectTimeout?.cancel();
    _connectTimeout = null;
    _channel = null;
    _subscription = null;
    _lessonId = null;
    _leaseId = null;
    _lastError = message;
    _errorController.add(message);
    _setState(next);
  }

  void _setState(ConnectionState next) {
    if (_disposed) return;
    if (_state == next) return;
    _state = next;
    if (!_connectionController.isClosed) {
      _connectionController.add(next);
    }
    notifyListeners();
  }

  void _startHeartbeat() {
    _stopHeartbeat();
    _heartbeat = Timer.periodic(const Duration(seconds: 20), (_) {
      if (_disposed) return;
      ping();
    });
  }

  void _stopHeartbeat() {
    _heartbeat?.cancel();
    _heartbeat = null;
  }

  void _debug(String message) {
    if (kDebugMode) {
      debugPrint('[RealtimeClient] $message');
    }
  }

  @visibleForTesting
  static RealtimeMessageType parseType(String? raw) {
    switch (raw) {
      case 'connected':
        return RealtimeMessageType.connected;
      case 'session.ready':
        return RealtimeMessageType.sessionReady;
      case 'board.event':
        return RealtimeMessageType.boardEvent;
      case 'board.events':
        return RealtimeMessageType.boardEvents;
      case 'board.snapshot':
        return RealtimeMessageType.boardSnapshot;
      case 'board.sync':
        return RealtimeMessageType.boardSync;
      case 'drawing.lifecycle':
        return RealtimeMessageType.drawingLifecycle;
      case 'audio.delta':
        return RealtimeMessageType.audioDelta;
      case 'audio.done':
        return RealtimeMessageType.audioDone;
      case 'audio.truncated':
        return RealtimeMessageType.audioTruncated;
      case 'user.speech_started':
        return RealtimeMessageType.userSpeechStarted;
      case 'mic.unlock':
        return RealtimeMessageType.micUnlock;
      case 'mic.lock':
        return RealtimeMessageType.micLock;
      case 'teacher.state':
        return RealtimeMessageType.teacherState;
      case 'transcript.entry':
        return RealtimeMessageType.transcriptEntry;
      case 'lesson.state':
        return RealtimeMessageType.lessonState;
      case 'session.interrupted':
        return RealtimeMessageType.sessionInterrupted;
      case 'session.ended':
        return RealtimeMessageType.sessionEnded;
      case 'viewport.focus':
        return RealtimeMessageType.viewportFocus;
      case 'startup.status':
        return RealtimeMessageType.startupStatus;
      case 'billing.tick':
        return RealtimeMessageType.billingTick;
      case 'billing.exhausted':
        return RealtimeMessageType.billingExhausted;
      case 'lesson.plan.ready':
      case 'lesson.segment.ready':
      case 'lesson.segment.started':
      case 'lesson.paused':
      case 'lesson.resumed':
      case 'lesson.completed':
      case 'speech.started':
      case 'speech.audio.delta':
      case 'speech.completed':
      case 'speech.cancelled':
      case 'board.operation.pending':
      case 'board.write':
      case 'board.svg.ready':
      case 'board.operation.completed':
      case 'board.operation.failed':
      case 'student.transcript':
      case 'tutor.interrupted':
      case 'tutor.answer.started':
      case 'tutor.resumed':
      case 'session.recovering':
      case 'session.restored':
        return RealtimeMessageType.teachingEvent;
      case 'error':
      case 'session.error':
        return RealtimeMessageType.error;
      case 'pong':
        return RealtimeMessageType.pong;
      case 'session.updated':
      case 'session.created':
        return RealtimeMessageType.unknown;
      default:
        return RealtimeMessageType.unknown;
    }
  }

  @override
  void dispose() {
    _disposed = true;
    _intentionallyDisconnected = true;
    _reconnectTimer?.cancel();
    _reconnectTimer = null;
    _stopHeartbeat();
    _connectTimeout?.cancel();
    _connectTimeout = null;
    unawaited(_subscription?.cancel());
    _subscription = null;
    _channel?.sink.close();
    _channel = null;
    _messageController.close();
    _connectionController.close();
    _errorController.close();
    super.dispose();
  }
}

/// Dependency key: the [RealtimeClient] is provided at the shell so every
/// lesson screen shares one socket per lesson.
class RealtimeClientScope extends InheritedNotifier<RealtimeClient> {
  const RealtimeClientScope({
    super.key,
    required RealtimeClient notifier,
    required super.child,
  }) : super(notifier: notifier);

  static RealtimeClient of(BuildContext context) {
    final scope =
        context.dependOnInheritedWidgetOfExactType<RealtimeClientScope>();
    if (scope == null) {
      throw StateError('RealtimeClientScope not found in the widget tree.');
    }
    return scope.notifier!;
  }

  static RealtimeClient? maybeOf(BuildContext context) {
    return context
        .dependOnInheritedWidgetOfExactType<RealtimeClientScope>()
        ?.notifier;
  }
}
