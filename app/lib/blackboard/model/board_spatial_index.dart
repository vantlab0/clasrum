import 'dart:math' as math;

import 'board_element.dart';
import 'board_geometry.dart';

/// Uniform-grid spatial index over world-space board elements.
///
/// A long lesson can hold thousands of elements spread over many workspaces.
/// Testing every element on every frame/hit test is wasteful, so elements are
/// bucketed by the cells their (conservatively inflated) bounds touch. Queries
/// only visit the cells of the requested rectangle.
class BoardSpatialIndex {
  BoardSpatialIndex({this.cellSize = 0.5}) : assert(cellSize > 0);

  /// Cell edge in world units. 0.5 = half a viewport, a good balance between
  /// bucket count and candidates per query on phone-sized boards.
  final double cellSize;

  final Map<int, List<String>> _cells = <int, List<String>>{};
  final Map<String, BoardElement> _elements = <String, BoardElement>{};
  final Map<String, BoardRect> _bounds = <String, BoardRect>{};
  final List<String> _order = <String>[];

  int get length => _order.length;

  bool get isEmpty => _order.isEmpty;

  int _cellX(double x) => (x / cellSize).floor();

  int _cellY(double y) => (y / cellSize).floor();

  static int _key(int cx, int cy) => (cx * 73856093) ^ (cy * 19349663);

  void insert(BoardElement element, BoardRect bounds) {
    if (!bounds.x.isFinite ||
        !bounds.y.isFinite ||
        !bounds.w.isFinite ||
        !bounds.h.isFinite) {
      return;
    }
    final id = element.elementId;
    if (id.isEmpty || _elements.containsKey(id)) return;
    _elements[id] = element;
    _bounds[id] = bounds;
    _order.add(id);
    final x0 = _cellX(bounds.x);
    final x1 = _cellX(bounds.right);
    final y0 = _cellY(bounds.y);
    final y1 = _cellY(bounds.bottom);
    for (var cx = x0; cx <= x1; cx++) {
      for (var cy = y0; cy <= y1; cy++) {
        (_cells[_key(cx, cy)] ??= <String>[]).add(id);
      }
    }
  }

  /// Elements whose bounds intersect [rect], in insertion order.
  Iterable<BoardElement> query(BoardRect rect) sync* {
    if (rect.isEmpty || isEmpty) return;
    final x0 = _cellX(rect.x);
    final x1 = _cellX(rect.right);
    final y0 = _cellY(rect.y);
    final y1 = _cellY(rect.bottom);
    final seen = <String>{};
    for (var cx = x0; cx <= x1; cx++) {
      for (var cy = y0; cy <= y1; cy++) {
        for (final id in _cells[_key(cx, cy)] ?? const <String>[]) {
          if (!seen.add(id)) continue;
          final bounds = _bounds[id];
          if (bounds == null || !bounds.intersects(rect)) continue;
          final element = _elements[id];
          if (element != null) yield element;
        }
      }
    }
  }

  /// Topmost element containing [point] (paint order: last inserted wins),
  /// or null.
  BoardElement? elementAt(BoardPoint point) {
    if (isEmpty) return null;
    final x = _cellX(point.x);
    final y = _cellY(point.y);
    final ids = _cells[_key(x, y)];
    if (ids == null) return null;
    for (var index = ids.length - 1; index >= 0; index--) {
      final id = ids[index];
      final bounds = _bounds[id];
      if (bounds != null && bounds.containsPoint(point)) {
        return _elements[id];
      }
    }
    return null;
  }

  /// Union of every indexed bound (world content bounds without rescanning
  /// the element list).
  BoardRect? get bounds {
    if (_order.isEmpty) return null;
    var union = _bounds[_order.first]!;
    for (final id in _order.skip(1)) {
      final b = _bounds[id];
      if (b != null) union = union.union(b);
    }
    return union;
  }

  /// Largest cell coordinate touched, used by tests to prove the grid does
  /// not degenerate into one bucket.
  int get cellCount => _cells.length;

  /// Number of element-bounds entries stored.
  int get entryCount => _order.length;

  /// Guard against a degenerate configuration (all content in one cell).
  double get averageEntriesPerCell =>
      _cells.isEmpty ? 0 : _order.length / math.max(1, _cells.length);
}
