import 'dart:math' as math;
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:flutter_math_fork/flutter_math.dart';
import 'package:flutter_math_fork/tex.dart';

import 'model/board_document.dart';
import 'model/board_element.dart';
import 'model/board_event.dart';
import 'model/board_geometry.dart';
import 'model/board_metrics.dart';
import 'model/board_table.dart';
import 'model/board_text_segments.dart';
import 'model/board_transform.dart';
import 'model/chalk_palette.dart';
import 'model/drawing_plan.dart';
import 'render/chalk_text.dart';
import 'render/board_render_cache.dart';
import 'render/generative_renderer.dart';
import 'render/legacy_drawing_renderer.dart';
import 'render/svg_picture_cache.dart';
import 'runtime/speech_word_highlight.dart';
import 'render/writing_pen.dart';
import 'runtime/animation_scheduler.dart';
import 'runtime/blackboard_controller.dart';
import 'runtime/board_viewport_controller.dart';
import 'runtime/board_vertical_layout.dart';

/// True when a `draw_diagram` payload uses the legacy step list.
///
/// `steps` and `nodes`/`edges` are alternative encodings of the same diagram;
/// dispatching both would paint the same logical element twice.
bool boardDiagramUsesLegacySteps(Map<String, dynamic> payload) =>
    (payload['steps'] as List?)?.isNotEmpty ?? false;

/// Small breathing room around painted chalk text, in logical pixels.
const double _textPaddingPx = 4.0;

/// Nudge all painted board text slightly right so it does not hug the edge.
const double _textInkOffsetPx = 10.0;

/// On narrow screens never let an explicit (often tiny backend column) wrap
/// width squeeze prose into a tall stack. The board is reflowed vertically, so
/// a generous width is safe and keeps every line readable.
const double _narrowMinWrapFraction = 0.90;

bool _isNarrowBoard(Size size) => BoardVerticalLayout.isNarrow(size);

String? _textForTextElement(BoardElement element) {
  final payload = element.payload;
  final text = payload['text'] as String?;
  if (text != null && text.isNotEmpty) return text;
  if (payload.containsKey('term') && payload.containsKey('text')) {
    return '${payload['term']}: ${payload['text']}';
  }
  if (payload.containsKey('items')) {
    final items = payload['items'];
    if (items is List) return items.join('\n');
  }
  return null;
}

String _styleForType(String type) {
  switch (type) {
    case 'write_heading':
      return 'heading';
    case 'write_definition':
      return 'definition';
    case 'write_bullet_list':
      return 'bullet';
    default:
      return 'body';
  }
}

int _headingLevel(BoardElement element) {
  final raw = element.payload['heading_level'] ??
      element.payload['level'] ??
      element.payload['style'];
  if (raw is String) {
    final value = raw.toLowerCase();
    if (value.length == 2 && value[0] == 'h') {
      return (int.tryParse(value[1]) ?? 1).clamp(1, 6);
    }
  }
  return (asDouble(raw)?.round() ?? 1).clamp(1, 6);
}

/// Logical-pixel wrap width shared by painting and measurement so the reflow
/// heights always match the chalk that is actually drawn.
double _textWrapWidthPx({
  required BoardTransform transform,
  required Map<String, dynamic> payload,
  required double originPx,
  required bool narrow,
}) {
  final maxWidthNorm = (payload['max_width'] as num?)?.toDouble();
  final scaledWidth = transform.width * transform.viewportScale;
  // The right edge of the *viewport* is independent of pan offset. Using
  // sx(1.0) here collapses the wrap width after a rightward pan and turns one
  // line of prose into a huge stack of stale measured bounds.
  final viewportRightPx = transform.contentRect.right;
  var width = maxWidthNorm != null
      ? maxWidthNorm * scaledWidth - 2 * _textPaddingPx
      : viewportRightPx - originPx - 2 * _textPaddingPx;
  if (narrow && width < scaledWidth * _narrowMinWrapFraction) {
    width = scaledWidth * _narrowMinWrapFraction;
  }
  return width.clamp(40.0, scaledWidth);
}

/// Real measured size for reflow. Text is measured with the same chalk engine
/// and the same narrow wrap width the painter will use, so stacked blocks get
/// their true height on the very first frame (no extra paint pass needed).
BoardRect? _boundsForVerticalReflow({
  required BoardElement element,
  required BoardTransform transform,
  required bool narrow,
  required ChalkTextEngine textEngine,
  required BoardBoundsRegistry bounds,
}) {
  final cached = bounds[element.elementId];
  final text = _textForTextElement(element);
  if (!narrow || text == null || text.isEmpty || element.isLatex) {
    return cached ?? BoardBoundsEstimator.estimate(element);
  }
  final rawStyle =
      (element.style ?? element.payload['style'] ?? _styleForType(element.type))
          .toString()
          .toLowerCase();
  final spec = ChalkTextStyleSpec.forName(
    rawStyle,
    headingLevel: _headingLevel(element),
    definitionTerm: element.type == BoardEventType.writeDefinition.wireName,
  );
  final fontScale = (element.payload['font_scale'] as num?)?.toDouble() ?? 1.0;
  final fontSizePx =
      transform.fontPixels(spec.heightFraction) * fontScale.clamp(0.5, 2.5);
  final wrapPx = _textWrapWidthPx(
    transform: transform,
    payload: element.payload,
    originPx: transform.sx(BoardVerticalLayout.sideMargin),
    narrow: true,
  );
  final align = element.payload['align']?.toString();
  final textAlign = align == 'center'
      ? TextAlign.center
      : align == 'right'
          ? TextAlign.right
          : TextAlign.left;
  final sizePx = textEngine.measure(
    text: text,
    spec: spec,
    color: ChalkPalette.resolve(element.color),
    fontSizePx: fontSizePx,
    maxWidthPx: wrapPx,
    textAlign: textAlign,
  );
  return transform.normalizedRect(
    Rect.fromLTWH(0, 0, sizePx.width, sizePx.height),
  );
}

/// The tutorial board widget (CONTRACTS §10).
///
/// Six layered [CustomPainter]s — background, text, equation, drawing, graph,
/// annotations — all reading from one [BlackboardController]. Coordinates are
/// normalized [0,1] and mapped to pixels via a single [BoardTransform] (content
/// rect with padding). No WebView, no HTML canvas, no screenshots.
class BlackboardView extends StatelessWidget {
  const BlackboardView({
    super.key,
    required this.controller,
    this.interactive = true,
    this.viewportController,
    this.avatarExclusion,
    this.canvasMode = false,
  });

  final BlackboardController controller;
  final bool interactive;
  final BoardViewportController? viewportController;

  /// Render every preserved page side by side on one horizontal canvas.
  final bool canvasMode;

  /// Normalized rect occupied by the tutor avatar overlay. Narrow-screen
  /// reflow keeps content out of it (right-side switch, else below it).
  final BoardRect? avatarExclusion;

  /// Elements actually sent to a canvas in the most recent paint. Exposed for
  /// culling regressions without depending on the private painter type.
  static int get debugPaintedElementCount =>
      _BoardPainter.debugPaintedElementCount;
  static set debugPaintedElementCount(int value) =>
      _BoardPainter.debugPaintedElementCount = value;

  @override
  Widget build(BuildContext context) {
    // SVG illustrations decode asynchronously; repaint when a picture is ready.
    SvgPictureCache.instance.onChanged = controller.notifyRepaint;
    final viewport = viewportController;
    final repaint = viewport == null
        ? controller.repaint
        : _CombinedListenable(<Listenable>[
            controller.repaint,
            viewport,
          ]);

    return ListenableBuilder(
      listenable: repaint,
      builder: (context, _) {
        return LayoutBuilder(
          builder: (context, constraints) {
            final size = Size(
              constraints.maxWidth.isFinite ? constraints.maxWidth : 600,
              constraints.maxHeight.isFinite ? constraints.maxHeight : 400,
            );
            var transform = BoardTransform.fromSize(size);
            final viewport = viewportController;
            if (viewport != null) {
              transform = transform.withViewport(
                offset: viewport.offset,
                scale: viewport.scale,
                logicalExtent: viewport.contentExtent,
                horizontalExtent: viewport.horizontalExtent,
              );
            }
            final document =
                canvasMode ? controller.document.asCanvas() : controller.document;
            // Vertical reading reflow is for a single legacy board page only.
            // The continuous world keeps its two-lane authoritative layout and
            // is navigated by pan/zoom on every device class.
            final narrow = _isNarrowBoard(size) && !canvasMode;
            final reflow = BoardVerticalLayout.positions(
              document: document,
              narrow: narrow,
              exclusionRect: avatarExclusion,
              boundsOf: (element) => _boundsForVerticalReflow(
                element: element,
                transform: transform,
                narrow: narrow,
                textEngine: controller.renderCache.textEngine,
                bounds: controller.renderCache.bounds,
              ),
            );

            return Stack(
              clipBehavior: Clip.hardEdge,
              children: <Widget>[
                CustomPaint(
                  size: size,
                  painter: _BoardPainter(
                    document: document,
                    transform: transform,
                    animations: controller.animations,
                    controller: controller,
                    bounds: controller.renderCache.bounds,
                    interactive: interactive,
                    textEngine: controller.renderCache.textEngine,
                    geometryCache: controller.renderCache.geometry,
                    layerPictures: controller.renderCache.layerPictures,
                    reflow: reflow,
                    narrow: narrow,
                    speechTokenHighlights: controller.speechTokenHighlights,
                  ),
                ),
                // LaTeX elements are real flutter_math_fork widgets layered on
                // the same normalized transform. The canvas painter still owns
                // every other layer and owns measured bounds for annotations.
                Positioned.fill(
                  child: _LatexOverlay(
                    controller: controller,
                    document: document,
                    transform: transform,
                    reflow: reflow,
                    speechTokenHighlights: controller.speechTokenHighlights,
                  ),
                ),
              ],
            );
          },
        );
      },
    );
  }
}

/// Merges multiple [Listenable]s into one so a single [ListenableBuilder] can
/// repaint when any source notifies.
class _CombinedListenable extends Listenable {
  _CombinedListenable(this.listenables);

  final List<Listenable> listenables;

  @override
  void addListener(void Function() listener) {
    for (final l in listenables) {
      l.addListener(listener);
    }
  }

  @override
  void removeListener(void Function() listener) {
    for (final l in listenables) {
      l.removeListener(listener);
    }
  }
}

/// Renders LaTeX equations with flutter_math_fork on top of the canvas board.
///
typedef _EquationSizeCallback = void Function(Size size);

/// Publishes the real laid-out size of a `flutter_math_fork` widget. Equations
/// cannot be measured by the canvas painter, so their bounds must come from the
/// overlay's layout pass instead of an estimator.
class _MeasuredEquation extends SingleChildRenderObjectWidget {
  const _MeasuredEquation({
    super.key,
    required this.onMeasured,
    required Widget child,
  }) : super(child: child);

  final _EquationSizeCallback onMeasured;

  @override
  RenderObject createRenderObject(BuildContext context) =>
      _RenderMeasuredEquation(onMeasured: onMeasured);

  @override
  void updateRenderObject(
    BuildContext context,
    covariant _RenderMeasuredEquation renderObject,
  ) {
    renderObject.onMeasured = onMeasured;
  }
}

class _RenderMeasuredEquation extends RenderProxyBox {
  _RenderMeasuredEquation({required _EquationSizeCallback onMeasured})
      : _onMeasured = onMeasured;

  _EquationSizeCallback _onMeasured;
  Size _lastNotifiedSize = Size.zero;
  _EquationSizeCallback? _lastNotifiedCallback;

  set onMeasured(_EquationSizeCallback value) {
    if (_onMeasured == value) return;
    _onMeasured = value;
    markNeedsLayout();
  }

  @override
  void performLayout() {
    super.performLayout();
    // The callback closure changes on every rebuild when the viewport moves,
    // even when the intrinsic formula size does not. Re-publish so bounds
    // follow the new rect.
    if (size == _lastNotifiedSize &&
        identical(_lastNotifiedCallback, _onMeasured)) {
      return;
    }
    _lastNotifiedSize = size;
    _lastNotifiedCallback = _onMeasured;
    _onMeasured(size);
  }

  @override
  void detach() {
    _lastNotifiedSize = Size.zero;
    _lastNotifiedCallback = null;
    super.detach();
  }
}

/// Parsed syntax trees are cached by source string: animation frames only
/// rebuild clip rectangles, they do not reparse TeX on every repaint.
class _LatexOverlay extends StatefulWidget {
  const _LatexOverlay({
    required this.controller,
    required this.document,
    required this.transform,
    required this.reflow,
    this.speechTokenHighlights = const <String, Set<int>>{},
  });

  final BlackboardController controller;
  final BoardDocument document;
  final BoardTransform transform;
  final Map<String, BoardPoint> reflow;

  /// Live speech-highlight state (elementId → matched token indexes).
  final Map<String, Set<int>> speechTokenHighlights;

  @override
  State<_LatexOverlay> createState() => _LatexOverlayState();
}

class _LatexOverlayState extends State<_LatexOverlay> {
  @override
  Widget build(BuildContext context) {
    final document = widget.document;
    // Only the visible world slice can produce pixels. Querying the spatial
    // index keeps this rebuild proportional to the screen, not the lesson.
    final visible = widget.transform.visibleLogicalRect.inflate(0.10);
    final candidates = <BoardElement>[
      ...document.elementsForLayerInRect(2, visible),
      ...document.elementsForLayerInRect(3, visible),
    ];
    final equations = candidates
        .where((e) => e.isLatex || e.hasRichText || e.isTable)
        .toList(growable: false);
    return IgnorePointer(
      child: Stack(
        clipBehavior: Clip.hardEdge,
        children: <Widget>[
          for (final element in equations) _equation(element),
        ],
      ),
    );
  }

  Widget _equation(BoardElement element) {
    if (element.isTable) return _table(element);
    if (element.hasRichText) {
      final segments = element.textSegments;
      final hasMath = segments.any((s) => s.isMath);
      final hasProse =
          segments.any((s) => !s.isMath && s.text.trim().isNotEmpty);
      // Prose + math (e.g. "Final answer: \(...\)") must go through the
      // rich renderer; whole-element LaTeX would mangle the prose.
      if (!element.isLatex || (hasMath && hasProse)) {
        return _richElement(element);
      }
    }
    final expression =
        (element.latex ?? element.payload['text']?.toString() ?? '').trim();
    if (expression.isEmpty) return const SizedBox.shrink();

    final position = widget.controller.animations.resolvedPosition(
      element.elementId,
      widget.reflow[element.elementId] ?? element.position ?? BoardPoint.zero,
    );
    final estimated = BoardBoundsEstimator.estimate(element);
    final width = element.size?.w ?? estimated?.w ?? 0.34;
    final height = element.size?.h ?? estimated?.h ?? 0.09;
    final rect = Rect.fromLTWH(
      widget.transform.sx(position.x),
      widget.transform.sy(position.y),
      math.max(24.0,
          width * widget.transform.width * widget.transform.viewportScale),
      math.max(
        20.0,
        height * widget.transform.height * widget.transform.viewportScale,
      ),
    );
    final progress = widget.controller.animations
        .progress(element.elementId)
        .clamp(0.0, 1.0);
    final color = ChalkPalette.resolve(element.color);
    final fontScale =
        (element.payload['font_scale'] as num?)?.toDouble() ?? 1.0;
    final fontSize = widget.transform.fontPixels(0.034, fontScale: fontScale);

    return Positioned.fromRect(
      rect: rect,
      child: ClipRect(
        clipper: _ProgressiveRevealClipper(progress),
        child: SizedBox.expand(
          child: FittedBox(
            fit: BoxFit.scaleDown,
            alignment: Alignment.topLeft,
            child: _MeasuredEquation(
              key: ValueKey<String>(element.elementId),
              onMeasured: (measured) {
                // FittedBox(scaleDown) never enlarges and may shrink the
                // formula into the allocated rect. Publish the painted size,
                // not the unscaled intrinsic size.
                final fit = measured.width <= 0 || measured.height <= 0
                    ? 0.0
                    : math
                        .min(
                          rect.width / measured.width,
                          rect.height / measured.height,
                        )
                        .clamp(0.0, 1.0);
                widget.controller.renderCache.bounds.put(
                  element.elementId,
                  widget.transform.normalizedRect(
                    ui.Rect.fromLTWH(
                      rect.left,
                      rect.top,
                      measured.width * fit,
                      measured.height * fit,
                    ),
                  ),
                );
              },
              child: (widget.speechTokenHighlights[element.elementId] ??
                          const <int>{})
                      .isEmpty
                  ? _mathWidget(expression, fontSize, color)
                  : Container(
                      decoration: BoxDecoration(
                        color: const Color(0x40FFC93C),
                        borderRadius: BorderRadius.circular(4),
                      ),
                      padding: const EdgeInsets.symmetric(
                          horizontal: 3, vertical: 1),
                      child: _mathWidget(expression, fontSize, color),
                    ),
            ),
          ),
        ),
      ),
    );
  }

  /// Structured table (`write_table`): native Flutter table with chalk text and
  /// LaTeX cells. Wide tables scale down inside their reserved board rect.
  Widget _table(BoardElement element) {
    final data = element.table;
    if (data == null || !data.isValid) return const SizedBox.shrink();
    final position = widget.controller.animations.resolvedPosition(
      element.elementId,
      widget.reflow[element.elementId] ?? element.position ?? BoardPoint.zero,
    );
    final estimated = BoardBoundsEstimator.estimate(element);
    final width = element.size?.w ?? estimated?.w ?? 0.6;
    final height = element.size?.h ?? estimated?.h ?? 0.28;
    final rect = Rect.fromLTWH(
      widget.transform.sx(position.x),
      widget.transform.sy(position.y),
      math.max(24.0, width * widget.transform.width * widget.transform.viewportScale),
      math.max(20.0, height * widget.transform.height * widget.transform.viewportScale),
    );
    final progress =
        widget.controller.animations.progress(element.elementId).clamp(0.0, 1.0);
    final color = ChalkPalette.resolve(element.color);
    final fontSize = widget.transform.fontPixels(0.024).clamp(8.0, 40.0);
    widget.controller.renderCache.bounds.put(
      element.elementId,
      widget.transform.normalizedRect(rect),
    );
    final flexTotal =
        data.columns.fold<double>(0.0, (sum, column) => sum + column.flex);
    final intrinsicWidth = math.max(rect.width, flexTotal * 110.0);

    return Positioned.fromRect(
      rect: rect,
      child: ClipRect(
        clipper: _ProgressiveRevealClipper(progress),
        child: FittedBox(
          fit: BoxFit.scaleDown,
          alignment: Alignment.topLeft,
          child: SizedBox(
            width: intrinsicWidth,
            child: _tableView(data, fontSize, color),
          ),
        ),
      ),
    );
  }

  Widget _tableView(BoardTableData data, double fontSize, Color color) {
    TableRow buildRow(int index, BoardTableRow row) {
      final isHeader = data.header && index == 0;
      return TableRow(
        children: <Widget>[
          for (final cell in row.cells)
            Padding(
              padding: EdgeInsets.symmetric(
                horizontal: data.padding,
                vertical: data.padding * 0.6,
              ),
              child: Align(
                alignment: switch (cell.alignment ?? 'left') {
                  'center' => Alignment.center,
                  'right' => Alignment.centerRight,
                  _ => Alignment.centerLeft,
                },
                child: cell.hasLatex
                    ? _mathWidget(cell.latex!, fontSize, color)
                    : Text(
                        cell.text,
                        softWrap: true,
                        style: TextStyle(
                          fontFamily: ChalkFonts.script,
                          fontFamilyFallback: ChalkFonts.fallback,
                          fontSize: fontSize,
                          height: 1.25,
                          fontWeight: isHeader || cell.header
                              ? FontWeight.w700
                              : FontWeight.w400,
                          color: color,
                          decoration:
                              isHeader ? TextDecoration.underline : null,
                          decorationColor: color,
                        ),
                      ),
              ),
            ),
        ],
      );
    }

    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        if (data.caption != null && data.caption!.trim().isNotEmpty)
          Padding(
            padding: EdgeInsets.only(
              left: data.padding,
              right: data.padding,
              bottom: data.padding * 0.5,
            ),
            child: Text(
              data.caption!,
              style: TextStyle(
                fontFamily: ChalkFonts.script,
                fontFamilyFallback: ChalkFonts.fallback,
                fontSize: fontSize * 0.9,
                fontStyle: FontStyle.italic,
                color: ChalkPalette.withOpacity(color, 0.8),
              ),
            ),
          ),
        Table(
          border: data.border
              ? TableBorder.all(
                  color: ChalkPalette.withOpacity(color, 0.35),
                  width: 1,
                )
              : null,
          defaultColumnWidth: const FlexColumnWidth(),
          columnWidths: <int, TableColumnWidth>{
            for (var index = 0; index < data.columns.length; index++)
              index: FlexColumnWidth(data.columns[index].flex),
          },
          defaultVerticalAlignment: TableCellVerticalAlignment.middle,
          children: <TableRow>[
            for (var index = 0; index < data.rows.length; index++)
              buildRow(index, data.rows[index]),
          ],
        ),
      ],
    );
  }

  /// Mixed prose with inline math / emphasis segments, painted as widgets
  /// over the canvas (which only publishes bounds for this element).
  Widget _richElement(BoardElement element) {
    final position = widget.controller.animations.resolvedPosition(
      element.elementId,
      widget.reflow[element.elementId] ?? element.position ?? BoardPoint.zero,
    );
    final estimated = BoardBoundsEstimator.estimate(element);
    final maxWidthNorm = (element.payload['max_width'] as num?)?.toDouble();
    final widthNorm = element.size?.w ?? maxWidthNorm ?? estimated?.w ?? 0.5;
    final widthPx = math.max(
      24.0,
      widthNorm * widget.transform.width * widget.transform.viewportScale,
    );
    final progress = widget.controller.animations
        .progress(element.elementId)
        .clamp(0.0, 1.0);
    final color = ChalkPalette.resolve(element.color);
    final fontScale =
        (element.payload['font_scale'] as num?)?.toDouble() ?? 1.0;
    final spec = ChalkTextStyleSpec.forName(
      element.style ?? element.payload['style']?.toString(),
      headingLevel: _headingLevel(element),
      definitionTerm: element.type == BoardEventType.writeDefinition.wireName,
    );
    final fontSize =
        widget.transform.fontPixels(spec.heightFraction, fontScale: fontScale);
    final left = widget.transform.sx(position.x);
    final top = widget.transform.sy(position.y);

    final hasTermSegment = element.payload['term'] is String &&
        (element.payload['term'] as String).isNotEmpty;
    final segments = <BoardTextSegment>[
      if (hasTermSegment)
        BoardTextSegment(
          BoardSegmentKind.bold,
          '${element.payload['term']}: ',
        ),
      ...element.textSegments,
    ];
    // Live speech highlighting: matched token indexes are global across
    // element.textSegments (the synthetic term segment is not tokenized).
    final speechTokens = boardSpeechTokens(element);
    final matchedIndexes =
        widget.speechTokenHighlights[element.elementId] ?? const <int>{};
    final matchedBySegment = <int, List<SpeechToken>>{};
    for (final ti in matchedIndexes) {
      if (ti < 0 || ti >= speechTokens.length) continue;
      final tok = speechTokens[ti];
      (matchedBySegment[tok.segmentIndex] ??= <SpeechToken>[]).add(tok);
    }

    final baseStyle = TextStyle(
      fontSize: fontSize,
      height: spec.lineHeight,
      color: color,
      fontFamily: ChalkFonts.script,
      fontFamilyFallback: ChalkFonts.fallback,
      decoration: TextDecoration.none,
    );

    // Split into paragraph blocks around display-math segments.
    final termOffset = hasTermSegment ? 1 : 0;
    final blocks = <Widget>[];
    var inlineRun = <({BoardTextSegment segment, int origIndex})>[];
    void flushInline() {
      if (inlineRun.isEmpty) return;
      final run = inlineRun;
      inlineRun = <({BoardTextSegment segment, int origIndex})>[];
      blocks.add(
        RichText(
          text: TextSpan(
            style: baseStyle,
            children: <InlineSpan>[
              for (final item in run)
                _segmentSpan(
                  item.segment,
                  baseStyle,
                  color,
                  matchedTokens:
                      matchedBySegment[item.origIndex] ?? const <SpeechToken>[],
                ),
            ],
          ),
        ),
      );
    }

    for (var si = 0; si < segments.length; si++) {
      final segment = segments[si];
      final origIndex = si - termOffset;
      if (segment.kind == BoardSegmentKind.mathDisplay) {
        flushInline();
        final mathWidget = _mathWidget(segment.text, fontSize * 1.05, color,
            displayMode: true);
        blocks.add(
          Padding(
            padding: const EdgeInsets.symmetric(vertical: 4),
            child: Align(
              alignment: Alignment.centerLeft,
              child: FittedBox(
                fit: BoxFit.scaleDown,
                alignment: Alignment.centerLeft,
                child: (matchedBySegment[origIndex] ?? const <SpeechToken>[])
                        .isEmpty
                    ? mathWidget
                    : Container(
                        decoration: BoxDecoration(
                          color: const Color(0x40FFC93C),
                          borderRadius: BorderRadius.circular(4),
                        ),
                        padding: const EdgeInsets.symmetric(
                            horizontal: 3, vertical: 1),
                        child: mathWidget,
                      ),
              ),
            ),
          ),
        );
      } else {
        inlineRun.add((segment: segment, origIndex: origIndex));
      }
    }
    flushInline();

    return Positioned(
      left: left,
      top: top,
      width: widthPx,
      child: ClipRect(
        clipper: _ProgressiveRevealClipper(progress),
        child: _MeasuredEquation(
          key: ValueKey<String>(element.elementId),
          onMeasured: (measured) {
            if (measured.width <= 0 || measured.height <= 0) return;
            widget.controller.renderCache.bounds.put(
              element.elementId,
              widget.transform.normalizedRect(
                ui.Rect.fromLTWH(
                  left,
                  top,
                  math.min(measured.width, widthPx),
                  measured.height,
                ),
              ),
            );
          },
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            mainAxisSize: MainAxisSize.min,
            children: blocks,
          ),
        ),
      ),
    );
  }

  InlineSpan _segmentSpan(
    BoardTextSegment segment,
    TextStyle base,
    Color color, {
    List<SpeechToken> matchedTokens = const <SpeechToken>[],
  }) {
    const highlightBg = Color(0x59FFC93C);
    switch (segment.kind) {
      case BoardSegmentKind.bold:
        if (matchedTokens.isEmpty) {
          return TextSpan(
            text: segment.text,
            style: base.copyWith(fontWeight: FontWeight.w700),
          );
        }
        return _highlightedSpan(
          segment.text,
          base.copyWith(fontWeight: FontWeight.w700),
          highlightBg,
          matchedTokens,
        );
      case BoardSegmentKind.highlight:
        if (matchedTokens.isEmpty) {
          return TextSpan(
            text: segment.text,
            style: base.copyWith(
              fontWeight: FontWeight.w600,
              backgroundColor: highlightBg,
            ),
          );
        }
        return _highlightedSpan(
          segment.text,
          base.copyWith(fontWeight: FontWeight.w600),
          highlightBg,
          matchedTokens,
        );
      case BoardSegmentKind.mathInline:
        final math = _mathWidget(segment.text, base.fontSize ?? 16, color);
        return WidgetSpan(
          alignment: PlaceholderAlignment.baseline,
          baseline: TextBaseline.alphabetic,
          child: matchedTokens.isEmpty
              ? math
              : Container(
                  decoration: BoxDecoration(
                    color: const Color(0x40FFC93C),
                    borderRadius: BorderRadius.circular(4),
                  ),
                  padding: const EdgeInsets.symmetric(horizontal: 2),
                  child: math,
                ),
        );
      case BoardSegmentKind.text:
      case BoardSegmentKind.mathDisplay:
        if (matchedTokens.isEmpty) {
          return TextSpan(text: segment.text, style: base);
        }
        return _highlightedSpan(segment.text, base, highlightBg, matchedTokens);
    }
  }

  /// Splits [text] at the matched token ranges, painting matched ranges
  /// with a live highlight background (spoken-so-far words).
  InlineSpan _highlightedSpan(
    String text,
    TextStyle style,
    Color background,
    List<SpeechToken> matchedTokens,
  ) {
    final ranges = matchedTokens
        .where((t) =>
            !t.isMath &&
            t.start >= 0 &&
            t.end > t.start &&
            t.end <= text.length)
        .toList()
      ..sort((a, b) => a.start.compareTo(b.start));
    if (ranges.isEmpty) return TextSpan(text: text, style: style);
    final children = <InlineSpan>[];
    var cursor = 0;
    for (final tok in ranges) {
      if (tok.start < cursor) continue;
      if (tok.start > cursor) {
        children.add(
            TextSpan(text: text.substring(cursor, tok.start), style: style));
      }
      children.add(TextSpan(
        text: text.substring(tok.start, tok.end),
        style: style.copyWith(backgroundColor: background),
      ));
      cursor = tok.end;
    }
    if (cursor < text.length) {
      children.add(TextSpan(text: text.substring(cursor), style: style));
    }
    return TextSpan(children: children, style: style);
  }

  Widget _mathWidget(String expression, double fontSize, Color color,
      {bool displayMode = false}) {
    final textStyle = TextStyle(
      fontSize: fontSize,
      color: color,
      height: 1.15,
      decoration: TextDecoration.none,
    );
    final ast = _parse(expression);
    if (ast != null) {
      return Math(
        ast: ast,
        mathStyle: displayMode ? MathStyle.display : MathStyle.text,
        textStyle: textStyle,
        textScaleFactor: 1.0,
      );
    }
    // Invalid/incomplete TeX degrades to the readable source expression as
    // plain text. Raw parser exception text is never shown to the student,
    // and a math failure stays isolated from audio/board synchronization.
    return Text(expression, style: textStyle);
  }

  /// Strips one layer of math delimiters (\(...\), $$...$$, \[...\], $...$).
  /// Legacy/backend payloads may carry delimiters (or a prose prefix handled
  /// by the rich route); the TeX parser needs bare math source.
  String _stripMathDelimiters(String expression) {
    var t = expression.trim();
    for (var i = 0; i < 2; i++) {
      if (t.length > 4 && t.startsWith(r'\(') && t.endsWith(r'\)')) {
        t = t.substring(2, t.length - 2).trim();
      } else if (t.length > 4 && t.startsWith(r'\[') && t.endsWith(r'\]')) {
        t = t.substring(2, t.length - 2).trim();
      } else if (t.length > 4 && t.startsWith(r'$$') && t.endsWith(r'$$')) {
        t = t.substring(2, t.length - 2).trim();
      } else if (t.length > 2 &&
          t.startsWith(r'$') &&
          !t.startsWith(r'$$') &&
          t.endsWith(r'$')) {
        t = t.substring(1, t.length - 1).trim();
      } else {
        break;
      }
    }
    return t;
  }

  SyntaxTree? _parse(String expression) {
    final cleaned = _stripMathDelimiters(expression);
    final cache = widget.controller.renderCache.latex;
    if (cache.containsKey(cleaned)) return cache.get<SyntaxTree>(cleaned);
    SyntaxTree? tree;
    try {
      tree = SyntaxTree(
        greenRoot: TexParser(
          cleaned,
          const TexParserSettings(),
        ).parse(),
      );
    } catch (_) {
      tree = null;
    }
    cache.put(cleaned, tree);
    return tree;
  }
}

class _ProgressiveRevealClipper extends CustomClipper<Rect> {
  const _ProgressiveRevealClipper(this.progress);

  final double progress;

  @override
  Rect getClip(Size size) =>
      Rect.fromLTWH(0, 0, size.width * progress, size.height);

  @override
  bool shouldReclip(_ProgressiveRevealClipper oldClipper) =>
      oldClipper.progress != progress;
}

/// The single painter that draws all six layers in order.
class _BoardPainter extends CustomPainter {
  _BoardPainter({
    required this.document,
    required this.transform,
    required this.animations,
    required this.controller,
    required this.bounds,
    required this.interactive,
    required this.textEngine,
    required this.geometryCache,
    required this.layerPictures,
    required this.reflow,
    required this.narrow,
    this.speechTokenHighlights = const <String, Set<int>>{},
  });

  final BoardDocument document;
  final BoardTransform transform;
  final BoardAnimationScheduler animations;
  final BlackboardController controller;
  final BoardBoundsRegistry bounds;
  final bool interactive;
  final ChalkTextEngine textEngine;
  final BoardGeometryCache geometryCache;
  final BoardLayerPictureCache layerPictures;
  final Map<String, BoardPoint> reflow;
  final bool narrow;

  /// Live speech-highlight state: elementId → matched board-token indexes.
  final Map<String, Set<int>> speechTokenHighlights;

  /// Test/debug counter: elements actually sent to a canvas this frame.
  static int debugPaintedElementCount = 0;

  static const double _cullMarginNorm = 0.06;

  ChalkTextEngine get _textEngine => textEngine;

  @override
  void paint(ui.Canvas canvas, ui.Size size) {
    try {
      debugPaintedElementCount = 0;
      final rect = transform.contentRect;
      // Drop measurement bounds for erased/removed elements so a restored board
      // cannot reuse stale geometry from a previous revision.
      bounds.pruneIfChanged(document.revision, document.elements.keys);
      final visible = transform.visibleLogicalRect.inflate(_cullMarginNorm);
      final reflowKey = _reflowSignature();

      // 1. background — true black board (no border frame)
      final bgPaint = Paint()..color = ChalkPalette.board;
      canvas.drawRect(rect, bgPaint);

      // Layer order: 2 text, 3 equation, 4 drawing, 5 graph, 6 annotation.
      // Within a level, insertion order = z-order.
      for (final layer in <int>[2, 3, 4, 5, 6]) {
        final key = _layerKey(layer, reflowKey);
        if (animations.isAnimatingLevel(layer)) {
          // Animated layers change every frame. Paint them directly and drop
          // their stale picture; they are recorded once after they settle.
          layerPictures.invalidate(layer);
          _paintLayerElements(canvas, layer, visible);
          continue;
        }
        final cached = layerPictures.pictureFor(layer, key);
        if (cached != null) {
          canvas.drawPicture(cached);
          final cachedBounds = layerPictures.boundsFor(layer, key);
          final cachedOwners = layerPictures.ownersFor(layer, key);
          if (cachedBounds != null && cachedOwners != null) {
            bounds.restore(cachedBounds, cachedOwners);
          }
          continue;
        }
        final recorder = ui.PictureRecorder();
        _paintLayerElements(ui.Canvas(recorder), layer, visible);
        final picture = recorder.endRecording();
        layerPictures.put(
          layer,
          key,
          picture,
          Map<String, BoardRect>.fromEntries(bounds.entries),
          bounds.owners,
        );
        canvas.drawPicture(picture);
      }

      // Waiting pen: a subtle animated chalk indicator inside a reserved
      // drawing region while a progressive illustration is pending. It never
      // creates board content and is removed as soon as real drawing starts.
      if (controller.waitingPenRegion != null) {
        _paintWaitingPen(
          canvas,
          controller.waitingPenRegion!,
          size,
          failed: controller.waitingPenFailed,
        );
      }

      // Handwriting pen: follows the actual writing position of the element
      // currently being revealed (text, equation or drawing stroke).
      if (controller.writingPenElementId != null) {
        final tip = _writingPenTip();
        if (tip != null) {
          _paintWritingPen(canvas, tip);
        }
      }
    } catch (_) {
      // Never crash the board painter; keep the last stable frame.
      // The text measurement cache is intentionally retained across frames.
    }
  }

  String _reflowSignature() {
    final keys = reflow.keys.toList()..sort();
    final buffer = StringBuffer();
    for (final key in keys) {
      final point = reflow[key]!;
      buffer
        ..write(key)
        ..write(':')
        ..write(point.x.toStringAsFixed(4))
        ..write(',')
        ..write(point.y.toStringAsFixed(4))
        ..write(';');
    }
    return buffer.toString();
  }

  String _layerKey(int layer, String reflowKey) {
    final buffer = StringBuffer()
      ..write(layer)
      ..write('|')
      ..write(document.revision)
      ..write('|')
      ..write(transform.hashCode)
      ..write('|')
      ..write(narrow)
      ..write('|')
      ..write(reflowKey);
    // Annotations read the bounds registry, so their cached commands must also
    // follow any measurement change in the other layers.
    if (layer == 6)
      buffer
        ..write('|')
        ..write(bounds.version);
    // Optional subtle illustration motion must invalidate the cached layer on
    // every tick; static plans keep the normal cached path.
    if (layer == BoardEventType.drawPlan.layer) {
      final animated = document.elementsForLayer(layer).any((element) {
        if (element.kind != BoardEventType.drawPlan) return false;
        final elements = element.payload['elements'];
        return elements is List &&
            elements.any((item) => item is Map && item['animation'] is Map);
      });
      if (animated)
        buffer
          ..write('|anim:')
          ..write(animations.frameEpoch);
    }
    return buffer.toString();
  }

  void _paintLayerElements(
    ui.Canvas canvas,
    int layer,
    BoardRect visible,
  ) {
    // Visible-region query through the document's spatial index: a long
    // lesson never costs one full element scan per layer per frame.
    for (final element in document.elementsForLayerInRect(layer, visible)) {
      final resolved = animations.resolvedPosition(
        element.elementId,
        reflow[element.elementId] ?? element.position ?? BoardPoint.zero,
      );
      // Highlights paint against the measured bounds of their targets and are
      // cheap, so never cull them by their own (often placeholder) box.
      final annotation = element.kind == BoardEventType.highlight ||
          element.kind == BoardEventType.highlightEquation;
      if (!annotation) {
        final box = _cullBoundsFor(element, resolved);
        if (box != null && !box.isEmpty && !visible.intersects(box)) {
          // Offscreen elements are not painted, but viewport extent/follow and
          // fullness still need a conservative box for them. Publish it once.
          if (bounds[element.elementId] == null) {
            bounds.put(element.elementId, box);
          }
          continue;
        }
      }
      debugPaintedElementCount++;
      _paintElement(canvas, element);
    }
  }

  BoardRect? _cullBoundsFor(BoardElement element, BoardPoint resolvedPosition) {
    final base = element.position ?? BoardPoint.zero;
    final dx = resolvedPosition.x - base.x;
    final dy = resolvedPosition.y - base.y;
    final source = bounds[element.elementId] ??
        element.declaredBounds ??
        BoardBoundsEstimator.estimate(
          element,
          verticalExtent: transform.logicalExtent,
        );
    if (source == null) return null;
    return BoardRect(
      source.x + dx + _worldShiftFor(element),
      source.y + dy,
      source.w,
      source.h,
    );
  }

  void _paintElement(ui.Canvas canvas, BoardElement element) {
    var shifted = false;
    var worldShift = 0.0;
    try {
      final progress = animations.progress(element.elementId);
      final resolvedPosition = animations.resolvedPosition(
        element.elementId,
        reflow[element.elementId] ?? element.position ?? BoardPoint.zero,
      );
      final color = ChalkPalette.resolve(element.color);
      // Illustrations never inherit muted teaching chalk: dark/gray/off-white
      // ink is invisible on the black board. Sanitize at the render boundary.
      final illustrationColor = ChalkPalette.resolveIllustration(
        element.color,
        fallbackRole: 'cyan',
      );
      worldShift = _worldShiftFor(element);
      if (worldShift != 0.0) {
        canvas.save();
        canvas.translate(transform.sx(worldShift), 0);
        bounds.beginPaintShift(worldShift);
        shifted = true;
      }

      switch (element.kind) {
        case BoardEventType.writeText:
        case BoardEventType.writeHeading:
        case BoardEventType.writeDefinition:
        case BoardEventType.writeBulletList:
        case BoardEventType.updateText:
          // Direct board writes with style=equation travel as write_text. Route
          // them (and prose with inline math/emphasis markup) to the widget
          // overlay instead of drawing raw markup as prose.
          if (element.isLatex || element.hasRichText) {
            _paintEquationElement(
                canvas, element, resolvedPosition, progress, color);
          } else {
            _paintTextElement(
                canvas, element, resolvedPosition, progress, color);
          }
          break;
        case BoardEventType.writeEquation:
        case BoardEventType.updateEquation:
          _paintEquationElement(
              canvas, element, resolvedPosition, progress, color);
          break;
        case BoardEventType.writeTable:
          // Structured table: painted by the widget overlay (native text +
          // LaTeX cells), never as canvas geometry.
          break;
        case BoardEventType.highlightEquation:
          _paintHighlightEquation(
              canvas, element, resolvedPosition, progress, color);
          break;
        case BoardEventType.drawLine:
          _paintDrawLine(
              canvas, element, resolvedPosition, progress, illustrationColor);
          break;
        case BoardEventType.drawShape:
          _paintDrawShape(
              canvas, element, resolvedPosition, progress, illustrationColor);
          break;
        case BoardEventType.drawPath:
          _paintDrawPath(
              canvas, element, resolvedPosition, progress, illustrationColor);
          break;
        case BoardEventType.drawArrow:
          _paintDrawArrow(
              canvas, element, resolvedPosition, progress, illustrationColor);
          break;
        case BoardEventType.drawDiagram:
          // A diagram is one logical element. Legacy `steps` and modern
          // `nodes`/`edges` are alternative encodings, never two paint passes.
          if (boardDiagramUsesLegacySteps(element.payload)) {
            _paintDrawing(
                canvas, element, resolvedPosition, progress, illustrationColor);
          } else {
            _paintDrawDiagram(
                canvas, element, resolvedPosition, progress, illustrationColor);
          }
          break;
        case BoardEventType.drawPlan:
          _paintDrawPlan(
              canvas, element, resolvedPosition, progress, illustrationColor);
          break;
        case BoardEventType.svgIllustration:
          _paintSvgIllustration(
              canvas, element, resolvedPosition, progress, transform);
          break;
        case BoardEventType.createCoordinateSystem:
          _paintCoordinateSystem(
              canvas, element, resolvedPosition, progress, illustrationColor);
          break;
        case BoardEventType.plotFunction:
          _paintPlotFunction(
              canvas, element, resolvedPosition, progress, illustrationColor);
          break;
        case BoardEventType.plotPoints:
          _paintPlotPoints(
              canvas, element, resolvedPosition, progress, illustrationColor);
          break;
        case BoardEventType.addGraphLabel:
          _paintGraphLabel(
              canvas, element, resolvedPosition, progress, illustrationColor);
          break;
        case BoardEventType.highlight:
          _paintHighlight(canvas, element, resolvedPosition, progress, color);
          break;
        case BoardEventType.erase:
        case BoardEventType.eraseElement:
        case BoardEventType.clear:
        case BoardEventType.moveElement:
        case BoardEventType.setVisibility:
        case BoardEventType.reorderElement:
          break;
        case BoardEventType.extendDrawPlan:
          // Batch extension updates an existing draw_plan; nothing extra to paint.
          break;
        case BoardEventType.viewportFocus:
          // Viewport focus does not produce rendered board content.
          break;
        case BoardEventType.unknown:
          break;
      }
    } catch (e) {
      debugPrint(
          '[BlackboardView] paint failed type=${element.type} id=${element.elementId} error=$e');
    } finally {
      if (shifted) {
        bounds.endPaintShift(worldShift);
        canvas.restore();
      }
    }
  }

  /// World-space X translation for elements that paint absolute page-local
  /// geometry (lines, diagrams, drawing plans, graph samples).
  ///
  /// Positioned elements are already shifted by
  /// [BoardDocument._displayElement] in canvas mode; elements without a
  /// position carry their geometry in workspace-local coordinates, so their
  /// origin must be applied here or every workspace paints on top of page 0.
  /// Annotations resolve target bounds (already in world space) and are never
  /// shifted.
  double _worldShiftFor(BoardElement element) {
    if (!document.canvasMode) return 0.0;
    if (element.position != null) return 0.0;
    if (element.isAnnotation) return 0.0;
    if (element.pageIndex <= 0) return 0.0;
    return document.worldOriginOf(element.pageIndex);
  }

  // ----------------------------------------------------------------- text --

  void _paintTextElement(
    ui.Canvas canvas,
    BoardElement element,
    BoardPoint position,
    double progress,
    Color color,
  ) {
    final payload = element.payload;
    // Equation-style text is routed by the caller to [_paintEquationElement]
    // and rendered by [_LatexOverlay], never as prose on this canvas.
    final rawStyle =
        (element.style ?? payload['style'] ?? _styleForType(element.type))
            .toString()
            .toLowerCase();

    final isHeading = rawStyle == 'heading' ||
        rawStyle == 'subheading' ||
        rawStyle.startsWith('h');
    final effectiveColor =
        isHeading ? ChalkPalette.blue : ChalkPalette.resolve(element.color);
    final underline = payload['underline'] == true || isHeading;

    final text = _textForTextElement(element);
    if (text == null || text.isEmpty) return;

    final px = transform.sx(position.x) + _textInkOffsetPx;
    final py = transform.sy(position.y);

    final bold = payload['bold'] == true || rawStyle == 'definition';
    final headingLevel = _headingLevel(element);
    final styleSpec = ChalkTextStyleSpec.forName(
      rawStyle,
      headingLevel: headingLevel,
      definitionTerm: element.type == BoardEventType.writeDefinition.wireName,
    );

    final fontScale = (payload['font_scale'] as num?)?.toDouble() ?? 1.0;
    final fontSizePx = transform.fontPixels(styleSpec.heightFraction) *
        fontScale.clamp(0.5, 2.5);
    // TextPainter is the source of truth for wrapping. Its max width uses the
    // viewport scale and, on narrow screens, a generous minimum so prose never
    // collapses into a tall overlapping stack.
    final maxWidthPx = _textWrapWidthPx(
      transform: transform,
      payload: payload,
      originPx: px,
      narrow: narrow,
    );

    final alignStr = (payload['align'] as String?) ?? 'left';
    final textAlign = alignStr == 'center'
        ? TextAlign.center
        : alignStr == 'right'
            ? TextAlign.right
            : TextAlign.left;

    // Highlight behind text (no opaque white).
    final highlight = payload['highlight'] == true;
    if (highlight) {
      final layout = _textEngine.layout(
        text: text,
        spec: styleSpec,
        color: color,
        fontSizePx: fontSizePx,
        maxWidthPx: maxWidthPx,
        textAlign: textAlign,
        bold: bold,
      );
      final highlightColor = ChalkPalette.resolveIllustration(
        payload['highlight_color'] ?? 'yellow',
        fallbackRole: 'yellow',
      );
      final bgRect = Rect.fromLTWH(
        px - 4,
        py - 2,
        layout.width + 8,
        layout.height + 4,
      );
      final bgPaint = Paint()
        ..color = ChalkPalette.withOpacity(highlightColor, 0.22)
        ..style = PaintingStyle.fill;
      canvas.drawRRect(
        RRect.fromRectAndRadius(bgRect, const Radius.circular(4)),
        bgPaint,
      );
    }

    // Live speech highlight: translucent backdrop behind words the tutor
    // has already spoken (matched via speech_word_highlight.dart).
    final matchedTokens = speechTokenHighlights[element.elementId];
    if (matchedTokens != null && matchedTokens.isNotEmpty) {
      final tokens = boardSpeechTokens(element);
      final layout = _textEngine.layout(
        text: text,
        spec: styleSpec,
        color: color,
        fontSizePx: fontSizePx,
        maxWidthPx: maxWidthPx,
        textAlign: textAlign,
        bold: bold,
      );
      canvas.save();
      canvas.translate(px, py);
      canvas.clipPath(layout.revealClip(progress));
      final hlPaint = Paint()
        ..color = const Color(0x59FFC93C)
        ..style = PaintingStyle.fill;
      for (final idx in matchedTokens) {
        if (idx < 0 || idx >= tokens.length) continue;
        final tok = tokens[idx];
        if (tok.isMath || tok.segmentIndex != 0) continue;
        if (tok.start < 0 || tok.end > text.length || tok.end <= tok.start)
          continue;
        final boxes = layout.painter.getBoxesForSelection(
          TextSelection(baseOffset: tok.start, extentOffset: tok.end),
        );
        for (final box in boxes) {
          final rect = Rect.fromLTRB(box.left, box.top, box.right, box.bottom)
              .inflate(2);
          canvas.drawRRect(
            RRect.fromRectAndRadius(rect, const Radius.circular(4)),
            hlPaint,
          );
        }
      }
      canvas.restore();
    }

    final paintedRect = _textEngine.paintText(
      canvas,
      text,
      origin: Offset(px, py),
      spec: styleSpec,
      color: effectiveColor,
      fontSizePx: fontSizePx,
      maxWidthPx: maxWidthPx,
      progress: progress,
      textAlign: textAlign,
      underline: underline,
      bold: bold,
    );

    // Convert the TextPainter-painted rect through the viewport-aware inverse
    // so measured bounds stay truthful while zoomed or panned. They are what
    // collision checks, focus and viewport clamping should consume.
    final measured = transform.normalizedRect(paintedRect);
    final padX = _textPaddingPx / (transform.width * transform.viewportScale);
    final padY = _textPaddingPx / (transform.height * transform.viewportScale);
    final padded = BoardRect(
      measured.x - padX,
      measured.y - padY,
      measured.w + 2 * padX,
      measured.h + 2 * padY,
    );
    // Keep raw measured bounds: the viewport grows its virtual extent from
    // them, while painters/annotations still clamp at the point of use.
    bounds.put(
      element.elementId,
      padded.isEmpty
          ? BoardRect.fromPositionSize(position, BoardSize(0.2, 0.05))
          : padded,
    );
  }

  /// Paints every non-prose label through the same chalk engine as board text.
  ///
  /// Raw TextPainter labels ignored `font_scale`, reveal progress, grain and
  /// the H1-H6 style contract, which made diagrams look doubled/scattered
  /// next to ordinary chalk writing.
  Size _paintChalkLabel(
    ui.Canvas canvas,
    String text,
    Offset origin, {
    required Color color,
    required double progress,
    required double maxWidthPx,
    Map<String, dynamic>? payload,
    String style = 'label',
  }) {
    final spec = ChalkTextStyleSpec.forName(style);
    final fontScale =
        ((payload?['font_scale'] as num?)?.toDouble() ?? 1.0).clamp(0.5, 2.5);
    final painted = _textEngine.paintText(
      canvas,
      text,
      origin: origin,
      spec: spec,
      color: color,
      fontSizePx: transform.fontPixels(spec.heightFraction) * fontScale,
      maxWidthPx: math.max(24.0, maxWidthPx),
      progress: progress,
    );
    return Size(painted.width, painted.height);
  }

  // ------------------------------------------------------------- equation --

  void _paintEquationElement(
    ui.Canvas canvas,
    BoardElement element,
    BoardPoint position,
    double progress,
    Color color,
  ) {
    // LaTeX is painted by [_LatexOverlay] using flutter_math_fork. The canvas
    // only publishes measured bounds so highlights and collision checks wrap
    // the real formula rather than a placeholder box.
    final cached = bounds[element.elementId];
    final estimated = BoardBoundsEstimator.estimate(element);
    // Keep the measured formula size, but track the live (possibly animated or
    // reflowed) position so moves cannot leave stale bounds behind.
    final width = cached?.w ?? element.size?.w ?? estimated?.w ?? 0.34;
    final height = cached?.h ?? element.size?.h ?? estimated?.h ?? 0.09;
    bounds.put(
      element.elementId,
      BoardRect.fromLTWH(position.x, position.y, width, height),
    );
  }

  // ------------------------------------------------------------ drawings --

  void _paintDrawLine(
    ui.Canvas canvas,
    BoardElement element,
    BoardPoint position,
    double progress,
    Color color,
  ) {
    final payload = element.payload;
    final start = BoardPoint.tryParse(payload['start']) ?? BoardPoint.zero;
    final end = BoardPoint.tryParse(payload['end']) ?? BoardPoint.zero;
    final strokeWidth =
        transform.strokePixels((payload['stroke_width'] as num?)?.toDouble());
    final dash = (payload['dash'] as List?)
        ?.whereType<num>()
        .map<double>((e) => e.toDouble())
        .toList();

    final path = Path()
      ..moveTo(transform.sx(start.x), transform.sy(start.y))
      ..lineTo(transform.sx(end.x), transform.sy(end.y));
    _strokePath(canvas, path, color, strokeWidth,
        dash: dash, progress: progress);
    bounds.put(element.elementId, BoardRect.fromPoints(start, end));
  }

  void _paintDrawShape(
    ui.Canvas canvas,
    BoardElement element,
    BoardPoint position,
    double progress,
    Color color,
  ) {
    final payload = element.payload;
    final shape = payload['shape'] as String?;
    final pos = position;
    final size = element.size ?? const BoardSize(0.2, 0.14);
    final rect = transform.rectToPixels(BoardRect.fromPositionSize(pos, size));
    final strokeWidth =
        transform.strokePixels((payload['stroke_width'] as num?)?.toDouble());
    final rawFill = payload['fill_color'];
    final Color? fill = rawFill == null
        ? null
        : ChalkPalette.withOpacity(
            ChalkPalette.resolveIllustration(rawFill, fallbackRole: 'cyan'),
            0.25,
          );

    final path = Path();
    switch (shape) {
      case 'rect':
        path.addRRect(RRect.fromRectAndRadius(rect, const Radius.circular(6)));
        break;
      case 'circle':
      case 'ellipse':
        path.addOval(rect);
        break;
      case 'triangle':
        path.addPolygon(
          <Offset>[
            Offset(rect.center.dx, rect.top),
            Offset(rect.right, rect.bottom),
            Offset(rect.left, rect.bottom),
          ],
          true,
        );
        break;
      case 'rhombus':
        path.addPolygon(
          <Offset>[
            Offset(rect.center.dx, rect.top),
            Offset(rect.right, rect.center.dy),
            Offset(rect.center.dx, rect.bottom),
            Offset(rect.left, rect.center.dy),
          ],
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
            .toList();
        if (pts != null && pts.isNotEmpty) {
          path.addPolygon(pts, true);
        } else {
          path.addRect(rect);
        }
        break;
    }

    if (fill != null && progress >= 1.0) {
      canvas.drawPath(path, Paint()..color = fill);
    }
    // Suitable drawing progression: reveal the outline along its length.
    _strokePath(canvas, path, color, strokeWidth, progress: progress);
    bounds.put(
      element.elementId,
      BoardRect.fromLTWH(pos.x, pos.y, size.w, size.h),
    );
  }

  void _paintDrawPath(
    ui.Canvas canvas,
    BoardElement element,
    BoardPoint position,
    double progress,
    Color color,
  ) {
    final payload = element.payload;
    final pts = (payload['points'] as List?)
            ?.whereType<Map<dynamic, dynamic>>()
            .map((e) => BoardPoint.tryParse(e))
            .whereType<BoardPoint>()
            .toList() ??
        <BoardPoint>[];
    if (pts.length < 2) return;

    final path = Path()
      ..moveTo(transform.sx(pts.first.x), transform.sy(pts.first.y));
    for (var i = 1; i < pts.length; i++) {
      path.lineTo(transform.sx(pts[i].x), transform.sy(pts[i].y));
    }
    if (payload['closed'] == true) path.close();

    final strokeWidth =
        transform.strokePixels((payload['stroke_width'] as num?)?.toDouble());
    final rawFill = payload['fill_color'];
    if (payload['closed'] == true && rawFill != null) {
      final fill = ChalkPalette.withOpacity(
        ChalkPalette.resolveIllustration(rawFill, fallbackRole: 'cyan'),
        0.22,
      );
      canvas.drawPath(path, Paint()..color = fill);
    }
    final strokePaint = Paint()
      ..color = color
      ..style = PaintingStyle.stroke
      ..strokeWidth = strokeWidth;
    canvas.drawPath(path, strokePaint);

    final xs = pts.map((p) => p.x);
    final ys = pts.map((p) => p.y);
    final minX = xs.reduce((a, b) => a < b ? a : b);
    final maxX = xs.reduce((a, b) => a > b ? a : b);
    final minY = ys.reduce((a, b) => a < b ? a : b);
    final maxY = ys.reduce((a, b) => a > b ? a : b);
    bounds.put(
      element.elementId,
      BoardRect(
        minX,
        minY,
        math.max(0.0, maxX - minX),
        math.max(0.0, maxY - minY),
      ),
    );
  }

  void _paintDrawArrow(
    ui.Canvas canvas,
    BoardElement element,
    BoardPoint position,
    double progress,
    Color color,
  ) {
    final payload = element.payload;
    final start = BoardPoint.tryParse(payload['start']) ?? BoardPoint.zero;
    final end = BoardPoint.tryParse(payload['end']) ?? BoardPoint.zero;
    final strokeWidth =
        transform.strokePixels((payload['stroke_width'] as num?)?.toDouble());
    final curve = (payload['curve'] as num?)?.toDouble() ?? 0;

    final path = Path()..moveTo(transform.sx(start.x), transform.sy(start.y));
    if (curve.abs() > 0.01) {
      final control = BoardPoint(
        start.x + (end.x - start.x) * 0.5 + curve * (start.y - end.y) * 0.3,
        start.y + (end.y - start.y) * 0.5 + curve * (end.x - start.x) * 0.3,
      );
      path.quadraticBezierTo(
        transform.sx(control.x),
        transform.sy(control.y),
        transform.sx(end.x),
        transform.sy(end.y),
      );
    } else {
      path.lineTo(transform.sx(end.x), transform.sy(end.y));
    }
    _strokePath(canvas, path, color, strokeWidth, progress: progress);

    // arrowhead
    final arrowPaint = Paint()
      ..color = color
      ..style = PaintingStyle.fill;
    final tip = Offset(transform.sx(end.x), transform.sy(end.y));
    final headSize = transform.unit * 0.025;
    canvas.drawPath(
      Path()
        ..moveTo(tip.dx, tip.dy)
        ..lineTo(tip.dx - headSize * 1.2, tip.dy - headSize * 0.6)
        ..lineTo(tip.dx - headSize * 1.2, tip.dy + headSize * 0.6)
        ..close(),
      arrowPaint,
    );
    final label = payload['label'] as String?;
    if (label != null && label.isNotEmpty) {
      _paintChalkLabel(
        canvas,
        label,
        tip + const Offset(8, -10),
        color: color,
        progress: progress,
        maxWidthPx: transform.width * 0.3,
        payload: element.payload,
      );
    }
    bounds.put(element.elementId, BoardRect.fromPoints(start, end));
  }

  void _paintDrawDiagram(
    ui.Canvas canvas,
    BoardElement element,
    BoardPoint position,
    double progress,
    Color color,
  ) {
    final payload = element.payload;
    final nodesRaw = payload['nodes'] as List? ?? const [];
    final edgesRaw = payload['edges'] as List? ?? const [];

    // Register same-event node geometry before resolving edges. Previously
    // edges were drawn first and their own endpoints were missing from the
    // bounds registry, so most diagrams silently lost their connections.
    final nodeBounds = <String, BoardRect>{};
    final nodeRects = <String, ui.Rect>{};
    for (final raw in nodesRaw) {
      if (raw is! Map) continue;
      final id = raw['id'] as String?;
      final nodePos = BoardPoint.tryParse(raw['position']);
      final nodeSize =
          BoardSize.tryParse(raw['size']) ?? const BoardSize(0.09, 0.06);
      if (nodePos == null || id == null) continue;
      final logical = BoardRect.fromPositionSize(nodePos, nodeSize);
      nodeBounds[id] = logical;
      nodeRects[id] = transform.rectToPixels(logical);
      bounds.put(id, logical);
    }

    // Edges first (under nodes), revealed with the same progress clock.
    for (final raw in edgesRaw) {
      if (raw is! Map) continue;
      final fromId = raw['from'] as String?;
      final toId = raw['to'] as String?;
      if (fromId == null || toId == null) continue;
      final from = bounds[fromId];
      final to = bounds[toId];
      if (from == null || to == null) continue;
      final p1 = transform.toPixels(from.center);
      final p2 = transform.toPixels(to.center);
      final edgePath = Path()
        ..moveTo(p1.dx, p1.dy)
        ..lineTo(p2.dx, p2.dy);
      final edgeColor = ChalkPalette.resolveIllustration(
        raw['color'] ?? payload['color'],
        fallbackRole: 'blue',
      );
      _strokePath(
        canvas,
        edgePath,
        edgeColor,
        transform.strokePixels(2.0),
        progress: progress,
      );
    }

    // Nodes and chalk labels.
    for (final raw in nodesRaw) {
      if (raw is! Map) continue;
      final id = raw['id'] as String?;
      final rect = id == null ? null : nodeRects[id];
      if (rect == null) continue;
      final nodeColor = ChalkPalette.resolveIllustration(
        raw['color'],
        fallbackRole: 'violet',
      );
      final visibleColor = ChalkPalette.withOpacity(nodeColor, progress);

      final path = Path();
      switch (raw['shape'] as String?) {
        case 'circle':
        case 'ellipse':
          path.addOval(rect);
          break;
        default:
          path.addRRect(
              RRect.fromRectAndRadius(rect, const Radius.circular(8)));
          break;
      }
      canvas.drawPath(
        path,
        Paint()..color = ChalkPalette.withOpacity(visibleColor, 0.18),
      );
      canvas.drawPath(
        path,
        Paint()
          ..color = visibleColor
          ..style = PaintingStyle.stroke
          ..strokeWidth = transform.strokePixels(1.5),
      );

      final label = raw['label'] as String?;
      if (label != null && label.isNotEmpty) {
        final spec = ChalkTextStyleSpec.forName('label');
        final fontScale =
            ((element.payload['font_scale'] as num?)?.toDouble() ?? 1.0)
                .clamp(0.5, 2.5);
        final labelSize = _textEngine.measure(
          text: label,
          spec: spec,
          color: nodeColor,
          fontSizePx: transform.fontPixels(spec.heightFraction) * fontScale,
          maxWidthPx: math.max(24.0, rect.width - 12),
        );
        _paintChalkLabel(
          canvas,
          label,
          Offset(
            rect.left + 6,
            rect.top + math.max(0.0, (rect.height - labelSize.height) / 2),
          ),
          color: nodeColor,
          progress: progress,
          maxWidthPx: rect.width - 12,
          payload: element.payload,
        );
      }
    }

    if (nodeBounds.isNotEmpty) {
      var union = nodeBounds.values.first;
      for (final box in nodeBounds.values.skip(1)) {
        union = union.union(box);
      }
      bounds.put(element.elementId, union);
    }
  }

  // ----------------------------------------------------------------- graphs --

  void _paintCoordinateSystem(
    ui.Canvas canvas,
    BoardElement element,
    BoardPoint position,
    double progress,
    Color color,
  ) {
    final payload = element.payload;
    final size = element.size ?? const BoardSize(0.5, 0.5);
    final rect = transform.rectToPixels(
      BoardRect.fromPositionSize(position, size),
    );
    final xRange = (payload['x_range'] as List?)
        ?.whereType<num>()
        .map<double>((e) => e.toDouble())
        .toList();
    final yRange = (payload['y_range'] as List?)
        ?.whereType<num>()
        .map<double>((e) => e.toDouble())
        .toList();
    final bool grid = (payload['grid'] as bool?) ?? true;

    final axisPaint = Paint()
      ..color = ChalkPalette.withOpacity(color, 0.35)
      ..style = PaintingStyle.stroke
      ..strokeWidth = transform.strokePixels(1.2);
    final gridPaint = Paint()
      ..color = ChalkPalette.withOpacity(color, 0.12)
      ..style = PaintingStyle.stroke
      ..strokeWidth = transform.strokePixels(0.6);

    canvas.drawLine(Offset(rect.left, rect.center.dy),
        Offset(rect.right, rect.center.dy), axisPaint);
    canvas.drawLine(Offset(rect.center.dx, rect.top),
        Offset(rect.center.dx, rect.bottom), axisPaint);

    if (grid && xRange != null && yRange != null) {
      final xStep = (payload['x_step'] as num?)?.toDouble() ??
          (xRange[1] - xRange[0]) / 5;
      final yStep = (payload['y_step'] as num?)?.toDouble() ??
          (yRange[1] - yRange[0]) / 5;
      final xMin = xRange[0], xMax = xRange[1];
      final yMin = yRange[0], yMax = yRange[1];
      var x = xMin;
      while (x <= xMax) {
        final px = rect.left + (x - xMin) / (xMax - xMin) * rect.width;
        canvas.drawLine(
            Offset(px, rect.top), Offset(px, rect.bottom), gridPaint);
        x += xStep;
      }
      var y = yMin;
      while (y <= yMax) {
        final py = rect.bottom - (y - yMin) / (yMax - yMin) * rect.height;
        canvas.drawLine(
            Offset(rect.left, py), Offset(rect.right, py), gridPaint);
        y += yStep;
      }
    }

    final xLabel = payload['x_label'] as String?;
    final yLabel = payload['y_label'] as String?;
    var pxLeft = rect.left;
    var pxTop = rect.top;
    var pxRight = rect.right;
    var pxBottom = rect.bottom;
    if (xLabel != null && xLabel.isNotEmpty) {
      final size = _textEngine.measure(
        text: xLabel,
        spec: ChalkTextStyleSpec.forName('label'),
        color: color,
        fontSizePx: transform
            .fontPixels(ChalkTextStyleSpec.forName('label').heightFraction),
        maxWidthPx: rect.width,
      );
      final labelLeft = rect.center.dx - size.width / 2;
      final labelTop = rect.bottom + 6;
      _paintChalkLabel(
        canvas,
        xLabel,
        Offset(labelLeft, labelTop),
        color: color,
        progress: progress,
        maxWidthPx: rect.width,
        payload: element.payload,
      );
      pxLeft = math.min(pxLeft, labelLeft);
      pxTop = math.min(pxTop, labelTop);
      pxRight = math.max(pxRight, labelLeft + size.width);
      pxBottom = math.max(pxBottom, labelTop + size.height);
    }
    if (yLabel != null && yLabel.isNotEmpty) {
      final spec = ChalkTextStyleSpec.forName('label');
      final size = _textEngine.measure(
        text: yLabel,
        spec: spec,
        color: color,
        fontSizePx: transform.fontPixels(spec.heightFraction),
        maxWidthPx: rect.width,
      );
      final labelLeft = rect.left - size.width - 6;
      final labelTop = rect.center.dy - size.height / 2;
      _paintChalkLabel(
        canvas,
        yLabel,
        Offset(labelLeft, labelTop),
        color: color,
        progress: progress,
        maxWidthPx: rect.width,
        payload: element.payload,
      );
      pxLeft = math.min(pxLeft, labelLeft);
      pxTop = math.min(pxTop, labelTop);
      pxRight = math.max(pxRight, labelLeft + size.width);
      pxBottom = math.max(pxBottom, labelTop + size.height);
    }

    // Axis labels are drawn outside the coordinate rect but remain part of the
    // element's measured footprint for scroll extent and reflow.
    bounds.put(
      element.elementId,
      transform.normalizedRect(
        ui.Rect.fromLTRB(pxLeft, pxTop, pxRight, pxBottom),
      ),
    );
  }

  void _paintPlotFunction(
    ui.Canvas canvas,
    BoardElement element,
    BoardPoint position,
    double progress,
    Color color,
  ) {
    final payload = element.payload;
    final samples = (payload['samples'] as List?)
            ?.whereType<Map<dynamic, dynamic>>()
            .map((e) => BoardPoint.tryParse(e))
            .whereType<BoardPoint>()
            .toList() ??
        <BoardPoint>[];
    if (samples.length < 2) return;

    final strokeWidth =
        transform.strokePixels((payload['stroke_width'] as num?)?.toDouble());
    final style = payload['style'] as String?;

    final path = Path()
      ..moveTo(transform.sx(samples.first.x), transform.sy(samples.first.y));
    for (var i = 1; i < samples.length; i++) {
      path.lineTo(transform.sx(samples[i].x), transform.sy(samples[i].y));
    }
    final dash = style == 'dashed'
        ? <double>[transform.unit * 0.04, transform.unit * 0.03]
        : null;
    _strokePath(canvas, path, color, strokeWidth,
        dash: dash, progress: progress);

    final xs = samples.map((p) => p.x);
    final ys = samples.map((p) => p.y);
    final minX = xs.reduce((a, b) => a < b ? a : b);
    final maxX = xs.reduce((a, b) => a > b ? a : b);
    final minY = ys.reduce((a, b) => a < b ? a : b);
    final maxY = ys.reduce((a, b) => a > b ? a : b);
    bounds.put(
      element.elementId,
      BoardRect(
        minX,
        minY,
        math.max(0.0, maxX - minX),
        math.max(0.0, maxY - minY),
      ),
    );
  }

  void _paintPlotPoints(
    ui.Canvas canvas,
    BoardElement element,
    BoardPoint position,
    double progress,
    Color color,
  ) {
    final payload = element.payload;
    // Preserve each point's own colour: graph markers must not collapse to a
    // single element colour, and per-point colours are part of the tool contract.
    final parsedPoints = <MapEntry<BoardPoint, Object?>>[];
    for (final raw in (payload['points'] as List?) ?? const <Object>[]) {
      if (raw is! Map) continue;
      final point = BoardPoint.tryParse(raw);
      if (point == null) continue;
      parsedPoints.add(MapEntry<BoardPoint, Object?>(point, raw['color']));
    }
    final pts = parsedPoints.map((entry) => entry.key).toList();
    for (final entry in parsedPoints) {
      final point = entry.key;
      final pointColor = ChalkPalette.resolveIllustration(
        entry.value ?? payload['color'],
        fallbackRole: 'coral',
      );
      final center = transform.toPixels(point);
      canvas.drawCircle(
          center, transform.unit * 0.015, Paint()..color = pointColor);
    }
    final xs = pts.map((p) => p.x);
    final ys = pts.map((p) => p.y);
    final minX = xs.reduce((a, b) => a < b ? a : b);
    final maxX = xs.reduce((a, b) => a > b ? a : b);
    final minY = ys.reduce((a, b) => a < b ? a : b);
    final maxY = ys.reduce((a, b) => a > b ? a : b);
    bounds.put(
        element.elementId,
        BoardRect(
          minX,
          minY,
          (maxX - minX).clamp(0, 1),
          (maxY - minY).clamp(0, 1),
        ));
  }

  void _paintGraphLabel(
    ui.Canvas canvas,
    BoardElement element,
    BoardPoint position,
    double progress,
    Color color,
  ) {
    final payload = element.payload;
    final text = payload['text'] as String?;
    if (text == null || text.isEmpty) return;
    final at = BoardPoint.tryParse(payload['at']) ?? position;
    final center = transform.toPixels(at);
    final size = _paintChalkLabel(
      canvas,
      text,
      Offset(center.dx + 6, center.dy),
      color: color,
      progress: progress,
      maxWidthPx: transform.width * 0.3,
      payload: element.payload,
    );
    final measured = transform.normalizedRect(
      ui.Rect.fromLTWH(center.dx + 6, center.dy, size.width, size.height),
    );
    bounds.put(element.elementId, measured);
  }

  // ----------------------------------------------------------- annotations --

  void _paintHighlight(
    ui.Canvas canvas,
    BoardElement element,
    BoardPoint position,
    double progress,
    Color color,
  ) {
    final payload = element.payload;
    final style = payload['style'] as String? ?? 'box';
    // A reveal cue drives a draw_plan stage; it is not a visible annotation.
    if (style == 'reveal') return;
    final targetIds =
        (payload['target_ids'] as List?)?.whereType<String>().toList() ??
            <String>[];
    if (targetIds.isEmpty) return;

    final rects = <BoardRect>[];
    for (final id in targetIds) {
      final r = bounds[id];
      if (r != null && !r.isEmpty) rects.add(r);
    }
    if (rects.isEmpty) return;

    final union = rects.reduce((a, b) => a.union(b));
    // Keep the raw union in the registry for extent growth, but paint only
    // inside the current virtual board.
    final pixelRect = transform.rectToPixels(
      union.clampToExtent(transform.logicalExtent),
    );
    final highlightColor = ChalkPalette.resolveIllustration(
      payload['color'],
      fallbackRole: 'yellow',
    );

    switch (style) {
      case 'underline':
        final linePaint = Paint()
          ..color = highlightColor
          ..style = PaintingStyle.stroke
          ..strokeWidth = transform.strokePixels(2.5)
          ..strokeCap = StrokeCap.round;
        canvas.drawPath(
          ChalkGeometry.wavyLine(
            Offset(pixelRect.left, pixelRect.bottom + 4),
            Offset(pixelRect.right, pixelRect.bottom + 4),
          ),
          linePaint,
        );
        break;
      case 'circle':
        final circlePaint = Paint()
          ..color = highlightColor
          ..style = PaintingStyle.stroke
          ..strokeWidth = transform.strokePixels(2.0);
        canvas.drawPath(
          ChalkGeometry.wobblyEllipse(pixelRect.inflate(8)),
          circlePaint,
        );
        break;
      case 'box':
      default:
        final boxPaint = Paint()
          ..color = ChalkPalette.withOpacity(highlightColor, 0.25);
        canvas.drawRRect(
          RRect.fromRectAndRadius(
              pixelRect.inflate(6), const Radius.circular(6)),
          boxPaint,
        );
        final strokePaint = Paint()
          ..color = highlightColor
          ..style = PaintingStyle.stroke
          ..strokeWidth = transform.strokePixels(2.0);
        canvas.drawRRect(
          RRect.fromRectAndRadius(
              pixelRect.inflate(6), const Radius.circular(6)),
          strokePaint,
        );
        break;
    }
    final label = payload['label'] as String?;
    if (label != null && label.isNotEmpty) {
      final spec = ChalkTextStyleSpec.forName('label');
      final labelSize = _textEngine.measure(
        text: label,
        spec: spec,
        color: highlightColor,
        fontSizePx: transform.fontPixels(spec.heightFraction),
        maxWidthPx: pixelRect.width,
      );
      _paintChalkLabel(
        canvas,
        label,
        Offset(pixelRect.left, pixelRect.top - labelSize.height - 6),
        color: highlightColor,
        progress: progress,
        maxWidthPx: pixelRect.width,
        payload: element.payload,
      );
    }
    bounds.put(element.elementId, union);
  }

  void _paintHighlightEquation(
    ui.Canvas canvas,
    BoardElement element,
    BoardPoint position,
    double progress,
    Color color,
  ) {
    final payload = element.payload;
    final rect = transform.rectToPixels(BoardRect.fromPositionSize(
      position,
      element.size ?? const BoardSize(0.3, 0.09),
    ));
    final highlightColor = ChalkPalette.resolveIllustration(
      payload['color'],
      fallbackRole: 'yellow',
    );

    final boxPaint = Paint()
      ..color = ChalkPalette.withOpacity(highlightColor, 0.25);
    canvas.drawRRect(
      RRect.fromRectAndRadius(rect.inflate(4), const Radius.circular(4)),
      boxPaint,
    );
    final strokePaint = Paint()
      ..color = highlightColor
      ..style = PaintingStyle.stroke
      ..strokeWidth = transform.strokePixels(2.0);
    canvas.drawRRect(
      RRect.fromRectAndRadius(rect.inflate(4), const Radius.circular(4)),
      strokePaint,
    );
    bounds.put(
      element.elementId,
      BoardRect.fromLTWH(
        position.x,
        position.y,
        element.size?.w ?? 0.3,
        element.size?.h ?? 0.09,
      ),
    );
  }

  void _paintDrawing(
    ui.Canvas canvas,
    BoardElement element,
    BoardPoint position,
    double progress,
    Color color,
  ) {
    final payload = parseDrawingPayload(element.payload);

    final steps = payload.steps;
    if (steps.isEmpty) return;

    final sz = element.size ?? BoardSize(0.3, 0.2);

    final result = DrawingRenderer.render(
      canvas,
      steps,
      transform,
      position,
      sz,
      progress: progress,
      textEngine: textEngine,
    );

    // Write measured bounds so highlights can target drawing parts. Renderer
    // child ids are not document ids, so they are owned by the board element.
    for (final id in result.elementIds) {
      final b = result.bounds[id];
      if (b != null) {
        bounds.putOwned(element.elementId, id, b);
      }
    }
  }

  static final Set<String> _loggedPlanRenders = <String>{};

  /// Paints a sanitized SVG illustration decoded by [SvgPictureCache].
  void _paintSvgIllustration(
    ui.Canvas canvas,
    BoardElement element,
    BoardPoint position,
    double progress,
    BoardTransform transform,
  ) {
    final payload = SvgIllustrationPayload(element.payload);
    final svg = payload.svg;
    if (svg.trim().isEmpty) return;
    SvgPictureCache.instance.request(svg);
    final decoded = SvgPictureCache.instance.get(svg);
    if (decoded == null) {
      if (SvgPictureCache.instance.hasFailed(svg)) {
        final placement = element.size == null
            ? null
            : BoardRect.fromPositionSize(position, element.size!);
        final rect = placement ??
            BoardRect(
                position.x, position.y, 1.0 - position.x, 1.0 - position.y);
        final topLeft = transform.toPixels(rect.topLeft);
        final bottomRight = transform.toPixels(rect.bottomRight);
        bounds.put(element.elementId, rect);
        final tp = TextPainter(
          text: const TextSpan(
            text: 'Diagram could not be rendered',
            style: TextStyle(color: Color(0x99FFFFFF), fontSize: 14),
          ),
          textDirection: ui.TextDirection.ltr,
        )..layout(maxWidth: math.max(80, bottomRight.dx - topLeft.dx));
        tp.paint(canvas, topLeft + const Offset(8, 8));
        tp.dispose();
      }
      return; // repaint happens when decoding completes / failed
    }

    final placement = element.size == null
        ? null
        : BoardRect.fromPositionSize(position, element.size!);
    final rect = placement ??
        BoardRect(position.x, position.y, 1.0 - position.x, 1.0 - position.y);
    final topLeft = transform.toPixels(rect.topLeft);
    final bottomRight = transform.toPixels(rect.bottomRight);
    final width = bottomRight.dx - topLeft.dx;
    final height = bottomRight.dy - topLeft.dy;
    if (width <= 0 ||
        height <= 0 ||
        decoded.size.width <= 0 ||
        decoded.size.height <= 0) {
      return;
    }
    final scale =
        math.min(width / decoded.size.width, height / decoded.size.height);
    final drawnW = decoded.size.width * scale;
    final drawnH = decoded.size.height * scale;
    canvas.save();
    canvas.translate(
      topLeft.dx + (width - drawnW) / 2,
      topLeft.dy + (height - drawnH) / 2,
    );
    canvas.scale(scale, scale);
    canvas.drawPicture(decoded.picture);
    canvas.restore();
    bounds.put(element.elementId, rect);
  }

  void _paintDrawPlan(
    ui.Canvas canvas,
    BoardElement element,
    BoardPoint position,
    double progress,
    Color color,
  ) {
    final plan = DrawingPlan.tryParse(element.payload);
    if (plan == null) return;
    if (_loggedPlanRenders.add(element.elementId)) {
      debugPrint(
        '[BlackboardView] renderer received valid drawing plan element=${element.elementId} elements=${plan.elements.length} stages=${plan.stages.length}',
      );
    }
    // Generated plan coordinates are plan-local; the board element owns the
    // placement on the (possibly virtual) board. Illustrations are complete on
    // arrival: no cue-gated stages and no staged reveal annotations.
    final placement = element.size == null
        ? null
        : BoardRect.fromPositionSize(position, element.size!);
    final result = GenerativeDrawingRenderer.render(
      canvas,
      plan,
      transform,
      progress: progress,
      animationClockMs: animations.animationClock.inMilliseconds,
      textEngine: textEngine,
      geometryCache: geometryCache,
      placement: placement,
    );
    for (final entry in result.elementBounds.entries) {
      bounds.putOwned(element.elementId, entry.key, entry.value);
    }
    // Also register the overall plan bounds for the board element id.
    final boxes = result.elementBounds.values.toList(growable: false);
    if (boxes.isNotEmpty) {
      var union = boxes.first;
      for (final b in boxes.skip(1)) {
        union = union.union(b);
      }
      bounds.put(element.elementId, union);
    }
  }

  // ----------------------------------------------------------------- pen --

  /// Draws the subtle animated waiting pen inside a reserved drawing region.
  ///
  /// The pen drifts naturally between waypoints with brief pauses and direction
  /// changes, driven purely by the frame epoch (no extra ticker, no asset).
  void _paintWaitingPen(
    ui.Canvas canvas,
    BoardRect region,
    ui.Size size, {
    bool failed = false,
  }) {
    // Seconds on the single board clock (not a separate ticker).
    final t = animations.animationClock.inMicroseconds / 1000000.0;

    // Map the reserved region through the live transform so the pen stays
    // inside it while scrolling/zooming, on mobile and desktop alike. The
    // region is workspace-local: in continuous world mode it must be placed at
    // the active workspace origin, not at page 0.
    final originShift = document.canvasMode
        ? document.worldOriginOf(document.activePage)
        : 0.0;
    final rect = transform
        .rectToPixels(region)
        .shift(Offset(transform.sx(originShift), 0));
    final w = rect.width;
    final h = rect.height;
    final ox = rect.left;
    final oy = rect.top;
    if (w <= 0 || h <= 0) return;
    // Keep every point inside the reserved region (inset margin).
    final marginX = math.min(w * 0.12, 14.0);
    final marginY = math.min(h * 0.18, 14.0);
    final innerLeft = ox + marginX;
    final innerRight = math.max(innerLeft, ox + w - marginX);
    final innerTop = oy + marginY;
    final innerBottom = math.max(innerTop, oy + h - marginY);

    if (failed) {
      // Subtle retry/error state: a muted small mark, never blocking.
      final paint = Paint()
        ..color = ChalkPalette.secondary.withValues(alpha: 0.55)
        ..style = PaintingStyle.stroke
        ..strokeWidth = 1.4
        ..strokeCap = StrokeCap.round;
      final cx = ox + w / 2;
      final cy = oy + h / 2;
      canvas.drawLine(Offset(cx - 5, cy + 4), Offset(cx + 5, cy - 4), paint);
      canvas.drawLine(Offset(cx - 5, cy - 4), Offset(cx + 5, cy + 4), paint);
      return;
    }

    // Waiting animation: an organic monochrome shimmer. Soft white grain
    // drifts through the reserved region on a slow, smooth field (sums of
    // sines at different speeds), so it reads as a calm breathing texture
    // rather than a spinner that never ends. Black and white only: white
    // ink at varying alpha over the black board.
    final step = math.max(7.0, math.min(w, h) / 18.0);
    final cols = ((innerRight - innerLeft) / step).floor();
    final rows = ((innerBottom - innerTop) / step).floor();
    if (cols <= 0 || rows <= 0) return;
    final spanX = innerRight - innerLeft;
    final spanY = innerBottom - innerTop;
    for (var row = 0; row <= rows; row++) {
      for (var col = 0; col <= cols; col++) {
        final nx = col / math.max(1, cols);
        final ny = row / math.max(1, rows);
        // Two drifting wave systems + a slow radial breath: values stay in
        // [-1, 1] and change smoothly, so neighbours light up together.
        final waveA =
            math.sin(nx * 5.2 + t * 0.55 + math.sin(ny * 2.6 - t * 0.21));
        final waveB =
            math.cos(ny * 4.4 - t * 0.37 + math.sin(nx * 3.1 + t * 0.17));
        final breath = math.sin(t * 0.45 + nx * 1.4 + ny * 1.2);
        final field = (waveA * 0.5 + waveB * 0.4 + breath * 0.25);
        // Sharpened positive lobe: most dots are near-invisible, the crest
        // is a soft white glint -> organic sparkle, not a uniform grid.
        final v = math.max(0.0, field);
        final intensity = v * v * v;
        if (intensity < 0.02) continue;
        final center = Offset(
          innerLeft + spanX * nx,
          innerTop + spanY * ny,
        );
        canvas.drawCircle(
          center,
          0.9 + intensity * 2.4,
          Paint()
            ..color = Colors.white.withValues(alpha: 0.08 + intensity * 0.62)
            ..style = PaintingStyle.fill,
        );
      }
    }
  }

  /// Computes the handwriting-pen tip in CANVAS PIXELS for the element
  /// currently being revealed, following the actual reveal progress and the
  /// live transform (scrolling/zooming/reflow safe; hit testing untouched).
  ui.Offset? _writingPenTip() {
    final id = controller.writingPenElementId;
    if (id == null) return null;
    final element = controller.document[id];
    if (element == null || !element.isVisible) return null;
    if (!animations.isAnimatingElement(id)) return null;
    final progress = animations.progress(id).clamp(0.0, 1.0);
    if (progress >= 1.0) return null;
    final position = animations.resolvedPosition(
      id,
      reflow[id] ?? element.position ?? BoardPoint.zero,
    );
    return WritingPenResolver.resolve(
      element: element,
      position: position,
      progress: progress,
      transform: transform,
      textEngine: _textEngine,
      bounds: bounds,
      narrow: narrow,
      textForElement: _textForTextElement,
      styleForType: _styleForType,
      headingLevel: _headingLevel,
      textWrapWidthPx: (t, payload, originPx, narrowFlag) => _textWrapWidthPx(
        transform: t,
        payload: payload,
        originPx: originPx,
        narrow: narrowFlag,
      ),
    );
  }

  /// Paints the small handwriting pen tip at a canvas-pixel position.
  void _paintWritingPen(ui.Canvas canvas, ui.Offset tip) {
    // A small chalk/pen mark; no glow, no hit-test interference.
    final body = Paint()
      ..color = ChalkPalette.primary.withValues(alpha: 0.85)
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1.4
      ..strokeCap = StrokeCap.round;
    final angle = 0.62;
    final len = 9.0;
    final dx = math.cos(angle) * len;
    final dy = math.sin(angle) * len;
    canvas.drawLine(tip.translate(-dx * 0.4, -dy * 0.4), tip, body);
    final tipPaint = Paint()
      ..color = ChalkPalette.yellow.withValues(alpha: 0.9)
      ..style = PaintingStyle.fill;
    canvas.drawCircle(tip, 1.7, tipPaint);
  }

  void _strokePath(
    ui.Canvas canvas,
    Path path,
    Color color,
    double strokeWidth, {
    List<double>? dash,
    double progress = 1,
  }) {
    final effectivePath =
        progress < 1 ? ChalkGeometry.revealPath(path, progress) : path;
    final drawPath = dash == null || dash.isEmpty
        ? effectivePath
        : ChalkGeometry.dashedPath(effectivePath, dash);
    final paint = Paint()
      ..color = color
      ..style = PaintingStyle.stroke
      ..strokeWidth = strokeWidth
      ..strokeCap = StrokeCap.round
      ..strokeJoin = StrokeJoin.round;
    canvas.drawPath(drawPath, paint);
  }

  @override
  bool shouldRepaint(covariant _BoardPainter old) =>
      old.document.lastSequence != document.lastSequence ||
      old.animations.frameEpoch != animations.frameEpoch ||
      old.transform != transform ||
      old.narrow != narrow ||
      !_sameReflow(old.reflow, reflow);
}

bool _sameReflow(Map<String, BoardPoint> a, Map<String, BoardPoint> b) {
  if (a.length != b.length) return false;
  for (final entry in a.entries) {
    if (b[entry.key] != entry.value) return false;
  }
  return true;
}
