import 'dart:math' as math;
import 'dart:ui' show Size;

import 'package:flutter/foundation.dart' show immutable;

/// Device class for the teaching board, derived from the actual viewport
/// dimensions (never from a platform name).
enum BoardProfileKind { mobileLandscape, tablet, desktop }

/// Centralized responsive board profile.
///
/// Mirrors `backend/app/board/layout.py:LayoutProfile` exactly; both suites
/// validate their constants against `docs/contracts/event_types.json`.
///
/// World units are board-height units, so the profile changes *relative*
/// typography, column width, margins and reserved control bands -- not the
/// continuous world model.
@immutable
class BoardProfile {
  const BoardProfile._({
    required this.kind,
    required this.viewport,
    required this.textScale,
    required this.columnWidth,
    required this.marginX,
    required this.marginY,
    required this.elementGap,
    required this.sectionGap,
    required this.minTextPx,
    required this.minHeadingPx,
    required this.maxHeadingPx,
    required this.bottomReserved,
    required this.safety,
  });

  factory BoardProfile.forViewport(Size viewport) {
    final width = viewport.width.isFinite && viewport.width > 0 ? viewport.width : 800.0;
    final height = viewport.height.isFinite && viewport.height > 0 ? viewport.height : 600.0;
    final size = Size(width, height);
    if (height <= 520) {
      return BoardProfile._(
        kind: BoardProfileKind.mobileLandscape,
        viewport: size,
        textScale: 1.15,
        columnWidth: 0.74,
        marginX: 0.025,
        marginY: 0.055,
        elementGap: 0.012,
        sectionGap: 0.024,
        minTextPx: 10.5,
        minHeadingPx: 15.0,
        maxHeadingPx: 40.0,
        bottomReserved: 0.12,
        safety: 1.18,
      );
    }
    if (width >= 1200 && height >= 700) {
      return BoardProfile._(
        kind: BoardProfileKind.desktop,
        viewport: size,
        textScale: 1.0,
        columnWidth: 0.62,
        marginX: 0.035,
        marginY: 0.045,
        elementGap: 0.016,
        sectionGap: 0.032,
        minTextPx: 10.0,
        minHeadingPx: 14.0,
        maxHeadingPx: 120.0,
        bottomReserved: 0.0,
        safety: 1.12,
      );
    }
    return BoardProfile._(
      kind: BoardProfileKind.tablet,
      viewport: size,
      textScale: 1.05,
      columnWidth: 0.66,
      marginX: 0.035,
      marginY: 0.045,
      elementGap: 0.015,
      sectionGap: 0.030,
      minTextPx: 10.5,
      minHeadingPx: 15.0,
      maxHeadingPx: 52.0,
      bottomReserved: 0.06,
      safety: 1.14,
    );
  }

  final BoardProfileKind kind;
  final Size viewport;

  /// Relative typography multiplier applied to the base height fractions.
  final double textScale;

  /// Natural reading column in world units (1 unit = board height).
  final double columnWidth;
  final double marginX;
  final double marginY;
  final double elementGap;
  final double sectionGap;

  /// Readability clamps in logical pixels.
  final double minTextPx;
  final double minHeadingPx;
  final double maxHeadingPx;

  /// Vertical band kept clear of board content for bottom overlays.
  final double bottomReserved;

  /// Extra height safety for wrapped text estimates.
  final double safety;

  double get viewportHeight => viewport.height;
  double get viewportWidth => viewport.width;

  String get name => switch (kind) {
        BoardProfileKind.mobileLandscape => 'mobile_landscape',
        BoardProfileKind.tablet => 'tablet',
        BoardProfileKind.desktop => 'desktop',
      };

  /// Viewport-aware font fraction: applies the profile multiplier, then a
  /// pixel floor for readability and a heading ceiling so headings never
  /// dominate a small landscape screen.
  double effectiveFontFraction(double baseFraction, {bool heading = false}) {
    final height = math.max(1.0, viewportHeight);
    var fraction = baseFraction * textScale;
    final px = fraction * height;
    final floor = heading ? minHeadingPx : minTextPx;
    if (px < floor) fraction = floor / height;
    if (heading && px > maxHeadingPx) fraction = maxHeadingPx / height;
    return fraction;
  }

  /// Avatar side in logical pixels: proportional to the viewport with
  /// accessible bounds; desktop keeps today's 172 px.
  double get avatarSizePx =>
      (math.min(viewportWidth, viewportHeight) * 0.20).clamp(72.0, 172.0);

  /// Push-to-talk height: 48 px minimum touch target, 64 px on large boards.
  double get micHeightPx => (viewportHeight * 0.16).clamp(48.0, 64.0);

  /// Listening pill width for the mic.
  double get micListeningWidthPx => micHeightPx * 2.4;
}
