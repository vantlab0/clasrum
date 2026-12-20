library conversation_voice_client;

/// MinGPT conversation voice WebSocket client.
///
/// Conversation voice is conversation-scoped, NOT lesson-scoped: it connects
/// to ``GET /api/v1/ws/conversations/{conversation_id}/voice?token=<jwt>`` and
/// uses server VAD (continuous, always-open mic) instead of the classroom
/// mic.unlock push-to-talk gate. The xAI API key never reaches the client —
/// the backend bridges to Grok Live Voice.
///
/// Server→client (JSON text frames):
///   connected            {lease_id, lesson_id}
///   session.ready        {lesson_id, student_id, lease_id, conversation_id,
///                          conversation_mode, thread_id, audio{...}}
///   audio.delta          {data: base64 pcm16, sample_rate, response_id}
///   audio.done           {response_id}
///   transcript.entry     {entry: {speaker, text, started_at}}
///   teacher.state        {speaking, listening, thinking}
///   session.interrupted  {reason, at_sequence}
///   session.ended        {reason}
///   error                {code, message, retryable}
///   pong                 {t}
///
/// Client→server:
///   binary frame         raw PCM16 mono 16 kHz microphone audio (continuous)
///   {type: session.interrupt}   barge-in
///   {type: session.end, reason} end the voice session
///   {type: ping, t}             keepalive
import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

import '../core/config.dart';
import '../core/storage.dart';

enum ConversationVoiceMessageType {
  connected,
  sessionReady,
  audioDelta,
  audioDone,
  transcriptEntry,
  teacherState,
  sessionInterrupted,
  sessionEnded,
  error,
  pong,
  unknown,
}

class ConversationVoiceMessage {
  const ConversationVoiceMessage({
    required this.type,
    required this.payload,
  });

  final ConversationVoiceMessageType type;
  final Map<String, dynamic> payload;

  String? get conversationId => payload['conversation_id'] as String?;
  String? get threadId => payload['thread_id'] as String?;
  String? get leaseId => payload['lease_id'] as String?;
  String? get conversationMode => payload['conversation_mode'] as String?;
  String? get audioData => payload['data'] as String?;
  int? get audioSampleRate => payload['sample_rate'] is int
      ? payload['sample_rate'] as int
      : (payload['sample_rate'] is num
          ? (payload['sample_rate'] as num).toInt()
          : null);
  String? get responseId =>
      (payload['response_id'] ?? payload['responseId'])?.toString();
  String? get speaker => payload['speaker'] as String?;
  String? get text => payload['text'] as String?;
  String? get errorCode => payload['code'] as String?;
  String? get errorMessage => payload['message'] as String?;
  bool get errorRetryable => payload['retryable'] == true;
}

enum ConversationVoiceConnectionState {
  disconnected,
  connecting,
  connected,
  error,
}

/// Client for the MinGPT conversation voice WebSocket.
///
/// Streams PCM16 microphone audio to the backend and decodes server messages.
/// Audio playback and message rendering are independent.
class ConversationVoiceClient extends ChangeNotifier {
  ConversationVoiceClient({
    required this.config,
    required this.storage,
  });

  final AppConfig config;
  final AppStorage storage;

  final StreamController<ConversationVoiceMessage> _messageController =
      StreamController<ConversationVoiceMessage>.broadcast();
  final StreamController<ConversationVoiceConnectionState>
      _connectionController = StreamController.broadcast();
  final StreamController<String> _errorController = StreamController<String>.broadcast();

  Stream<ConversationVoiceMessage> get messages => _messageController.stream;
  Stream<ConversationVoiceConnectionState> get connectionState =>
      _connectionController.stream;
  Stream<String> get errors => _errorController.stream;

  ConversationVoiceConnectionState _state =
      ConversationVoiceConnectionState.disconnected;
  ConversationVoiceConnectionState get state => _state;

  String? _conversationId;
  String? get conversationId => _conversationId;

  String? _sessionId;
  String? get sessionId => _sessionId;

  WebSocketChannel? _channel;
  StreamSubscription<dynamic>? _subscription;
  Timer? _heartbeat;
  Timer? _connectTimeout;
  String? _lastError;
  String? get lastError => _lastError;
  bool _disposed = false;

  Future<void> connect({required String conversationId}) async {
    _disposed = false;
    _conversationId = conversationId;
    _lastError = null;
    final token = storage.token;
    if (token == null) {
      _fail(
        ConversationVoiceConnectionState.disconnected,
        'unauthorized',
        'No auth token stored. Sign in first.',
      );
      return;
    }

    _setState(ConversationVoiceConnectionState.connecting);

    final uri = config.conversationVoiceSocketUri(conversationId, token: token);
    try {
      _channel = WebSocketChannel.connect(uri);
    } catch (e) {
      _fail(
        ConversationVoiceConnectionState.disconnected,
        'network_error',
        'Unable to connect to the voice session.',
      );
      return;
    }

    _subscription = _channel!.stream.listen(
      _onData,
      onError: _onError,
      onDone: _onDone,
      cancelOnError: false,
    );

    _connectTimeout?.cancel();
    _connectTimeout = Timer(const Duration(seconds: 30), () {
      if (_disposed) return;
      if (_state == ConversationVoiceConnectionState.connecting) {
        _fail(
          ConversationVoiceConnectionState.error,
          'timeout',
          'The voice session timed out. Try reconnecting.',
        );
      }
    });
  }

  Future<void> disconnect() async {
    _disposed = true;
    _connectTimeout?.cancel();
    _connectTimeout = null;
    _heartbeat?.cancel();
    _heartbeat = null;
    await _subscription?.cancel();
    _subscription = null;
    await _channel?.sink.close();
    _channel = null;
    _conversationId = null;
    _sessionId = null;
    if (!_disposed) _setState(ConversationVoiceConnectionState.disconnected);
  }

  /// Stream raw PCM16 microphone frames to the backend (16 kHz mono).
  void sendAudioFrame(Uint8List pcm16) {
    if (_channel == null || _disposed) return;
    try {
      _channel!.sink.add(pcm16);
    } catch (e) {
      _debug('audio send failed: $e');
    }
  }

  /// Barge-in: cancel the tutor response so the student can speak.
  Future<void> interrupt() async {
    await _send(<String, dynamic>{'type': 'session.interrupt'});
  }

  /// End the voice session.
  Future<void> end({String? reason}) async {
    await _send(<String, dynamic>{
      'type': 'session.end',
      if (reason != null) 'reason': reason,
    });
  }

  Future<void> ping() async {
    await _send(<String, dynamic>{'type': 'ping', 't': DateTime.now().millisecondsSinceEpoch});
  }

  Future<void> _send(Map<String, dynamic> message) async {
    if (_channel == null || _disposed) return;
    try {
      _channel!.sink.add(jsonEncode(message));
    } catch (e) {
      _debug('ws send failed: $e');
      _fail(
        ConversationVoiceConnectionState.error,
        'network_error',
        'The voice connection was lost.',
      );
    }
  }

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
      _debug('ignored binary frame of length ${data.length}');
    }
  }

  void _handle(Map<String, dynamic> decoded) {
    final rawType = decoded['type'] as String?;
    final type = parseType(rawType);
    final message = ConversationVoiceMessage(type: type, payload: decoded);

    switch (type) {
      case ConversationVoiceMessageType.connected:
        _sessionId = decoded['lease_id'] as String?;
        _debug('voice connected conversation=${decoded['lesson_id']}');
        break;
      case ConversationVoiceMessageType.sessionReady:
        _sessionId = decoded['lease_id'] as String?;
        _conversationId = decoded['conversation_id'] as String? ?? _conversationId;
        _connectTimeout?.cancel();
        _connectTimeout = null;
        _startHeartbeat();
        if (_state == ConversationVoiceConnectionState.connecting) {
          _setState(ConversationVoiceConnectionState.connected);
        }
        break;
      case ConversationVoiceMessageType.sessionInterrupted:
        _setState(ConversationVoiceConnectionState.disconnected);
        break;
      case ConversationVoiceMessageType.sessionEnded:
        _setState(ConversationVoiceConnectionState.disconnected);
        break;
      case ConversationVoiceMessageType.error:
        final message =
            decoded['message'] as String? ?? 'The voice session reported an error.';
        final code = decoded['code'] as String?;
        final parts = <String>[message];
        if (code != null && code.isNotEmpty && !message.contains(code)) {
          parts.add('[$code]');
        }
        final full = parts.join(' ').trim();
        _lastError = full;
        _errorController.add(full);
        break;
      case ConversationVoiceMessageType.pong:
        break;
      case ConversationVoiceMessageType.unknown:
        _debug('ignored unknown ws message type=${decoded['type']}');
        break;
      default:
        break;
    }

    if (!_disposed) {
      _messageController.add(message);
    }
  }

  void _onError(Object error, StackTrace? stack) {
    if (_disposed) return;
    _debug('ws error: $error');
    _lastError = 'Voice connection interrupted.';
    _errorController.add(_lastError!);
    _setState(ConversationVoiceConnectionState.error);
  }

  void _onDone() {
    if (_disposed) return;
    _heartbeat?.cancel();
    _heartbeat = null;
    _connectTimeout?.cancel();
    _connectTimeout = null;
    _channel = null;
    _subscription = null;
    _sessionId = null;
    if (!_disposed) {
      _setState(ConversationVoiceConnectionState.disconnected);
    }
  }

  void _fail(
    ConversationVoiceConnectionState next,
    String code,
    String message,
  ) {
    _connectTimeout?.cancel();
    _connectTimeout = null;
    _channel = null;
    _subscription = null;
    _conversationId = null;
    _lastError = message;
    _errorController.add(message);
    _setState(next);
  }

  void _setState(ConversationVoiceConnectionState next) {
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
      debugPrint('[ConversationVoiceClient] $message');
    }
  }

  @visibleForTesting
  static Map<String, dynamic> sessionEndPayload({String? reason}) =>
      <String, dynamic>{
        'type': 'session.end',
        if (reason != null) 'reason': reason,
      };

  @visibleForTesting
  static Map<String, dynamic> interruptPayload() =>
      <String, dynamic>{'type': 'session.interrupt'};

  @visibleForTesting
  static Map<String, dynamic> pingPayload() =>
      <String, dynamic>{'type': 'ping', 't': 0};

  static ConversationVoiceMessageType parseType(String? raw) {
    switch (raw) {
      case 'connected':
        return ConversationVoiceMessageType.connected;
      case 'session.ready':
        return ConversationVoiceMessageType.sessionReady;
      case 'audio.delta':
        return ConversationVoiceMessageType.audioDelta;
      case 'audio.done':
        return ConversationVoiceMessageType.audioDone;
      case 'transcript.entry':
        return ConversationVoiceMessageType.transcriptEntry;
      case 'teacher.state':
        return ConversationVoiceMessageType.teacherState;
      case 'session.interrupted':
        return ConversationVoiceMessageType.sessionInterrupted;
      case 'session.ended':
        return ConversationVoiceMessageType.sessionEnded;
      case 'error':
      case 'session.error':
        return ConversationVoiceMessageType.error;
      case 'pong':
        return ConversationVoiceMessageType.pong;
      default:
        return ConversationVoiceMessageType.unknown;
    }
  }

  @override
  void dispose() {
    _disposed = true;
    _connectTimeout?.cancel();
    _connectTimeout = null;
    _stopHeartbeat();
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
