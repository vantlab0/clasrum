import 'dart:math' as math;
import 'dart:ui' as ui;

import 'package:flutter/painting.dart';

import '../model/board_element.dart';
import '../model/board_event.dart';
import '../model/board_geometry.dart';
import '../model/board_metrics.dart';
import '../model/board_transform.dart';
import '../model/chalk_palette.dart';
import 'board_render_cache.dart';
import '../render/chalk_text.dart';

/// Computes the small handwriting pen tip in CANVAS PIXELS for the element
/// currently being revealed. Pure layout math; no rendering, no hit testing.
///
/// Text follows actual [ChalkTextLayout] reveal progress (wrapped lines move
/// to the next line naturally; pen is never parked at the end of the block
/// while the first line is still being written). Equations follow the reveal
/// sweep over the equation rect. Drawings follow the actual revealed geometry;
/// shapes use a suitable outline drawing progression. Labels/annotations sweep
/// across their measured box. Always uses the live [transform] so scrolling,
/// zooming and reflow keep the tip aligned.
class WritingPenResolver {
  const WritingPenResolver._();

  static bool isTextKind(BoardEventType kind) {
    switch (kind) {
      case BoardEventType.writeText:
      case BoardEventType.writeHeading:
      case BoardEventType.writeDefinition:
      case BoardEventType.writeBulletList:
      case BoardEventType.updateText:
        return true;
      default:
        return false;
    }
  }

  static bool isDrawingKind(BoardEventType kind) {
    switch (kind) {
      case BoardEventType.drawLine:
      case BoardEventType.drawPath:
      case BoardEventType.drawArrow:
      case BoardEventType.drawShape:
      case BoardEventType.drawDiagram:
        return true;
      default:
        return false;
    }
  }

  static ui.Offset? resolve({
    required BoardElement element,
    required BoardPoint position,
    required double progress,
    required BoardTransform transform,
    required ChalkTextEngine textEngine,
    required BoardBoundsRegistry bounds,
    required bool narrow,
    required String? Function(BoardElement) textForElement,
    required String Function(String) styleForType,
    required int Function(BoardElement) headingLevel,
    required double Function(BoardTransform, Map<String, dynamic>, double, bool) textWrapWidthPx,
  }) {
    final p = progress.clamp(0.0, 1.0);
    if (p >= 1.0) return null;
    final kind = element.kind;
    final payload = element.payload;

    // --- Text kinds -------------------------------------------------------
    if (isTextKind(kind) && !element.isLatex) {
      final text = textForElement(element);
      if (text == null || text.isEmpty) return null;
      // Match blackboard_view.dart's painted text origin (10px right nudge).
      final px = transform.sx(position.x) + 10.0;
      final py = transform.sy(position.y);
      final rawStyle =
          (element.style ?? payload['style'] ?? styleForType(element.type))
              .toString()
              .toLowerCase();
      final styleSpec = ChalkTextStyleSpec.forName(
        rawStyle,
        headingLevel: headingLevel(element),
        definitionTerm: kind == BoardEventType.writeDefinition,
      );
      final fontScale = (payload['font_scale'] as num?)?.toDouble() ?? 1.0;
      final heading = styleSpec.name.startsWith('h') ||
          styleSpec.name == 'heading' ||
          styleSpec.name == 'subheading';
      final fontSizePx = transform.fontPixels(
            styleSpec.heightFraction,
            heading: heading,
          ) *
          fontScale.clamp(0.5, 2.5);
      final maxWidthPx = textWrapWidthPx(transform, payload, px, narrow);
      final alignStr = (payload['align'] as String?) ?? 'left';
      final textAlign = alignStr == 'center'
          ? TextAlign.center
          : alignStr == 'right'
              ? TextAlign.right
              : TextAlign.left;
      final layout = textEngine.layout(
        text: text,
        spec: styleSpec,
        color: ChalkPalette.primary,
        fontSizePx: fontSizePx,
        maxWidthPx: maxWidthPx,
        textAlign: textAlign,
      );
      final edge = layout.revealEdge(p);
      return ui.Offset(px + edge.dx, py + edge.dy);
    }

    // --- Equations --------------------------------------------------------
    if (kind == BoardEventType.writeEquation ||
        kind == BoardEventType.updateEquation ||
        element.isLatex) {
      final px = transform.sx(position.x);
      final py = transform.sy(position.y);
      final estimated = BoardBoundsEstimator.estimate(element);
      final width = element.size?.w ?? estimated?.w ?? 0.34;
      final height = element.size?.h ?? estimated?.h ?? 0.09;
      final rectW = math.max(24.0, transform.worldWidthToPixels(width));
      final rectH = math.max(20.0, transform.worldHeightToPixels(height));
      return ui.Offset(px + rectW * p, py + rectH * 0.5);
    }

    // --- Drawing kinds ----------------------------------------------------
    if (isDrawingKind(kind)) {
      return _drawingTip(element, position, p, transform);
    }

    // --- Labels / annotations / other ------------------------------------
    final size = element.size;
    final px = transform.sx(position.x);
    final py = transform.sy(position.y);
    final measured = bounds[element.elementId];
    final rectW = transform.worldWidthToPixels(measured?.w ?? size?.w ?? 0.2);
    final rectH = transform.worldHeightToPixels(measured?.h ?? size?.h ?? 0.05);
    return ui.Offset(px + rectW * p, py + rectH * 0.5);
  }

  static ui.Offset? _drawingTip(
    BoardElement element,
    BoardPoint position,
    double progress,
    BoardTransform transform,
  ) {
    final kind = element.kind;
    final payload = element.payload;
    ui.Offset toPx(BoardPoint p) => ui.Offset(transform.sx(p.x), transform.sy(p.y));

    if (kind == BoardEventType.drawLine || kind == BoardEventType.drawArrow) {
      final start = BoardPoint.tryParse(payload['start']) ?? BoardPoint.zero;
      final end = BoardPoint.tryParse(payload['end']) ?? BoardPoint.zero;
      if (kind == BoardEventType.drawArrow) {
        final curve = (payload['curve'] as num?)?.toDouble() ?? 0;
        if (curve.abs() > 0.01) {
          final control = BoardPoint(
            start.x + (end.x - start.x) * 0.5 + curve * (start.y - end.y) * 0.3,
            start.y + (end.y - start.y) * 0.5 + curve * (end.x - start.x) * 0.3,
          );
          return _quadPoint(toPx(start), toPx(control), toPx(end), progress);
        }
      }
      return ui.Offset.lerp(toPx(start), toPx(end), progress);
    }

    if (kind == BoardEventType.drawPath) {
      final pts = (payload['points'] as List?)
              ?.whereType<Map<dynamic, dynamic>>()
              .map((e) => BoardPoint.tryParse(e))
              .whereType<BoardPoint>()
              .toList() ??
          const <BoardPoint>[];
      if (pts.length < 2) return null;
      final path = ui.Path()..moveTo(toPx(pts.first).dx, toPx(pts.first).dy);
      for (var i = 1; i < pts.length; i++) {
        path.lineTo(toPx(pts[i]).dx, toPx(pts[i]).dy);
      }
      if (payload['closed'] == true) path.close();
      return pathTipAt(path, progress);
    }

    if (kind == BoardEventType.drawShape) {
      final shapePath = shapeOutlinePath(element, position, transform);
      if (shapePath != null) return pathTipAt(shapePath, progress);
    }

    if (kind == BoardEventType.drawDiagram) {
      final size = element.size ?? const BoardSize(0.2, 0.14);
      final px = transform.sx(position.x);
      final py = transform.sy(position.y);
      final rectW = transform.worldWidthToPixels(size.w);
      final rectH = transform.worldHeightToPixels(size.h);
      return ui.Offset(px + rectW * progress, py + rectH * 0.5);
    }

    return null;
  }

  static ui.Offset? pathTipAt(ui.Path path, double progress) {
    final revealed = ChalkGeometry.revealPath(path, progress);
    ui.Offset? last;
    for (final metric in revealed.computeMetrics()) {
      if (metric.length <= 0) continue;
      final tangent = metric.getTangentForOffset(metric.length);
      if (tangent != null) last = tangent.position;
    }
    if (last != null) return last;
    for (final metric in path.computeMetrics()) {
      final tangent = metric.getTangentForOffset(0);
      if (tangent != null) return tangent.position;
    }
    return null;
  }

  static ui.Offset _quadPoint(ui.Offset p0, ui.Offset c, ui.Offset p1, double t) {
    final mt = 1 - t;
    return ui.Offset(
      mt * mt * p0.dx + 2 * mt * t * c.dx + t * t * p1.dx,
      mt * mt * p0.dy + 2 * mt * t * c.dy + t * t * p1.dy,
    );
  }

  static ui.Path? shapeOutlinePath(
      BoardElement element, BoardPoint position, BoardTransform transform) {
    final payload = element.payload;
    final shape = payload['shape'] as String?;
    final size = element.size ?? const BoardSize(0.2, 0.14);
    final rect = transform.rectToPixels(BoardRect.fromPositionSize(position, size));
    final path = ui.Path();
    switch (shape) {
      case 'rect':
        path.addRRect(ui.RRect.fromRectAndRadius(rect, const ui.Radius.circular(6)));
        break;
      case 'circle':
      case 'ellipse':
        path.addOval(rect);
        break;
      case 'triangle':
        path.addPolygon(
          [ui.Offset(rect.center.dx, rect.top), ui.Offset(rect.right, rect.bottom), ui.Offset(rect.left, rect.bottom)],
          true,
        );
        break;
      case 'rhombus':
        path.addPolygon(
          [ui.Offset(rect.center.dx, rect.top), ui.Offset(rect.right, rect.center.dy), ui.Offset(rect.center.dx, rect.bottom), ui.Offset(rect.left, rect.center.dy)],
          true,
        );
        break;
      case 'cylinder':
        path.addOval(rect);
        break;
      case 'polygon':
      default:
        final pts = (payload['points'] as List?)
                ?.whereType<Map<dynamic, dynamic>>()
                .map((e) => BoardPoint.tryParse(e))
                .whereType<BoardPoint>()
                .map((p) => transform.toPixels(p))
                .toList() ??
            const <ui.Offset>[];
        if (pts.isNotEmpty) {
          path.addPolygon(pts, true);
        } else {
          path.addRect(rect);
        }
        break;
    }
    return path;
  }
}
