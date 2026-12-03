import 'dart:async';

import 'package:file_picker/file_picker.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';
import 'package:speech_to_text/speech_to_text.dart';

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
import 'mini_gpt_input_bar.dart';
import 'widgets/mini_gpt_chrome.dart';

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

  // ------------------------------------------------------- chrome integration
  /// Recent conversations backing the sidebar history (real conversation
  /// history service; `ConversationService.listConversations`).
  final List<MiniGptChatItem> _recentChats = <MiniGptChatItem>[];

  /// Attachments picked from the chrome composer, uploaded through the
  /// existing [UploadService]; ready ones are sent with the next message.
  final List<PendingAttachment> _pendingAttachments = <PendingAttachment>[];

  final ImagePicker _imagePicker = ImagePicker();

  // Voice: existing speech-to-text implementation.
  final SpeechToText _speech = SpeechToText();
  bool _speechAvailable = false;
  bool _listening = false;

  @override
  void initState() {
    super.initState();
    _mode = widget.conversationMode;
    _conversationId = widget.conversationId;
    _courseTitle = widget.courseTitle;
    _topicTitle = widget.topicTitle;
    _bootstrap();
    _loadRecentChats();
    _initSpeech();
  }

  @override
  void dispose() {
    _scrollController.dispose();
    _conversations.dispose();
    _uploads.dispose();
    if (_listening) _speech.stop();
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
      if (mounted) {
        setState(() { _sending = false; _streamingIndex = null; });
        _scrollToBottom();
        unawaited(_loadRecentChats()); // refresh sidebar titles/order after a message
      }
    }
  }

  Future<void> _newChat() async {
    // New chat always creates a SEPARATE general_chat conversation.
    setState(() { _sending = false; });
    _messages.clear();
    _pendingAttachments.clear();
    try {
      final conv = await _conversations.createConversation(conversationMode: ConversationMode.generalChat);
      if (!mounted) return;
      setState(() {
        _conversation = conv; _conversationId = conv.id; _mode = ConversationMode.generalChat;
        _courseTitle = null; _topicTitle = null;
      });
      unawaited(_loadRecentChats());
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

  /// Sidebar `onSelectChat` receives a conversation id; resolve it through the
  /// conversation-history service, then open it.
  Future<void> _openConversationById(String id) async {
    if (id.isEmpty || id == _conversationId) return;
    try {
      final conv = await _conversations.getConversation(id);
      if (!mounted) return;
      await _openConversation(conv);
    } catch (_) {/* keep current conversation */}
  }

  void _scrollToBottom() {
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (_scrollController.hasClients) {
        _scrollController.animateTo(_scrollController.position.maxScrollExtent,
            duration: const Duration(milliseconds: 200), curve: Curves.easeOut);
      }
    });
  }

  // ------------------------------------------------- chrome wiring (UI only)
  /// `MiniGptChrome.onSend` passes just the text; fold in any uploaded
  /// attachments so message sending + rendering stay intact.
  void _onChromeSend(String message) {
    final ready = _pendingAttachments.where((a) => a.ready).toList();
    _pendingAttachments.removeWhere((a) => a.ready);
    _send(message, ready);
  }

  // ------------------------------------------------------------ attachments
  /// Connect the attachment popup to the existing upload service.
  /// `type` is 'gallery' | 'camera' | 'file'.
  Future<void> _handleAttachment(String type) async {
    try {
      switch (type) {
        case 'gallery':
          await _pickGallery();
          break;
        case 'camera':
          await _pickCamera();
          break;
        case 'file':
          await _pickFile();
          break;
      }
    } catch (e) {
      _snack('Could not add attachment');
    }
  }

  Future<void> _pickGallery() async {
    final image = await _imagePicker.pickImage(source: ImageSource.gallery, imageQuality: 88);
    if (image != null) await _addPickedFile(image);
  }

  Future<void> _pickCamera() async {
    final image = await _imagePicker.pickImage(source: ImageSource.camera, imageQuality: 88);
    if (image != null) await _addPickedFile(image);
  }

  Future<void> _pickFile() async {
    final files = await FilePicker.pickFiles(type: FileType.any);
    for (final f in files) {
      Uint8List? bytes;
      int? size = f.lengthSync();
      try {
        bytes = await f.readAsBytes();
        size ??= bytes.length;
      } catch (_) {/* may not be readable */}
      await _addAttachment(PendingAttachment(
        localPath: f.path ?? f.name,
        name: f.name,
        sizeBytes: size,
        isImage: _isImageName(f.name),
        bytes: bytes,
      ));
    }
  }

  Future<void> _addPickedFile(XFile file) async {
    final bytes = kIsWeb ? await file.readAsBytes() : null;
    final length = await file.length();
    await _addAttachment(PendingAttachment(
      localPath: file.path,
      name: file.name,
      mimeType: file.mimeType,
      sizeBytes: length,
      isImage: true,
      bytes: bytes,
    ));
  }

  /// Add + upload through the existing [UploadService]; queued for next send.
  Future<void> _addAttachment(PendingAttachment attachment) async {
    if (!mounted) return;
    setState(() { _pendingAttachments.add(attachment); attachment.isUploading = true; });
    try {
      await _uploadAttachment(attachment); // existing upload service
      if (!mounted) return;
      setState(() { attachment.isUploading = false; });
      _snack('Attached ${attachment.name}');
    } catch (e) {
      if (!mounted) return;
      setState(() { attachment.isUploading = false; attachment.error = 'Upload failed'; });
      _snack('Could not upload ${attachment.name}');
    }
  }

  bool _isImageName(String name) {
    final n = name.toLowerCase();
    return n.endsWith('.png') || n.endsWith('.jpg') || n.endsWith('.jpeg') ||
        n.endsWith('.gif') || n.endsWith('.webp') || n.endsWith('.bmp');
  }

  Future<void> _uploadAttachment(PendingAttachment attachment) => _uploads.upload(attachment);

  // ------------------------------------------------------------------ voice
  Future<void> _initSpeech() async {
    try {
      _speechAvailable = await _speech.initialize(
        onError: (e) {},
        onStatus: (status) {
          if (mounted) setState(() => _listening = status == 'listening');
        },
      );
    } catch (_) {
      _speechAvailable = false;
    }
  }

  /// Voice mode — connect to the existing speech-to-text implementation.
  void startVoiceMode() => _toggleSpeech();

  /// Dictation — connect to the existing speech-to-text implementation.
  void startSpeechToText() => _toggleSpeech();

  Future<void> _toggleSpeech() async {
    if (!_speechAvailable) {
      _snack('Voice input isn\'t available on this device.');
      return;
    }
    if (_listening) {
      await _speech.stop();
      if (mounted) setState(() => _listening = false);
      return;
    }
    await _speech.listen(
      onResult: (result) {
        // Recognized words are submitted through the same message pipeline.
        if (result.finalResult) {
          final words = result.recognizedWords.trim();
          if (mounted) setState(() => _listening = false);
          if (words.isNotEmpty) {
            final ready = _pendingAttachments.where((a) => a.ready).toList();
            _pendingAttachments.removeWhere((a) => a.ready);
            _send(words, ready);
          }
        }
      },
    );
    if (mounted) setState(() => _listening = true);
  }

  void _snack(String message) {
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(message)));
  }

  // --------------------------------------------------------------- menu bar
  /// Menu actions (`profile` | `settings` | `logout`, plus `upgrade`):
  /// existing authentication + navigation stay intact.
  Future<void> _handleMenuAction(String action) async {
    final st = widget.storage ?? _NullStorage();
    switch (action) {
      case 'profile':
        if (!mounted) return;
        Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => ProfileScreen(config: widget.config, storage: st)));
        return;
      case 'settings':
        if (!mounted) return;
        Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => SettingsScreen(config: widget.config, storage: st)));
        return;
      case 'upgrade':
        if (!mounted) return;
        Navigator.of(context).push(MaterialPageRoute<void>(builder: (_) => const UpgradeScreen()));
        return;
      case 'logout':
        final auth = AuthScope.maybeOf(context)?.authService;
        if (auth != null) { await auth.signOut(); } else { await st.clearUserScopedData(); }
        return;
    }
  }

  // ------------------------------------------------------- sidebar history
  /// Real conversation history from the conversation-history service.
  Future<void> _loadRecentChats() async {
    try {
      final items = await _conversations.listConversations(limit: 100);
      if (!mounted) return;
      setState(() {
        _recentChats
          ..clear()
          ..addAll(items.map((c) => MiniGptChatItem(id: c.id, title: c.title)).toList());
      });
    } catch (_) {/* keep existing history */}
  }

  // ------------------------------------------------------------------ build
  @override
  Widget build(BuildContext context) {
    final isTopic = _mode == ConversationMode.topicLearning;

    // Existing MiniGPT conversation body (message list rendering untouched).
    final Widget existingChatMessageList = SafeArea(
      top: false,
      bottom: false,
      child: _loading
          ? const Center(child: CircularProgressIndicator())
          : _error != null
              ? _errorView()
              : Column(
                  children: <Widget>[
                    if (isTopic && (_topicTitle != null)) _topicContextBar(),
                    Expanded(child: _messageList()),
                  ],
                ),
    );

    // Only header, sidebar presentation and composer UI are replaced by chrome.
    return MiniGptChrome(
      recentChats: _recentChats,

      activeChatId: _conversationId,

      onNewChat: _newChat,
      onSelectChat: _openConversationById,
      onSend: _onChromeSend,
      onVoiceMode: startVoiceMode,
      onDictation: startSpeechToText,
      onAttachment: _handleAttachment,
      onMenuAction: _handleMenuAction,

      child: existingChatMessageList,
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

/// Fallback no-op storage so MiniGPT works when embedded without persistence.
class _NullStorage implements AppStorage {
  @override
  dynamic noSuchMethod(Invocation invocation) => null;
}
