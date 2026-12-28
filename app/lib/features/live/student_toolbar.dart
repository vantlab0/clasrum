import 'dart:ui' show ImageFilter;

import 'package:flutter/material.dart';

import '../../blackboard/model/board_transform.dart';

import '../../core/theme.dart';
import 'student_board_controller.dart';

/// Floating student toolbar pinned to the bottom-centre of the blackboard.
///
/// Compact pill, horizontally scrollable so it never overflows a phone, with
/// colour/width in a popover and a confirmed clear action.
class StudentToolbar extends StatelessWidget {
  const StudentToolbar({
    super.key,
    required this.controller,
    this.locked = false,
    this.onUnlock,
    this.onLock,
    this.micListening = false,
    this.micBusy = false,
    this.micMuted = false,
    this.onMicTap,
    this.onMicLongPress,
    this.onMuteToggle,
    this.micWaveLevels = const <double>[],
    this.micPulse,
    this.canSubmitBoard = false,
    this.submittingBoard = false,
    this.onSubmitBoard,
  });

  final StudentBoardController controller;
  /// When locked (hands-free mode), drawing tools are hidden to avoid
  /// accidental freehand input being mistaken for intentional drawing.
  final bool locked;
  final VoidCallback? onUnlock;
  final VoidCallback? onLock;

  // Mic: always-on with VAD; mute toggles capture.
  final bool micListening;
  final bool micBusy;
  final bool micMuted;
  final VoidCallback? onMicTap;
  final VoidCallback? onMicLongPress;
  final VoidCallback? onMuteToggle;
  final List<double> micWaveLevels;
  final Animation<double>? micPulse;

  /// Explicit board submission (no auto-send).
  final bool canSubmitBoard;
  final bool submittingBoard;
  final VoidCallback? onSubmitBoard;

  static const List<(StudentTool, IconData, String)> _tools = <(StudentTool, IconData, String)>[
    (StudentTool.pen, Icons.edit_outlined, 'Pen'),
    (StudentTool.eraser, Icons.cleaning_services_outlined, 'Eraser'),
  ];

  @override
  Widget build(BuildContext context) {
    return SafeArea(
      top: false,
      child: Align(
        alignment: Alignment.bottomCenter,
        child: Padding(
          padding: const EdgeInsets.only(bottom: 10),
          child: AnimatedBuilder(
            animation: controller,
            builder: (context, _) => ClipRRect(
              borderRadius: BorderRadius.circular(999),
              child: BackdropFilter(
                filter: ImageFilter.blur(sigmaX: 18, sigmaY: 18),
                child: Container(
                  constraints: BoxConstraints(
                    maxWidth: MediaQuery.sizeOf(context).width - 24,
                  ),
                  padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 5),
                  decoration: BoxDecoration(
                    color: const Color(0xFF101210).withValues(alpha: 0.82),
                    borderRadius: BorderRadius.circular(999),
                    border: Border.all(color: Colors.white.withValues(alpha: 0.12)),
                  ),
                  child: SingleChildScrollView(
                    scrollDirection: Axis.horizontal,
                    child: Row(
                      mainAxisSize: MainAxisSize.min,
                      children: <Widget>[
                        if (locked) ...<Widget>[
                          _iconButton(
                            icon: Icons.draw_outlined,
                            tooltip: 'Enable drawing tools',
                            onTap: () => onUnlock?.call(),
                          ),
                          const SizedBox(width: 6),
                          _buildMicButton(),
                          const SizedBox(width: 6),
                        ] else ...<Widget>[
                          _iconButton(
                            icon: Icons.lock_open_outlined,
                            tooltip: 'Lock toolbar (hands-free)',
                            onTap: () => onLock?.call(),
                          ),
                          _divider(),
                          for (final tool in _tools.take(1))
                            _iconButton(
                              icon: tool.$2,
                              tooltip: tool.$3,
                              selected: controller.tool == tool.$1,
                              onTap: () => controller.setTool(tool.$1),
                            ),
                          Padding(
                            padding: const EdgeInsets.symmetric(horizontal: 6),
                            child: _buildMicButton(),
                          ),
                          for (final tool in _tools.skip(1))
                            _iconButton(
                              icon: tool.$2,
                              tooltip: tool.$3,
                              selected: controller.tool == tool.$1,
                              onTap: () => controller.setTool(tool.$1),
                            ),
                          _divider(),
                          _submitButton(),
                          _divider(),
                          _iconButton(
                            icon: Icons.palette_outlined,
                            tooltip: 'Colour and width',
                            onTap: () => _openSettings(context),
                          ),
                          _iconButton(
                            icon: Icons.undo,
                            tooltip: 'Undo',
                            enabled: controller.canUndo,
                            onTap: () => controller.undo(),
                          ),
                          _iconButton(
                            icon: Icons.redo,
                            tooltip: 'Redo',
                            enabled: controller.canRedo,
                            onTap: () => controller.redo(),
                          ),
                          _iconButton(
                            icon: Icons.layers_clear_outlined,
                            tooltip: 'Clear my work',
                            onTap: () => _confirmClear(context),
                          ),
                        ],
                      ],
                    ),
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _buildMicButton() {
    final muted = micMuted;
    final bg = muted
        ? const Color(0xFF3A3F46)
        : (micListening ? const Color(0xFFE85C5C) : const Color(0xFFD94A4A));
    return Tooltip(
      message: muted
          ? 'Mic muted — tap to unmute'
          : (micListening ? 'Listening (auto VAD) — tap to mute' : 'Mic on — tap to mute'),
      child: GestureDetector(
        onTap: micBusy ? null : (onMuteToggle ?? onMicTap),
        onLongPress: (!muted && micListening) ? onMicLongPress : null,
        child: AnimatedContainer(
          duration: const Duration(milliseconds: 180),
          curve: Curves.easeOutCubic,
          width: (!muted && micListening) ? 72 : 44,
          height: 44,
          margin: const EdgeInsets.symmetric(horizontal: 2),
          decoration: BoxDecoration(
            color: bg,
            borderRadius: BorderRadius.circular(999),
            boxShadow: [
              BoxShadow(
                color: bg.withValues(alpha: muted ? 0.15 : 0.45),
                blurRadius: 10,
                offset: const Offset(0, 3),
              ),
            ],
            border: Border.all(color: Colors.white.withValues(alpha: 0.22)),
          ),
          child: Center(
            child: micBusy
                ? const SizedBox(
                    width: 18,
                    height: 18,
                    child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
                  )
                : muted
                    ? const Icon(Icons.mic_off, size: 22, color: Colors.white)
                    : micListening
                        ? _micWave()
                        : const Icon(Icons.mic, size: 24, color: Colors.white),
          ),
        ),
      ),
    );
  }

  Widget _micWave() {
    final levels = micWaveLevels.isEmpty
        ? List<double>.filled(12, 0.2)
        : (micWaveLevels.length > 12
            ? micWaveLevels.sublist(micWaveLevels.length - 12)
            : micWaveLevels);
    Widget bars = Row(
      mainAxisSize: MainAxisSize.min,
      mainAxisAlignment: MainAxisAlignment.center,
      children: List<Widget>.generate(levels.length, (i) {
        final v = levels[i].clamp(0.08, 1.0);
        final h = (4 + 16 * v).clamp(4.0, 20.0);
        return Padding(
          padding: const EdgeInsets.symmetric(horizontal: 1.0),
          child: AnimatedContainer(
            duration: const Duration(milliseconds: 90),
            curve: Curves.easeOut,
            width: 2.4,
            height: h,
            decoration: BoxDecoration(
              color: Colors.white.withValues(alpha: 0.92),
              borderRadius: BorderRadius.circular(99),
            ),
          ),
        );
      }),
    );
    final pulse = micPulse;
    if (pulse != null) {
      return AnimatedBuilder(animation: pulse!, builder: (context, _) => bars);
    }
    return bars;
  }

  Widget _submitButton() {
    final active = canSubmitBoard && !submittingBoard;
    final color = active ? const Color(0xFF2E9B57) : Colors.white.withValues(alpha: 0.28);
    return Tooltip(
      message: submittingBoard
          ? 'Submitting...'
          : (canSubmitBoard ? 'Submit writing to AI' : 'Write something to submit'),
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 1),
        child: Material(
          color: active ? const Color(0xFF2E9B57) : Colors.transparent,
          shape: const CircleBorder(),
          child: InkWell(
            customBorder: const CircleBorder(),
            onTap: active ? onSubmitBoard : null,
            child: SizedBox(
              width: 34,
              height: 34,
              child: submittingBoard
                  ? const Padding(
                      padding: EdgeInsets.all(8),
                      child: CircularProgressIndicator(strokeWidth: 2, color: Colors.white),
                    )
                  : Icon(Icons.check, size: 18, color: active ? Colors.white : color),
            ),
          ),
        ),
      ),
    );
  }

  Widget _iconButton({
    required IconData icon,
    required String tooltip,
    required VoidCallback onTap,
    bool selected = false,
    bool enabled = true,
  }) {
    return Tooltip(
      message: tooltip,
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 1),
        child: Material(
          color: selected ? Colors.white : Colors.transparent,
          shape: const CircleBorder(),
          child: InkWell(
            customBorder: const CircleBorder(),
            onTap: enabled ? onTap : null,
            child: SizedBox(
              width: 34,
              height: 34,
              child: Icon(
                icon,
                size: 17,
                color: selected
                    ? AppColors.primary
                    : Colors.white.withValues(alpha: enabled ? 0.82 : 0.28),
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _divider() => Container(
        width: 1,
        height: 20,
        margin: const EdgeInsets.symmetric(horizontal: 4),
        color: Colors.white.withValues(alpha: 0.14),
      );

  Future<void> _openSettings(BuildContext context) async {
    const colors = <Color>[
      Color(0xFFF2F0E8),
      Color(0xFFFFD740),
      Color(0xFF9CC9E3),
      Color(0xFF76FF03),
      Color(0xFFFF8A8A),
      Color(0xFF1DE9B6),
      Color(0xFFFF80AB),
    ];
    const widths = <double>[1.5, 2.4, 4.0, 6.0];
    await showModalBottomSheet<void>(
      context: context,
      backgroundColor: const Color(0xFF14161C),
      shape: const RoundedRectangleBorder(
        borderRadius: BorderRadius.vertical(top: Radius.circular(20)),
      ),
      builder: (sheetContext) => SafeArea(
        top: false,
        child: Padding(
          padding: const EdgeInsets.fromLTRB(18, 14, 18, 18),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: <Widget>[
              const Text('Ink',
                  style: TextStyle(color: Colors.white, fontSize: 14, fontWeight: FontWeight.w600)),
              const SizedBox(height: 10),
              Wrap(
                spacing: 10,
                children: <Widget>[
                  for (final color in colors)
                    GestureDetector(
                      onTap: () {
                        controller.setColor(color);
                        Navigator.of(sheetContext).pop();
                      },
                      child: Container(
                        width: 30,
                        height: 30,
                        decoration: BoxDecoration(
                          color: color,
                          shape: BoxShape.circle,
                          border: Border.all(
                            color: controller.color == color
                                ? Colors.white
                                : Colors.white24,
                            width: controller.color == color ? 2 : 1,
                          ),
                        ),
                      ),
                    ),
                ],
              ),
              const SizedBox(height: 16),
              const Text('Thickness',
                  style: TextStyle(color: Colors.white, fontSize: 14, fontWeight: FontWeight.w600)),
              const SizedBox(height: 6),
              Wrap(
                spacing: 8,
                children: <Widget>[
                  for (final width in widths)
                    ChoiceChip(
                      label: Text('${width.toStringAsFixed(1)}'),
                      selected: controller.width == width,
                      onSelected: (_) {
                        controller.setWidth(width);
                        Navigator.of(sheetContext).pop();
                      },
                    ),
                ],
              ),
            ],
          ),
        ),
      ),
    );
  }

  Future<void> _confirmClear(BuildContext context) async {
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        backgroundColor: const Color(0xFF16181F),
        title: const Text('Clear your work?',
            style: TextStyle(color: Colors.white, fontSize: 17)),
        content: const Text(
          'All your annotations on this board will be removed. '
          'The tutor\'s teaching content stays untouched.',
          style: TextStyle(color: Colors.white70, fontSize: 13),
        ),
        actions: <Widget>[
          TextButton(
            onPressed: () => Navigator.of(dialogContext).pop(false),
            child: const Text('Cancel', style: TextStyle(color: Colors.white70)),
          ),
          FilledButton(
            onPressed: () => Navigator.of(dialogContext).pop(true),
            style: FilledButton.styleFrom(backgroundColor: const Color(0xFFFF5A5F)),
            child: const Text('Clear'),
          ),
        ],
      ),
    );
    if (confirmed == true) controller.clearWorkspace();
  }
}

/// Draws the in-progress stroke/shape preview in world coordinates.
class StudentPreviewPainter extends CustomPainter {
  StudentPreviewPainter({
    required this.controller,
    required this.transform,
  }) : super(repaint: controller);

  final StudentBoardController controller;
  final BoardTransform transform;

  @override
  void paint(Canvas canvas, Size size) {
    final points = controller.pendingPoints;
    if (points.isEmpty) return;
    final paint = Paint()
      ..color = controller.color.withValues(
        alpha: controller.tool == StudentTool.highlighter ? 0.35 : 0.85,
      )
      ..strokeWidth = controller.width * 2
      ..strokeCap = StrokeCap.round
      ..strokeJoin = StrokeJoin.round
      ..style = PaintingStyle.stroke;
    if (controller.tool == StudentTool.pen ||
        controller.tool == StudentTool.highlighter) {
      final path = Path()
        ..moveTo(transform.sx(points.first.dx), transform.sy(points.first.dy));
      for (final point in points.skip(1)) {
        path.lineTo(transform.sx(point.dx), transform.sy(point.dy));
      }
      canvas.drawPath(path, paint);
      return;
    }
    if (controller.tool == StudentTool.eraser) {
      canvas.drawCircle(
        Offset(transform.sx(points.last.dx), transform.sy(points.last.dy)),
        controller.eraserRadius * transform.worldScale,
        Paint()
          ..color = Colors.white24
          ..style = PaintingStyle.stroke
          ..strokeWidth = 1.5,
      );
      return;
    }
    final start = controller.pendingStart;
    if (start == null) return;
    final startPx = Offset(transform.sx(start.dx), transform.sy(start.dy));
    final endPx = Offset(transform.sx(points.last.dx), transform.sy(points.last.dy));
    switch (controller.tool) {
      case StudentTool.line:
        canvas.drawLine(startPx, endPx, paint);
      case StudentTool.rectangle:
        canvas.drawRect(Rect.fromPoints(startPx, endPx), paint);
      case StudentTool.ellipse:
        canvas.drawOval(Rect.fromPoints(startPx, endPx), paint);
      case StudentTool.arrow:
        canvas.drawLine(startPx, endPx, paint);
      default:
        break;
    }
  }

  @override
  bool shouldRepaint(covariant StudentPreviewPainter oldDelegate) => true;
}
