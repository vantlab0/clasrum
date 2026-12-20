import 'dart:math' as math;
import 'dart:ui' show Size;

import 'board_element.dart';
import 'board_geometry.dart';
import 'board_metrics.dart';

/// Continuous world-coordinate helpers for the infinite horizontal blackboard.
///
/// The board is **one** surface: `y` is fixed to the board height (`0..1`) and
/// `x` grows without bound in board-height units (mirrors backend
/// `app/board/world.py`). There are no visible pages and no vertical camera.
///
/// Legacy lessons stored page-local coordinates (`x`/`w` normalized to the
/// viewport width). They are projected deterministically at read time with
/// [legacyAspect]; the original page index is kept only as historical metadata.
class BoardWorldLayout {
  const BoardWorldLayout._();

  /// Reference viewport aspect assumed for legacy page-local coordinates.
  /// Mirrors backend `LEGACY_ASPECT`.
  static const double legacyAspect = 16.0 / 9.0;

  /// Gap between two migrated legacy workspaces.
  static const double workspaceGap = 0.02;

  /// Smallest advance of an empty legacy workspace.
  static const double minWorkspaceAdvance = 0.30;

  /// A legacy workspace never advances further than one reference viewport.
  static const double maxWorkspaceAdvance = 1.0;

  /// Right margin kept after the last measured legacy content.
  static const double contentRightMargin = 0.04;

  /// Right margin kept after the newest world content.
  static const double worldRightMargin = 0.04;

  // ---------------------------------------------------------------------------
  // Legacy origin migration (identical formula to the backend)
  // ---------------------------------------------------------------------------

  /// Resolves the world origin of every legacy workspace.
  ///
  /// Persisted origins (old page-width units) always win; workspaces that
  /// predate world coordinates are packed from their real content. Origins are
  /// monotonic, so migrated workspaces can never overlap. Returned in world
  /// units (multiplied by [legacyAspect]).
  static Map<int, double> originsFor(
    Iterable<BoardElement> elements, {
    Map<int, double> persisted = const <int, double>{},
  }) {
    final byPage = <int, List<BoardElement>>{};
    var maxPage = 0;
    for (final element in elements) {
      if (!element.isVisible) continue;
      if (element.isWorldSpace) continue;
      byPage.putIfAbsent(element.pageIndex, () => <BoardElement>[]).add(element);
      if (element.pageIndex > maxPage) maxPage = element.pageIndex;
    }
    for (final page in persisted.keys) {
      if (page > maxPage) maxPage = page;
    }
    final origins = <int, double>{};
    var cursor = 0.0;
    for (var page = 0; page <= maxPage; page++) {
      final persistedOrigin = persisted[page];
      final origin = persistedOrigin == null
          ? cursor
          : math.max(cursor, persistedOrigin);
      origins[page] = _r(origin * legacyAspect);
      final nextPersisted = persisted[page + 1];
      if (nextPersisted != null) {
        cursor = math.max(cursor, nextPersisted);
        continue;
      }
      var right = 0.0;
      var hasContent = false;
      for (final element in byPage[page] ?? const <BoardElement>[]) {
        right = math.max(right, localRight(element));
        hasContent = true;
      }
      final advance = !hasContent
          ? minWorkspaceAdvance
          : (right + contentRightMargin)
              .clamp(minWorkspaceAdvance, maxWorkspaceAdvance);
      cursor = origin + advance + workspaceGap;
    }
    return origins;
  }

  static double _r(double value) => (value * 10000).roundToDouble() / 10000;

  // ---------------------------------------------------------------------------
  // Element geometry
  // ---------------------------------------------------------------------------

  /// Best local bounds for [element] without a renderer measurement.
  static BoardRect? localBounds(BoardElement element) {
    final declared = element.declaredBounds;
    if (declared != null && !declared.isEmpty) return declared;
    return BoardBoundsEstimator.estimate(element);
  }

  /// World position explicitly stamped by the backend, if any.
  static BoardPoint? stampedWorldPosition(BoardElement element) {
    if (!element.isWorldSpace) return null;
    final raw = element.payload['world_position'];
    final parsed = BoardPoint.tryParse(raw);
    if (parsed != null) return parsed;
    final x = asDouble(element.payload['world_x']);
    final y = asDouble(element.payload['world_y']);
    if (x != null && y != null) return BoardPoint(x, y);
    return element.position;
  }

  /// Right edge of one element in its own legacy workspace.
  static double localRight(BoardElement element) {
    final position = element.position ?? BoardPoint.zero;
    final bounds = localBounds(element);
    final width = bounds?.w ?? element.size?.w ?? 0.18;
    return position.x + math.max(0.02, width);
  }

  /// World position of [element] given resolved legacy [origins] (world units).
  static BoardPoint worldPositionOf(
    BoardElement element,
    Map<int, double> origins,
  ) {
    final stamped = stampedWorldPosition(element);
    if (stamped != null) return stamped;
    final local = element.position ?? BoardPoint.zero;
    final origin = origins[element.pageIndex] ?? 0.0;
    return BoardPoint(origin + local.x * legacyAspect, local.y);
  }

  /// World size of [element]: legacy widths scale by [legacyAspect].
  static BoardSize worldSizeOf(
    BoardElement element, {
    BoardRect? measured,
  }) {
    final bounds = measured ?? localBounds(element);
    final w = bounds?.w ?? element.size?.w ?? 0.18;
    final h = bounds?.h ?? element.size?.h ?? 0.08;
    if (element.isWorldSpace) return BoardSize(w, h);
    return BoardSize(w * legacyAspect, h);
  }

  /// Union of all visible element bounds in world coordinates.
  static BoardRect? worldBounds(
    Iterable<BoardElement> elements, {
    Map<int, double> origins = const <int, double>{},
  }) {
    BoardRect? union;
    for (final element in elements) {
      if (!element.isVisible) continue;
      final position = worldPositionOf(element, origins);
      final size = worldSizeOf(element);
      final rect = BoardRect(position.x, position.y, size.w, size.h);
      union = union == null ? rect : union.union(rect);
    }
    return union;
  }

  /// Total navigable horizontal extent (at least one viewport).
  static double worldExtent(
    Iterable<BoardElement> elements, {
    Map<int, double> origins = const <int, double>{},
  }) {
    final bounds = worldBounds(elements, origins: origins);
    if (bounds == null || bounds.isEmpty) return 1.0;
    return math.max(1.0, bounds.right + worldRightMargin);
  }

  /// Right edge of the newest visible content, used to follow the lesson.
  static double latestContentX(
    Iterable<BoardElement> elements, {
    Map<int, double> origins = const <int, double>{},
  }) {
    final bounds = worldBounds(elements, origins: origins);
    return bounds == null ? 0.0 : bounds.right;
  }

  // ---------------------------------------------------------------------------
  // Screen hints
  // ---------------------------------------------------------------------------

  /// Rect the tutor avatar covers on a board of [size], in world units.
  ///
  /// The avatar sits bottom-left on wide boards and bottom-right on narrow
  /// ones; the layout engine keeps new content out of it when reported.
  static BoardRect? avatarExclusion(Size size) {
    if (!size.width.isFinite || !size.height.isFinite || size.height <= 0) {
      return null;
    }
    final aspect = size.width / size.height;
    // Same responsive avatar side as BoardProfile.avatarSizePx: the exclusion
    // must track the real overlay or the backend reserves the wrong space.
    final avatarPx =
        (math.min(size.width, size.height) * 0.20).clamp(72.0, 172.0);
    final height = (avatarPx / size.height + 0.03).clamp(0.10, 0.35);
    final width = height * 1.15;
    final x = aspect >= 1.2 ? 0.03 : math.max(0.03, aspect - width - 0.03);
    final y = math.max(0.0, 1.0 - height - 0.02);
    return BoardRect(x, y, width, height);
  }
}
