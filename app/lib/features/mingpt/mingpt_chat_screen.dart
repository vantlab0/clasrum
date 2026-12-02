import 'dart:async';
import 'dart:ui';

import 'package:flutter/material.dart';

import '../../core/config.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';
import '../../features/profile/profile_screen.dart';
import '../../features/settings/settings_screen.dart';
import '../../features/upgrade/upgrade_screen.dart';
import '../../main.dart';
import '../../services/conversation_service.dart';
import '../../services/upload_service.dart';
import 'ai_response_renderer.dart';
import 'mini_gpt_icons.dart';
import 'mini_gpt_input_bar.dart';
import 'mini_gpt_sidebar.dart';

/// MiniGPT — dedicated full-screen chat page (NOT a bottom sheet).
///
/// Two independent modes (server-authoritative, restored from backend):
/// - [ConversationMode.generalChat]: opened directly; natural conversation,
///   no forced lesson; sidebar + new chat.
/// - [ConversationMode.topicLearning]: created by selecting a course topic;
///   topic-learning LangGraph lesson; back returns to Topics context; no sidebar.
class MinGptChatScreen extends StatefulWidget {
  const MinGptChatScreen({
    super.key,
    required this.config,
    this.storage,
    this.conversationMode = ConversationMode.generalChat,
    this.conversationId,
    this.courseId,
    this.courseTitle,
    this.topicId,
    this.topicTitle,
  });

  final AppConfig config;
  final AppStorage? storage;
  final ConversationMode conversationMode;
  final String? conversationId;
  final String? courseId;
  final String? courseTitle;
  final String? topicId;
  final String? topicTitle;

  @override
  State<MinGptChatScreen> createState() => _MinGptChatScreenState();
}

/// Backwards-compatible alias.
typedef MinGPTScreen = MinGptChatScreen;

class _MinGptChatScreenState extends State<MinGptChatScreen> {
  late final ConversationService _conversations =
      ConversationService(config: widget.config, storage: widget.storage ?? _NullStorage());
  late final UploadService _uploads =
      UploadService(config: widget.config, storage: widget.storage ?? _NullStorage());

  final ScrollController _scrollController = ScrollController();
  final List<ChatMessage> _messages = <ChatMessage>[];

  Conversation? _conversation;
  String? _conversationId;
  ConversationMode _mode = ConversationMode.generalChat;
  bool _loading = true;
  bool _sending = false;
  String? _error;
  // streaming assistant message index
  int? _streamingIndex;

  String? _courseTitle;
  String? _topicTitle;

  @override
  void initState() {
    super.initState();
    _mode = widget.conversationMode;
    _conversationId = widget.conversationId;
    _courseTitle = widget.courseTitle;
    _topicTitle = widget.topicTitle;
    _bootstrap();
  }

  @override
  void dispose() {
    _scrollController.dispose();
    _conversations.dispose();
    _uploads.dispose();
    super.dispose();
  }

  Future<void> _bootstrap() async {
    setState(() { _loading = true; _error = null; });
    try {
      if (_conversationId != null && _conversationId!.isNotEmpty) {
        await _restoreConversation(_conversationId!);
      } else {
        // create a brand-new conversation through the authenticated backend
        final conv = await _conversations.createConversation(
          conversationMode: _mode,
          courseId: widget.courseId,
          topicId: widget.topicId,
          // course/topic titles are resolved + persisted server-side
        );
        if (!mounted) return;
        _conversation = conv;
        _conversationId = conv.id;
        _mode = conv.conversationMode;
        _courseTitle = conv.courseTitle ?? _courseTitle;
        _topicTitle = conv.topicTitle ?? _topicTitle;
      }
    } catch (e) {
      if (!mounted) return;
      setState(() { _error = 'Could not start the conversation. Please try again.'; });
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  Future<void> _restoreConversation(String id) async {
    final conv = await _conversations.getConversation(id);
    _conversation = conv;
    _mode = conv.conversationMode; // persisted; restore correct mode
    _courseTitle = conv.courseTitle ?? _courseTitle;
    _topicTitle = conv.topicTitle ?? _topicTitle ?? conv.title;
    final messages = await _conversations.getMessages(id);
    if (!mounted) return;
    _messages
      ..clear()
      ..addAll(messages);
  }

  // ------------------------------------------------------------- messaging
  Future<void> _send(String text, List<PendingAttachment> attachments) async {
    final id = _conversationId;
    if (id == null || _sending) return; // prevent duplicate submissions
    final trimmed = text.trim();
    final attachmentWires = attachments.map((a) => a.toWire()).toList();
    if (trimmed.isEmpty && attachmentWires.isEmpty) return;

    setState(() {
      _sending = true;
      _messages.add(ChatMessage(role: 'user', content: trimmed, attachments: attachmentWires));
      // add empty streaming assistant placeholder
      _messages.add(const ChatMessage(role: 'assistant', content: ''));
      _streamingIndex = _messages.length - 1;
    });
    _scrollToBottom();

    try {
      await for (final event in _conversations.sendMessageStream(
        id, content: trimmed, attachments: attachmentWires,
      )) {
        if (!mounted) return;
        if (event.containsKey('error')) throw Exception(event['error']);
        final delta = event['delta'] as String?;
        if (delta != null && _streamingIndex != null) {
          final idx = _streamingIndex!;
          final current = _messages[idx].content;
          setState(() { _messages[idx] = ChatMessage(role: 'assistant', content: current + delta); });
          _scrollToBottom();
        }
        // final event carries authoritative cleaned content
        if (event['done'] == true) {
          final content = event['content'] as String?;
          if (content != null && _streamingIndex != null) {
            final idx = _streamingIndex!;
            setState(() { _messages[idx] = ChatMessage(role: 'assistant', content: content); });
          }
        }
      }
    } catch (e) {
      if (!mounted) return;
      setState(() {
        if (_streamingIndex != null) {
          final idx = _streamingIndex!;
          _messages[idx] = ChatMessage(role: 'assistant', content: _messages[idx].content.isEmpty
              ? 'Sorry, I couldn\'t reach MiniGPT. Please try again.'
              : _messages[idx].content);
        }
      });
    } finally {
      if (mounted) { setState(() { _sending = false; _streamingIndex = null; }); _scrollToBottom(); }
    }
  }

  Future<void> _newChat() async {
    // New chat always creates a SEPARATE general_chat conversation.
    setState(() { _sending = false; });
    _messages.clear();
    try {
      final conv = await _conversations.createConversation(conversationMode: ConversationMode.generalChat);
      if (!mounted) return;
      setState(() {
        _conversation = conv; _conversationId = conv.id; _mode = ConversationMode.generalChat;
        _courseTitle = null; _topicTitle = null;
      });
    } catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Could not start a new chat')));
    }
  }

  Future<void> _openConversation(Conversation conv) async {
    setState(() { _loading = true; _messages.clear(); });
    _conversationId = conv.id;
    try { await _restoreConversation(conv.id); } catch (_) {}
    if (!mounted) return;
    setState(() { _loading = false; _mode = conv.conversationMode; });
    _scrollToBottom();
  }

  void _scrollToBottom() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (_scrollController.hasClients) {
        _scrollController.animateTo(_scrollController.position.maxScrollExtent,
            duration: const Duration(milliseconds: 200), curve: Curves.easeOut);
      }
    });
  }

  Future<void> _uploadAttachment(PendingAttachment attachment) => _uploads.upload(attachment);

  // ------------------------------------------------------------------ build
  @override
  Widget build(BuildContext context) {
    final isTopic = _mode == ConversationMode.topicLearning;
    return Scaffold(
      backgroundColor: AppColors.background,
      drawer: isTopic ? null : MiniGptSidebar(
        config: widget.config,
        storage: widget.storage ?? _NullStorage(),
        onNewChat: _newChat,
        onSelectConversation: _openConversation,
      ),
      // keyboard-aware: resize body when keyboard opens; composer stays visible
      resizeToAvoidBottomInset: true,
      appBar: _buildHeader(context, isTopic),
      body: SafeArea(
        top: false,
        child: _loading
            ? const Center(child: CircularProgressIndicator())
            : _error != null
                ? _errorView()
                : Column(
                    children: <Widget>[
                      if (isTopic && (_topicTitle != null)) _topicContextBar(),
                      Expanded(child: _messageList()),
                      MiniGptInputBar(
                        onSend: _send,
                        isSubmitting: _sending,
                        attachmentUploader: _uploadAttachment,
                        // empty-input waveform -> real voice mode (speech-to-text)
                      ),
                    ],
                  ),
      ),
    );
  }

  PreferredSizeWidget _buildHeader(BuildContext context, bool isTopic) {
    return PreferredSize(
      preferredSize: const Size.fromHeight(56),
      child: ClipRect(
        child: BackdropFilter(
          filter: ImageFilter.blur(sigmaX: 14, sigmaY: 14),
          child: Container(
            color: AppColors.background.withValues(alpha: 0.6),
            padding: EdgeInsets.only(top: MediaQuery.paddingOf(context).top, left: 12, right: 12),
            height: 56 + MediaQuery.paddingOf(context).top,
            child: Row(
              children: <Widget>[
                if (isTopic)
                  MiniGptCircleButton(
                    semantics: 'Back',
                    onTap: () => Navigator.of(context).pop(),
                    child: const Icon(Icons.arrow_back, color: Colors.white, size: 20),
                  )
                else
                  Builder(
                    builder: (ctx) => MiniGptCircleButton(
                      semantics: 'Open sidebar',
                      onTap: () => Scaffold.of(ctx).openDrawer(),
                      child: const MiniGptMenuLinesIcon(size: 22),
                    ),
                  ),
                const SizedBox(width: 10),
                Expanded(
                  child: Text(
                    isTopic ? (_topicTitle ?? 'Topic') : 'MiniGPT',
                    maxLines: 1, overflow: TextOverflow.ellipsis,
                    style: const TextStyle(color: Colors.white, fontSize: 16, fontWeight: FontWeight.w600),
                  ),
                ),
                _accountPill(context),
              ],
            ),
          ),
        ),
      ),
    );
  }

  Widget _accountPill(BuildContext context) {
    return Container(
      decoration: BoxDecoration(
        color: Colors.white.withValues(alpha: 0.12),
        borderRadius: BorderRadius.circular(999),
      ),
      padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 4),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          MiniGptCircleButton(
            size: 34, semantics: 'New chat',
            background: Colors.transparent,
            onTap: _newChat,
            child: const MiniGptNewChatIcon(size: 20),
          ),
          _AccountMenu(config: widget.config, storage: widget.storage),
        ],
      ),
    );
  }

  Widget _topicContextBar() {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
      color: AppColors.surface,
      child: Row(children: <Widget>[
        Icon(Icons.school_outlined, size: 15, color: AppColors.primary),
        const SizedBox(width: 8),
        Expanded(child: Text(
          _courseTitle != null ? '${_courseTitle!} · ${_topicTitle ?? ''}' : (_topicTitle ?? ''),
          maxLines: 1, overflow: TextOverflow.ellipsis,
          style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 12),
        )),
      ]),
    );
  }

  Widget _messageList() {
    return ListView.builder(
      controller: _scrollController,
      padding: const EdgeInsets.fromLTRB(16, 12, 16, 8),
      itemCount: _messages.length,
      itemBuilder: (context, index) {
        final message = _messages[index];
        if (message.isUser) {
          return _userBubble(message);
        }
        // AI: document-like on the surface, NOT a rectangular bubble.
        return Padding(
          key: ValueKey<String>('ai_$index'),
          padding: const EdgeInsets.symmetric(vertical: 10),
          child: AiResponseRenderer(
            data: message.content,
            isStreaming: index == _streamingIndex,
          ),
        );
      },
    );
  }

  Widget _userBubble(ChatMessage message) {
    return Align(
      alignment: Alignment.centerRight,
      child: Container(
        margin: const EdgeInsets.symmetric(vertical: 6),
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
        constraints: BoxConstraints(maxWidth: MediaQuery.sizeOf(context).width * 0.78),
        decoration: BoxDecoration(
          color: AppColors.primary,
          borderRadius: BorderRadius.circular(AppRadius.lg),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.end,
          children: <Widget>[
            if (message.content.isNotEmpty) Text(message.content, style: const TextStyle(color: Colors.white, fontSize: 15, height: 1.4)),
            for (final a in message.attachments)
              Padding(padding: const EdgeInsets.only(top: 4), child: Text('📎 ${a['name'] ?? 'attachment'}', style: const TextStyle(color: Colors.white70, fontSize: 12))),
          ],
        ),
      ),
    );
  }

  Widget _errorView() {
    return Center(
      child: Column(mainAxisSize: MainAxisSize.min, children: <Widget>[
        Text(_error!, style: const TextStyle(color: AppColors.white)),
        const SizedBox(height: 12),
        ElevatedButton(onPressed: _bootstrap, child: const Text('Retry')),
      ]),
    );
  }
}

/// Anchored three-dot account menu: Profile, Settings, Logout, other actions.
class _AccountMenu extends StatelessWidget {
  const _AccountMenu({required this.config, required this.storage});
  final AppConfig config;
  final AppStorage? storage;

  @override
  Widget build(BuildContext context) {
    return PopupMenuButton<String>(
      tooltip: 'More',
      icon: const Icon(Icons.more_vert, color: Colors.white, size: 20),
      color: AppColors.surfaceHigh,
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(14)),
      onSelected: (value) => _onSelected(context, value),
      itemBuilder: (context) => <PopupMenuEntry<String>>[
        const PopupMenuItem<String>(value: 'profile', child: _MenuRow(icon: Icons.person_outline, label: 'Profile')),
        const PopupMenuItem<String>(value: 'settings', child: _MenuRow(icon: Icons.settings_outlined, label: 'Settings')),
        const PopupMenuItem<String>(value: 'upgrade', child: _MenuRow(icon: Icons.workspace_premium_outlined, label: 'Upgrade to Pro')),
        const PopupMenuDivider(),
        const PopupMenuItem<String>(value: 'logout', child: _MenuRow(icon: Icons.logout, label: 'Logout')),
      ],
    );
  }

  Future<void> _onSelected(BuildContext context, String value) async {
    final st = storage;
    switch (value) {
      case 'profile':
        if (st != null) Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => ProfileScreen(config: config, storage: st)));
        return;
      case 'settings':
        if (st != null) Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => SettingsScreen(config: config, storage: st)));
        return;
      case 'upgrade':
        Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => const UpgradeScreen()));
        return;
      case 'logout':
        final auth = AuthScope.maybeOf(context)?.authService;
        if (auth != null) { await auth.signOut(); } else { await st?.clearUserScopedData(); }
        return;
    }
  }
}

class _MenuRow extends StatelessWidget {
  const _MenuRow({required this.icon, required this.label});
  final IconData icon;
  final String label;
  @override
  Widget build(BuildContext context) => Row(children: <Widget>[Icon(icon, size: 18, color: AppColors.white), const SizedBox(width: 12), Text(label, style: const TextStyle(color: AppColors.white))]);
}

/// Fallback no-op storage so MiniGPT works when embedded without persistence.
class _NullStorage implements AppStorage {
  @override
  dynamic noSuchMethod(Invocation invocation) => null;
}
