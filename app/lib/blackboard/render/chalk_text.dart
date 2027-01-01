import 'dart:math' as math;
import 'dart:ui' as ui;

import 'package:flutter/painting.dart';

import '../model/board_geometry.dart';
import '../model/board_metrics.dart';
import '../model/chalk_palette.dart';

/// Bundled chalk fonts (see `app/assets/fonts/README.md`). The renderer always
/// falls back to the platform font when the asset/family is unavailable, so
/// the board still renders in tests or if fonts fail to load.
class ChalkFonts {
  const ChalkFonts._();

  /// Family declared in pubspec.yaml for `PatrickHand-Regular.ttf`.
  static const String script = 'Chalkboard';

  /// Secondary family declared for the optional `Caveat` accent face.
  static const String accent = 'ChalkScript';

  static const List<String> fallback = <String>[
    'ChalkScript',
    'Segoe Print',
    'Comic Sans MS',
  ];

  /// Code-block presentation family (CONTRACTS §3.1 `code` style).
  static const List<String> monospaceFallback = <String>[
    'Courier New',
    'Consolas',
    'monospace',
  ];
}

/// Per-style chalk typography: normalized size + weight/letter spacing/opacity.
class ChalkTextStyleSpec {
  const ChalkTextStyleSpec({
    required this.name,
    required this.heightFraction,
    this.weight = FontWeight.w400,
    this.letterSpacingEm = 0.01,
    this.lineHeight = BoardTextMetrics.lineHeight,
    this.opacity = 1,
    this.monospace = false,
  });

  final String name;

  /// Font size as a fraction of the board content height.
  final double heightFraction;
  final FontWeight weight;
  final double letterSpacingEm;
  final double lineHeight;
  final double opacity;
  final bool monospace;

  static const Map<String, ChalkTextStyleSpec> _specs =
      <String, ChalkTextStyleSpec>{
    // Distinct H1-H6 specs (CONTRACTS §3.1): a level-4 heading must not be
    // visually identical to a level-2 one.
    'h1': ChalkTextStyleSpec(
      name: 'h1',
      heightFraction: 0.05817,
      weight: FontWeight.w700,
      letterSpacingEm: 0.022,
    ),
    'h2': ChalkTextStyleSpec(
      name: 'h2',
      heightFraction: 0.04782,
      weight: FontWeight.w700,
      letterSpacingEm: 0.02,
    ),
    'h3': ChalkTextStyleSpec(
      name: 'h3',
      heightFraction: 0.0414,
      weight: FontWeight.w600,
      letterSpacingEm: 0.018,
    ),
    'h4': ChalkTextStyleSpec(
      name: 'h4',
      heightFraction: 0.03623,
      weight: FontWeight.w600,
      letterSpacingEm: 0.015,
    ),
    'h5': ChalkTextStyleSpec(
      name: 'h5',
      heightFraction: 0.03229,
      weight: FontWeight.w500,
      letterSpacingEm: 0.012,
    ),
    'h6': ChalkTextStyleSpec(
      name: 'h6',
      heightFraction: 0.0285,
      weight: FontWeight.w500,
      letterSpacingEm: 0.01,
    ),
    'heading': ChalkTextStyleSpec(
      name: 'heading',
      heightFraction: 0.05817,
      weight: FontWeight.w700,
      letterSpacingEm: 0.022,
    ),
    'subheading': ChalkTextStyleSpec(
      name: 'subheading',
      heightFraction: 0.04782,
      weight: FontWeight.w700,
      letterSpacingEm: 0.02,
    ),
    'body': ChalkTextStyleSpec(name: 'body', heightFraction: 0.04106),
    'small': ChalkTextStyleSpec(
      name: 'small',
      heightFraction: 0.03231,
      opacity: 0.95,
    ),
    'equation': ChalkTextStyleSpec(
      name: 'equation',
      heightFraction: 0.0475,
      weight: FontWeight.w500,
      letterSpacingEm: 0.005,
    ),
    'definition': ChalkTextStyleSpec(
      name: 'definition',
      heightFraction: 0.04106,
      opacity: 0.98,
    ),
    'definitionTerm': ChalkTextStyleSpec(
      name: 'definitionTerm',
      heightFraction: 0.0475,
      weight: FontWeight.w500,
      letterSpacingEm: 0.015,
    ),
    'bullet': ChalkTextStyleSpec(name: 'bullet', heightFraction: 0.03887),
    'numbered': ChalkTextStyleSpec(name: 'numbered', heightFraction: 0.03887),
    'label': ChalkTextStyleSpec(name: 'label', heightFraction: 0.03024),
    'caption': ChalkTextStyleSpec(
      name: 'caption',
      heightFraction: 0.02806,
      opacity: 0.82,
    ),
    'note': ChalkTextStyleSpec(
      name: 'note',
      heightFraction: 0.0345,
      opacity: 0.9,
    ),
    'code': ChalkTextStyleSpec(
      name: 'code',
      heightFraction: 0.03231,
      monospace: true,
      letterSpacingEm: 0,
      lineHeight: 1.35,
    ),
  };

  /// Style spec for a CONTRACTS §3.1 style name (`heading`, `body`, `code`…).
  static ChalkTextStyleSpec forName(
    String? style, {
    int headingLevel = 2,
    bool definitionTerm = false,
  }) {
    if (definitionTerm) return _specs['definitionTerm']!;
    final normalized = (style ?? 'body').toLowerCase().trim();
    if (normalized == 'heading' || normalized == 'subheading') {
      // H1 was too large; legacy level 1 is rendered at the H2 size.
      final level = headingLevel.clamp(2, 6);
      return _specs['h$level'] ?? _specs['subheading']!;
    }
    if (normalized == 'numbered') return _specs['numbered']!;
    return _specs[normalized] ?? _specs['body']!;
  }

  String get cacheKey =>
      '$name|${heightFraction.toStringAsFixed(4)}|${weight.value}|'
      '${letterSpacingEm.toStringAsFixed(3)}|${lineHeight.toStringAsFixed(2)}|'
      '${opacity.toStringAsFixed(2)}|$monospace';
}

/// One chalk-dust speck generated deterministically for a text layout.
class ChalkSpeck {
  const ChalkSpeck(this.dx, this.dy, this.radius, this.alpha);

  final double dx;
  final double dy;
  final double radius;
  final double alpha;
}

/// A laid-out run of chalk text plus its deterministic dust pattern.
class ChalkTextLayout {
  ChalkTextLayout({
    required this.text,
    required this.painter,
    required this.spec,
    required this.color,
    required this.fontSizePx,
    required this.maxWidthPx,
    required this.grain,
    required this.grainPaths,
    required this.lines,
    required this.revealSpan,
  });

  final String text;
  final TextPainter painter;
  final ChalkTextStyleSpec spec;
  final Color color;
  final double fontSizePx;
  final double maxWidthPx;
  final List<ChalkSpeck> grain;

  /// Specks bucketed by alpha into reusable paths. Painting four to eight
  /// paths per frame replaces one canvas draw call per speck without changing
  /// the deterministic texture.
  final List<ui.Path> grainPaths;

  /// Painter line boxes, used to reveal wrapped text in reading order.
  final List<ui.LineMetrics> lines;

  /// Total horizontal distance of all lines (a short minimum per line so
  /// empty lines still consume a slice of the reveal clock).
  final double revealSpan;

  double get width => painter.width;
  double get height => painter.height;

  /// Clip region for [progress].
  ///
  /// A wrapped run is revealed line by line instead of sweeping one block-wide
  /// vertical band across every line at once. The returned path is a union of
  /// non-overlapping line rectangles; painting the glyph run once through this
  /// clip cannot duplicate a glyph.
  ui.Path revealClip(double progress) {
    final p = progress.clamp(0.0, 1.0);
    final clip = ui.Path();
    final padX = fontSizePx * 0.3;
    final padY = fontSizePx * 0.28;

    if (p >= 1) {
      clip.addRect(Rect.fromLTWH(
        -padX,
        -fontSizePx * 0.45,
        width + padX * 2,
        height + fontSizePx * 0.9,
      ));
      return clip;
    }
    if (p <= 0) return clip;

    var remaining = revealSpan * p;
    for (final line in lines) {
      if (remaining <= 0) break;
      final lineWidth = math.max(line.width, fontSizePx * 0.6);
      final shown = (remaining / lineWidth).clamp(0.0, 1.0);
      clip.addRect(Rect.fromLTWH(
        line.left - padX,
        line.baseline - line.ascent - padY,
        lineWidth * shown + padX * 2,
        line.height + padY * 2,
      ));
      remaining -= lineWidth;
    }
    return clip;
  }

  /// Pixel position of the active chalk-dust edge for [progress].
  ui.Offset revealEdge(double progress) {
    final p = progress.clamp(0.0, 1.0);
    if (lines.isEmpty) {
      return ui.Offset(width * p, height * 0.5);
    }
    var remaining = revealSpan * p;
    var last = lines.last;
    for (final line in lines) {
      last = line;
      final lineWidth = math.max(line.width, fontSizePx * 0.6);
      if (remaining <= lineWidth) {
        return ui.Offset(
          line.left + lineWidth * (remaining / lineWidth).clamp(0.0, 1.0),
          line.baseline - line.ascent + line.height * 0.5,
        );
      }
      remaining -= lineWidth;
    }
    return ui.Offset(
      last.left + math.max(last.width, fontSizePx * 0.6),
      last.baseline - last.ascent + last.height * 0.5,
    );
  }

  void dispose() {
    for (final path in grainPaths) {
      path.reset();
    }
    painter.dispose();
  }
}

/// Measures and paints chalk text with a progressive left→right stroke reveal.
///
/// TextPainters are cached by content/style/color/size/max-width (measurement
/// cache, CONTRACTS §10 render requirements); the progressive reveal clips the
/// already-laid-out glyph run along the writing direction, adds a deterministic
/// dust band at the reveal edge and a soft chalk halo, so it reads as chalk
/// being drawn — never as a whole-widget fade.
class ChalkTextEngine {
  ChalkTextEngine({this.maxCachedLayouts = 128});

  final int maxCachedLayouts;
  final Map<String, ChalkTextLayout> _cache = <String, ChalkTextLayout>{};
  final List<String> _lru = <String>[];

  int get cachedLayoutCount => _cache.length;

  /// Lay out [text]. [maxWidthPx] must be finite and > 0 (pass a large value
  /// when the text should not wrap).
  ChalkTextLayout layout({
    required String text,
    required ChalkTextStyleSpec spec,
    required Color color,
    required double fontSizePx,
    required double maxWidthPx,
    TextAlign textAlign = TextAlign.left,
    bool bold = false,
  }) {
    final safeSize = fontSizePx.clamp(6.0, 200.0);
    final safeWidth =
        maxWidthPx.isFinite && maxWidthPx > 0 ? maxWidthPx : 10000.0;
    // Alpha is a per-frame paint concern, not a layout concern. Keeping it out
    // of the key prevents an animated fade from creating a new TextPainter and
    // grain set on every tick.
    final opaqueColor = color.withValues(alpha: 1.0);
    final key = '${text.length}:${_stableHash(text)}|${spec.cacheKey}|'
        '${opaqueColor.toARGB32()}|${safeSize.toStringAsFixed(2)}|'
        '${safeWidth.round()}|${textAlign.index}|bold=$bold';
    final cached = _cache[key];
    if (cached != null) {
      _touch(key);
      return cached;
    }
    final painter = TextPainter(
      text: TextSpan(
        text: text,
        style: _textStyle(
          spec: spec,
          color: opaqueColor,
          fontSizePx: safeSize,
          bold: bold,
        ),
      ),
      textDirection: TextDirection.ltr,
      textAlign: textAlign,
      maxLines: null,
    )..layout(maxWidth: safeWidth);
    final lines = painter.computeLineMetrics().toList(growable: false);
    final revealSpan = lines.isEmpty
        ? painter.width
        : lines.fold<double>(
            0,
            (sum, line) => sum + math.max(line.width, safeSize * 0.6),
          );
    final grain = _generateGrain(text, spec, painter.width, painter.height, safeSize);
    final layout = ChalkTextLayout(
      text: text,
      painter: painter,
      spec: spec,
      color: opaqueColor,
      fontSizePx: safeSize,
      maxWidthPx: safeWidth,
      grain: grain,
      grainPaths: _bucketGrain(grain),
      lines: lines,
      revealSpan: revealSpan,
    );
    _cache[key] = layout;
    _lru.add(key);
    while (_cache.length > maxCachedLayouts) {
      final oldest = _lru.removeAt(0);
      _cache.remove(oldest)?.dispose();
    }
    return layout;
  }

  /// Convenience measure without retaining the result in the caller.
  Size measure({
    required String text,
    required ChalkTextStyleSpec spec,
    required Color color,
    required double fontSizePx,
    required double maxWidthPx,
    TextAlign textAlign = TextAlign.left,
  }) {
    final layout = this.layout(
      text: text,
      spec: spec,
      color: color,
      fontSizePx: fontSizePx,
      maxWidthPx: maxWidthPx,
      textAlign: textAlign,
    );
    return Size(layout.width, layout.height);
  }

  /// Paints [text] with its reveal [progress] (0 = nothing, 1 = complete).
  ///
  /// [origin] is the top-left pixel anchor. Returns the painted pixel bounds.
  Rect paintText(
    ui.Canvas canvas,
    String text, {
    required Offset origin,
    required ChalkTextStyleSpec spec,
    required Color color,
    required double fontSizePx,
    required double maxWidthPx,
    double progress = 1,
    double opacity = 1,
    TextAlign textAlign = TextAlign.left,
    bool underline = false,
    bool bold = false,
  }) {
    final layout = this.layout(
      text: text,
      spec: spec,
      color: color,
      fontSizePx: fontSizePx,
      maxWidthPx: maxWidthPx,
      textAlign: textAlign,
      bold: bold,
    );
    paintLayout(
      canvas,
      layout,
      origin: origin,
      progress: progress,
      opacity: opacity,
      underline: underline,
    );
    return Rect.fromLTWH(origin.dx, origin.dy, layout.width, layout.height);
  }

  /// Paints an already-laid-out run (avoids re-measuring inside loops).
  void paintLayout(
    ui.Canvas canvas,
    ChalkTextLayout layout, {
    required Offset origin,
    double progress = 1,
    double opacity = 1,
    bool underline = false,
  }) {
    final clamped = progress.clamp(0.0, 1.0);
    if (clamped <= 0.002 || opacity <= 0.002) return;
    canvas.save();
    canvas.translate(origin.dx, origin.dy);
    // One clip region per painted line: wrapped text grows in reading order
    // instead of every line being sliced at the same x at the same instant.
    canvas.clipPath(layout.revealClip(clamped));

    final alpha = opacity * layout.spec.opacity;
    // Paint the glyph run exactly once.  The old "halo" pass painted the same
    // glyphs again beneath the base run, which reads as a dark ghost on the
    // black board.  Chalk texture comes from the deterministic grain/dust band
    // below, not from duplicating the silhouette.
    if (alpha >= 0.999) {
      layout.painter.paint(canvas, Offset.zero);
    } else {
      canvas.saveLayer(
        Rect.fromLTWH(0, 0, layout.width + 2, layout.height + 2),
        Paint()..color = Color.fromRGBO(0, 0, 0, alpha),
      );
      layout.painter.paint(canvas, Offset.zero);
      canvas.restore();
    }

    _paintGrain(canvas, layout, clamped, alpha);

    if (underline) {
      _paintUnderline(canvas, layout, clamped, alpha);
    }
    canvas.restore();
  }

  void _paintGrain(
    ui.Canvas canvas,
    ChalkTextLayout layout,
    double progress,
    double alpha,
  ) {
    // The reveal clip already hides specks outside the written lines, so grain
    // can be drawn in one pass without a second x-threshold per line.
    final edge = layout.revealEdge(progress);
    final paint = Paint()..style = PaintingStyle.fill;
    for (var bucket = 0; bucket < layout.grainPaths.length; bucket++) {
      final bucketAlpha = (bucket + 1) / layout.grainPaths.length;
      paint.color = layout.color.withValues(
        alpha: (bucketAlpha * alpha).clamp(0.0, 1.0),
      );
      canvas.drawPath(layout.grainPaths[bucket], paint);
    }
    if (progress < 1) {
      // Chalk dust band right at the drawing edge: a few short dry strokes.
      final edgePaint = Paint()
        ..strokeWidth = math.max(0.7, layout.fontSizePx * 0.035)
        ..strokeCap = StrokeCap.round
        ..color = layout.color.withValues(alpha: 0.16 * alpha);
      for (var i = 0; i < 5; i++) {
        final y = edge.dy + (i - 2) * layout.fontSizePx * 0.13;
        final length = layout.fontSizePx * (0.22 + (i % 3) * 0.12);
        final startX = edge.dx - length * 0.5;
        canvas.drawLine(
          Offset(startX, y),
          Offset(startX + length, y + layout.fontSizePx * 0.02),
          edgePaint,
        );
      }
    }
  }

  void _paintUnderline(
    ui.Canvas canvas,
    ChalkTextLayout layout,
    double progress,
    double alpha,
  ) {
    final width = layout.width * progress;
    final path = Path();
    final y = layout.painter.height + layout.fontSizePx * 0.12;
    final steps = math.max(2, (width / (layout.fontSizePx * 0.55)).ceil());
    for (var i = 0; i <= steps; i++) {
      final t = i / steps;
      final x = width * t;
      final wobble = math.sin(t * math.pi * 4.3) * layout.fontSizePx * 0.04;
      if (i == 0) {
        path.moveTo(0, y + wobble);
      } else {
        path.lineTo(x, y + wobble);
      }
    }
    final paint = Paint()
      ..style = PaintingStyle.stroke
      ..strokeWidth = math.max(1.0, layout.fontSizePx * 0.055)
      ..strokeCap = StrokeCap.round
      ..color = ChalkPalette.yellow.withValues(alpha: 0.85 * alpha);
    canvas.drawPath(path, paint);
  }

  void clear() {
    for (final layout in _cache.values) {
      layout.dispose();
    }
    _cache.clear();
    _lru.clear();
  }

  void dispose() => clear();

  void _touch(String key) {
    _lru.remove(key);
    _lru.add(key);
  }

  TextStyle _textStyle({
    required ChalkTextStyleSpec spec,
    required Color color,
    required double fontSizePx,
    bool bold = false,
  }) {
    final family = spec.monospace ? 'monospace' : ChalkFonts.script;
    return TextStyle(
      color: color,
      fontSize: fontSizePx,
      fontWeight: bold ? FontWeight.w700 : spec.weight,
      letterSpacing: fontSizePx * spec.letterSpacingEm,
      height: spec.lineHeight,
      fontFamily: family,
      fontFamilyFallback:
          spec.monospace ? ChalkFonts.monospaceFallback : ChalkFonts.fallback,
    );
  }

  static List<ChalkSpeck> _generateGrain(
    String text,
    ChalkTextStyleSpec spec,
    double width,
    double height,
    double fontSizePx,
  ) {
    if (width <= 0 || height <= 0) return const <ChalkSpeck>[];
    // Seed from the full content: same-length lines must not share a speckle
    // pattern and look like duplicated chalk.
    final random = math.Random(_stableHash('$text|${spec.cacheKey}'));
    final count = (text.length * 1.6 + 8).clamp(10, 120).round();
    final specks = <ChalkSpeck>[];
    for (var i = 0; i < count; i++) {
      final dx = random.nextDouble() * width;
      final dy = random.nextDouble() * height;
      final radius = (0.35 + random.nextDouble() * 1.1) *
          (fontSizePx / 32).clamp(0.6, 2.2);
      final alpha = 0.04 + random.nextDouble() * 0.13;
      specks.add(ChalkSpeck(dx, dy, radius, alpha));
    }
    // A few larger dry patches where the chalk skipped.
    for (var i = 0; i < 4; i++) {
      specks.add(
        ChalkSpeck(
          random.nextDouble() * width,
          random.nextDouble() * height,
          (fontSizePx * 0.02) * (0.5 + random.nextDouble()),
          0.035,
        ),
      );
    }
    return List<ChalkSpeck>.unmodifiable(specks);
  }

  static List<ui.Path> _bucketGrain(List<ChalkSpeck> specks) {
    const buckets = 8;
    final paths = List<ui.Path>.generate(buckets, (_) => ui.Path());
    for (final speck in specks) {
      final bucket = (speck.alpha * buckets).round().clamp(1, buckets) - 1;
      paths[bucket].addOval(
        Rect.fromCircle(
          center: Offset(speck.dx, speck.dy),
          radius: speck.radius,
        ),
      );
    }
    return paths;
  }

  static int _stableHash(String value) {
    var hash = 0x811c9dc5;
    for (var i = 0; i < value.length; i++) {
      hash ^= value.codeUnitAt(i);
      hash = (hash * 0x01000193) & 0x7fffffff;
    }
    return hash;
  }
}

/// Normalized geometry helpers shared by text-rendering call sites.
class ChalkGeometry {
  const ChalkGeometry._();

  /// A hand-drawn-ish rectangle path with deterministic corner jitter.
  static Path wobblyRect(Rect rect, {double jitter = 0.6, int seed = 7}) {
    final random = math.Random(seed);
    double j() => (random.nextDouble() - 0.5) * jitter * 2;
    final path = Path();
    final topLeft = Offset(rect.left + j(), rect.top + j());
    final topRight = Offset(rect.right + j(), rect.top + j());
    final bottomRight = Offset(rect.right + j(), rect.bottom + j());
    final bottomLeft = Offset(rect.left + j(), rect.bottom + j());
    path.moveTo(topLeft.dx, topLeft.dy);
    path.quadraticBezierTo(
      rect.center.dx + j(),
      rect.top + j(),
      topRight.dx,
      topRight.dy,
    );
    path.quadraticBezierTo(
      rect.right + j(),
      rect.center.dy + j(),
      bottomRight.dx,
      bottomRight.dy,
    );
    path.quadraticBezierTo(
      rect.center.dx + j(),
      rect.bottom + j(),
      bottomLeft.dx,
      bottomLeft.dy,
    );
    path.quadraticBezierTo(
      rect.left + j(),
      rect.center.dy + j(),
      topLeft.dx,
      topLeft.dy,
    );
    return path;
  }

  /// Hand-drawn ellipse-ish loop (two wobbly halves) for chalk circles.
  static Path wobblyEllipse(Rect rect, {double jitter = 1.2, int seed = 11}) {
    final random = math.Random(seed);
    double j() => (random.nextDouble() - 0.5) * jitter * 2;
    final center = rect.center;
    final path = Path();
    final start = Offset(rect.left + j(), center.dy + j());
    path.moveTo(start.dx, start.dy);
    path.cubicTo(
      rect.left + j(),
      rect.top + j(),
      rect.right + j(),
      rect.top + j(),
      rect.right + j(),
      center.dy + j(),
    );
    path.cubicTo(
      rect.right + j(),
      rect.bottom + j(),
      rect.left + j(),
      rect.bottom + j(),
      start.dx,
      start.dy,
    );
    return path;
  }

  /// Builds a wavy underline path (for highlight/underline annotations).
  static Path wavyLine(Offset start, Offset end, {double amplitude = 1.4}) {
    final path = Path()..moveTo(start.dx, start.dy);
    final length = (end - start).distance;
    final steps = math.max(2, (length / 26).ceil());
    final direction = (end - start) / math.max(length, 1);
    final normal = Offset(-direction.dy, direction.dx);
    for (var i = 1; i <= steps; i++) {
      final t = i / steps;
      final wave = math.sin(t * math.pi * steps * 0.9) * amplitude;
      final point = start + (end - start) * t + normal * wave;
      path.lineTo(point.dx, point.dy);
    }
    return path;
  }

  /// Dashes a path using its metrics (Flutter has no built-in dash pattern).
  static Path dashedPath(Path source, List<double> dashPattern) {
    if (dashPattern.isEmpty) return source;
    final pattern = dashPattern
        .where((value) => value.isFinite && value > 0)
        .toList(growable: false);
    if (pattern.isEmpty) return source;
    final dashed = Path();
    for (final metric in source.computeMetrics()) {
      var distance = 0.0;
      var index = 0;
      while (distance < metric.length) {
        final length = pattern[index % pattern.length];
        final end = math.min(distance + length, metric.length);
        if (index.isEven) {
          dashed.addPath(metric.extractPath(distance, end), Offset.zero);
        }
        distance = end;
        index++;
      }
    }
    return dashed;
  }

  /// Returns the visible prefix of [path] for reveal progress in `[0, 1]`.
  static Path revealPath(Path path, double progress) {
    if (progress >= 1) return path;
    if (progress <= 0) return Path();
    final metrics = path.computeMetrics().toList(growable: false);
    final total = metrics.fold<double>(0, (sum, metric) => sum + metric.length);
    if (total <= 0) return path;
    var remaining = total * progress.clamp(0.0, 1.0);
    final revealed = Path();
    for (final metric in metrics) {
      if (remaining <= 0) break;
      final take = math.min(remaining, metric.length);
      revealed.addPath(metric.extractPath(0, take), Offset.zero);
      remaining -= take;
    }
    return revealed;
  }

  /// Normalized bounds of a pixel rect, clamped to the board.
  static BoardRect normalizedBounds(Rect pixelRect, Rect contentRect) {
    if (contentRect.width <= 0 || contentRect.height <= 0) {
      return BoardRect.zero;
    }
    return BoardRect(
      (pixelRect.left - contentRect.left) / contentRect.width,
      (pixelRect.top - contentRect.top) / contentRect.height,
      pixelRect.width / contentRect.width,
      pixelRect.height / contentRect.height,
    ).clamp01();
  }
}
