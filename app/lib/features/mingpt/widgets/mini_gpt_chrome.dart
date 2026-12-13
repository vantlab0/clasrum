import 'dart:io';
import 'dart:ui';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';

import '../../../core/theme.dart';
import '../../../core/widgets/translucent_popup.dart';
import '../mini_gpt_input_bar.dart' show PendingAttachment;

// MiniGPT theme: Ice White canvas + Deep Slate Navy + steel blue-grey.
const _iceWhite = Color(0xFFF4F6F9); // #F4F6F9
const _navy = Color(0xFF2B3E5C); // #2B3E5C Deep Slate Navy
const _kNavy = _navy;
const _steel = Color(0xFF72849E); // #72849E steel blue-grey

const _bg = _iceWhite;
const _surface = Color(0xCCFFFFFF); // frosted white
const _border = Color(0x142B3E5C); // rgba(43,62,92,0.08)
const _blue = _navy; // navy accent
const _white = Colors.white;

// bottom floating input capsule
const _kComposer = Color(0xF0F4F6F9); // rgba(244,246,249,0.94)

// empty-state vertical gradient stops
const _kGradientColors = <Color>[_iceWhite, _iceWhite, _steel, _navy];
const _kGradientStops = <double>[0.0, 0.58, 0.82, 1.0];

class MiniGptChatItem {
  final String id;
  final String title;
  final bool pinned;

  const MiniGptChatItem({
    required this.id,
    required this.title,
    this.pinned = false,
  });
}

class MiniGptChrome extends StatefulWidget {
  final Widget child;
  final List<MiniGptChatItem> recentChats;
  final String? activeChatId;

  final VoidCallback onNewChat;
  final ValueChanged<String> onSelectChat;
  final ValueChanged<String> onSend;
  final VoidCallback onVoiceMode;
  final VoidCallback onDictation;
  final ValueChanged<String> onAttachment;
  final ValueChanged<String> onMenuAction;

  /// called when realtime voice is successfully connected
  final VoidCallback? onVoiceConnected;

  /// reports live voice amplitude (0..1) so the waveform follows voice audio
  final void Function(double)? onVoiceAmplitude;

  /// called when the live voice session ends (user tapped waveform or error).
  final VoidCallback? onVoiceEnd;

  // per-chat actions (three-dot menu)
  final ValueChanged<String>? onRenameChat;
  final ValueChanged<String>? onPinChat;
  final ValueChanged<String>? onShareChat;
  final ValueChanged<String>? onDeleteChat;

  /// Whether any chat/message exists; switches conditional background.
  final bool hasMessages;

  /// Attachments queued in the parent, previewed as pills above the
  /// composer until the next send consumes them.
  final List<PendingAttachment> pendingAttachments;

  /// Removes one queued attachment from the preview strip.
  final ValueChanged<PendingAttachment>? onRemoveAttachment;

  const MiniGptChrome({
    super.key,
    required this.child,
    required this.recentChats,
    this.hasMessages = false,
    this.pendingAttachments = const <PendingAttachment>[],
    this.onRemoveAttachment,
    this.activeChatId,
    required this.onNewChat,
    required this.onSelectChat,
    required this.onSend,
    required this.onVoiceMode,
    required this.onDictation,
    required this.onAttachment,
    required this.onMenuAction,
    this.onVoiceConnected,
    this.onVoiceAmplitude,
    this.onVoiceEnd,
    this.onRenameChat,
    this.onPinChat,
    this.onShareChat,
    this.onDeleteChat,
  });

  @override
  State<MiniGptChrome> createState() => MiniGptChromeState();
}

class MiniGptChromeState extends State<MiniGptChrome> {
  final _controller = TextEditingController();
  final _focusNode = FocusNode();

  bool _sidebarOpen = false;
  bool _voiceActive = false;
  // voice mode transitions through a 'connecting' phase then live wave
  bool _voiceConnecting = false;
  double _voiceAmplitude = 0.0;

  /// Anchors the attachment popup to the `+` (plus) composer button.
  final GlobalKey _attachKey = GlobalKey();

  bool get _hasText => _controller.text.trim().isNotEmpty;

  @override
  void dispose() {
    _controller.dispose();
    _focusNode.dispose();
    super.dispose();
  }

  void _newChat() {
    _controller.clear();
    _focusNode.unfocus();
    setState(() => _sidebarOpen = false);
    widget.onNewChat();
  }

  void _send() {
    final message = _controller.text.trim();
    if (message.isEmpty) {
      // Empty-state blue waveform button starts live voice mode.
      _enterVoice();
      return;
    }

    widget.onSend(message);
    _controller.clear();
    setState(() {});
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: _iceWhite,
      resizeToAvoidBottomInset: true,
      body: Stack(
        children: [
          // conditional background: empty-state gradient -> solid Ice White
          Positioned.fill(
            child: AnimatedSwitcher(
              duration: const Duration(milliseconds: 320),
              switchInCurve: Curves.easeInOut,
              switchOutCurve: Curves.easeInOut,
              child: AnimatedContainer(
                key: ValueKey<bool>(widget.hasMessages),
                duration: const Duration(milliseconds: 320),
                curve: Curves.easeInOut,
                decoration: BoxDecoration(
                  color: widget.hasMessages ? _iceWhite : null,
                  gradient: widget.hasMessages
                      ? null
                      : const LinearGradient(
                          begin: Alignment.topCenter,
                          end: Alignment.bottomCenter,
                          colors: _kGradientColors,
                          stops: _kGradientStops,
                        ),
                ),
              ),
            ),
          ),
          Positioned.fill(child: widget.child),

          // Floating header
          Positioned(
            top: MediaQuery.paddingOf(context).top + 16,
            left: 16,
            right: 16,
            child: _header(),
          ),

          // Bottom composer
          Positioned(
            left: 16,
            right: 16,
            bottom: MediaQuery.viewInsetsOf(context).bottom > 0
                ? 12
                : MediaQuery.paddingOf(context).bottom + 24,
            child: _composer(),
          ),

          // Sidebar backdrop
          if (_sidebarOpen)
            Positioned.fill(
              child: GestureDetector(
                onTap: () => setState(() => _sidebarOpen = false),
                child: BackdropFilter(
                  filter: ImageFilter.blur(sigmaX: 3, sigmaY: 3),
                  child: Container(
                    color: Colors.black.withValues(alpha: 0.60),
                  ),
                ),
              ),
            ),

          // Sidebar drawer
          AnimatedPositioned(
            duration: const Duration(milliseconds: 300),
            curve: Curves.easeOut,
            top: 0,
            bottom: 0,
            left: _sidebarOpen ? 0 : -300,
            width: 280,
            child: _sidebar(),
          ),
        ],
      ),
    );
  }

  Widget _header() {
    return Row(
      mainAxisAlignment: MainAxisAlignment.spaceBetween,
      children: [
        _glassButton(
          size: 46,
          child: const CustomPaint(
            size: Size(20, 20),
            painter: _MenuPainter(),
          ),
          onTap: () {
            _focusNode.unfocus();
            setState(() => _sidebarOpen = true);
          },
        ),
        ClipRRect(
          borderRadius: BorderRadius.circular(40),
          child: BackdropFilter(
            filter: ImageFilter.blur(sigmaX: 12, sigmaY: 12),
            child: Container(
              height: 46,
              padding: const EdgeInsets.symmetric(horizontal: 6),
              decoration: BoxDecoration(
                color: _surface,
                border: Border.all(color: _border, width: 1),
                borderRadius: BorderRadius.circular(40),
                boxShadow: <BoxShadow>[
                  BoxShadow(
                      color: _navy.withValues(alpha: 0.06),
                      blurRadius: 12,
                      offset: const Offset(0, 4)),
                ],
              ),
              child: Row(
                children: [
                  _pillAction(
                    child: const CustomPaint(
                      size: Size(19, 19),
                      painter: _NewChatPainter(),
                    ),
                    onTap: _newChat,
                  ),

                  // translucent popup modal menu (rounded, soft animation)
                  Tooltip(
                    message: 'More options',
                    child: GestureDetector(
                      behavior: HitTestBehavior.opaque,
                      onTap: () async {
                        final value = await showTranslucentMenu<String>(
                          context: context,
                          title: 'More options',
                          items: const [
                            TranslucentMenuItem(
                                label: 'Profile',
                                icon: Icons.person_outline,
                                value: 'profile'),
                            TranslucentMenuItem(
                                label: 'Settings',
                                icon: Icons.settings_outlined,
                                value: 'settings'),
                            TranslucentMenuItem(
                                label: 'Logout',
                                icon: Icons.logout,
                                value: 'logout',
                                destructive: true),
                          ],
                        );
                        if (value != null) widget.onMenuAction(value);
                      },
                      child: const Padding(
                        padding: EdgeInsets.all(7),
                        child: Icon(Icons.more_vert, color: _navy, size: 21),
                      ),
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ],
    );
  }

  Widget _composer() {
    final pill = AnimatedContainer(
      duration: const Duration(milliseconds: 300),
      curve: Curves.easeOut,
      // static (unfocused) width reduced ~15px; expands on click to original size
      width: _focusNode.hasFocus ? 540 : 425,
      constraints: const BoxConstraints(maxWidth: 540),
      height: 50,
      child: ClipRRect(
        borderRadius: BorderRadius.circular(40),
        child: BackdropFilter(
          filter: ImageFilter.blur(sigmaX: 16, sigmaY: 16),
          child: AnimatedContainer(
            duration: const Duration(milliseconds: 180),
            decoration: BoxDecoration(
              // bright frosted Ice White pill
              color: _kComposer,
              borderRadius: BorderRadius.circular(40),
              // inner highlight border
              border: Border.all(color: const Color(0xD9FFFFFF), width: 1),
              // elevated shadow
              boxShadow: <BoxShadow>[
                BoxShadow(
                    color: _navy.withValues(alpha: 0.16),
                    blurRadius: 24,
                    offset: const Offset(0, 8)),
              ],
            ),
            // live-wave transition (voice-only) keeps same capsule size
            child: _voiceActive
                ? _LiveWaveform(
                    connecting: _voiceConnecting,
                    amplitude: _voiceAmplitude,
                    onTap: _exitVoice)
                : Row(
                    children: [
                      const SizedBox(width: 4),
                      _composerButton(
                        key: _attachKey,
                        child: const Icon(
                          Icons.add,
                          color: _navy,
                          size: 23,
                        ),
                        onTap: _showAttachments,
                      ),
                      Expanded(
                        child: TextField(
                          controller: _controller,
                          focusNode: _focusNode,
                          style: const TextStyle(
                            color: _navy,
                            fontSize: 15.5,
                            fontWeight: FontWeight.w400,
                            letterSpacing: -0.15,
                          ),
                          cursorColor: _blue,
                          textInputAction: TextInputAction.send,
                          onChanged: (_) => setState(() {}),
                          onSubmitted: (_) => _send(),
                          decoration: const InputDecoration(
                            hintText: 'Reply to MiniGpt',
                            hintStyle: TextStyle(
                              color: Color(0xFF72849E),
                              fontSize: 15.5,
                            ),
                            border: InputBorder.none,
                            enabledBorder: InputBorder.none,
                            focusedBorder: InputBorder.none,
                            disabledBorder: InputBorder.none,
                            // No secondary background / highlight inside typing area
                            filled: false,
                            fillColor: Colors.transparent,
                            contentPadding: EdgeInsets.symmetric(horizontal: 8),
                            isCollapsed: true,
                          ),
                        ),
                      ),
                      _composerButton(
                        child: const Icon(
                          Icons.mic_none,
                          color: _navy,
                          size: 21,
                        ),
                        onTap: _enterVoice,
                      ),
                      const SizedBox(width: 2),
                      GestureDetector(
                        onTap: _send,
                        child: Container(
                          width: 38,
                          height: 38,
                          decoration: BoxDecoration(
                            color: _blue,
                            borderRadius: BorderRadius.circular(40),
                          ),
                          alignment: Alignment.center,
                          child: CustomPaint(
                            size: const Size(20, 20),
                            painter:
                                _hasText ? _SendPainter() : _WaveformPainter(),
                          ),
                        ),
                      ),
                      const SizedBox(width: 5),
                    ],
                  ),
          ),
        ),
      ),
    );

    return Center(
      child: ConstrainedBox(
        constraints: const BoxConstraints(maxWidth: 540),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: <Widget>[
            if (widget.pendingAttachments.isNotEmpty) ...<Widget>[
              _attachmentPreviewStrip(),
              const SizedBox(height: 10),
            ],
            Center(child: pill),
          ],
        ),
      ),
    );
  }

  /// Pill previews for queued attachments, sitting directly above the
  /// composer pill. Images show a real clipped thumbnail; uploads in
  /// flight and failures are labelled instead of hiding state.
  Widget _attachmentPreviewStrip() {
    return SizedBox(
      height: 54,
      child: ListView.separated(
        scrollDirection: Axis.horizontal,
        itemCount: widget.pendingAttachments.length,
        separatorBuilder: (_, __) => const SizedBox(width: 8),
        itemBuilder: (context, index) =>
            _attachmentPill(widget.pendingAttachments[index]),
      ),
    );
  }

  Widget _attachmentPill(PendingAttachment attachment) {
    final hasError = attachment.error != null;
    return Container(
      constraints: const BoxConstraints(maxWidth: 230),
      padding: const EdgeInsets.fromLTRB(6, 6, 4, 6),
      decoration: BoxDecoration(
        color: _kComposer,
        borderRadius: BorderRadius.circular(999),
        border: Border.all(
          color: hasError ? const Color(0xFFE5484D) : const Color(0x242B3E5C),
        ),
        boxShadow: <BoxShadow>[
          BoxShadow(
            color: _navy.withValues(alpha: 0.08),
            blurRadius: 12,
            offset: const Offset(0, 4),
          ),
        ],
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          _attachmentThumb(attachment),
          const SizedBox(width: 9),
          Flexible(
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Text(
                  attachment.name,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(
                    color: _navy,
                    fontSize: 12.5,
                    fontWeight: FontWeight.w500,
                  ),
                ),
                Text(
                  attachment.error ??
                      (attachment.isUploading ? 'Uploading…' : 'Ready to send'),
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: TextStyle(
                    color: hasError ? const Color(0xFFE5484D) : _steel,
                    fontSize: 10.5,
                  ),
                ),
              ],
            ),
          ),
          if (attachment.isUploading)
            const Padding(
              padding: EdgeInsets.symmetric(horizontal: 6),
              child: SizedBox(
                width: 14,
                height: 14,
                child: CircularProgressIndicator(strokeWidth: 2, color: _navy),
              ),
            ),
          GestureDetector(
            onTap: () => widget.onRemoveAttachment?.call(attachment),
            behavior: HitTestBehavior.opaque,
            child: const Padding(
              padding: EdgeInsets.all(7),
              child: Icon(Icons.close, size: 16, color: _steel),
            ),
          ),
        ],
      ),
    );
  }

  Widget _attachmentThumb(PendingAttachment attachment) {
    final fallback = Icon(
      attachment.isImage
          ? Icons.image_outlined
          : Icons.insert_drive_file_outlined,
      size: 18,
      color: _navy,
    );
    Widget child = fallback;
    if (attachment.isImage) {
      if (attachment.bytes != null && attachment.bytes!.isNotEmpty) {
        child = Image.memory(
          attachment.bytes!,
          width: 36,
          height: 36,
          fit: BoxFit.cover,
          errorBuilder: (_, __, ___) => fallback,
        );
      } else if (!kIsWeb && attachment.localPath.isNotEmpty) {
        child = Image.file(
          File(attachment.localPath),
          width: 36,
          height: 36,
          fit: BoxFit.cover,
          errorBuilder: (_, __, ___) => fallback,
        );
      }
    }
    return ClipOval(
      child: Container(
        width: 36,
        height: 36,
        color: _navy.withValues(alpha: 0.08),
        alignment: Alignment.center,
        child: child,
      ),
    );
  }

  void _enterVoice() {
    setState(() {
      _voiceActive = true;
      _voiceConnecting = true;
    });
    widget.onVoiceMode();
  }

  void _exitVoice() {
    setState(() {
      _voiceActive = false;
      _voiceConnecting = false;
    });
    widget.onVoiceEnd?.call();
  }

  /// Called by parent when realtime voice successfully connects.
  void onVoiceConnected() {
    if (mounted) setState(() => _voiceConnecting = false);
  }

  /// Called by parent with live voice amplitude (0..1).
  void onVoiceAmplitude(double value) {
    if (mounted) setState(() => _voiceAmplitude = value.clamp(0.0, 1.0));
  }

  /// Called by parent when the live voice session ends; restores the composer.
  void onVoiceEnd() {
    if (mounted)
      setState(() {
        _voiceActive = false;
        _voiceConnecting = false;
      });
  }

  Future<void> _showChatActions(
      BuildContext context, MiniGptChatItem chat) async {
    await showDialog<void>(
      context: context,
      builder: (ctx) => _ChatActionsSheet(
        chat: chat,
        onRename: () {
          Navigator.of(ctx).pop();
          _showRenameDialog(context, chat);
        },
        onPin: () {
          Navigator.of(ctx).pop();
          widget.onPinChat?.call(chat.id);
        },
        onShare: () {
          Navigator.of(ctx).pop();
          widget.onShareChat?.call(chat.id);
        },
        onDelete: () {
          Navigator.of(ctx).pop();
          widget.onDeleteChat?.call(chat.id);
        },
      ),
    );
  }

  Future<void> _showRenameDialog(
      BuildContext context, MiniGptChatItem chat) async {
    final controller = TextEditingController(text: chat.title);
    await showDialog<void>(
      context: context,
      builder: (ctx) => AlertDialog(
        backgroundColor: AppColors.primary,
        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(18)),
        title: const Text('Rename chat',
            style: TextStyle(
                color: Colors.white,
                fontSize: 16,
                fontWeight: FontWeight.w600)),
        content: TextField(
          controller: controller,
          autofocus: true,
          style: const TextStyle(color: Colors.white),
          cursorColor: Colors.white,
          decoration: InputDecoration(
            hintText: 'Chat title',
            hintStyle: const TextStyle(color: Color(0xFF9E9E9E)),
            enabledBorder: const UnderlineInputBorder(
                borderSide: BorderSide(color: Color(0x4DFFFFFF))),
            focusedBorder: const UnderlineInputBorder(
                borderSide: BorderSide(color: Colors.white)),
          ),
          onSubmitted: (_) {
            final v = controller.text.trim();
            if (v.isNotEmpty) widget.onRenameChat?.call(chat.id + '\u0000' + v);
            Navigator.of(ctx).pop();
          },
        ),
        actions: <Widget>[
          TextButton(
              onPressed: () => Navigator.of(ctx).pop(),
              child: const Text('Cancel',
                  style: TextStyle(color: Color(0xFFA3A3A3)))),
          TextButton(
            onPressed: () {
              final v = controller.text.trim();
              if (v.isNotEmpty)
                widget.onRenameChat?.call(chat.id + '\u0000' + v);
              Navigator.of(ctx).pop();
            },
            child: const Text('Save',
                style: TextStyle(
                    color: Colors.white, fontWeight: FontWeight.w600)),
          ),
        ],
      ),
    );
    controller.dispose();
  }

  Widget _sidebar() {
    return Material(
      // match app UI: Ice White canvas + navy, hairline border
      color: _bg,
      child: SafeArea(
        child: Padding(
          padding: const EdgeInsets.all(16),
          child: Column(
            children: [
              Row(
                children: [
                  // Back button: close sidebar and return to home screen.
                  IconButton(
                    tooltip: 'Back to home',
                    padding: EdgeInsets.zero,
                    constraints: const BoxConstraints(),
                    onPressed: () {
                      setState(() => _sidebarOpen = false);
                      final navigator = Navigator.of(context);
                      navigator.popUntil((route) => route.isFirst);
                    },
                    icon: const Icon(
                      Icons.arrow_back,
                      color: _navy,
                    ),
                  ),
                  const SizedBox(width: 2),
                  Container(
                    width: 28,
                    height: 28,
                    alignment: Alignment.center,
                    decoration: const BoxDecoration(
                      color: _blue,
                      shape: BoxShape.circle,
                    ),
                    child: const Text(
                      'M',
                      style: TextStyle(
                        color: _navy,
                        fontWeight: FontWeight.w600,
                        fontSize: 14,
                      ),
                    ),
                  ),
                  const SizedBox(width: 8),
                  const Text(
                    'MiniGpt',
                    style: TextStyle(
                      color: _navy,
                      fontSize: 16,
                      fontWeight: FontWeight.w500,
                    ),
                  ),
                  const Spacer(),
                  IconButton(
                    onPressed: () => setState(() => _sidebarOpen = false),
                    icon: const Icon(
                      Icons.close,
                      color: Color(0xFFA1A1AA),
                    ),
                  ),
                ],
              ),
              const SizedBox(height: 16),
              SizedBox(
                width: double.infinity,
                child: OutlinedButton.icon(
                  onPressed: _newChat,
                  icon: const Icon(Icons.edit_outlined, size: 18),
                  label: const Text('New chat'),
                  style: OutlinedButton.styleFrom(
                    foregroundColor: _navy,
                    backgroundColor: Colors.white,
                    side: const BorderSide(color: Color(0x142B3E5C)),
                    padding: const EdgeInsets.symmetric(
                      horizontal: 12,
                      vertical: 13,
                    ),
                    alignment: Alignment.centerLeft,
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(12),
                    ),
                  ),
                ),
              ),
              const SizedBox(height: 24),
              const Align(
                alignment: Alignment.centerLeft,
                child: Padding(
                  padding: EdgeInsets.only(left: 8, bottom: 8),
                  child: Text(
                    'RECENT',
                    style: TextStyle(
                      color: Color(0xFF737373),
                      fontSize: 11,
                      fontWeight: FontWeight.w500,
                      letterSpacing: 1,
                    ),
                  ),
                ),
              ),
              Expanded(
                child: ListView.builder(
                  itemCount: widget.recentChats.length,
                  itemBuilder: (context, index) {
                    final chat = widget.recentChats[index];
                    final active = chat.id == widget.activeChatId;

                    return Padding(
                      padding: const EdgeInsets.only(bottom: 4),
                      child: InkWell(
                        borderRadius: BorderRadius.circular(12),
                        onTap: () {
                          setState(() => _sidebarOpen = false);
                          widget.onSelectChat(chat.id);
                        },
                        child: Container(
                          padding: const EdgeInsets.only(
                            left: 12,
                            top: 8,
                            bottom: 8,
                            right: 4,
                          ),
                          decoration: BoxDecoration(
                            color: active
                                ? const Color(0xFF242424)
                                : Colors.transparent,
                            borderRadius: BorderRadius.circular(12),
                          ),
                          child: Row(
                            children: <Widget>[
                              if (chat.pinned) ...[
                                const Icon(Icons.push_pin,
                                    size: 12, color: _navy),
                                const SizedBox(width: 4),
                              ],
                              Expanded(
                                child: Text(
                                  chat.title,
                                  maxLines: 1,
                                  overflow: TextOverflow.ellipsis,
                                  style: TextStyle(
                                    color: active
                                        ? const Color(0xFFE5E5E5)
                                        : const Color(0xFFA3A3A3),
                                    fontSize: 13,
                                  ),
                                ),
                              ),
                              // three-dot menu
                              SizedBox(
                                width: 32,
                                height: 32,
                                child: InkWell(
                                  borderRadius: BorderRadius.circular(16),
                                  onTap: () => _showChatActions(context, chat),
                                  child: const Icon(
                                    Icons.more_vert,
                                    size: 18,
                                    color: Color(0xFFA3A3A3),
                                  ),
                                ),
                              ),
                            ],
                          ),
                        ),
                      ),
                    );
                  },
                ),
              ),
              const Divider(color: Color(0x142B3E5C)),
              Row(
                children: [
                  Container(
                    width: 32,
                    height: 32,
                    alignment: Alignment.center,
                    decoration: BoxDecoration(
                      color: Colors.white,
                      border: Border.all(color: _border),
                      shape: BoxShape.circle,
                    ),
                    child: const Text(
                      'U',
                      style: TextStyle(color: _navy, fontSize: 12),
                    ),
                  ),
                  const SizedBox(width: 10),
                  const Expanded(
                    child: Text(
                      'User',
                      style: TextStyle(
                        color: Color(0xFFD4D4D4),
                        fontSize: 13,
                        fontWeight: FontWeight.w500,
                      ),
                    ),
                  ),
                  const Text(
                    'MiniGpt',
                    style: TextStyle(
                      color: Color(0xFF737373),
                      fontSize: 11,
                    ),
                  ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _glassButton({
    required double size,
    required Widget child,
    required VoidCallback onTap,
  }) {
    return GestureDetector(
      onTap: onTap,
      child: ClipOval(
        child: BackdropFilter(
          filter: ImageFilter.blur(sigmaX: 12, sigmaY: 12),
          child: Container(
            width: size,
            height: size,
            alignment: Alignment.center,
            decoration: BoxDecoration(
              color: _surface,
              shape: BoxShape.circle,
              border: Border.all(color: _border, width: 1),
              boxShadow: <BoxShadow>[
                BoxShadow(
                    color: _navy.withValues(alpha: 0.06),
                    blurRadius: 12,
                    offset: const Offset(0, 4)),
              ],
            ),
            child: child,
          ),
        ),
      ),
    );
  }

  Widget _pillAction({
    required Widget child,
    required VoidCallback onTap,
  }) {
    return GestureDetector(
      onTap: onTap,
      child: SizedBox(
        width: 36,
        height: 36,
        child: Center(child: child),
      ),
    );
  }

  Widget _composerButton({
    Key? key,
    required Widget child,
    required VoidCallback onTap,
  }) {
    return GestureDetector(
      key: key,
      onTap: onTap,
      child: SizedBox(
        width: 36,
        height: 36,
        child: Center(child: child),
      ),
    );
  }

  void _showAttachments() {
    // Anchor popup to the `+` (plus) button; soft popout on open.
    final RenderBox? box =
        _attachKey.currentContext?.findRenderObject() as RenderBox?;
    final screenHeight = MediaQuery.sizeOf(context).height;
    final Offset topLeft =
        box != null ? box.localToGlobal(Offset.zero) : const Offset(16, 600);

    final double left = topLeft.dx.clamp(8.0, double.infinity);
    final double bottom =
        (screenHeight - topLeft.dy + 10).clamp(8.0, double.infinity);

    showGeneralDialog<String>(
      context: context,
      barrierDismissible: true,
      barrierLabel: 'Dismiss',
      barrierColor: Colors.transparent,
      transitionDuration: const Duration(milliseconds: 240),
      transitionBuilder: (ctx, animation, secondaryAnimation, child) {
        final curved = CurvedAnimation(
          parent: animation,
          curve: Curves.easeOutBack,
          reverseCurve: Curves.easeInCubic,
        );
        // soft popout: gentle scale-up + fade-in from the `+` button
        return FadeTransition(
          opacity: curved,
          child: ScaleTransition(
            scale: Tween<double>(begin: 0.86, end: 1.0).animate(curved),
            alignment: Alignment.bottomLeft,
            child: child,
          ),
        );
      },
      pageBuilder: (ctx, animation, secondaryAnimation) {
        return Stack(
          children: [
            // tap-outside dismiss
            Positioned.fill(
              child: GestureDetector(
                behavior: HitTestBehavior.opaque,
                onTap: () => Navigator.of(ctx).pop(),
                child: const SizedBox.expand(),
              ),
            ),
            Positioned(
              left: left,
              bottom: bottom,
              child: _AttachmentPopup(
                onSelected: (value) => Navigator.of(ctx).pop(value),
              ),
            ),
          ],
        );
      },
    ).then((value) {
      if (value != null) widget.onAttachment(value);
    });
  }
}

class _AttachmentPopup extends StatelessWidget {
  const _AttachmentPopup({required this.onSelected});

  final ValueChanged<String> onSelected;

  @override
  Widget build(BuildContext context) {
    return Container(
      width: 260,
      padding: const EdgeInsets.symmetric(vertical: 10, horizontal: 8),
      decoration: BoxDecoration(
        color: const Color(0xFF262626),
        borderRadius: BorderRadius.circular(20),
        border: Border.all(color: _border),
        boxShadow: const [
          BoxShadow(
            color: Colors.black87,
            blurRadius: 30,
            offset: Offset(0, 10),
          ),
        ],
      ),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: [
          _AttachmentRow(
            icon: Icons.photo_library_outlined,
            label: 'Gallery',
            value: 'gallery',
            onSelected: onSelected,
          ),
          _AttachmentRow(
            icon: Icons.photo_camera_outlined,
            label: 'Camera',
            value: 'camera',
            onSelected: onSelected,
          ),
          _AttachmentRow(
            icon: Icons.upload_file_outlined,
            label: 'Upload file',
            value: 'file',
            onSelected: onSelected,
          ),
        ],
      ),
    );
  }
}

class _AttachmentRow extends StatelessWidget {
  const _AttachmentRow({
    required this.icon,
    required this.label,
    required this.value,
    required this.onSelected,
  });

  final IconData icon;
  final String label;
  final String value;
  final ValueChanged<String> onSelected;

  @override
  Widget build(BuildContext context) {
    return Material(
      color: Colors.transparent,
      child: InkWell(
        borderRadius: BorderRadius.circular(14),
        onTap: () => onSelected(value),
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
          child: Row(
            children: [
              Icon(icon, size: 26, color: _white),
              const SizedBox(width: 14),
              Expanded(
                child: Text(
                  label,
                  style: const TextStyle(
                    color: _white,
                    fontSize: 16,
                    fontWeight: FontWeight.w500,
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _MenuPainter extends CustomPainter {
  const _MenuPainter();

  @override
  void paint(Canvas canvas, Size size) {
    final p = Paint()
      ..color = _kNavy
      ..strokeWidth = 2.3
      ..strokeCap = StrokeCap.round;

    canvas.drawLine(
      const Offset(2, 6.5),
      Offset(size.width - 2, 6.5),
      p,
    );
    canvas.drawLine(
      const Offset(2, 13.5),
      Offset(size.width * .68, 13.5),
      p,
    );
  }

  @override
  bool shouldRepaint(covariant CustomPainter oldDelegate) => false;
}

class _NewChatPainter extends CustomPainter {
  const _NewChatPainter();

  @override
  void paint(Canvas canvas, Size size) {
    final p = Paint()
      ..color = _kNavy
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1.8
      ..strokeCap = StrokeCap.round
      ..strokeJoin = StrokeJoin.round;

    final path = Path()
      ..moveTo(11, 3)
      ..lineTo(5, 3)
      ..quadraticBezierTo(3, 3, 3, 5)
      ..lineTo(3, 17)
      ..quadraticBezierTo(3, 19, 5, 19)
      ..lineTo(17, 19)
      ..quadraticBezierTo(19, 19, 19, 17)
      ..lineTo(19, 12);

    canvas.drawPath(path, p);

    final pen = Path()
      ..moveTo(11, 15)
      ..lineTo(15, 14)
      ..lineTo(21, 7)
      ..quadraticBezierTo(23, 5, 21, 3)
      ..quadraticBezierTo(19, 1, 17, 3)
      ..lineTo(10, 11)
      ..close();

    canvas.drawPath(pen, p);
  }

  @override
  bool shouldRepaint(covariant CustomPainter oldDelegate) => false;
}

class _WaveformPainter extends CustomPainter {
  @override
  void paint(Canvas canvas, Size size) {
    final p = Paint()
      ..color = Colors.white
      ..strokeWidth = 2.3
      ..strokeCap = StrokeCap.round;

    const bars = [
      [6.0, 10.5, 13.5],
      [9.0, 7.0, 17.0],
      [12.0, 5.0, 19.0],
      [15.0, 8.5, 15.5],
      [18.0, 11.0, 13.0],
    ];

    for (final bar in bars) {
      canvas.drawLine(
        Offset(bar[0], bar[1]),
        Offset(bar[0], bar[2]),
        p,
      );
    }
  }

  @override
  bool shouldRepaint(covariant CustomPainter oldDelegate) => false;
}

class _SendPainter extends CustomPainter {
  @override
  void paint(Canvas canvas, Size size) {
    final p = Paint()
      ..color = Colors.white
      ..strokeWidth = 2.5
      ..strokeCap = StrokeCap.round
      ..strokeJoin = StrokeJoin.round
      ..style = PaintingStyle.stroke;

    final path = Path()
      ..moveTo(10, 18)
      ..lineTo(10, 5)
      ..moveTo(4, 11)
      ..lineTo(10, 5)
      ..lineTo(16, 11);

    canvas.drawPath(path, p);
  }

  @override
  bool shouldRepaint(covariant CustomPainter oldDelegate) => false;
}

class _ChatActionsSheet extends StatelessWidget {
  const _ChatActionsSheet({
    required this.chat,
    required this.onRename,
    required this.onPin,
    required this.onShare,
    required this.onDelete,
  });

  final MiniGptChatItem chat;
  final VoidCallback onRename;
  final VoidCallback onPin;
  final VoidCallback onShare;
  final VoidCallback onDelete;

  @override
  Widget build(BuildContext context) {
    return Dialog(
      backgroundColor: Colors.transparent,
      insetPadding: const EdgeInsets.symmetric(horizontal: 48, vertical: 24),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(18)),
      child: ClipRRect(
        borderRadius: BorderRadius.circular(18),
        child: BackdropFilter(
          filter: ImageFilter.blur(sigmaX: 16, sigmaY: 16),
          child: Container(
            constraints: const BoxConstraints(maxWidth: 320),
            decoration: BoxDecoration(
              color: Colors.white.withValues(alpha: 0.92),
              borderRadius: BorderRadius.circular(18),
              border: Border.all(
                  color: Colors.white.withValues(alpha: 0.85), width: 1),
              boxShadow: <BoxShadow>[
                BoxShadow(
                    color: const Color(0xFF2B3E5C).withValues(alpha: 0.16),
                    blurRadius: 24,
                    offset: const Offset(0, 8))
              ],
            ),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: <Widget>[
                Padding(
                  padding: const EdgeInsets.fromLTRB(18, 16, 18, 10),
                  child: Text(
                    chat.title,
                    maxLines: 1,
                    overflow: TextOverflow.ellipsis,
                    style: const TextStyle(
                        color: Color(0xFF2B3E5C),
                        fontSize: 14,
                        fontWeight: FontWeight.w600),
                  ),
                ),
                const Divider(color: Color(0x142B3E5C), height: 1),
                _action(
                    icon: Icons.edit_outlined,
                    label: 'Rename',
                    onTap: onRename),
                _action(
                    icon:
                        chat.pinned ? Icons.push_pin : Icons.push_pin_outlined,
                    label: chat.pinned ? 'Unpin chat' : 'Pin chat',
                    onTap: onPin),
                _action(
                    icon: Icons.share_outlined,
                    label: 'Share chat',
                    onTap: onShare),
                _action(
                    icon: Icons.delete_outline,
                    label: 'Delete chat',
                    onTap: onDelete,
                    destructive: true),
                const SizedBox(height: 8),
              ],
            ),
          ),
        ),
      ),
    );
  }

  Widget _action(
      {required IconData icon,
      required String label,
      required VoidCallback onTap,
      bool destructive = false}) {
    final color = destructive ? Colors.redAccent : const Color(0xFF2B3E5C);
    return Material(
      color: Colors.transparent,
      child: InkWell(
        onTap: onTap,
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 13),
          child: Row(
            children: <Widget>[
              Icon(icon, size: 19, color: color),
              const SizedBox(width: 12),
              Text(label,
                  style: TextStyle(
                      color: color, fontSize: 15, fontWeight: FontWeight.w500)),
            ],
          ),
        ),
      ),
    );
  }
}

/// Full-size live waveform shown when voice mode is active (voice-only).
class _LiveWaveform extends StatefulWidget {
  const _LiveWaveform(
      {this.onTap, this.connecting = false, this.amplitude = 0.0});
  final VoidCallback? onTap;
  final bool connecting;
  final double amplitude;

  @override
  State<_LiveWaveform> createState() => _LiveWaveformState();
}

class _LiveWaveformState extends State<_LiveWaveform>
    with SingleTickerProviderStateMixin {
  late final AnimationController _c = AnimationController(
      vsync: this, duration: const Duration(milliseconds: 900))
    ..repeat();

  @override
  void dispose() {
    _c.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return GestureDetector(
      onTap: widget.onTap,
      child: widget.connecting
          ? const Center(
              child:
                  Row(mainAxisAlignment: MainAxisAlignment.center, children: [
              SizedBox(
                  width: 14,
                  height: 14,
                  child:
                      CircularProgressIndicator(strokeWidth: 2, color: _navy)),
              SizedBox(width: 10),
              Text('Connecting to Mingbai',
                  style: TextStyle(
                      color: _navy, fontSize: 14, fontWeight: FontWeight.w500))
            ]))
          : Center(
              child: AnimatedBuilder(
                animation: _c,
                builder: (_, __) => SizedBox(
                  height: 32,
                  child: Row(
                    mainAxisAlignment: MainAxisAlignment.center,
                    crossAxisAlignment: CrossAxisAlignment.center,
                    children: List.generate(28, (i) {
                      final phase = (_c.value * 6.283185307179586 + i * 0.5);
                      final base =
                          (8 + 14 * (0.5 + 0.5 * _sinApprox(phase))).clamp(
                        4.0,
                        28.0,
                      );
                      // Mix live amplitude (0..1) into bar height so the wave
                      // responds to speech while keeping an idle breathing motion.
                      final ampBoost = widget.amplitude * 20.0;
                      final h = (base + ampBoost).clamp(4.0, 40.0);
                      return Container(
                        width: 3,
                        height: h,
                        margin: const EdgeInsets.symmetric(horizontal: 1.5),
                        decoration: BoxDecoration(
                            color: _navy,
                            borderRadius: BorderRadius.circular(2)),
                      );
                    }),
                  ),
                ),
              ),
            ),
    );
  }

  double _sinApprox(double x) {
    const twoPi = 6.283185307179586;
    x = x % twoPi;
    if (x < 0) x += twoPi;
    if (x > 3.141592653589793) return -_sinApprox(x - 3.141592653589793);
    final x3 = x * x * x;
    final x5 = x3 * x * x;
    final x7 = x5 * x * x;
    return x - x3 / 6 + x5 / 120 - x7 / 5040;
  }
}
