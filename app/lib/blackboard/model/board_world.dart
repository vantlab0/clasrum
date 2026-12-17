import 'dart:math' as math;

import 'board_element.dart';
import 'board_event.dart';
import 'board_geometry.dart';
import 'board_metrics.dart';

/// Continuous world-space layout for the infinite teaching blackboard.
///
/// World units match the renderer's normalized units: `1.0` is one viewport
/// width horizontally and one viewport height vertically. Unlike the legacy
/// page model, world X is a single growing axis: every workspace keeps its
/// content at a stable world origin and new workspace is appended to the
/// right. Origins are persisted with the board document once a workspace is
/// allocated; legacy documents (which only carry `page_index`) are migrated
/// deterministically by packing their real content widths, so no history is
/// lost and no artificial fixed-size page grid is re-created.
class BoardWorldLayout {
  const BoardWorldLayout._();

  /// Breathing room between two adjacent workspaces.
  static const double workspaceGap = 0.02;

  /// Smallest advance of one workspace (an empty or very narrow board still
  /// gets a readable slot instead of collapsing onto its neighbour).
  static const double minWorkspaceAdvance = 0.30;

  /// A single workspace never advances further than one viewport width: the
  /// board is a horizontal world, not a strip of arbitrarily wide pages.
  static const double maxWorkspaceAdvance = 1.0;

  /// Right margin kept after the last measured content.
  static const double contentRightMargin = 0.04;

  // ---------------------------------------------------------------------------
  // Two-lane teaching geometry (normalized inside one workspace).
  // ---------------------------------------------------------------------------

  /// Written explanations (headings, definitions, equations, steps, lists).
  static const double textLaneStart = 0.04;
  static const double textLaneEnd = 0.52;

  /// Diagrams, graphs, charts and other supporting visuals.
  static const double visualLaneStart = 0.54;
  static const double visualLaneEnd = 0.96;

  /// X at which a legacy element is considered to belong to the visual lane.
  static const double laneSplit = 0.53;

  static double get textLaneWidth => textLaneEnd - textLaneStart;

  static double get visualLaneWidth => visualLaneEnd - visualLaneStart;

  /// True for elements that belong in the right-hand visual lane.
  static bool isVisualElement(BoardElement element) {
    switch (element.kind) {
      case BoardEventType.drawLine:
      case BoardEventType.drawShape:
      case BoardEventType.drawPath:
      case BoardEventType.drawArrow:
      case BoardEventType.drawDiagram:
      case BoardEventType.drawPlan:
      case BoardEventType.svgIllustration:
      case BoardEventType.createCoordinateSystem:
      case BoardEventType.plotFunction:
      case BoardEventType.plotPoints:
      case BoardEventType.addGraphLabel:
        return true;
      default:
        return false;
    }
  }

  /// True for written teaching content (left lane).
  static bool isTextElement(BoardElement element) {
    switch (element.kind) {
      case BoardEventType.writeText:
      case BoardEventType.writeHeading:
      case BoardEventType.writeDefinition:
      case BoardEventType.writeBulletList:
      case BoardEventType.writeTable:
      case BoardEventType.writeEquation:
      case BoardEventType.updateText:
      case BoardEventType.updateEquation:
        return true;
      default:
        return false;
    }
  }

  /// Lane name (`text`, `visual` or `annotation`) for [element].
  static String laneFor(BoardElement element) {
    if (element.isAnnotation) return 'annotation';
    if (isVisualElement(element)) return 'visual';
    if (isTextElement(element)) return 'text';
    return 'visual';
  }

  static double laneStartFor(String lane) =>
      lane == 'visual' ? visualLaneStart : textLaneStart;

  // ---------------------------------------------------------------------------
  // World origins
  // ---------------------------------------------------------------------------

  /// Best local bounds for [element] without a renderer measurement.
  static BoardRect? localBounds(BoardElement element) {
    final declared = element.declaredBounds;
    if (declared != null && !declared.isEmpty) return declared;
    return BoardBoundsEstimator.estimate(element);
  }

  /// World position explicitly stamped by the backend on this element, if any.
  static BoardPoint? stampedWorldPosition(BoardElement element) {
    final raw = element.payload['world_position'];
    final parsed = BoardPoint.tryParse(raw);
    if (parsed != null) return parsed;
    final x = asDouble(element.payload['world_x']);
    final y = asDouble(element.payload['world_y']);
    if (x != null && y != null) return BoardPoint(x, y);
    return null;
  }

  /// Local right edge of one element inside its own workspace.
  static double localRight(BoardElement element) {
    final position = element.position ?? BoardPoint.zero;
    final bounds = localBounds(element);
    final width = bounds?.w ?? element.size?.w ?? 0.18;
    return position.x + math.max(0.02, width);
  }

  /// Resolves the world origin of every workspace.
  ///
  /// Persisted origins (written with the workspace allocation event) always
  /// win. Workspaces that predate world coordinates are packed from their
  /// actual content, so a text-only workspace advances by its text width and
  /// a workspace containing a wide diagram advances by the diagram's right
  /// edge. Origins are monotonically increasing, which guarantees that no two
  /// workspaces can overlap.
  static Map<int, double> originsFor(
    Iterable<BoardElement> elements, {
    Map<int, double> persisted = const <int, double>{},
  }) {
    final byPage = <int, List<BoardElement>>{};
    var maxPage = 0;
    for (final element in elements) {
      if (!element.isVisible) continue;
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
      final origin =
          persistedOrigin == null ? cursor : math.max(cursor, persistedOrigin);
      origins[page] = origin;
      // The next workspace's origin is already persisted: no need to measure
      // this one again (long lessons stay O(workspaces), not O(elements)).
      final nextPersisted = persisted[page + 1];
      if (nextPersisted != null) {
        cursor = math.max(cursor, nextPersisted);
        continue;
      }
      var right = 0.0;
      var hasContent = false;
      for (final element in byPage[page] ?? const <BoardElement>[]) {
        final stamped = stampedWorldPosition(element);
        final local = stamped == null
            ? localRight(element)
            : stamped.x - origin + (localBounds(element)?.w ?? 0.18);
        right = math.max(right, local);
        hasContent = true;
      }
      final advance = !hasContent
          ? minWorkspaceAdvance
          : (right + contentRightMargin).clamp(
              minWorkspaceAdvance,
              maxWorkspaceAdvance,
            );
      cursor = origin + advance + workspaceGap;
    }
    return origins;
  }

  /// World position of [element] given resolved [origins].
  static BoardPoint worldPositionOf(
    BoardElement element,
    Map<int, double> origins,
  ) {
    final stamped = stampedWorldPosition(element);
    if (stamped != null) return stamped;
    final local = element.position ?? BoardPoint.zero;
    final origin = origins[element.pageIndex] ?? element.pageIndex.toDouble();
    return BoardPoint(origin + local.x, local.y);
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
      final bounds = localBounds(element);
      final width = bounds?.w ?? element.size?.w ?? 0.18;
      final height = bounds?.h ?? element.size?.h ?? 0.08;
      final rect = BoardRect(position.x, position.y, width, height);
      union = union == null ? rect : union.union(rect);
    }
    return union;
  }

  /// Total scrollable horizontal extent (at least one viewport).
  static double worldExtent(
    Iterable<BoardElement> elements, {
    Map<int, double> origins = const <int, double>{},
  }) {
    final bounds = worldBounds(elements, origins: origins);
    if (bounds == null || bounds.isEmpty) return 1.0;
    return math.max(1.0, bounds.right + contentRightMargin);
  }

  /// Right edge of the newest visible content, used to follow the lesson.
  static double latestContentX(
    Iterable<BoardElement> elements, {
    Map<int, double> origins = const <int, double>{},
  }) {
    final bounds = worldBounds(elements, origins: origins);
    return bounds == null ? 0.0 : bounds.right;
  }

  /// Nearest workspace origin at or left of [worldX], for history navigation.
  static int workspaceAt(double worldX, Map<int, double> origins) {
    var best = 0;
    var bestOrigin = double.negativeInfinity;
    for (final entry in origins.entries) {
      if (entry.value <= worldX + 1e-6 && entry.value >= bestOrigin) {
        bestOrigin = entry.value;
        best = entry.key;
      }
    }
    return best;
  }
}
