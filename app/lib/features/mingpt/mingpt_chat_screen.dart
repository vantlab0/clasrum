import 'dart:async';
import 'dart:ui';

import 'package:file_picker/file_picker.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';
import 'package:record/record.dart';
import 'package:speech_to_text/speech_to_text.dart';

import '../../core/config.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';
import '../../features/profile/profile_screen.dart';
import '../../features/settings/settings_screen.dart';
import '../../features/subscription/subscription_screen.dart';
import '../../main.dart';
import '../../services/conversation_voice_client.dart';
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
  late final ConversationService _conversations = ConversationService(
      config: widget.config, storage: widget.storage ?? _NullStorage());
  late final UploadService _uploads = UploadService(
      config: widget.config, storage: widget.storage ?? _NullStorage());

  final ScrollController _scrollController = ScrollController();
  final GlobalKey<MiniGptChromeState> _chromeKey =
      GlobalKey<MiniGptChromeState>();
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

  // Voice: existing speech-to-text implementation (dictation into the field).
  final SpeechToText _speech = SpeechToText();
  bool _speechAvailable = false;
  bool _listening = false;

  // Live voice (conversation-scoped realtime session).
  ConversationVoiceClient? _voiceClient;
  AudioRecorder? _voiceRecorder;
  StreamSubscription<Uint8List>? _voiceRecorderSub;
  StreamSubscription<dynamic>? _ampSub;
  StreamSubscription<dynamic>? _voiceMsgSub;
  StreamSubscription<dynamic>? _voiceConnSub;
  bool _voiceConnected = false;
  String? _voiceError;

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
    _endVoiceSession(silent: true);
    super.dispose();
  }

  Future<void> _bootstrap() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      if (_conversationId != null && _conversationId!.isNotEmpty) {
        await _restoreConversation(_conversationId!);
      }
      // No conversation id yet: stay a local draft. The backend conversation
      // is created lazily by _ensureConversation() on the first send (or
      // voice start), so merely opening MiniGPT never auto-saves an empty
      // "General chat" into history.
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _error = 'Could not start the conversation. Please try again.';
      });
    } finally {
      if (mounted) setState(() => _loading = false);
    }
    // Teaching mode: start teaching automatically once the topic conversation
    // opens. For a deferred (id-less) topic draft, _send creates the
    // conversation lazily via _ensureConversation with the widget's
    // course/topic ids, then posts the teaching prompt.
    if (_mode == ConversationMode.topicLearning && _messages.isEmpty) {
      _startTeaching();
    }
  }

  void _startTeaching() {
    final topic = _topicTitle ?? _courseTitle ?? 'this topic';
    _send(
        'Please start teaching me about $topic now, beginning with the first small piece, bit by bit.',
        const []);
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
    if (_sending) return; // prevent duplicate submissions
    final trimmed = text.trim();
    final attachmentWires = attachments.map((a) => a.toWire()).toList();
    if (trimmed.isEmpty && attachmentWires.isEmpty) return;

    // The first message must appear IMMEDIATELY on clicking send, even before
    // the backend conversation id is ready; never swallow it.
    setState(() {
      _sending = true;
      _messages.add(ChatMessage(
          role: 'user', content: trimmed, attachments: attachmentWires));
      // add empty streaming assistant placeholder
      _messages.add(const ChatMessage(role: 'assistant', content: ''));
      _streamingIndex = _messages.length - 1;
    });
    _scrollToBottom();

    final id = await _ensureConversation();
    if (id == null) {
      // backend conversation unavailable: keep the user's message, report.
      if (!mounted) return;
      setState(() {
        if (_streamingIndex != null) {
          final idx = _streamingIndex!;
          _messages[idx] = ChatMessage(
              role: 'assistant',
              content: 'Sorry, I couldn\'t reach MiniGPT. Please try again.');
        }
        _sending = false;
        _streamingIndex = null;
      });
      return;
    }

    try {
      await for (final event in _conversations.sendMessageStream(
        id,
        content: trimmed,
        attachments: attachmentWires,
      )) {
        if (!mounted) return;
        if (event.containsKey('error')) throw Exception(event['error']);
        final delta = event['delta'] as String?;
        if (delta != null && _streamingIndex != null) {
          final idx = _streamingIndex!;
          final current = _messages[idx].content;
          setState(() {
            _messages[idx] =
                ChatMessage(role: 'assistant', content: current + delta);
          });
          _scrollToBottom();
        }
        // final event carries authoritative cleaned content
        if (event['done'] == true) {
          final content = event['content'] as String?;
          if (content != null && _streamingIndex != null) {
            final idx = _streamingIndex!;
            setState(() {
              _messages[idx] = ChatMessage(role: 'assistant', content: content);
            });
          }
        }
      }
    } catch (e) {
      if (!mounted) return;
      setState(() {
        if (_streamingIndex != null) {
          final idx = _streamingIndex!;
          _messages[idx] = ChatMessage(
              role: 'assistant',
              content: _messages[idx].content.isEmpty
                  ? 'Sorry, I couldn\'t reach MiniGPT. Please try again.'
                  : _messages[idx].content);
        }
      });
    } finally {
      if (mounted) {
        setState(() {
          _sending = false;
          _streamingIndex = null;
        });
        _scrollToBottom();
        unawaited(
            _loadRecentChats()); // refresh sidebar titles/order after a message
      }
    }
  }

  /// Ensure a backend conversation id exists (creates one if needed), so the
  /// first message can be sent even if it arrives before bootstrap finishes.
  Future<String?> _ensureConversation() async {
    if (_conversationId != null && _conversationId!.isNotEmpty)
      return _conversationId;
    try {
      final conv = await _conversations.createConversation(
        conversationMode: _mode,
        courseId: widget.courseId,
        topicId: widget.topicId,
      );
      if (!mounted) return null;
      _conversation = conv;
      _conversationId = conv.id;
      _mode = conv.conversationMode;
      _courseTitle = conv.courseTitle ?? _courseTitle;
      _topicTitle = conv.topicTitle ?? _topicTitle;
      return conv.id;
    } catch (e) {
      return null;
    }
  }

  Future<void> _onRenameChat(String payload) async {
    final sep = payload.indexOf('\u0000');
    if (sep < 0) return;
    final id = payload.substring(0, sep);
    final title = payload.substring(sep + 1).trim();
    if (title.isEmpty) return;
    try {
      await _conversations.updateConversation(id, title: title);
      await _loadRecentChats();
      _snack('Chat renamed');
    } catch (_) {
      _snack('Could not rename chat');
    }
  }

  Future<void> _onPinChat(String id) async {
    final current = _recentChats.where((c) => c.id == id).toList();
    final pinned = current.isNotEmpty ? current.first.pinned : false;
    try {
      await _conversations.updateConversation(id, pinned: !pinned);
      await _loadRecentChats();
    } catch (_) {
      _snack('Could not update pin');
    }
  }

  Future<void> _onShareChat(String id) async {
    await _showShareDialog(id);
  }

  Future<void> _showShareDialog(String id) async {
    Conversation? conv;
    try {
      conv = await _conversations.getConversation(id);
    } catch (_) {}
    if (!mounted) return;
    final notifier = ValueNotifier<bool>(conv?.public ?? false);
    await showDialog<void>(
      context: context,
      builder: (ctx) => _ChatShareDialog(
        conversationId: id,
        title: conv?.title ?? 'MiniGPT chat',
        service: _conversations,
        linkBuilder: _sharedChatUrl,
      ),
    );
    notifier.dispose();
    await _loadRecentChats();
  }

  String _sharedChatUrl(String token) {
    final base = widget.config.apiBaseUrl.replaceAll(RegExp(r'/+$'), '');
    // app is served under /clasrum; shared chats live at /clasrum/shared/<token>
    return '$base/clasrum/shared/$token';
  }

  Future<void> _onDeleteChat(String id) async {
    try {
      await _conversations.deleteConversation(id);
      if (id == _conversationId) {
        _messages.clear();
        await _newChat();
      }
      await _loadRecentChats();
      _snack('Chat deleted');
    } catch (_) {
      _snack('Could not delete chat');
    }
  }

  Future<void> _newChat() async {
    // Start a fresh LOCAL general-chat draft. The backend conversation is
    // created lazily on the first send (_ensureConversation), so tapping
    // "new chat" and leaving without typing saves nothing.
    setState(() {
      _sending = false;
      _conversation = null;
      _conversationId = null;
      _mode = ConversationMode.generalChat;
      _courseTitle = null;
      _topicTitle = null;
    });
    _messages.clear();
    _pendingAttachments.clear();
    unawaited(_loadRecentChats());
  }

  Future<void> _openConversation(Conversation conv) async {
    setState(() {
      _loading = true;
      _messages.clear();
    });
    _conversationId = conv.id;
    try {
      await _restoreConversation(conv.id);
    } catch (_) {}
    if (!mounted) return;
    setState(() {
      _loading = false;
      _mode = conv.conversationMode;
    });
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
    final image = await _imagePicker.pickImage(
        source: ImageSource.gallery, imageQuality: 88);
    if (image != null) await _addPickedFile(image);
  }

  Future<void> _pickCamera() async {
    final image = await _imagePicker.pickImage(
        source: ImageSource.camera, imageQuality: 88);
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
    setState(() {
      _pendingAttachments.add(attachment);
      attachment.isUploading = true;
    });
    try {
      await _uploadAttachment(attachment); // existing upload service
      if (!mounted) return;
      setState(() {
        attachment.isUploading = false;
      });
      _snack('Attached ${attachment.name}');
    } catch (e) {
      if (!mounted) return;
      setState(() {
        attachment.isUploading = false;
        attachment.error = 'Upload failed';
      });
      _snack('Could not upload ${attachment.name}');
    }
  }

  bool _isImageName(String name) {
    final n = name.toLowerCase();
    return n.endsWith('.png') ||
        n.endsWith('.jpg') ||
        n.endsWith('.jpeg') ||
        n.endsWith('.gif') ||
        n.endsWith('.webp') ||
        n.endsWith('.bmp');
  }

  Future<void> _uploadAttachment(PendingAttachment attachment) =>
      _uploads.upload(attachment);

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

  /// Live voice-only mode: conversation-scoped realtime session with the Qwen
  /// Realtime model (server VAD, continuous dialogue, barge-in).
  ///
  /// Creates/ensures a backend voice session bound to the conversation, opens
  /// the conversation-scoped WebSocket, streams PCM16 mic audio, and feeds
  /// amplitude into the live waveform. Transcript turns are appended to the
  /// MinGPT message list.
  Future<void> _startRealtimeVoice() async {
    final id = _conversationId ?? await _ensureConversation();
    if (id == null) return;
    if (_voiceClient != null) return; // already active

    if (mounted)
      setState(() {
        _voiceConnected = false;
        _voiceError = null;
      });

    try {
      // 1) Create/ensure the backend voice session (REST).
      final session = await _conversations.createVoiceSession(id);
      _debug('voice session created: $session');

      // 2) Open the conversation-scoped WebSocket.
      final client = ConversationVoiceClient(
        config: widget.config,
        storage: widget.storage ?? _NullStorage(),
      );
      _voiceClient = client;

      _voiceMsgSub = client.messages.listen((msg) {
        if (!mounted) return;
        switch (msg.type) {
          case ConversationVoiceMessageType.sessionReady:
            _onVoiceConnected(session: session);
            break;
          case ConversationVoiceMessageType.audioDelta:
            // Audio is played by the audio layer (handled elsewhere / out of
            // scope for this vertical slice); we keep the UI in live-wave mode.
            break;
          case ConversationVoiceMessageType.transcriptEntry:
            _onVoiceTranscript(msg);
            break;
          case ConversationVoiceMessageType.sessionEnded:
            _onVoiceEnded(reason: msg.payload['reason'] as String?);
            break;
          case ConversationVoiceMessageType.error:
            _onVoiceError(msg.errorMessage ?? 'Voice session error');
            break;
          default:
            break;
        }
      });
      _voiceConnSub = client.connectionState.listen((state) {
        if (!mounted) return;
        if (state == ConversationVoiceConnectionState.error) {
          _onVoiceError(client.lastError ?? 'Voice connection failed');
        }
      });

      await client.connect(conversationId: id);

      // 3) Open the mic and stream PCM16 continuously (server VAD segments turns).
      _voiceRecorder = AudioRecorder();
      if (await _voiceRecorder!.hasPermission()) {
        final stream = await _voiceRecorder!.startStream(const RecordConfig(
          encoder: AudioEncoder.pcm16bits,
          sampleRate: 16000,
          numChannels: 1,
          echoCancel: true,
          noiseSuppress: true,
        ));
        _voiceRecorderSub?.cancel();
        _voiceRecorderSub = stream.listen(
          (chunk) => client.sendAudioFrame(Uint8List.fromList(chunk)),
        );
        // live waveform follows voice audio amplitude
        _ampSub?.cancel();
        _ampSub = _voiceRecorder!
            .onAmplitudeChanged(const Duration(milliseconds: 100))
            .listen((amp) {
          final db = amp.current; // dBFS
          final norm = ((db + 45) / 45).clamp(0.0, 1.0); // ~-45dB..0dB -> 0..1
          _onVoiceAmplitude(norm.toDouble());
        });
      }

      // If the socket reports ready before we get here, _onVoiceConnected has
      // already flipped the UI to the live waveform.
      if (!mounted) return;
      if (_voiceClient?.state == ConversationVoiceConnectionState.connected &&
          !_voiceConnected) {
        _onVoiceConnected(session: session);
      }
    } catch (e) {
      _debug('voice start failed: $e');
      if (!mounted) return;
      setState(() => _voiceError = 'Could not start the voice session.');
      // Still flip to waveform so the user can tap to exit/retry.
      _chromeKey.currentState?.onVoiceConnected();
    }
  }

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

  void _onVoiceAmplitude(double value) {
    _chromeKey.currentState?.onVoiceAmplitude(value);
  }

  void _onVoiceConnected({required Map<String, dynamic> session}) {
    if (!mounted) return;
    setState(() {
      _voiceConnected = true;
      _voiceError = null;
    });
    _chromeKey.currentState?.onVoiceConnected();
    _debug('voice connected session=${session['session_id']}');
  }

  void _onVoiceTranscript(ConversationVoiceMessage msg) {
    if (!mounted) return;
    final entry = msg.payload['entry'];
    if (entry == null) return;
    final speaker = (entry['speaker'] as String?) ?? 'assistant';
    final text = (entry['text'] as String?) ?? '';
    if (text.trim().isEmpty) return;
    final role = speaker == 'student' ? 'user' : 'assistant';
    setState(() {
      _messages.add(ChatMessage(
        role: role,
        content: text,
        id: msg.payload['entry_id']?.toString() ?? '',
      ));
    });
    _scrollToBottom();
  }

  void _onVoiceError(String message) {
    if (!mounted) return;
    setState(() => _voiceError = message);
    _snack(message);
  }

  void _onVoiceEnded({String? reason}) {
    if (!mounted) return;
    setState(() {
      _voiceConnected = false;
    });
    _chromeKey.currentState?.onVoiceEnd?.call();
    _debug('voice ended reason=$reason');
  }

  void _onVoiceConnectedAdapter() {
    // Chrome requests the connecting -> live wave transition. The real signal
    // comes from the WS session.ready handler (_onVoiceConnected), but this
    // keeps the chrome callback contract satisfied.
    if (!mounted) return;
    setState(() => _voiceConnected = true);
    _chromeKey.currentState?.onVoiceConnected();
  }

  void _debug(String message) {
    if (kDebugMode) {
      debugPrint('[MinGptChatScreen] $message');
    }
  }

  /// Stop the mic, close the WebSocket, tell the backend to end the session,
  /// and restore the text composer.
  Future<void> _endVoiceSession({bool silent = false}) async {
    _voiceRecorderSub?.cancel();
    _voiceRecorderSub = null;
    _ampSub?.cancel();
    _ampSub = null;
    _voiceMsgSub?.cancel();
    _voiceMsgSub = null;
    _voiceConnSub?.cancel();
    _voiceConnSub = null;

    // Stop the recorder.
    final recorder = _voiceRecorder;
    _voiceRecorder = null;
    if (recorder != null) {
      try {
        if (await recorder.hasPermission()) {
          await recorder.stop();
        }
      } catch (_) {}
      await recorder.dispose();
    }

    // Close the WS (sends session.end via disconnect path is best-effort;
    // also call end() explicitly when not silent).
    final client = _voiceClient;
    _voiceClient = null;
    if (!silent && client != null) {
      try {
        await client.end(reason: 'student');
      } catch (_) {}
    }
    await client?.disconnect();

    if (!mounted) return;
    setState(() {
      _voiceConnected = false;
      _voiceError = null;
    });
  }

  void _snack(String message) {
    if (!mounted) return;
    ScaffoldMessenger.of(context)
        .showSnackBar(SnackBar(content: Text(message)));
  }

  // --------------------------------------------------------------- menu bar
  /// Menu actions (`profile` | `settings` | `logout`, plus `upgrade`):
  /// existing authentication + navigation stay intact.
  Future<void> _handleMenuAction(String action) async {
    final st = widget.storage ?? _NullStorage();
    switch (action) {
      case 'profile':
        if (!mounted) return;
        Navigator.of(context).push(MaterialPageRoute<void>(
            builder: (_) => ProfileScreen(config: widget.config, storage: st)));
        return;
      case 'settings':
        if (!mounted) return;
        Navigator.of(context).push(MaterialPageRoute<void>(
            builder: (_) =>
                SettingsScreen(config: widget.config, storage: st)));
        return;
      case 'upgrade':
        if (!mounted) return;
        await showSubscriptionBottomSheet(context,
            config: widget.config, storage: st);
        return;
      case 'logout':
        final auth = AuthScope.maybeOf(context)?.authService;
        if (auth != null) {
          await auth.signOut();
        } else {
          await st.clearUserScopedData();
        }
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
          ..addAll(items
              .map((c) =>
                  MiniGptChatItem(id: c.id, title: c.title, pinned: c.pinned))
              .toList());
        _recentChats.sort((a, b) => (b.pinned ? 1 : 0) - (a.pinned ? 1 : 0));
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
      key: _chromeKey,
      recentChats: _recentChats,
      hasMessages: _messages.isNotEmpty,
      activeChatId: _conversationId,
      onNewChat: _newChat,
      onSelectChat: _openConversationById,
      onSend: _onChromeSend,
      onVoiceMode: _startRealtimeVoice,
      onVoiceConnected: _onVoiceConnectedAdapter,
      onVoiceAmplitude: _onVoiceAmplitude,
      onVoiceEnd: _endVoiceSession,
      onDictation: startSpeechToText,
      onAttachment: _handleAttachment,
      pendingAttachments: _pendingAttachments,
      onRemoveAttachment: (attachment) {
        setState(() => _pendingAttachments.remove(attachment));
      },
      onMenuAction: _handleMenuAction,
      onRenameChat: _onRenameChat,
      onPinChat: _onPinChat,
      onShareChat: _onShareChat,
      onDeleteChat: _onDeleteChat,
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
        Expanded(
            child: Text(
          _courseTitle != null
              ? '${_courseTitle!} · ${_topicTitle ?? ''}'
              : (_topicTitle ?? ''),
          maxLines: 1,
          overflow: TextOverflow.ellipsis,
          style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 12),
        )),
      ]),
    );
  }

  Widget _messageList() {
    if (_messages.isEmpty) return _emptyState();
    // The chrome header (floating pill row at top: inset + 16, height 46)
    // and composer (floating pill, height 50) overlay this list, so the
    // scroll padding must clear both: the first bubble starts below the
    // header pill, and the last message can scroll fully above the
    // composer instead of hiding underneath it.
    final topInset = MediaQuery.paddingOf(context).top;
    final bottomInset = MediaQuery.paddingOf(context).bottom;
    final keyboardInset = MediaQuery.viewInsetsOf(context).bottom;
    final bottomPadding = keyboardInset > 0
        ? keyboardInset + 12 + 50 + 16
        : bottomInset + 24 + 50 + 16;
    return ListView.builder(
      controller: _scrollController,
      padding: EdgeInsets.fromLTRB(16, topInset + 78, 16, bottomPadding),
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

  Widget _emptyState() {
    return Center(
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 28),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.center,
          children: const <Widget>[
            // empty-state greeting typography
            Text(
              'How can I help you today?',
              textAlign: TextAlign.center,
              style: TextStyle(
                color: Color(0xFF2B3E5C), // Deep Slate Navy
                fontSize: 26,
                fontWeight: FontWeight.bold,
                letterSpacing: -0.02 * 26, // tight -0.02em
                height: 1.2,
              ),
            ),
            SizedBox(height: 8),
            Text(
              'Ask anything — I\u2019ll explain, solve, and write with you.',
              textAlign: TextAlign.center,
              style: TextStyle(
                  color: Color(0xFF72849E), fontSize: 15), // muted steel slate
            ),
          ],
        ),
      ),
    );
  }

  Widget _userBubble(ChatMessage message) {
    return Align(
      alignment: Alignment.centerRight,
      child: Container(
        margin: const EdgeInsets.symmetric(vertical: 6),
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
        constraints:
            BoxConstraints(maxWidth: MediaQuery.sizeOf(context).width * 0.78),
        decoration: BoxDecoration(
          // user bubble: solid Deep Slate Navy + white text
          color: AppColors.primary,
          borderRadius: BorderRadius.circular(AppRadius.lg),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.end,
          children: <Widget>[
            if (message.content.isNotEmpty)
              Text(message.content,
                  style: const TextStyle(
                      color: Colors.white, fontSize: 15, height: 1.4)),
            for (final a in message.attachments)
              Padding(
                  padding: const EdgeInsets.only(top: 4),
                  child: Text('📎 ${a['name'] ?? 'attachment'}',
                      style: const TextStyle(
                          color: Colors.white70, fontSize: 12))),
          ],
        ),
      ),
    );
  }

  Widget _errorView() {
    return Center(
      child: Column(mainAxisSize: MainAxisSize.min, children: <Widget>[
        Text(_error!, style: const TextStyle(color: AppColors.primary)),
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

/// Share popup: centered rounded modal with read-only share link, copy button,
/// and a public/private toggle controlling whether the chat is viewable in a
/// browser without login (copying user + AI messages) or only by users.
class _ChatShareDialog extends StatefulWidget {
  const _ChatShareDialog({
    required this.conversationId,
    required this.title,
    required this.service,
    required this.linkBuilder,
  });

  final String conversationId;
  final String title;
  final ConversationService service;
  final String Function(String token) linkBuilder;

  @override
  State<_ChatShareDialog> createState() => _ChatShareDialogState();
}

class _ChatShareDialogState extends State<_ChatShareDialog> {
  final TextEditingController _link = TextEditingController();
  bool _public = false;
  bool _loading = true;
  bool _updating = false;
  String? _token;

  @override
  void initState() {
    super.initState();
    _refresh();
  }

  @override
  void dispose() {
    _link.dispose();
    super.dispose();
  }

  Future<void> _refresh() async {
    try {
      final conv = await widget.service.getConversation(widget.conversationId);
      if (!mounted) return;
      _public = conv.public;
      _token = conv.shareToken;
    } catch (_) {}
    _syncLink();
    if (mounted) setState(() => _loading = false);
  }

  void _syncLink() {
    _link.text = (_public && _token != null && _token!.isNotEmpty)
        ? widget.linkBuilder(_token!)
        : '';
  }

  Future<void> _setPublic(bool value) async {
    setState(() => _updating = true);
    try {
      final conv = await widget.service
          .updateConversation(widget.conversationId, public: value);
      if (!mounted) return;
      _public = conv.public;
      _token = conv.shareToken;
      _syncLink();
    } catch (_) {
      if (mounted)
        ScaffoldMessenger.of(context).showSnackBar(
            const SnackBar(content: Text('Could not update sharing')));
    } finally {
      if (mounted) setState(() => _updating = false);
    }
  }

  Future<void> _copy() async {
    if (_link.text.trim().isEmpty) return;
    await Clipboard.setData(ClipboardData(text: _link.text.trim()));
    if (!mounted) return;
    ScaffoldMessenger.of(context)
        .showSnackBar(const SnackBar(content: Text('Link copied')));
  }

  @override
  Widget build(BuildContext context) {
    return Dialog(
      backgroundColor: Colors.transparent,
      insetPadding: const EdgeInsets.symmetric(horizontal: 32, vertical: 24),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(20)),
      child: ClipRRect(
        borderRadius: BorderRadius.circular(20),
        child: BackdropFilter(
          filter: ImageFilter.blur(sigmaX: 16, sigmaY: 16),
          child: Container(
            constraints: const BoxConstraints(maxWidth: 460),
            decoration: BoxDecoration(
              color: Colors.white.withValues(alpha: 0.92),
              borderRadius: BorderRadius.circular(20),
              border: Border.all(
                  color: Colors.white.withValues(alpha: 0.85), width: 1),
              boxShadow: <BoxShadow>[
                BoxShadow(
                    color: const Color(0xFF2B3E5C).withValues(alpha: 0.16),
                    blurRadius: 24,
                    offset: const Offset(0, 8))
              ],
            ),
            child: Padding(
              padding: const EdgeInsets.fromLTRB(20, 18, 20, 16),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: <Widget>[
                  Row(children: <Widget>[
                    const Icon(Icons.share_outlined,
                        color: Color(0xFF2B3E5C), size: 20),
                    const SizedBox(width: 8),
                    Expanded(
                        child: Text('Share chat',
                            style: const TextStyle(
                                color: Color(0xFF2B3E5C),
                                fontSize: 17,
                                fontWeight: FontWeight.w600),
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis)),
                    InkWell(
                        onTap: () => Navigator.of(context).pop(),
                        child: const Padding(
                            padding: EdgeInsets.all(4),
                            child: Icon(Icons.close,
                                color: Color(0xFFA3A3A3), size: 18))),
                  ]),
                  const SizedBox(height: 14),
                  // copy link input (read-only) + copy button
                  Container(
                    padding: const EdgeInsets.only(
                        left: 12, right: 6, top: 4, bottom: 4),
                    decoration: BoxDecoration(
                        color: const Color(0x1FFFFFFF),
                        borderRadius: BorderRadius.circular(12),
                        border: Border.all(color: const Color(0x4DFFFFFF))),
                    child: Row(children: <Widget>[
                      Expanded(
                        child: TextField(
                          controller: _link,
                          readOnly: true, // cannot be edited
                          enableInteractiveSelection: true,
                          maxLines: 1,
                          style: const TextStyle(
                              color: Color(0xFF2B3E5C), fontSize: 14),
                          decoration: InputDecoration(
                            hintText: _public
                                ? 'Link'
                                : 'Set to Public to generate a link',
                            hintStyle: const TextStyle(
                                color: Color(0xFF9E9E9E), fontSize: 14),
                            border: InputBorder.none,
                            isDense: true,
                            contentPadding:
                                const EdgeInsets.symmetric(vertical: 10),
                          ),
                        ),
                      ),
                      const SizedBox(width: 6),
                      ElevatedButton.icon(
                        onPressed: _link.text.trim().isEmpty ? null : _copy,
                        icon: const Icon(Icons.copy, size: 16),
                        label: const Text('Copy'),
                        style: ElevatedButton.styleFrom(
                          backgroundColor: Colors.white,
                          foregroundColor: AppColors.primary,
                          disabledBackgroundColor: const Color(0x33FFFFFF),
                          disabledForegroundColor: Color(0x66FFFFFF),
                          elevation: 0,
                          padding: const EdgeInsets.symmetric(
                              horizontal: 12, vertical: 10),
                          shape: RoundedRectangleBorder(
                              borderRadius: BorderRadius.circular(10)),
                        ),
                      ),
                    ]),
                  ),
                  const SizedBox(height: 12),
                  // public / private toggle
                  Container(
                    padding:
                        const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                    decoration: BoxDecoration(
                        color: const Color(0x1FFFFFFF),
                        borderRadius: BorderRadius.circular(12)),
                    child: Row(children: <Widget>[
                      Icon(_public ? Icons.public : Icons.lock_outline,
                          color: Color(0xFF2B3E5C), size: 19),
                      const SizedBox(width: 10),
                      Expanded(
                        child: Column(
                            crossAxisAlignment: CrossAxisAlignment.start,
                            mainAxisSize: MainAxisSize.min,
                            children: <Widget>[
                              Text(_public ? 'Public' : 'Private',
                                  style: const TextStyle(
                                      color: Color(0xFF2B3E5C),
                                      fontSize: 14,
                                      fontWeight: FontWeight.w600)),
                              Text(
                                  _public
                                      ? 'Anyone with the link can view this chat in a browser without logging in.'
                                      : 'Only you (signed-in users) can view this chat.',
                                  style: const TextStyle(
                                      color: Color(0xFFB8C4D6), fontSize: 12)),
                            ]),
                      ),
                      if (_loading || _updating)
                        const SizedBox(
                            width: 20,
                            height: 20,
                            child: CircularProgressIndicator(
                                strokeWidth: 2, color: Color(0xFF2B3E5C)))
                      else
                        Switch(
                            value: _public,
                            onChanged: _setPublic,
                            activeColor: Colors.white,
                            activeTrackColor: const Color(0xFF5A7196)),
                    ]),
                  ),
                ],
              ), // Column
            ), // Padding
          ), // Container
        ), // BackdropFilter
      ), // ClipRRect
    ); // Dialog
  }
}
