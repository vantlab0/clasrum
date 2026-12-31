import 'dart:ui' show Offset, Size;

import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/blackboard/blackboard.dart';
import 'package:clasrum/blackboard/model/board_transform.dart';
import 'package:clasrum/blackboard/runtime/board_viewport_controller.dart';

BoardEvent _event({
  required int sequence,
  required String type,
  String? elementId,
  Map<String, dynamic> payload = const <String, dynamic>{},
}) =>
    BoardEvent.fromJson(<String, dynamic>{
      'event_id': 'cont_$sequence',
      'session_id': 'sess_continuous',
      'sequence': sequence,
      'type': type,
      'element_id': elementId,
      'payload': payload,
      'created_at': '2026-12-20T00:00:00.000Z',
      'board_revision': sequence,
      'animate': false,
    });

BoardEvent _worldText(
  int sequence,
  String id, {
  required double x,
  double y = 0.07,
  double w = 0.5,
  double h = 0.08,
  String text = 'a teaching line',
  double? maxWidth,
}) =>
    _event(
      sequence: sequence,
      type: 'write_text',
      elementId: id,
      payload: <String, dynamic>{
        'text': text,
        'style': 'body',
        'coordinate_space': 'world',
        'position': <String, dynamic>{'x': x, 'y': y},
        'size': <String, dynamic>{'w': w, 'h': h},
        if (maxWidth != null) 'max_width': maxWidth,
      },
    );

BoardEvent _svg(int sequence, String id, double x) => _event(
      sequence: sequence,
      type: 'svg_illustration',
      elementId: id,
      payload: <String, dynamic>{
        'coordinate_space': 'world',
        'position': <String, dynamic>{'x': x, 'y': 0.2},
        'size': <String, dynamic>{'w': 0.45, 'h': 0.35},
        'svg': '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
            '<circle cx="5" cy="5" r="4" fill="#00D9FF"/></svg>',
        'view_box': '0 0 10 10',
      },
    );

void main() {
  group('continuous horizontal world', () {
    test('grows only to the right and keeps a fixed vertical extent', () {
      var document = BoardDocument.empty(sessionId: 'sess_continuous');
      for (var i = 1; i <= 40; i++) {
        document = document.apply(
          _worldText(i, 'el_$i', x: (i - 1) * 0.55, y: 0.07 + (i % 5) * 0.16),
        );
      }
      final elements = document.visibleElements.toList();
      expect(elements, hasLength(40));
      expect(elements.every((e) => e.position!.x >= 0), isTrue);
      expect(elements.every((e) => e.position!.y + e.size!.h <= 1.0), isTrue);
      expect(document.worldExtent, greaterThan(20));
    });

    test('legacy pages migrate onto one monotonic axis without loss', () {
      var document = BoardDocument.empty(sessionId: 'sess_continuous');
      document = document.applyAll(<BoardEvent>[
        _event(
          sequence: 1,
          type: 'write_text',
          elementId: 'p0',
          payload: <String, dynamic>{
            'text': 'page zero',
            'position': <String, dynamic>{'x': 0.1, 'y': 0.1},
            'size': <String, dynamic>{'w': 0.3, 'h': 0.1},
          },
        ),
        _event(
          sequence: 2,
          type: 'clear',
          payload: <String, dynamic>{
            'scope': 'all',
            'page_transition': true,
            'to_page': 1,
            'page_id': 'page_1',
          },
        ),
        _event(
          sequence: 3,
          type: 'write_text',
          elementId: 'p1',
          payload: <String, dynamic>{
            'text': 'page one',
            'position': <String, dynamic>{'x': 0.1, 'y': 0.1},
            'size': <String, dynamic>{'w': 0.3, 'h': 0.1},
          },
        ),
      ]);
      final elements = document.visibleElements.toList();
      expect(elements, hasLength(2));
      final p0 = elements.firstWhere((e) => e.elementId == 'p0');
      final p1 = elements.firstWhere((e) => e.elementId == 'p1');
      expect(p1.position!.x, greaterThan(p0.position!.x + p0.size!.w));
      expect(p1.position!.y, closeTo(p0.position!.y, 1e-6));
    });

    test('an element below the board is folded into the next column', () {
      final document = BoardDocument.empty(sessionId: 'sess_continuous').apply(
        _event(
          sequence: 1,
          type: 'write_text',
          elementId: 'deep',
          payload: <String, dynamic>{
            'text': 'stacked by the old mobile reflow',
            'position': <String, dynamic>{'x': 0.1, 'y': 1.4},
            'size': <String, dynamic>{'w': 0.3, 'h': 0.1},
          },
        ),
      );
      final element = document.visibleElements.single;
      expect(element.position!.y, lessThanOrEqualTo(0.9));
      expect(element.position!.x, greaterThan(0.1));
    });

    test('text estimation wraps inside a world max_width', () {
      final element = BoardElement.fromEvent(
        _worldText(
          1,
          'wrapped',
          x: 0.0,
          maxWidth: 0.35,
          text: 'Photosynthesis converts sunlight into chemical energy ' * 4,
        ),
        sequence: 1,
      )!;
      // No declared size: estimation is the only source of bounds here.
      final bounds = BoardBoundsEstimator.estimate(element.copyWith(clearSize: true));
      expect(bounds, isNotNull);
      expect(bounds!.w, lessThanOrEqualTo(0.37));
      expect(bounds.h, greaterThan(0.1));
    });

    test('SVG illustrations keep their world position', () {
      final document = BoardDocument.empty(sessionId: 'sess_continuous').apply(
        _svg(1, 'drawing', 5.25),
      );
      final element = document.visibleElements.single;
      expect(element.position!.x, 5.25);
      expect(element.kind, BoardEventType.svgIllustration);
      expect(
        document.elementsForLayerInRect(
          4,
          const BoardRect(5.0, 0.0, 2.0, 1.0),
        ),
        hasLength(1),
      );
    });

    test('long lesson culling only returns the visible world slice', () {
      var document = BoardDocument.empty(sessionId: 'sess_continuous');
      for (var i = 1; i <= 300; i++) {
        document = document.apply(_worldText(i, 'el_$i', x: i * 0.7));
      }
      final visible = document.elementsForLayerInRect(
        2,
        const BoardRect(140.0, 0.0, 3.0, 1.0),
      );
      expect(visible, isNotEmpty);
      expect(visible.length, lessThan(12));
      expect(visible.every((e) => e.position!.x >= 135 && e.position!.x <= 145),
          isTrue);
    });
  });

  group('horizontal camera', () {
    test('never moves vertically and has no zoom', () {
      final viewport = BoardViewportController()
        ..onViewportSizeChanged(const Size(900, 450))
        ..onContentBoundsChanged(const BoardRect(0, 0, 6, 1));
      viewport.setViewport(const Offset(2.0, 0.8), 2.0, userInitiated: true);
      expect(viewport.cameraY, 0.0);
      expect(viewport.cameraX, 2.0);
      expect(viewport.scale, 1.0);
      expect(viewport.visibleRect.y, 0.0);
      expect(viewport.visibleRect.h, 1.0);
    });

    test('drag right inspects earlier content, drag left explores later', () {
      final viewport = BoardViewportController()
        ..onViewportSizeChanged(const Size(800, 400))
        ..onContentBoundsChanged(const BoardRect(0, 0, 12, 1))
        ..setCameraX(6.0);
      viewport.panByPixels(160); // finger moves right
      expect(viewport.cameraX, lessThan(6.0));
      final earlier = viewport.cameraX;
      viewport.panByPixels(-320); // finger moves left
      expect(viewport.cameraX, greaterThan(earlier));
    });

    test('auto-follow advances the camera when content grows right', () async {
      final viewport = BoardViewportController()
        ..onViewportSizeChanged(const Size(800, 400));
      await viewport.followLatestContent(
        contentBounds: const BoardRect(0, 0, 4, 1),
        animate: false,
      );
      final first = viewport.cameraX;
      await viewport.followLatestContent(
        contentBounds: const BoardRect(0, 0, 9, 1),
        animate: false,
      );
      expect(viewport.cameraX, greaterThan(first));
      expect(viewport.visibleRect.right, greaterThanOrEqualTo(8.8));
    });

    test('manual exploration is never interrupted by auto-follow', () async {
      final viewport = BoardViewportController()
        ..onViewportSizeChanged(const Size(800, 400))
        ..onContentBoundsChanged(const BoardRect(0, 0, 10, 1));
      viewport.onManualInteractionStart();
      viewport.onManualInteractionEnd();
      final explored = viewport.cameraX;
      await viewport.followLatestContent(animate: false);
      expect(viewport.cameraX, explored);
      expect(viewport.followLatest, isFalse);
    });
  });

  group('world transform', () {
    test('one world unit is the board height on every aspect ratio', () {
      for (final size in <Size>[
        const Size(400, 800),
        const Size(800, 400),
        const Size(1200, 800),
      ]) {
        final transform = BoardTransform.fromSize(size);
        expect(transform.sy(1.0) - transform.sy(0.0),
            transform.sx(1.0) - transform.sx(0.0));
        expect(transform.visibleWorldRect.h, 1.0);
        expect(transform.visibleWorldRect.y, 0.0);
      }
    });

    test('camera shifts x only', () {
      final base = BoardTransform.fromSize(const Size(800, 400));
      final shifted = base.withCamera(2.5);
      expect(shifted.sy(0.4), base.sy(0.4));
      expect(shifted.sx(3.5), lessThan(base.sx(3.5)));
    });
  });
}
