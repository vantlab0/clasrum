import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../theme.dart';

/// A filled button that shows an animated "water" progress bar while loading.
/// Keeps label visible (no white spinner on white).
class WaterLoadingButton extends StatefulWidget {
  const WaterLoadingButton({
    super.key,
    required this.label,
    required this.onPressed,
    this.loading = false,
    this.icon,
    this.backgroundColor = AppColors.primary,
    this.foregroundColor = AppColors.pureWhite,
    this.minHeight = 48,
    this.fontSize = 14.5,
    this.expand = true,
  });

  final String label;
  final VoidCallback? onPressed;
  final bool loading;
  final Widget? icon;
  final Color backgroundColor;
  final Color foregroundColor;
  final double minHeight;
  final double fontSize;
  final bool expand;

  @override
  State<WaterLoadingButton> createState() => _WaterLoadingButtonState();
}

class _WaterLoadingButtonState extends State<WaterLoadingButton>
    with SingleTickerProviderStateMixin {
  late final AnimationController _c;

  @override
  void initState() {
    super.initState();
    _c = AnimationController(vsync: this, duration: const Duration(milliseconds: 1600))
      ..repeat();
  }

  @override
  void dispose() {
    _c.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final disabled = widget.loading || widget.onPressed == null;
    final radius = BorderRadius.circular(AppRadius.capsule);
    final child = ConstrainedBox(
      constraints: BoxConstraints(minHeight: widget.minHeight),
      child: ClipRRect(
        borderRadius: radius,
        child: Stack(
          alignment: Alignment.center,
          children: [
            Positioned.fill(
              child: DecoratedBox(
                decoration: BoxDecoration(
                  color: widget.backgroundColor.withValues(alpha: disabled && !widget.loading ? 0.55 : 1),
                  borderRadius: radius,
                  border: Border.all(color: AppColors.pureWhite.withValues(alpha: 0.2)),
                ),
              ),
            ),
            if (widget.loading)
              Positioned.fill(
                child: AnimatedBuilder(
                  animation: _c,
                  builder: (context, _) {
                    final t = _c.value;
                    // two soft moving "water" waves
                    return CustomPaint(
                      painter: _WaterPainter(
                        t: t,
                        color: widget.foregroundColor,
                      ),
                    );
                  },
                ),
              ),
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 12),
              child: Row(
                mainAxisSize: widget.expand ? MainAxisSize.max : MainAxisSize.min,
                mainAxisAlignment: MainAxisAlignment.center,
                children: [
                  Flexible(
                    child: Text(
                      widget.loading ? '${widget.label}...' : widget.label,
                      overflow: TextOverflow.ellipsis,
                      style: TextStyle(
                        fontSize: widget.fontSize,
                        fontWeight: FontWeight.w600,
                        color: widget.foregroundColor,
                      ),
                    ),
                  ),
                  if (widget.icon != null && !widget.loading) ...[
                    const SizedBox(width: 8),
                    IconTheme(
                      data: IconThemeData(color: widget.foregroundColor, size: 17),
                      child: widget.icon!,
                    ),
                  ],
                ],
              ),
            ),
          ],
        ),
      ),
    );

    final button = Material(
      color: Colors.transparent,
      child: InkWell(
        borderRadius: radius,
        onTap: disabled ? null : widget.onPressed,
        child: child,
      ),
    );
    if (widget.expand) return SizedBox(width: double.infinity, child: button);
    return button;
  }
}

class _WaterPainter extends CustomPainter {
  _WaterPainter({required this.t, required this.color});
  final double t;
  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    // Base fill rises slightly and shimmers
    final base = Paint()..color = color.withValues(alpha: 0.10);
    canvas.drawRect(Offset.zero & size, base);

    _drawWave(canvas, size, phase: t * 2 * math.pi, amplitude: size.height * 0.18,
        y: size.height * 0.52, alpha: 0.18, speed: 1.0);
    _drawWave(canvas, size, phase: t * 2 * math.pi + 1.6, amplitude: size.height * 0.14,
        y: size.height * 0.58, alpha: 0.12, speed: -0.8);
  }

  void _drawWave(Canvas canvas, Size size,
      {required double phase, required double amplitude, required double y, required double alpha, required double speed}) {
    final path = Path()..moveTo(0, size.height);
    for (double x = 0; x <= size.width; x += 2) {
      final nx = x / size.width;
      final dy = math.sin((nx * 2 * math.pi * 1.6) + phase * speed) * amplitude
          + math.sin((nx * 2 * math.pi * 0.8) - phase * 0.5) * (amplitude * 0.4);
      path.lineTo(x, y + dy);
    }
    path.lineTo(size.width, size.height);
    path.close();
    final paint = Paint()..color = color.withValues(alpha: alpha);
    canvas.drawPath(path, paint);
  }

  @override
  bool shouldRepaint(covariant _WaterPainter old) => old.t != t || old.color != color;
}
