import 'dart:async';
import 'dart:convert';

import 'package:http/http.dart' as http;

import '../core/config.dart';
import '../core/errors.dart';
import '../core/storage.dart';

/// MiniGPT conversation mode. Server-authoritative; never inferred.
enum ConversationMode {
  generalChat('general_chat'),
  topicLearning('topic_learning');

  const ConversationMode(this.wire);
  final String wire;

  static ConversationMode fromWire(String? value) => switch (value) {
        'topic_learning' => ConversationMode.topicLearning,
        _ => ConversationMode.generalChat,
      };
}

/// A backend-owned conversation (identity + metadata persisted server-side).
class Conversation {
  const Conversation({
    required this.id,
    required this.conversationMode,
    required this.title,
    this.courseId,
    this.courseTitle,
    this.topicId,
    this.topicTitle,
    this.status = 'created',
    this.progress = 0.0,
    this.createdAt,
    this.lastActivityAt,
    this.pinned = false,
    this.public = false,
    this.shareToken,
  });

  final String id;
  final ConversationMode conversationMode;
  final String title;
  final bool pinned;
  final bool public;
  final String? shareToken;
  final String? courseId;
  final String? courseTitle;
  final String? topicId;
  final String? topicTitle;
  final String status;
  final double progress;
  final DateTime? createdAt;
  final DateTime? lastActivityAt;

  bool get isTopicLearning => conversationMode == ConversationMode.topicLearning;

  factory Conversation.fromJson(Map<String, dynamic> json) => Conversation(
        id: (json['id'] ?? '').toString(),
        conversationMode: ConversationMode.fromWire(json['conversation_mode'] as String?),
        title: (json['title'] ?? json['topic_title'] ?? json['topic'] ?? 'Conversation').toString(),
        courseId: json['course_id'] as String?,
        courseTitle: json['course_title'] as String?,
        topicId: json['topic_id'] as String?,
        topicTitle: json['topic_title'] as String?,
        status: (json['status'] ?? 'created').toString(),
        progress: (json['progress'] as num?)?.toDouble() ?? 0.0,
        createdAt: DateTime.tryParse(json['created_at']?.toString() ?? ''),
        lastActivityAt: DateTime.tryParse(json['last_activity_at']?.toString() ?? ''),
        pinned: json['pinned'] == true,
        public: json['public'] == true,
        shareToken: json['share_token']?.toString(),
      );
}

/// One chat message (user or assistant). AI messages are rendered document-like.
class ChatMessage {
  const ChatMessage({
    required this.role,
    required this.content,
    this.id = '',
    this.attachments = const <Map<String, dynamic>>[],
    this.createdAt,
  });

  final String id;
  final String role; // user | assistant | system
  final String content;
  final List<Map<String, dynamic>> attachments;
  final DateTime? createdAt;

  bool get isUser => role == 'user';

  factory ChatMessage.fromJson(Map<String, dynamic> json) => ChatMessage(
        id: (json['id'] ?? '').toString(),
        role: (json['role'] ?? json['speaker'] ?? 'assistant').toString() == 'student'
            ? 'user'
            : (json['role'] ?? 'assistant').toString(),
        content: (json['content'] ?? json['text'] ?? '').toString(),
        attachments: ((json['attachments'] as List?) ?? const [])
            .whereType<Map>()
            .map((m) => Map<String, dynamic>.from(m))
            .toList(),
        createdAt: DateTime.tryParse(json['created_at']?.toString() ?? ''),
      );
}

/// Backend client for MiniGPT conversations.
class ConversationService {
  ConversationService({
    required this.config,
    required this.storage,
    http.Client? httpClient,
  }) : _http = httpClient ?? http.Client();

  final AppConfig config;
  final AppStorage storage;
  final http.Client _http;

  Map<String, String> get _headers {
    final token = storage.token;
    return <String, String>{
      'Content-Type': 'application/json',
      if (token != null && token.isNotEmpty) 'Authorization': 'Bearer $token',
    };
  }

  /// Create a completely new conversation through the authenticated backend.
  /// No client system prompt; mode is validated server-side.
  Future<Conversation> createConversation({
    ConversationMode conversationMode = ConversationMode.generalChat,
    String? courseId,
    String? topicId,
    String? learningLevel,
    int? durationMinutes,
  }) async {
    final response = await _post(
      config.apiUri('/conversations'),
      <String, dynamic>{
        'conversation_mode': conversationMode.wire,
        if (courseId != null) 'course_id': courseId,
        if (topicId != null) 'topic_id': topicId,
        if (learningLevel != null) 'learning_level': learningLevel,
        if (durationMinutes != null) 'duration_minutes': durationMinutes,
      },
    );
    return Conversation.fromJson(_decode(response));
  }

  Future<List<Conversation>> listConversations({
    ConversationMode? conversationMode,
    int limit = 50,
    int offset = 0,
  }) async {
    final uri = config.apiUri('/conversations', query: <String, String>{
      'limit': '$limit',
      'offset': '$offset',
      if (conversationMode != null) 'conversation_mode': conversationMode.wire,
    });
    final body = _decode(await _get(uri));
    final items = (body['items'] as List?) ?? const [];
    return items.whereType<Map>().map((m) => Conversation.fromJson(Map<String, dynamic>.from(m))).toList();
  }

  Future<Conversation> getConversation(String id) async =>
      Conversation.fromJson(_decode(await _get(config.apiUri('/conversations/$id'))));

  Future<Map<String, dynamic>> getConversationState(String id) async =>
      _decode(await _get(config.apiUri('/conversations/$id/state')));

  /// Rename title and/or pin a conversation.
  Future<Conversation> updateConversation(
    String id, {
    String? title,
    bool? pinned,
    bool? public,
  }) async {
    final response = await _patch(
      config.apiUri('/conversations/$id'),
      <String, dynamic>{
        if (title != null) 'title': title,
        if (pinned != null) 'pinned': pinned,
        if (public != null) 'public': public,
      },
    );
    return Conversation.fromJson(_decode(response));
  }

  /// Fetch a publicly-shared, read-only chat (no authentication).
  Future<Map<String, dynamic>> getSharedChat(String token) async {
    final uri = config.apiUri('/conversations/shared/\$token');
    final response = await _http.get(uri);
    if (response.statusCode < 200 || response.statusCode >= 300) {
      throw ApiException.fromEnvelope(statusCode: response.statusCode, body: const {});
    }
    final d = jsonDecode(response.body);
    return d is Map ? Map<String, dynamic>.from(d) : <String, dynamic>{};
  }

  /// Delete a conversation.
  Future<void> deleteConversation(String id) async {
    final uri = config.apiUri('/conversations/$id');
    try {
      final response = await _http.delete(uri, headers: _headers);
      if (response.statusCode >= 200 && response.statusCode < 300) return;
      Map<String, dynamic> body = const <String, dynamic>{};
      try { final d = jsonDecode(response.body); if (d is Map) body = Map<String, dynamic>.from(d); } catch (_) {}
      throw ApiException.fromEnvelope(statusCode: response.statusCode, body: body);
    } on ApiException { rethrow; } catch (e) { throw ApiException.network(e); }
  }

  Future<List<ChatMessage>> getMessages(String id) async {
    final body = _decode(await _get(config.apiUri('/conversations/$id/messages')));
    final messages = (body['messages'] as List?) ?? const [];
    return messages.whereType<Map>().map((m) => ChatMessage.fromJson(Map<String, dynamic>.from(m))).toList();
  }

  // ----------------------------------------------------------------- voice --

  /// Create/return a MinGPT voice session bound to [conversationId].
  ///
  /// POST /conversations/{id}/voice/sessions → {session_id, conversation_id,
  /// thread_id, conversation_mode, course_title, topic_title, subject, ws_path}
  Future<Map<String, dynamic>> createVoiceSession(String conversationId) async {
    final response = await _post(
      config.apiUri('/conversations/$conversationId/voice/sessions'),
      <String, dynamic>{},
    );
    return _decode(response);
  }

  /// End a MinGPT voice session and flush captured notes.
  ///
  /// POST /conversations/{id}/voice/sessions/end
  Future<Map<String, dynamic>> endVoiceSession(
    String conversationId, {
    String? reason,
  }) async {
    final response = await _post(
      config.apiUri('/conversations/$conversationId/voice/sessions/end'),
      <String, dynamic>{if (reason != null) 'reason': reason},
    );
    return _decode(response);
  }

  /// List notes captured for [conversationId] (voice + any other notes).
  ///
  /// GET /conversations/{id}/notes
  Future<List<Map<String, dynamic>>> listConversationNotes(
    String conversationId,
  ) async {
    final body = _decode(await _get(config.apiUri('/conversations/$conversationId/notes')));
    final items = (body as List?) ?? const [];
    return items.whereType<Map>().map((m) => Map<String, dynamic>.from(m)).toList();
  }

  Future<ConversationMode> getConversationMode(String id) async {
    final body = _decode(await _get(config.apiUri('/conversations/$id/messages')));
    return ConversationMode.fromWire(body['conversation_mode'] as String?);
  }

  /// Send a message (non-streaming). Prevents nothing itself; caller guards dupes.
  Future<Map<String, dynamic>> sendMessage(
    String conversationId, {
    String content = '',
    List<Map<String, dynamic>> attachments = const <Map<String, dynamic>>[],
  }) async {
    final response = await _post(
      config.apiUri('/conversations/$conversationId/messages'),
      <String, dynamic>{'content': content, 'attachments': attachments},
    );
    return _decode(response);
  }

  /// Streaming SSE send. Emits token deltas; completes with a final event.
  Stream<Map<String, dynamic>> sendMessageStream(
    String conversationId, {
    String content = '',
    List<Map<String, dynamic>> attachments = const <Map<String, dynamic>>[],
  }) async* {
    final token = storage.token;
    final request = http.Request('POST', config.apiUri('/conversations/$conversationId/messages/stream'))
      ..headers.addAll(<String, String>{
        'Content-Type': 'application/json',
        'Accept': 'text/event-stream',
        if (token != null && token.isNotEmpty) 'Authorization': 'Bearer $token',
      })
      ..body = jsonEncode(<String, dynamic>{'content': content, 'attachments': attachments});

    final http.StreamedResponse streamed;
    try {
      streamed = await _http.send(request);
    } catch (e) {
      throw ApiException.network(e);
    }
    if (streamed.statusCode < 200 || streamed.statusCode >= 300) {
      final bodyText = await streamed.stream.bytesToString();
      Map<String, dynamic> body = const <String, dynamic>{};
      try {
        final d = jsonDecode(bodyText);
        if (d is Map) body = Map<String, dynamic>.from(d);
      } catch (_) {}
      throw ApiException.fromEnvelope(statusCode: streamed.statusCode, body: body);
    }

    final buffer = StringBuffer();
    await for (final chunk in streamed.stream.transform(utf8.decoder)) {
      buffer.write(chunk);
      var raw = buffer.toString();
      int idx;
      while ((idx = raw.indexOf('\n\n')) != -1) {
        final event = raw.substring(0, idx);
        raw = raw.substring(idx + 2);
        for (final line in event.split('\n')) {
          if (!line.startsWith('data:')) continue;
          final data = line.substring(5).trim();
          if (data.isEmpty) continue;
          try {
            final decoded = jsonDecode(data);
            if (decoded is Map) yield Map<String, dynamic>.from(decoded);
          } catch (_) {/* ignore partial */}
        }
      }
      buffer
        ..clear()
        ..write(raw);
    }
  }

  Future<http.Response> _get(Uri uri) async {
    try {
      return await _http.get(uri, headers: _headers);
    } catch (e) {
      throw ApiException.network(e);
    }
  }

  Future<http.Response> _patch(Uri uri, Map<String, dynamic> body) async {
    try {
      return await _http.patch(uri, headers: _headers, body: jsonEncode(body));
    } catch (e) {
      throw ApiException.network(e);
    }
  }

  Future<http.Response> _post(Uri uri, Map<String, dynamic> body) async {
    try {
      return await _http.post(uri, headers: _headers, body: jsonEncode(body));
    } catch (e) {
      throw ApiException.network(e);
    }
  }

  Map<String, dynamic> _decode(http.Response response) {
    if (response.statusCode >= 200 && response.statusCode < 300) {
      try {
        final decoded = jsonDecode(response.body);
        return decoded is Map ? Map<String, dynamic>.from(decoded) : <String, dynamic>{};
      } catch (_) {
        return <String, dynamic>{};
      }
    }
    Map<String, dynamic> body = const <String, dynamic>{};
    try {
      final d = jsonDecode(response.body);
      if (d is Map) body = Map<String, dynamic>.from(d);
    } catch (_) {}
    throw ApiException.fromEnvelope(statusCode: response.statusCode, body: body);
  }

  void dispose() => _http.close();
}
