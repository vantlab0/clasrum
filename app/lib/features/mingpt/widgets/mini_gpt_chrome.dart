import 'dart:ui';

import 'package:flutter/material.dart';

const _bg = Color(0xFF000000);
const _surface = Color(0xF22D2D2D);
const _border = Color(0xFF3E3E3E);
const _blue = Color(0xFF3366FF);
const _white = Color(0xFFF3F4F6);

class MiniGptChatItem {
  final String id;
  final String title;

  const MiniGptChatItem({
    required this.id,
    required this.title,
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

  const MiniGptChrome({
    super.key,
    required this.child,
    required this.recentChats,
    this.activeChatId,
    required this.onNewChat,
    required this.onSelectChat,
    required this.onSend,
    required this.onVoiceMode,
    required this.onDictation,
    required this.onAttachment,
    required this.onMenuAction,
  });

  @override
  State<MiniGptChrome> createState() => _MiniGptChromeState();
}

class _MiniGptChromeState extends State<MiniGptChrome> {
  final _controller = TextEditingController();
  final _focusNode = FocusNode();

  bool _sidebarOpen = false;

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
      widget.onVoiceMode();
      return;
    }

    widget.onSend(message);
    _controller.clear();
    setState(() {});
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: _bg,
      resizeToAvoidBottomInset: true,
      body: Stack(
        children: [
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
            filter: ImageFilter.blur(sigmaX: 14, sigmaY: 14),
            child: Container(
              height: 46,
              padding: const EdgeInsets.symmetric(horizontal: 6),
              decoration: BoxDecoration(
                color: _surface,
                border: Border.all(color: _border),
                borderRadius: BorderRadius.circular(40),
                boxShadow: const [
                  BoxShadow(
                    color: Colors.black87,
                    blurRadius: 24,
                    offset: Offset(0, 6),
                  ),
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

                  PopupMenuButton<String>(
                    tooltip: 'More options',
                    color: const Color(0xFF222222),
                    icon: const Icon(
                      Icons.more_vert,
                      color: Colors.white,
                      size: 21,
                    ),
                    onSelected: widget.onMenuAction,
                    itemBuilder: (_) => const [
                      PopupMenuItem(
                        value: 'profile',
                        child: Text('Profile'),
                      ),
                      PopupMenuItem(
                        value: 'settings',
                        child: Text('Settings'),
                      ),
                      PopupMenuItem(
                        value: 'logout',
                        child: Text('Logout'),
                      ),
                    ],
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
    return Center(
      child: AnimatedContainer(
        duration: const Duration(milliseconds: 300),
        curve: Curves.easeOut,
        width: _focusNode.hasFocus ? 540 : 440,
        constraints: const BoxConstraints(maxWidth: 540),
        height: 50,
        child: ClipRRect(
          borderRadius: BorderRadius.circular(40),
          child: BackdropFilter(
            filter: ImageFilter.blur(sigmaX: 14, sigmaY: 14),
            child: AnimatedContainer(
              duration: const Duration(milliseconds: 180),
              decoration: BoxDecoration(
                color: _surface,
                borderRadius: BorderRadius.circular(40),
                border: Border.all(
                  color: _focusNode.hasFocus
                      ? const Color(0xFF525252)
                      : _border,
                ),
                boxShadow: const [
                  BoxShadow(
                    color: Colors.black87,
                    blurRadius: 30,
                    offset: Offset(0, 8),
                  ),
                ],
              ),
              child: Row(
                children: [
                  const SizedBox(width: 4),

                  _composerButton(
                    key: _attachKey,
                    child: const Icon(
                      Icons.add,
                      color: _white,
                      size: 23,
                    ),
                    onTap: _showAttachments,
                  ),

                  Expanded(
                    child: TextField(
                      controller: _controller,
                      focusNode: _focusNode,
                      style: const TextStyle(
                        color: _white,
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
                          color: Color(0xFF9E9E9E),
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
                      color: _white,
                      size: 21,
                    ),
                    onTap: widget.onDictation,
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
                        painter: _hasText
                            ? _SendPainter()
                            : _WaveformPainter(),
                      ),
                    ),
                  ),

                  const SizedBox(width: 5),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _sidebar() {
    return Material(
      color: const Color(0xFF171717),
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
                      color: _white,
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
                        color: Colors.white,
                        fontWeight: FontWeight.w600,
                        fontSize: 14,
                      ),
                    ),
                  ),
                  const SizedBox(width: 8),
                  const Text(
                    'MiniGpt',
                    style: TextStyle(
                      color: Colors.white,
                      fontSize: 16,
                      fontWeight: FontWeight.w500,
                    ),
                  ),
                  const Spacer(),
                  IconButton(
                    onPressed: () =>
                        setState(() => _sidebarOpen = false),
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
                    foregroundColor: Colors.white,
                    backgroundColor: const Color(0xFF262626),
                    side: const BorderSide(color: Color(0xFF363636)),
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
                          padding: const EdgeInsets.symmetric(
                            horizontal: 12,
                            vertical: 12,
                          ),
                          decoration: BoxDecoration(
                            color: active
                                ? const Color(0xFF242424)
                                : Colors.transparent,
                            borderRadius: BorderRadius.circular(12),
                          ),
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
                      ),
                    );
                  },
                ),
              ),

              const Divider(color: Color(0xFF2A2A2A)),

              Row(
                children: [
                  Container(
                    width: 32,
                    height: 32,
                    alignment: Alignment.center,
                    decoration: BoxDecoration(
                      color: const Color(0xFF2D2D2D),
                      border: Border.all(color: _border),
                      shape: BoxShape.circle,
                    ),
                    child: const Text(
                      'U',
                      style: TextStyle(color: Colors.white, fontSize: 12),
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
          filter: ImageFilter.blur(sigmaX: 14, sigmaY: 14),
          child: Container(
            width: size,
            height: size,
            alignment: Alignment.center,
            decoration: BoxDecoration(
              color: _surface,
              shape: BoxShape.circle,
              border: Border.all(color: _border),
              boxShadow: const [
                BoxShadow(
                  color: Colors.black87,
                  blurRadius: 24,
                  offset: Offset(0, 6),
                ),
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
    final double bottom = (screenHeight - topLeft.dy + 10).clamp(8.0, double.infinity);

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
      ..color = Colors.white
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
      ..color = Colors.white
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
