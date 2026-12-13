import 'dart:io';
import 'dart:ui';

import 'package:file_picker/file_picker.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:image_picker/image_picker.dart';
import 'package:speech_to_text/speech_to_text.dart';

/// A pending attachment shown in the composer before sending.
class PendingAttachment {
  PendingAttachment({
    required this.localPath,
    required this.name,
    this.mimeType,
    this.sizeBytes,
    this.uploadProgress = 0.0,
    this.uploadedUrl,
    this.uploadId,
    this.error,
    this.isUploading = false,
    this.isImage = false,
    this.bytes,
  });

  final String localPath;
  final String name;
  final String? mimeType;
  final int? sizeBytes;
  double uploadProgress;
  String? uploadedUrl;
  String? uploadId;
  String? error;
  bool isUploading;
  bool isImage;
  Uint8List? bytes;

  bool get ready => uploadedUrl != null && error == null && !isUploading;

  Map<String, dynamic> toWire() => <String, dynamic>{
        if (uploadId != null) 'id': uploadId,
        'name': name,
        if (mimeType != null) 'mime_type': mimeType,
        if (sizeBytes != null) 'size_bytes': sizeBytes,
        if (uploadedUrl != null) 'url': uploadedUrl,
        'kind': isImage ? 'image' : 'file',
      };
}

/// Uploads a picked attachment to the backend; reports progress + errors.
typedef AttachmentUploader = Future<void> Function(
    PendingAttachment attachment);

/// MiniGPT input bar — native Flutter replication of the reference design.
///
/// 50px pill, `rgba(45,45,45,0.95)`, `#3E3E3E` border, `#525252` focus,
/// 12px backdrop blur, full radius, Inter 16, placeholder "Reply to MiniGPT",
/// 36px `+`, 32px mic, 36px `#2B3E5C` action (waveform → send arrow).
class MiniGptInputBar extends StatefulWidget {
  const MiniGptInputBar({
    super.key,
    required this.onSend,
    this.controller,
    this.enabled = true,
    this.isSubmitting = false,
    this.onVoiceMode,
    this.attachmentUploader,
    this.hintText = 'Reply to MiniGPT',
    this.maxWidth = 440,
    this.focusedMaxWidth = 540,
  });

  final Future<void> Function(String text, List<PendingAttachment> attachments)
      onSend;
  final TextEditingController? controller;
  final bool enabled;
  final bool isSubmitting;
  final VoidCallback? onVoiceMode;
  final AttachmentUploader? attachmentUploader;
  final String hintText;
  final double maxWidth;
  final double focusedMaxWidth;

  @override
  State<MiniGptInputBar> createState() => MiniGptInputBarState();
}

class MiniGptInputBarState extends State<MiniGptInputBar> {
  late final TextEditingController _controller =
      widget.controller ?? TextEditingController();
  final FocusNode _focus = FocusNode();
  final List<PendingAttachment> _attachments = <PendingAttachment>[];
  final ImagePicker _imagePicker = ImagePicker();

  final SpeechToText _speech = SpeechToText();
  bool _speechAvailable = false;
  bool _listening = false;
  bool _focused = false;
  bool _ownController = false;
  bool _submittingLocal = false;

  bool get _hasText => _controller.text.trim().isNotEmpty;
  bool get _hasReadyAttachments => _attachments.any((a) => a.ready);
  bool get _hasSendable => _hasText || _hasReadyAttachments;
  bool get _submitting => widget.isSubmitting || _submittingLocal;

  @override
  void initState() {
    super.initState();
    _ownController = widget.controller == null;
    _controller.addListener(_onTextChanged);
    _focus.addListener(_onFocusChanged);
    _initSpeech();
  }

  @override
  void dispose() {
    _controller.removeListener(_onTextChanged);
    if (_ownController) _controller.dispose();
    _focus.removeListener(_onFocusChanged);
    _focus.dispose();
    if (_listening) _speech.stop();
    super.dispose();
  }

  void _onTextChanged() {
    // react immediately to text entered/cleared
    if (mounted) setState(() {});
  }

  void _onFocusChanged() {
    if (mounted) setState(() => _focused = _focus.hasFocus);
  }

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

  // ------------------------------------------------------------------ attach
  Future<void> _showAttachMenu() async {
    final overlay = Overlay.of(context);
    final renderBox = context.findRenderObject() as RenderBox?;
    final offset = (renderBox != null && renderBox.hasSize)
        ? renderBox.localToGlobal(Offset.zero)
        : Offset.zero;
    final controller = AnimationController(
      vsync: Navigator.of(context),
      duration: const Duration(milliseconds: 160),
    );
    late OverlayEntry entry;
    entry = OverlayEntry(
      builder: (ctx) => _AttachmentPopup(
        animation: controller,
        left: offset.dx + 8,
        bottom: MediaQuery.sizeOf(this.context).height - offset.dy + 8,
        onGallery: () {
          entry.remove();
          controller.dispose();
          _pickGallery();
        },
        onCamera: () {
          entry.remove();
          controller.dispose();
          _pickCamera();
        },
        onUploadFile: () {
          entry.remove();
          controller.dispose();
          _pickFile();
        },
        onDismiss: () {
          entry.remove();
          controller.dispose();
        },
      ),
    );
    overlay.insert(entry);
    controller.forward();
  }

  Future<void> _pickGallery() async {
    try {
      final image = await _imagePicker.pickImage(
          source: ImageSource.gallery, imageQuality: 88);
      if (image != null) await _addAttachment(image);
    } catch (e) {
      _addErrorAttachment('Gallery', e);
    }
  }

  Future<void> _pickCamera() async {
    try {
      final image = await _imagePicker.pickImage(
          source: ImageSource.camera, imageQuality: 88);
      if (image != null) await _addAttachment(image);
    } catch (e) {
      _addErrorAttachment('Camera', e);
    }
  }

  Future<void> _pickFile() async {
    try {
      final files = await FilePicker.pickFiles(type: FileType.any);
      for (final f in files) {
        await _addPlatformFile(f);
      }
    } catch (e) {
      _addErrorAttachment('File', e);
    }
  }

  Future<void> _addAttachment(XFile file) async {
    final bytes = kIsWeb ? await file.readAsBytes() : null;
    final length = await file.length();
    final attachment = PendingAttachment(
      localPath: file.path,
      name: file.name,
      mimeType: file.mimeType,
      sizeBytes: length,
      isImage: true,
      bytes: bytes,
    );
    setState(() => _attachments.add(attachment));
    await _upload(attachment);
  }

  Future<void> _addPlatformFile(PlatformFile f) async {
    Uint8List? bytes;
    int? size = f.lengthSync();
    try {
      bytes = await f.readAsBytes();
      size ??= bytes.length;
    } catch (_) {/* may not be readable */}
    final attachment = PendingAttachment(
      localPath: f.path ?? f.name,
      name: f.name,
      sizeBytes: size,
      isImage: _isImageName(f.name),
      bytes: bytes,
    );
    setState(() => _attachments.add(attachment));
    await _upload(attachment);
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

  void _addErrorAttachment(String label, Object error) {
    setState(() => _attachments.add(PendingAttachment(
          localPath: '',
          name: label,
          error: 'Could not add $label',
          isUploading: false,
        )));
  }

  Future<void> _upload(PendingAttachment attachment) async {
    final uploader = widget.attachmentUploader;
    if (uploader == null) {
      // No upload infrastructure bound: still allow removal; not sent.
      setState(() {
        attachment.isUploading = false;
        attachment.error = 'Upload unavailable';
      });
      return;
    }
    setState(() {
      attachment.isUploading = true;
      attachment.error = null;
    });
    try {
      await uploader(attachment);
      if (!mounted) return;
      setState(() {
        attachment.isUploading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        attachment.isUploading = false;
        attachment.error = 'Upload failed';
      });
    }
  }

  void _removeAttachment(PendingAttachment a) =>
      setState(() => _attachments.remove(a));

  // ------------------------------------------------------------------ voice
  Future<void> _toggleListening() async {
    if (!_speechAvailable) {
      _snack('Voice input isn\'t available on this device.');
      return;
    }
    if (_listening) {
      await _speech.stop();
      setState(() => _listening = false);
      return;
    }
    final base = _controller.text;
    await _speech.listen(
      onResult: (result) {
        final words = result.recognizedWords;
        _controller.text = base.isEmpty ? words : '$base $words'.trim();
        _controller.selection =
            TextSelection.collapsed(offset: _controller.text.length);
        if (result.finalResult) setState(() => _listening = false);
      },
    );
    setState(() => _listening = true);
  }

  void _snack(String message) {
    if (!mounted) return;
    ScaffoldMessenger.of(context)
        .showSnackBar(SnackBar(content: Text(message)));
  }

  // ------------------------------------------------------------------ submit
  Future<void> _submit() async {
    if (_submitting || !widget.enabled) return;
    if (!_hasSendable) return;
    if (_attachments.any((a) => a.isUploading)) return; // wait for uploads
    final ready = _attachments.where((a) => a.ready).toList();
    final text = _controller.text.trim();
    if (text.isEmpty && ready.isEmpty) return;
    setState(() => _submittingLocal = true);
    try {
      await widget.onSend(text, ready);
      _controller.clear();
      setState(() => _attachments.removeWhere((a) => a.ready));
    } finally {
      if (mounted) setState(() => _submittingLocal = false);
    }
  }

  // ------------------------------------------------------------------ build
  @override
  Widget build(BuildContext context) {
    final bottomInset = MediaQuery.viewInsetsOf(context).bottom;
    final screenWidth = MediaQuery.sizeOf(context).width;
    final maxWidth = _focused ? widget.focusedMaxWidth : widget.maxWidth;
    final width = (screenWidth - 24).clamp(0.0, maxWidth);

    return Padding(
      padding: EdgeInsets.fromLTRB(12, 8, 12, 12 + bottomInset),
      child: Center(
        child: ConstrainedBox(
          constraints: BoxConstraints(maxWidth: width),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: <Widget>[
              if (_attachments.isNotEmpty) _buildAttachmentStrip(),
              _buildPill(),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildPill() {
    return AnimatedContainer(
      duration: const Duration(milliseconds: 140),
      curve: Curves.easeOut,
      constraints: const BoxConstraints(minHeight: 50),
      child: ClipRRect(
        borderRadius: BorderRadius.circular(999),
        child: BackdropFilter(
          filter: ImageFilter.blur(sigmaX: 12, sigmaY: 12),
          child: Container(
            constraints: const BoxConstraints(minHeight: 50),
            padding: const EdgeInsets.only(left: 8, right: 6),
            decoration: BoxDecoration(
              color: const Color(0xFF2D2D2D).withValues(alpha: 0.95),
              borderRadius: BorderRadius.circular(999),
              border: Border.all(
                color: _focused
                    ? const Color(0xFF525252)
                    : const Color(0xFF3E3E3E),
              ),
              boxShadow: const <BoxShadow>[
                BoxShadow(
                    color: Color(0xBF000000),
                    blurRadius: 30,
                    offset: Offset(0, 8)),
              ],
            ),
            child: Row(
              crossAxisAlignment: CrossAxisAlignment.end,
              children: <Widget>[
                _circleButton(
                  size: 36,
                  iconSize: 21,
                  color: const Color(0xFFE5E5E5),
                  pressedColor: const Color(0xFF3A3A3A),
                  semantics: 'Add attachment',
                  icon: const Icon(Icons.add, size: 21),
                  onTap: widget.enabled ? _showAttachMenu : null,
                ),
                Expanded(child: _buildTextField()),
                Padding(
                  padding: const EdgeInsets.only(bottom: 7),
                  child: _circleButton(
                    size: 32,
                    iconSize: 19,
                    color: const Color(0xFFE5E5E5),
                    pressedColor: const Color(0xFF3A3A3A),
                    semantics: 'Voice input',
                    icon:
                        Icon(_listening ? Icons.mic : Icons.mic_none, size: 19),
                    onTap: widget.enabled ? _toggleListening : null,
                  ),
                ),
                const SizedBox(width: 4),
                Padding(
                  padding: const EdgeInsets.only(bottom: 5),
                  child: _buildActionButton(),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  Widget _buildTextField() {
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 13),
      child: TextField(
        controller: _controller,
        focusNode: _focus,
        enabled: widget.enabled,
        maxLines: 6,
        minLines: 1,
        keyboardType: TextInputType.multiline,
        textInputAction: TextInputAction.newline,
        cursorColor: Colors.white,
        style: const TextStyle(
          fontFamily: 'Inter',
          fontSize: 16,
          fontWeight: FontWeight.w400,
          color: Colors.white,
          height: 1.25,
        ),
        decoration: InputDecoration(
          isDense: true,
          border: InputBorder.none,
          enabledBorder: InputBorder.none,
          focusedBorder: InputBorder.none,
          disabledBorder: InputBorder.none,
          // No secondary background / highlight inside typing area
          filled: false,
          fillColor: Colors.transparent,
          contentPadding: EdgeInsets.zero,
          hintText: widget.hintText,
          hintStyle: const TextStyle(
            fontFamily: 'Inter',
            fontSize: 16,
            color: Color(0xFF8E8E93),
          ),
        ),
      ),
    );
  }

  Widget _buildActionButton() {
    final bool send = _hasSendable;
    return Semantics(
      button: true,
      label: send ? 'Send message' : 'Voice mode',
      child: _Pressable(
        onTap: !widget.enabled
            ? null
            : send
                ? _submit
                : widget.onVoiceMode ?? _toggleListening,
        builder: (pressed) => AnimatedContainer(
          duration: const Duration(milliseconds: 120),
          width: 36,
          height: 36,
          decoration: BoxDecoration(
            color: pressed ? const Color(0xFF23334C) : const Color(0xFF2B3E5C),
            shape: BoxShape.circle,
          ),
          child: Center(
            child: _submitting
                ? const SizedBox(
                    width: 16,
                    height: 16,
                    child: CircularProgressIndicator(
                        strokeWidth: 2, color: Colors.white),
                  )
                : send
                    ? const Icon(Icons.arrow_upward,
                        size: 19, color: Colors.white)
                    : const _WaveformIcon(size: 19, color: Colors.white),
          ),
        ),
      ),
    );
  }

  Widget _circleButton({
    required double size,
    required double iconSize,
    required Color color,
    required Color pressedColor,
    required Widget icon,
    required String semantics,
    VoidCallback? onTap,
  }) {
    return Semantics(
      button: true,
      label: semantics,
      child: _Pressable(
        onTap: onTap,
        builder: (pressed) => AnimatedContainer(
          duration: const Duration(milliseconds: 120),
          width: size,
          height: size,
          margin: const EdgeInsets.only(top: 5),
          decoration: BoxDecoration(
            color: pressed ? pressedColor : Colors.transparent,
            shape: BoxShape.circle,
          ),
          child: Center(
            child: IconTheme(
              data: IconThemeData(color: color, size: iconSize),
              child: icon,
            ),
          ),
        ),
      ),
    );
  }

  Widget _buildAttachmentStrip() {
    return Padding(
      padding: const EdgeInsets.only(bottom: 8),
      child: SizedBox(
        height: 54,
        child: ListView.separated(
          scrollDirection: Axis.horizontal,
          itemCount: _attachments.length,
          separatorBuilder: (_, __) => const SizedBox(width: 8),
          itemBuilder: (context, index) {
            final a = _attachments[index];
            return Container(
              constraints: const BoxConstraints(maxWidth: 230),
              padding: const EdgeInsets.fromLTRB(6, 6, 4, 6),
              decoration: BoxDecoration(
                color: const Color(0xFF2D2D2D).withValues(alpha: 0.95),
                borderRadius: BorderRadius.circular(999),
                border: Border.all(
                    color: a.error != null
                        ? const Color(0xFFE5484D)
                        : const Color(0xFF3E3E3E)),
              ),
              child: Row(
                mainAxisSize: MainAxisSize.min,
                children: <Widget>[
                  _attachmentThumb(a),
                  const SizedBox(width: 9),
                  Flexible(
                    child: Column(
                      mainAxisSize: MainAxisSize.min,
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: <Widget>[
                        Text(a.name,
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: const TextStyle(
                                color: Colors.white, fontSize: 12.5)),
                        Text(
                          a.error ??
                              (a.isUploading ? 'Uploading…' : 'Ready to send'),
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: TextStyle(
                            color: a.error != null
                                ? const Color(0xFFE5484D)
                                : const Color(0xFF8E8E93),
                            fontSize: 10.5,
                          ),
                        ),
                      ],
                    ),
                  ),
                  if (a.isUploading)
                    const Padding(
                      padding: EdgeInsets.symmetric(horizontal: 6),
                      child: SizedBox(
                        width: 14,
                        height: 14,
                        child: CircularProgressIndicator(
                            strokeWidth: 2, color: Colors.white),
                      ),
                    ),
                  GestureDetector(
                    onTap: () => _removeAttachment(a),
                    child: const Padding(
                      padding: EdgeInsets.all(7),
                      child:
                          Icon(Icons.close, size: 16, color: Color(0xFF8E8E93)),
                    ),
                  ),
                ],
              ),
            );
          },
        ),
      ),
    );
  }

  Widget _attachmentThumb(PendingAttachment a) {
    final fallback = Icon(
      a.isImage ? Icons.image_outlined : Icons.insert_drive_file_outlined,
      size: 18,
      color: const Color(0xFFE5E5E5),
    );
    Widget child = fallback;
    if (a.isImage) {
      if (a.bytes != null && a.bytes!.isNotEmpty) {
        child = Image.memory(
          a.bytes!,
          width: 36,
          height: 36,
          fit: BoxFit.cover,
          errorBuilder: (_, __, ___) => fallback,
        );
      } else if (!kIsWeb && a.localPath.isNotEmpty) {
        child = Image.file(
          File(a.localPath),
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
        color: Colors.white.withValues(alpha: 0.08),
        alignment: Alignment.center,
        child: child,
      ),
    );
  }
}

/// Five-bar waveform icon (custom; reference design).
class _WaveformIcon extends StatelessWidget {
  const _WaveformIcon({required this.size, required this.color});
  final double size;
  final Color color;

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      width: size,
      height: size,
      child: CustomPaint(painter: _WaveformPainter(color)),
    );
  }
}

class _WaveformPainter extends CustomPainter {
  _WaveformPainter(this.color);
  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    // five vertical bars, varying height, centered
    const heights = <double>[0.42, 0.72, 1.0, 0.72, 0.42];
    final barWidth = size.width * 0.11;
    final gap = (size.width - barWidth * 5) / 4;
    final paint = Paint()
      ..color = color
      ..style = PaintingStyle.fill;
    for (var i = 0; i < 5; i++) {
      final h = size.height * heights[i];
      final x = i * (barWidth + gap);
      final y = (size.height - h) / 2;
      final r = RRect.fromRectAndRadius(
          Rect.fromLTWH(x, y, barWidth, h), Radius.circular(barWidth / 2));
      canvas.drawRRect(r, paint);
    }
  }

  @override
  bool shouldRepaint(covariant _WaveformPainter oldDelegate) =>
      oldDelegate.color != color;
}

class _Pressable extends StatefulWidget {
  const _Pressable({required this.builder, this.onTap});
  final Widget Function(bool pressed) builder;
  final VoidCallback? onTap;

  @override
  State<_Pressable> createState() => _PressableState();
}

class _PressableState extends State<_Pressable> {
  bool _pressed = false;
  @override
  Widget build(BuildContext context) {
    return GestureDetector(
      onTapDown:
          widget.onTap == null ? null : (_) => setState(() => _pressed = true),
      onTapUp:
          widget.onTap == null ? null : (_) => setState(() => _pressed = false),
      onTapCancel:
          widget.onTap == null ? null : () => setState(() => _pressed = false),
      onTap: widget.onTap,
      child: widget.builder(_pressed),
    );
  }
}

/// Anchored attachment popup: Gallery / Camera / Upload file.
class _AttachmentPopup extends StatelessWidget {
  const _AttachmentPopup({
    required this.animation,
    required this.left,
    required this.bottom,
    required this.onGallery,
    required this.onCamera,
    required this.onUploadFile,
    required this.onDismiss,
  });

  final Animation<double> animation;
  final double left;
  final double bottom;
  final VoidCallback onGallery;
  final VoidCallback onCamera;
  final VoidCallback onUploadFile;
  final VoidCallback onDismiss;

  @override
  Widget build(BuildContext context) {
    return Stack(
      children: <Widget>[
        Positioned.fill(
            child: GestureDetector(
                onTap: onDismiss,
                behavior: HitTestBehavior.opaque,
                child: const SizedBox())),
        Positioned(
          left: left.clamp(8.0, 200.0),
          bottom: bottom,
          child: FadeTransition(
            opacity: animation,
            child: ScaleTransition(
              scale: Tween<double>(begin: 0.95, end: 1.0).animate(animation),
              alignment: Alignment.bottomLeft,
              child: Material(
                color: Colors.transparent,
                child: Container(
                  width: 200,
                  padding: const EdgeInsets.symmetric(vertical: 8),
                  decoration: BoxDecoration(
                    color: const Color(0xFF1C1C1E),
                    borderRadius: BorderRadius.circular(16),
                    border: Border.all(color: const Color(0xFF3E3E3E)),
                    boxShadow: const <BoxShadow>[
                      BoxShadow(
                          color: Color(0x66000000),
                          blurRadius: 24,
                          offset: Offset(0, 8))
                    ],
                  ),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    children: <Widget>[
                      _AttachmentRow(
                          icon: Icons.photo_library_outlined,
                          label: 'Gallery',
                          onTap: onGallery),
                      _AttachmentRow(
                          icon: Icons.photo_camera_outlined,
                          label: 'Camera',
                          onTap: onCamera),
                      _AttachmentRow(
                          icon: Icons.upload_file_outlined,
                          label: 'Upload file',
                          onTap: onUploadFile),
                    ],
                  ),
                ),
              ),
            ),
          ),
        ),
      ],
    );
  }
}

class _AttachmentRow extends StatelessWidget {
  const _AttachmentRow(
      {required this.icon, required this.label, required this.onTap});
  final IconData icon;
  final String label;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return InkWell(
      onTap: onTap,
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 11),
        child: Row(
          children: <Widget>[
            Icon(icon, size: 20, color: const Color(0xFFE5E5E5)),
            const SizedBox(width: 12),
            Expanded(
                child: Text(label,
                    style: const TextStyle(color: Colors.white, fontSize: 14))),
          ],
        ),
      ),
    );
  }
}
