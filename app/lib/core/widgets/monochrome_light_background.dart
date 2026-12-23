import 'package:flutter/material.dart';

import '../theme.dart';

/// Static, full-bleed warm stage used behind the home surface.
///
/// A single [CustomPainter] draws five things in this order:
///   1. a controlled five-stop warm-white vertical gradient,
///   2. a soft crimson ambient lift through the middle of the frame,
///   3. a diffused rose radial source low in the frame,
///   4. upward volumetric light spreading gently outward,
///   5. a handful of extremely thin, curved rose Bézier light rays.
///
/// Nothing here animates. The painter is const and reports `shouldRepaint ==
/// false`, so it is painted once per layout/size change and never again.
/// All drawing is clipped to the canvas bounds.
class MonochromeLightBackground extends StatelessWidget {
  const MonochromeLightBackground({super.key});

  @override
  Widget build(BuildContext context) {
    return RepaintBoundary(
      child: CustomPaint(
        // Foreground painter draws over the white fallback; a background
        // painter would be hidden by it.
        foregroundPainter: const _MonochromeLightPainter(),
        // Solid fallback prevents a black flash before the first paint.
        child: const ColoredBox(color: AppColors.gradientTop),
      ),
    );
  }
}

class _MonochromeLightPainter extends CustomPainter {
  const _MonochromeLightPainter();

  // Normalized ray geometry: a narrow origin near the source, rising and
  // spreading outward with different lengths, curvature and opacity.
  static const List<_RaySpec> _rays = <_RaySpec>[
    _RaySpec(0.50, 0.77, 0.52, 0.58, 0.46, 0.30, 0.44, -0.05, 1.1, 0.10),
    _RaySpec(0.49, 0.77, 0.49, 0.60, 0.34, 0.34, 0.18, 0.02, 0.9, 0.12),
    _RaySpec(0.47, 0.78, 0.44, 0.62, 0.26, 0.42, 0.10, 0.18, 0.7, 0.08),
    _RaySpec(0.52, 0.77, 0.53, 0.59, 0.66, 0.34, 0.82, 0.03, 1.0, 0.13),
    _RaySpec(0.54, 0.78, 0.57, 0.63, 0.74, 0.45, 0.91, 0.20, 0.8, 0.09),
    _RaySpec(0.45, 0.79, 0.40, 0.68, 0.16, 0.52, 0.02, 0.30, 0.6, 0.06),
    _RaySpec(0.58, 0.79, 0.64, 0.69, 0.88, 0.53, 0.99, 0.32, 0.6, 0.06),
  ];

  @override
  void paint(Canvas canvas, Size size) {
    if (size.width <= 0 || size.height <= 0) return;
    final Rect bounds = Offset.zero & size;
    canvas.save();
    canvas.clipRect(bounds);

    _drawBaseGradient(canvas, bounds);
    _drawAmbientLift(canvas, size);
    _drawSource(canvas, size);
    _drawUpwardLight(canvas, size);
    _drawRays(canvas, size);

    canvas.restore();
  }

  void _drawBaseGradient(Canvas canvas, Rect bounds) {
    const LinearGradient gradient = LinearGradient(
      begin: Alignment.topCenter,
      end: Alignment.bottomCenter,
      stops: <double>[0.0, 0.28, 0.55, 0.80, 1.0],
      colors: <Color>[
        AppColors.gradientTop,
        AppColors.gradientUpper,
        AppColors.gradientMiddle,
        AppColors.gradientLower,
        AppColors.gradientBottom,
      ],
    );
    canvas.drawRect(bounds, Paint()..shader = gradient.createShader(bounds));
  }

  /// A very wide, faint radial field that lifts the smoke-grey middle band so
  /// the transition into darkness reads as light falloff, not a color band.
  void _drawAmbientLift(Canvas canvas, Size size) {
    final Offset center = Offset(size.width * 0.5, size.height * 0.66);
    final double radius = size.width * 0.95 + size.height * 0.25;
    const RadialGradient gradient = RadialGradient(
      stops: <double>[0.0, 0.45, 1.0],
      colors: <Color>[
        Color(0x14B42332),
        Color(0x08B42332),
        Color(0x00000000),
      ],
    );
    canvas.drawCircle(
      center,
      radius,
      Paint()..shader = gradient.createShader(
        Rect.fromCircle(center: center, radius: radius),
      ),
    );
  }

  /// The diffused torch core: a squashed radial gradient low in the frame.
  void _drawSource(Canvas canvas, Size size) {
    final Offset source = Offset(size.width * 0.5, size.height * 0.755);
    final double radius = size.width * 0.36;
    const RadialGradient core = RadialGradient(
      stops: <double>[0.0, 0.28, 0.65, 1.0],
      colors: <Color>[
        Color(0x33E9A0A5),
        Color(0x1FE9A0A5),
        Color(0x0AE9A0A5),
        Color(0x00000000),
      ],
    );
    canvas.save();
    canvas.translate(source.dx, source.dy);
    canvas.scale(1.0, 0.42);
    canvas.drawCircle(
      Offset.zero,
      radius,
      Paint()..shader = core.createShader(
        Rect.fromCircle(center: Offset.zero, radius: radius),
      ),
    );
    canvas.restore();
  }

  /// Soft volumetric light travelling upward. Layered radial fields with
  /// decreasing alpha and increasing radius read as a beam that widens as it
  /// rises, without any hard cone edges.
  void _drawUpwardLight(Canvas canvas, Size size) {
    const List<_GlowLayer> layers = <_GlowLayer>[
      _GlowLayer(0.72, 0.34, 0.11),
      _GlowLayer(0.60, 0.46, 0.085),
      _GlowLayer(0.45, 0.60, 0.06),
      _GlowLayer(0.29, 0.78, 0.035),
      _GlowLayer(0.13, 0.98, 0.018),
    ];
    for (final layer in layers) {
      final Offset center = Offset(size.width * 0.5, size.height * layer.y);
      final double radius = size.width * layer.radius;
      final Color tint = Color.fromRGBO(180, 35, 50, layer.alpha * 0.6);
      final RadialGradient glow = RadialGradient(
        stops: const <double>[0.0, 0.55, 1.0],
        // The falloff stop must stay proportional to the layer's own alpha:
        // an absolute 0.35 painted five huge crimson discs and turned the
        // warm-white stage into a red wash.
        colors: <Color>[
          tint,
          tint.withValues(alpha: tint.a * 0.35),
          Colors.transparent,
        ],
      );
      canvas.drawCircle(
        center,
        radius,
        Paint()..shader = glow.createShader(
          Rect.fromCircle(center: center, radius: radius),
        ),
      );
    }
  }

  void _drawRays(Canvas canvas, Size size) {
    final Rect shaderRect = Offset.zero & size;
    for (final ray in _rays) {
      final Offset start = Offset(ray.x0 * size.width, ray.y0 * size.height);
      final Offset control1 =
          Offset(ray.x1 * size.width, ray.y1 * size.height);
      final Offset control2 =
          Offset(ray.x2 * size.width, ray.y2 * size.height);
      final Offset end = Offset(ray.x3 * size.width, ray.y3 * size.height);

      // Fade from the source to nothing at the ray tip.
      final Color tint = Color.fromRGBO(180, 35, 50, ray.alpha * 0.5);
      final LinearGradient fade = LinearGradient(
        begin: FractionalOffset(
          start.dx / size.width,
          start.dy / size.height,
        ),
        end: FractionalOffset(end.dx / size.width, end.dy / size.height),
        stops: const <double>[0.0, 0.35, 0.72, 1.0],
        colors: <Color>[
          tint,
          Color.fromRGBO(180, 35, 50, ray.alpha * 0.28),
          Color.fromRGBO(180, 35, 50, ray.alpha * 0.08),
          Colors.transparent,
        ],
      );
      final Path path = Path()
        ..moveTo(start.dx, start.dy)
        ..cubicTo(
          control1.dx,
          control1.dy,
          control2.dx,
          control2.dy,
          end.dx,
          end.dy,
        );
      canvas.drawPath(
        path,
        Paint()
          ..shader = fade.createShader(shaderRect)
          ..style = PaintingStyle.stroke
          ..strokeWidth = ray.width
          ..strokeCap = StrokeCap.round
          ..isAntiAlias = true,
      );
    }
  }

  @override
  bool shouldRepaint(covariant _MonochromeLightPainter oldDelegate) => false;
}

class _RaySpec {
  const _RaySpec(
    this.x0,
    this.y0,
    this.x1,
    this.y1,
    this.x2,
    this.y2,
    this.x3,
    this.y3,
    this.width,
    this.alpha,
  );

  final double x0, y0;
  final double x1, y1;
  final double x2, y2;
  final double x3, y3;
  final double width;
  final double alpha;
}

class _GlowLayer {
  const _GlowLayer(this.y, this.radius, this.alpha);

  final double y;
  final double radius;
  final double alpha;
}
