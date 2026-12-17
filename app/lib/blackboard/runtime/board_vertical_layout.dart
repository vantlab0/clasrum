import 'dart:math' as math;
import 'dart:ui' show Size;

import '../model/board_document.dart';
import '../model/board_element.dart';
import '../model/board_event.dart';
import '../model/board_geometry.dart';

/// Measured normalized bounds for an element. Text uses the chalk engine's
/// `TextPainter` result; everything else uses the render cache or estimator.
typedef BoardMeasuredBounds = BoardRect? Function(BoardElement element);

/// Client-side vertical reading mode for narrow (phone portrait) boards.
///
/// The backend still owns authoritative placement and snapshots. This is a purely
/// visual reflow of the same document: elements are sorted by their original
/// `y`, stacked top-to-bottom using measured heights, and lightly shifted in x
/// so nothing sits half off the screen. The document/sequence is never changed,
/// so replay and the server layout stay untouched.
class BoardVerticalLayout {
  const BoardVerticalLayout._();

  /// Portrait-ish viewports get vertical reading mode only on tablets.
  static const double aspectRatioThreshold = 0.8;

  /// Shortest viewport side (logical px) at or above which a portrait screen
  /// is a tablet. Phones never use the vertical layout: the live classroom is
  /// landscape-first (see `DeviceOrientationPolicy`), so a portrait phone
  /// shows the rotate-device screen instead of a rearranged board.
  static const double tabletMinShortestSide = 600.0;

  static const double sideMargin = 0.05; // ~90% content width on mobile
  static const double topMargin = 0.05;
  static const double blockGap = 0.024;

  /// True for portrait-shaped viewports (regardless of device class).
  static bool isPortraitViewport(Size size) =>
      size.height > 0 && size.width / size.height < aspectRatioThreshold;

  /// True when the board should reflow into a vertical reading layout.
  /// Tablets in portrait keep it; phones never do.
  static bool isNarrow(Size size) =>
      isPortraitViewport(size) &&
      math.min(size.width, size.height) >= tabletMinShortestSide;

  /// Normalized rect (board coordinates) occupied by the tutor avatar
  /// overlay: [avatarSize] square at the left edge, [bottomGap] above the
  /// safe-area bottom. Board content must never be placed inside it.
  ///
  /// The rect is inset to the avatar CIRCLE inscribed in its square box
  /// (15% each side): only the circle itself is off-limits — the corners
  /// and surrounding area beside/above the avatar stay writable.
  static BoardRect avatarExclusionFor({
    required Size screenSize,
    required double bottomPadding,
    double avatarSize = 172,
    double left = 4,
    double bottomGap = 48,
  }) {
    if (screenSize.width <= 0 || screenSize.height <= 0) {
      return const BoardRect(0, 0, 0, 0);
    }
    final inset = avatarSize * 0.15;
    final bottomPx = bottomPadding + bottomGap + avatarSize;
    final y = (screenSize.height - bottomPx) / screenSize.height;
    final x = (left + inset) / screenSize.width;
    final top = (y * screenSize.height + inset) / screenSize.height;
    return BoardRect(
      x,
      top.clamp(-1.0, 1.0),
      (avatarSize - inset * 2) / screenSize.width,
      (avatarSize - inset * 2) / screenSize.height,
    );
  }

  /// Returns normalized target positions keyed by element id. An empty map means
  /// "use the authoritative position" (desktop or nothing to reflow).
  static Map<String, BoardPoint> positions({
    required BoardDocument document,
    required BoardMeasuredBounds boundsOf,
    required bool narrow,
    BoardRect? exclusionRect,
  }) {
    if (!narrow) return const <String, BoardPoint>{};

    final candidates = <BoardElement>[];
    for (final element in document.visibleElements) {
      if (!_isBlockContent(element)) continue;
      final parentId = element.parentId;
      final parent =
          (parentId == null || parentId.isEmpty) ? null : document[parentId];
      final groupId = element.groupId ?? '';
      // Child labels/ticks follow their parent's block displacement. Members of
      // a *different* group keep their group placement instead of being pulled
      // away by an ungrouped parent.
      if (parent != null &&
          (groupId.isEmpty || groupId == (parent.groupId ?? ''))) {
        continue;
      }
      candidates.add(element);
    }
    if (candidates.isEmpty) return const <String, BoardPoint>{};

    final grouped = <String, List<BoardElement>>{};
    final blocks = <_Block>[];
    for (final element in candidates) {
      final groupId = element.groupId;
      if (groupId != null && groupId.isNotEmpty) {
        grouped.putIfAbsent(groupId, () => <BoardElement>[]).add(element);
      } else {
        blocks.add(_makeBlock(<BoardElement>[element], boundsOf));
      }
    }
    for (final members in grouped.values) {
      blocks.add(_makeBlock(members, boundsOf));
    }
    blocks.sort((a, b) {
      final order = a.top.compareTo(b.top);
      return order != 0 ? order : a.left.compareTo(b.left);
    });

    final positions = <String, BoardPoint>{};
    const maxWidth = 1.0 - 2 * sideMargin;
    var cursor = topMargin;
    for (final block in blocks) {
      // Keep stacking even past the first screen: the viewport owns virtual
      // vertical scrolling, so y > 1 is valid board space.
      final width = block.width.clamp(0.08, maxWidth);
      // Keep a sensible original x when it already fits; otherwise left-align.
      var x = block.left;
      if (x < sideMargin || x + width > 1.0 - sideMargin) {
        x = sideMargin;
      } else {
        x = x.clamp(sideMargin, 1.0 - sideMargin - width);
      }
      // Avatar exclusion: a block that would land under the avatar first
      // tries the free space immediately right of it (side switch); if
      // that cannot fit its width, it drops below the exclusion zone.
      if (exclusionRect != null && !exclusionRect.isEmpty) {
        final ex = exclusionRect;
        final blockRect = BoardRect(x, cursor, width, block.height);
        if (blockRect.intersects(ex)) {
          final rightX = ex.right + 0.014;
          if (rightX + width <= 1.0 - sideMargin) {
            x = rightX;
          } else {
            cursor = ex.bottom + 0.014;
          }
        }
      }
      final dx = x - block.left;
      final dy = cursor - block.top;
      for (final element in block.members) {
        final original = element.position ?? BoardPoint.zero;
        positions[element.elementId] = BoardPoint(
          original.x + dx,
          original.y + dy,
        );
      }
      cursor += math.max(0.0, block.height) + blockGap;
    }

    // Children that were not already placed by a group inherit their parent's
    // displacement. Iterate until stable so deeply nested diagrams (stage ->
    // node -> label -> axis tick) follow the same reflow; a bounded pass count
    // also guards against malformed parent cycles.
    final maxPasses = document.visibleElements.length + 1;
    for (var pass = 0; pass < maxPasses; pass++) {
      var changed = false;
      for (final element in document.visibleElements) {
        if (positions.containsKey(element.elementId)) continue;
        final parentId = element.parentId;
        if (parentId == null || parentId.isEmpty) continue;
        final parentTarget = positions[parentId];
        final parentOriginal = document[parentId]?.position;
        if (parentTarget == null || parentOriginal == null) continue;
        final original = element.position ?? BoardPoint.zero;
        positions[element.elementId] = BoardPoint(
          original.x + parentTarget.x - parentOriginal.x,
          original.y + parentTarget.y - parentOriginal.y,
        );
        changed = true;
      }
      if (!changed) break;
    }
    return positions;
  }

  static bool _isBlockContent(BoardElement element) {
    if (element.isAnnotation) return false;
    switch (element.kind) {
      case BoardEventType.viewportFocus:
      case BoardEventType.clear:
      case BoardEventType.erase:
      case BoardEventType.eraseElement:
      case BoardEventType.moveElement:
      case BoardEventType.unknown:
        return false;
      default:
        return true;
    }
  }

  static _Block _makeBlock(
    List<BoardElement> members,
    BoardMeasuredBounds boundsOf,
  ) {
    var left = 1.0;
    var top = 1.0;
    var right = 0.0;
    var bottom = 0.0;
    for (final element in members) {
      final original = element.position ?? BoardPoint.zero;
      final measured = boundsOf(element);
      final width = measured?.w ?? element.size?.w ?? 0.2;
      final height = measured?.h ?? element.size?.h ?? 0.08;
      left = math.min(left, original.x);
      top = math.min(top, original.y);
      right = math.max(right, original.x + width);
      bottom = math.max(bottom, original.y + height);
    }
    return _Block(
      members: members,
      top: top,
      left: left,
      width: math.max(0.08, right - left),
      height: math.max(0.03, bottom - top),
    );
  }
}

class _Block {
  const _Block({
    required this.members,
    required this.top,
    required this.left,
    required this.width,
    required this.height,
  });

  final List<BoardElement> members;
  final double top;
  final double left;
  final double width;
  final double height;
}
