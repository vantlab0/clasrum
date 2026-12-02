import 'dart:convert' as convert;

import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;

import '../../core/config.dart';
import '../../core/errors.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';

/// MinGPT chat interface, presented with the app's existing design tokens.
///
/// Supports two modes:
/// - [conversationMode]: general_chat (default, shows sidebar button)
/// - [conversationMode]: topic_learning (shows circular translucent BACK button)
class MinGptChatScreen extends StatefulWidget {
  const MinGptChatScreen({
    super.key,
    required this.config,
    this.storage,
    this.conversationMode = 'general_chat',
    this.courseTitle,
    this.topicTitle,
  });

  final AppConfig config;
  final AppStorage? storage;
  final String conversationMode;
  final String? courseTitle;
  final String? topicTitle;

  @override
  State<MinGptChatScreen> createState() => _MinGptChatScreenState();
}

/// Backwards-compatible alias.
typedef MinGPTScreen = MinGptChatScreen;

class _ChatMessage {
  _ChatMessage({required this.role, required this.text});

  final String role;
  final String text;
}

class _MinGptChatScreenState extends State<MinGptChatScreen> {
  final List<_ChatMessage> _messages = <_ChatMessage>[];
  final TextEditingController _controller = TextEditingController();
  final ScrollController _scrollController = ScrollController();
  bool _sending = false;

  @override
  void initState() {
    super.initState();
    _messages.add(_ChatMessage(
      role: 'assistant',
      text: 'Hi! I am MinGPT. Ask me anything and I will help you learn.',
    ));
  }

  @override
  void dispose() {
    _controller.dispose();
    _scrollController.dispose();
    super.dispose();
  }

  Map<String, String> get _authHeaders {
    final token = widget.storage?.token;
    return <String, String>{
      if (token != null) 'Authorization': 'Bearer $token',
      'Content-Type': 'application/json',
    };
  }

  Future<void> _send() async {
    final text = _controller.text.trim();
    if (text.isEmpty || _sending) return;
    setState(() {
      _messages.add(_ChatMessage(role: 'user', text: text));
      _controller.clear();
      _sending = true;
    });
    _scrollToBottom();

    try {
      final response = await http.post(
        widget.config.apiUri('/ai/learning-context'),
        headers: _authHeaders,
        body: convert.jsonEncode(<String, dynamic>{
          'topic': text,
          'learning_level': 'high_school',
          'feature': 'lesson',
        }),
      );
      String reply;
      if (response.statusCode == 200) {
        final data = convert.jsonDecode(response.body) as Map<String, dynamic>;
        reply = (data['description'] as String?)?.trim() ?? '';
        if (reply.isEmpty) reply = 'I am here to help.';
      } else {
        reply = 'Sorry, I could not reach the server right now.';
      }
      if (!mounted) return;
      setState(() {
        _messages.add(_ChatMessage(role: 'assistant', text: reply));
        _sending = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _messages.add(_ChatMessage(
          role: 'assistant',
          text: friendlyErrorMessage(e),
        ));
        _sending = false;
      });
    }
    _scrollToBottom();
  }

  void _scrollToBottom() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (_scrollController.hasClients) {
        _scrollController.animateTo(
          _scrollController.position.maxScrollExtent,
          duration: const Duration(milliseconds: 250),
          curve: Curves.easeOut,
        );
      }
    });
  }

  @override
  Widget build(BuildContext context) {
    return Container(
      color: AppColors.background,
      child: Column(
        children: <Widget>[
          Expanded(
            child: ListView.builder(
              controller: _scrollController,
              padding: const EdgeInsets.fromLTRB(16, 16, 16, 8),
              itemCount: _messages.length,
              itemBuilder: (context, index) {
                final message = _messages[index];
                final isUser = message.role == 'user';
                return Align(
                  alignment:
                      isUser ? Alignment.centerRight : Alignment.centerLeft,
                  child: Container(
                    margin: const EdgeInsets.symmetric(vertical: 6),
                    padding: const EdgeInsets.symmetric(
                        horizontal: 14, vertical: 10),
                    constraints: BoxConstraints(
                      maxWidth: MediaQuery.of(context).size.width * 0.78,
                    ),
                    decoration: BoxDecoration(
                      color: isUser
                          ? AppColors.primary
                          : AppColors.surfaceHigh,
                      borderRadius: BorderRadius.circular(AppRadius.lg),
                      border: Border.all(
                        color: isUser
                            ? AppColors.primaryMid
                            : AppColors.border,
                      ),
                    ),
                    child: Text(
                      message.text,
                      style: TextStyle(
                        color: isUser
                            ? AppColors.pureWhite
                            : AppColors.white,
                        fontSize: 15,
                        height: 1.4,
                      ),
                    ),
                  ),
                );
              },
            ),
          ),
          if (_sending)
            const Padding(
              padding: EdgeInsets.symmetric(vertical: 4),
              child: SizedBox(
                width: 18,
                height: 18,
                child: CircularProgressIndicator(strokeWidth: 2),
              ),
            ),
          SafeArea(
            top: false,
            child: Padding(
              padding: const EdgeInsets.fromLTRB(12, 8, 12, 12),
              child: Row(
                children: <Widget>[
                  Expanded(
                    child: TextField(
                      controller: _controller,
                      style: const TextStyle(color: AppColors.white),
                      decoration: InputDecoration(
                        hintText:
                            widget.conversationMode == 'topic_learning'
                                ? 'Ask about ${widget.topicTitle ?? 'topic'}...'
                                : 'Ask MinGPT…',
                        hintStyle:
                            const TextStyle(color: AppColors.mediumGraphite),
                        filled: true,
                        fillColor: AppColors.surfaceHigh,
                        border: OutlineInputBorder(
                          borderRadius:
                              BorderRadius.circular(AppRadius.capsule),
                          borderSide: const BorderSide(color: AppColors.border),
                        ),
                        enabledBorder: OutlineInputBorder(
                          borderRadius:
                              BorderRadius.circular(AppRadius.capsule),
                          borderSide: const BorderSide(color: AppColors.border),
                        ),
                        focusedBorder: OutlineInputBorder(
                          borderRadius:
                              BorderRadius.circular(AppRadius.capsule),
                          borderSide:
                              const BorderSide(color: AppColors.primary),
                        ),
                        contentPadding: const EdgeInsets.symmetric(
                            horizontal: 16, vertical: 12),
                      ),
                      onSubmitted: (_) => _send(),
                    ),
                  ),
                  const SizedBox(width: 8),
                  GestureDetector(
                    onTap: _send,
                    child: Container(
                      width: 44,
                      height: 44,
                      decoration: const BoxDecoration(
                        color: AppColors.primary,
                        shape: BoxShape.circle,
                      ),
                      child: const Icon(
                        Icons.send_rounded,
                        color: AppColors.pureWhite,
                        size: 20,
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
        ],
      ),
    );
  }
}
