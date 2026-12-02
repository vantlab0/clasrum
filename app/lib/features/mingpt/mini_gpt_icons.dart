import 'dart:math' as math;
import 'package:flutter/material.dart';

/// Circular-translucent header button shell used by MiniGPT.
class MiniGptCircleButton extends StatelessWidget {
  const MiniGptCircleButton({
    super.key,
    required this.child,
    required this.onTap,
    this.size = 40,
    this.semantics,
    this.background,
  });

  final Widget child;
  final VoidCallback? onTap;
  final double size;
  final String? semantics;
  final Color? background;

  @override
  Widget build(BuildContext context) {
    return Semantics(
      button: true,
      label: semantics,
      child: InkResponse(
        onTap: onTap,
        radius: size / 2,
        child: Container(
          width: size,
          height: size,
          decoration: BoxDecoration(
            color: background ?? Colors.white.withValues(alpha: 0.12),
            shape: BoxShape.circle,
          ),
          child: Center(child: child),
        ),
      ),
    );
  }
}

/// Two-line (hamburger-lite) sidebar button: first line longer, second shorter,
/// both left-aligned.
class MiniGptMenuLinesIcon extends StatelessWidget {
  const MiniGptMenuLinesIcon({super.key, this.color = Colors.white, this.size = 22});
  final Color color;
  final double size;

  @override
  Widget build(BuildContext context) {
    return SizedBox(width: size, height: size, child: CustomPaint(painter: _TwoLinePainter(color)));
  }
}

class _TwoLinePainter extends CustomPainter {
  _TwoLinePainter(this.color);
  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint()
      ..color = color
      ..strokeWidth = 2
      ..strokeCap = StrokeCap.round;
    final cx = size.width / 2;
    final cy = size.height / 2;
    final topY = cy - 4;
    final botY = cy + 4;
    // left-aligned lines; first longer
    final left = cx - size.width * 0.30;
    canvas.drawLine(Offset(left, topY), Offset(left + size.width * 0.58, topY), paint);
    canvas.drawLine(Offset(left, botY), Offset(left + size.width * 0.36, botY), paint);
  }

  @override
  bool shouldRepaint(covariant _TwoLinePainter old) => old.color != color;
}

/// Custom "new chat" icon: an incomplete square with a diagonal pen inserted
/// through it, pointing toward the bottom-left.
class MiniGptNewChatIcon extends StatelessWidget {
  const MiniGptNewChatIcon({super.key, this.color = Colors.white, this.size = 22});
  final Color color;
  final double size;

  @override
  Widget build(BuildContext context) {
    return SizedBox(width: size, height: size, child: CustomPaint(painter: _NewChatPainter(color)));
  }
}

class _NewChatPainter extends CustomPainter {
  _NewChatPainter(this.color);
  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    final s = size.width;
    final paint = Paint()
      ..color = color
      ..style = PaintingStyle.stroke
      ..strokeWidth = s * 0.085
      ..strokeCap = StrokeCap.round
      ..strokeJoin = StrokeJoin.round;

    final pad = s * 0.14;
    final rect = Rect.fromLTRB(pad, pad, s - pad, s - pad);
    // incomplete square: draw 3 sides + partial, leaving a gap (top-right area)
    final r = s * 0.18; // corner radius-ish; keep sharp corners for simplicity
    final path = Path()
      ..moveTo(rect.left + rect.width * 0.55, rect.top) // start partway along top
      ..lineTo(rect.left + r, rect.top)
      ..lineTo(rect.left, rect.top + r)
      ..lineTo(rect.left, rect.bottom - r)
      ..lineTo(rect.left + r, rect.bottom)
      ..lineTo(rect.right - r, rect.bottom)
      ..lineTo(rect.right, rect.bottom - r)
      ..lineTo(rect.right, rect.top + rect.height * 0.30); // stop short: incomplete
    canvas.drawPath(path, paint);

    // diagonal pen inserted through it, pointing toward bottom-left.
    final penPaint = Paint()
      ..color = color
      ..style = PaintingStyle.stroke
      ..strokeWidth = s * 0.09
      ..strokeCap = StrokeCap.round
      ..strokeJoin = StrokeJoin.round;
    // pen body from top-right to bottom-left
    final start = Offset(rect.right - rect.width * 0.10, rect.top + rect.height * 0.05);
    final tip = Offset(rect.left + rect.width * 0.18, rect.top + rect.height * 0.62);
    canvas.drawLine(start, tip, penPaint);
    // small pen nib at the bottom-left tip
    final angle = math.atan2(tip.dy - start.dy, tip.dx - start.dx);
    final nibLen = s * 0.12;
    final n1 = Offset(tip.dx + nibLen * math.cos(angle + math.pi * 0.75), tip.dy + nibLen * math.sin(angle + math.pi * 0.75));
    final n2 = Offset(tip.dx + nibLen * math.cos(angle - math.pi * 0.75), tip.dy + nibLen * math.sin(angle - math.pi * 0.75));
    canvas.drawLine(tip, n1, penPaint);
    canvas.drawLine(tip, n2, penPaint);
  }

  @override
  bool shouldRepaint(covariant _NewChatPainter old) => old.color != color;
}
