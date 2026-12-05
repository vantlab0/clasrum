import 'package:flutter/material.dart';

import '../../core/config.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';
import '../../services/conversation_service.dart';
import 'ai_response_renderer.dart';

/// Public read-only view of a shared chat (no login required).
/// Shows a copy of user-sent + AI response messages.
class SharedChatScreen extends StatelessWidget {
  const SharedChatScreen({super.key, required this.config, required this.token});

  final AppConfig config;
  final String token;

  @override
  Widget build(BuildContext context) {
    final service = ConversationService(config: config, storage: _NoStorage());
    return Scaffold(
      backgroundColor: AppColors.primary,
      appBar: AppBar(
        backgroundColor: AppColors.primary,
        elevation: 0,
        title: const Text('Shared chat', style: TextStyle(color: Colors.white, fontSize: 16, fontWeight: FontWeight.w600)),
        iconTheme: const IconThemeData(color: Colors.white),
      ),
      body: SafeArea(
        child: FutureBuilder<Map<String, dynamic>>(
          future: service.getSharedChat(token),
          builder: (context, snap) {
            if (snap.connectionState != ConnectionState.done) {
              return const Center(child: CircularProgressIndicator(color: Colors.white));
            }
            if (snap.hasError) {
              return const Center(child: Text('This shared chat is not available.', style: TextStyle(color: Colors.white)));
            }
            final data = snap.data ?? const <String, dynamic>{};
            final conv = (data['conversation'] as Map?) ?? const {};
            final title = (conv['title'] ?? 'Shared chat').toString();
            final messages = ((data['messages'] as List?) ?? const []).whereType<Map>().toList();
            return ListView(
              padding: const EdgeInsets.fromLTRB(16, 12, 16, 24),
              children: <Widget>[
                Padding(
                  padding: const EdgeInsets.only(bottom: 12, top: 4),
                  child: Text(title, style: const TextStyle(color: Colors.white, fontSize: 20, fontWeight: FontWeight.bold)),
                ),
                const Padding(
                  padding: EdgeInsets.only(bottom: 12),
                  child: Text('Read-only shared copy', style: TextStyle(color: Color(0xFFB8C4D6), fontSize: 12)),
                ),
                for (final m in messages) _message(m),
              ],
            );
          },
        ),
      ),
    );
  }

  Widget _message(Map m) {
    final role = (m['role'] ?? m['speaker'] ?? 'assistant').toString();
    final isUser = role == 'user' || role == 'student';
    final content = (m['content'] ?? m['text'] ?? '').toString();
    if (isUser) {
      return Align(
        alignment: Alignment.centerRight,
        child: Container(
          margin: const EdgeInsets.symmetric(vertical: 6),
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
          constraints: const BoxConstraints(maxWidth: 480),
          decoration: BoxDecoration(color: Colors.white, borderRadius: BorderRadius.circular(14)),
          child: Text(content, style: const TextStyle(color: AppColors.primary, fontSize: 15, height: 1.4)),
        ),
      );
    }
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 8),
      child: AiResponseRenderer(data: content),
    );
  }
}

class _NoStorage implements AppStorage {
  @override
  dynamic noSuchMethod(Invocation invocation) => null;
}
