import 'dart:math' as math;
import 'dart:ui' show Offset, Rect, Size;

import 'board_geometry.dart';
import 'board_profile.dart';

/// Maps continuous world coordinates to logical pixels inside one padded
/// content rect. This is the **single** transform used by every renderer, hit
/// test and measurement path - never duplicate viewport math elsewhere.
///
/// World model (mirrors backend `app/board/world.py`):
/// * one world unit equals the board viewport **height**, so x and y share one
///   scale and content is never stretched;
/// * `y` is fixed to `[0, 1]`; there is no vertical camera;
/// * `x` is non-negative and unbounded; [cameraX] selects the visible slice.
///
/// [localMode] is used only for generated drawing plans whose payload
/// coordinates are normalized `0..1` inside their own element region: in that
/// mode x maps the region width and y the region height, exactly as before.
class BoardTransform {
  BoardTransform._(
    this.size,
    this.contentRect, {
    this.cameraX = 0.0,
    this.worldRight,
    this.localMode = false,
    required this.profile,
  });

  /// Builds a transform that paints normalized `0..1` coordinates into
  /// [region] of [base]. Used by generated drawing plans, whose payload
  /// coordinates are plan-local while the board element owns the placement.
  factory BoardTransform.forRegion(BoardTransform base, BoardRect region) {
    final left = base.sx(region.x);
    final top = base.sy(region.y);
    return BoardTransform._(
      base.size,
      Rect.fromLTWH(
        left,
        top,
        math.max(1.0, base.worldWidthToPixels(region.w)),
        math.max(1.0, base.worldHeightToPixels(region.h)),
      ),
      localMode: true,
      profile: base.profile,
    );
  }

  /// Builds a transform for [size] with a proportional padding (content inset)
  /// so chalk never touches the physical board edge.
  factory BoardTransform.fromSize(
    Size size, {
    double insetFactor = 0.03,
    double minInset = 10,
    double topExtraInset = 0,
    double cameraX = 0.0,
    double? worldRight,
    BoardProfile? profile,
  }) {
    final width = size.width.isFinite && size.width > 0 ? size.width : 1.0;
    final height = size.height.isFinite && size.height > 0 ? size.height : 1.0;
    if (size.width <= 0 || size.height <= 0) {
      return BoardTransform._(
        Size(width, height),
        Rect.fromLTWH(0, 0, width, height),
        cameraX: cameraX,
        worldRight: worldRight,
        profile: profile ?? BoardProfile.forViewport(Size(width, height)),
      );
    }
    final resolvedProfile = profile ?? BoardProfile.forViewport(Size(width, height));
    final inset = math.max(minInset, math.min(width, height) * insetFactor);
    final rect = Rect.fromLTRB(
      inset,
      inset + topExtraInset,
      math.max(inset + 1, width - inset),
      math.max(inset + 1, height - inset),
    );
    return BoardTransform._(
      Size(width, height),
      rect,
      cameraX: math.max(0.0, cameraX),
      worldRight: worldRight,
      profile: resolvedProfile,
    );
  }

  final Size size;

  /// Responsive typography/column profile for this viewport.
  final BoardProfile profile;

  /// The board drawing area in logical pixels (screen space).
  final Rect contentRect;

  /// World-space x of the visible area's left edge (board-height units).
  final double cameraX;

  /// Right edge of known world content (world units), when known.
  final double? worldRight;

  /// Plan-local mapping mode (x by region width, y by region height).
  final bool localMode;

  double get width => contentRect.width;
  double get height => contentRect.height;

  /// Short edge of the content rect; used for jitter/strokes so the board looks
  /// identical in portrait and landscape.
  double get unit => math.min(width, height);

  /// Pixels per world unit. Uniform: the board height defines the scale.
  double get worldScale => contentRect.height;

  /// Width of the visible world slice in world units.
  double get visibleWidth {
    if (localMode) return 1.0;
    final width = contentRect.width / math.max(1.0, worldScale);
    final right = worldRight;
    return right == null ? width : math.min(width, math.max(width, right - cameraX));
  }

  /// The world rectangle currently visible (y is always the full board).
  BoardRect get visibleWorldRect =>
      BoardRect(cameraX, 0.0, math.max(0.0, visibleWidth), 1.0);

  /// Backward-compatible alias used by older render call sites.
  BoardRect get visibleLogicalRect => visibleWorldRect;

  /// Pixel X for world X, honoring the horizontal camera.
  double sx(double worldX) {
    if (localMode) return contentRect.left + worldX * contentRect.width;
    return contentRect.left + (worldX - cameraX) * worldScale;
  }

  /// Pixel Y for world Y. There is no vertical camera: y is always 0..1.
  double sy(double worldY) => contentRect.top + worldY * contentRect.height;

  Offset toPixels(BoardPoint point) => Offset(sx(point.x), sy(point.y));

  Size sizeToPixels(BoardSize boardSize) => Size(
        worldWidthToPixels(boardSize.w),
        worldHeightToPixels(boardSize.h),
      );

  Rect rectToPixels(BoardRect rect) => Rect.fromLTWH(
        sx(rect.x),
        sy(rect.y),
        worldWidthToPixels(rect.w),
        worldHeightToPixels(rect.h),
      );

  double worldWidthToPixels(double width) =>
      localMode ? width * contentRect.width : width * worldScale;

  double worldHeightToPixels(double height) => height * contentRect.height;

  /// Inverse mapping: pixels -> world coordinates.
  BoardPoint toWorld(Offset pixels) {
    if (localMode) {
      return BoardPoint(
        (pixels.dx - contentRect.left) / math.max(1.0, contentRect.width),
        (pixels.dy - contentRect.top) / math.max(1.0, contentRect.height),
      );
    }
    return BoardPoint(
      (pixels.dx - contentRect.left) / math.max(1.0, worldScale) + cameraX,
      (pixels.dy - contentRect.top) / math.max(1.0, contentRect.height),
    );
  }

  BoardRect worldRect(Rect pixels) => BoardRect(
        (pixels.left - contentRect.left) / math.max(1.0, worldScale) + cameraX,
        (pixels.top - contentRect.top) / math.max(1.0, contentRect.height),
        pixels.width / math.max(1.0, worldScale),
        pixels.height / math.max(1.0, contentRect.height),
      );

  /// Backward-compatible alias: pixels -> board coordinates.
  BoardRect normalizedRect(Rect pixels) => worldRect(pixels);

  /// Backward-compatible alias: pixels -> world coordinates.
  BoardPoint toNormalized(Offset pixels) => toWorld(pixels);

  /// Font size in pixels for a style expressed as a board-height fraction.
  ///
  /// Applies the responsive profile (multiplier + pixel floor/heading cap)
  /// using the same constants as the backend layout engine.
  double fontPixels(double heightFraction, {double fontScale = 1, bool heading = false}) {
    final effective = profile.effectiveFontFraction(
      heightFraction,
      heading: heading,
    );
    return contentRect.height * effective * fontScale;
  }

  /// Stroke width in logical pixels (CONTRACTS bounds stroke widths 0.5..4).
  double strokePixels(double? strokeWidth) =>
      (strokeWidth ?? 1.6).clamp(0.5, 6.0) * (worldScale / math.max(1.0, 400.0)) *
          math.max(1.0, math.min(2.5, unit / 400.0));

  /// Deterministic chalk jitter in logical pixels, normalized by the board unit.
  double jitterPixels(double normalizedJitter) =>
      normalizedJitter * unit;

  bool containsWorld(BoardPoint point) =>
      point.x >= 0 && point.y >= 0 && point.y <= 1.0;

  double distanceWorld(BoardPoint a, BoardPoint b) {
    final dx = (a.x - b.x) * worldScale;
    final dy = (a.y - b.y) * contentRect.height;
    return math.sqrt(dx * dx + dy * dy);
  }

  /// Returns a copy with another horizontal camera position.
  BoardTransform withCamera(double cameraX, {double? worldRight}) =>
      BoardTransform._(
        size,
        contentRect,
        cameraX: math.max(0.0, cameraX),
        worldRight: worldRight ?? this.worldRight,
        localMode: localMode,
        profile: profile,
      );

  BoardTransform copyWithSize(Size newSize, {double insetFactor = 0.03}) =>
      BoardTransform.fromSize(
        newSize,
        insetFactor: insetFactor,
        cameraX: cameraX,
        worldRight: worldRight,
        profile: profile,
      );

  @override
  bool operator ==(Object other) =>
      other is BoardTransform &&
      other.size == size &&
      other.contentRect == contentRect &&
      other.cameraX == cameraX &&
      other.worldRight == worldRight &&
      other.localMode == localMode &&
      other.profile.kind == profile.kind;

  @override
  int get hashCode =>
      Object.hash(size, contentRect, cameraX, worldRight, localMode, profile.kind);

  @override
  String toString() =>
      'BoardTransform(size=$size, content=$contentRect, cameraX=$cameraX, '
      'worldRight=$worldRight, local=$localMode)';
}
