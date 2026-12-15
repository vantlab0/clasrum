import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:pwony/blackboard/model/board_event.dart';
import 'package:pwony/blackboard/model/board_element.dart';
import 'package:pwony/blackboard/model/board_geometry.dart';
import 'package:pwony/blackboard/model/board_transform.dart';
import 'package:pwony/blackboard/render/writing_pen.dart';
import 'package:pwony/blackboard/render/board_render_cache.dart';
import 'package:pwony/blackboard/render/chalk_text.dart';
import 'package:pwony/blackboard/runtime/blackboard_controller.dart';
import 'package:pwony/blackboard/runtime/animation_scheduler.dart';

int _seq = 0;

BoardEvent _event(
  String type, {
  Map<String, dynamic> payload = const {},
  String? elementId,
}) {
  _seq++;
  return BoardEvent.fromJson(<String, dynamic>{
    'event_id': 'e$_seq',
    'session_id': 's',
    'type': type,
    'sequence': _seq,
    'board_revision': _seq,
    'element_id': elementId,
    'payload': payload,
    'depends_on': const [],
    'animate': true,
    'created_at': '2026-01-01T00:00:00Z',
  });
}

void main() {
  setUp(() => _seq = 0);

  group('waiting pen (requirement 1)', () {
    test('starts when drawing request begins', () {
      final c = BlackboardController(frameDriverFactory: (_) => _NoopDriver());
      addTearDown(c.dispose);
      expect(c.waitingPenRegion, isNull);
      c.notifyDrawingRequested(
        requestId: 'r1',
        region: const BoardRect(0.1, 0.1, 0.5, 0.5),
      );
      expect(c.waitingPenRegion, const BoardRect(0.1, 0.1, 0.5, 0.5));
      expect(c.animations.isAmbient, isTrue);
      // waiting pen does not block idle / teaching event loop
      expect(c.animations.isAnimating, isFalse);
      c.notifyDrawingCancelled(requestId: 'r1');
      expect(c.waitingPenRegion, isNull);
    });

    test('stops when first drawing batch arrives', () {
      final c = BlackboardController(frameDriverFactory: (_) => _NoopDriver());
      addTearDown(c.dispose);
      c.notifyDrawingRequested(
        requestId: 'r1',
        region: const BoardRect(0.1, 0.1, 0.5, 0.5),
      );
      expect(c.waitingPenRegion, isNotNull);
      // first batch: draw_plan
      c.enqueue(_event('draw_plan', elementId: 'plan1', payload: {
        'protocol': 'clasrum.drawing',
        'version': 1,
        'title': 't',
        'elements': [
          {
            'id': 'a',
            'kind': 'rectangle',
            'geometry': {
              'position': {'x': 0.1, 'y': 0.1},
              'size': {'w': 0.2, 'h': 0.2}
            }
          }
        ],
        'batch_index': 1,
      }));
      expect(c.waitingPenRegion, isNull,
          reason: 'pen stops at first real content');
      expect(c.document['plan1'], isNotNull, reason: 'actual drawing begins');
    });

    test('actual drawing begins before all batches arrive', () {
      final c = BlackboardController(frameDriverFactory: (_) => _NoopDriver());
      addTearDown(c.dispose);
      c.notifyDrawingRequested(region: const BoardRect(0, 0, 1, 1));
      c.enqueue(_event('draw_plan', elementId: 'plan1', payload: {
        'protocol': 'clasrum.drawing',
        'version': 1,
        'title': 't',
        'elements': [
          {
            'id': 'a',
            'kind': 'rectangle',
            'geometry': {
              'position': {'x': 0.1, 'y': 0.1},
              'size': {'w': 0.2, 'h': 0.2}
            }
          }
        ],
        'batch_index': 1,
        'complete': false,
      }));
      // not complete, but first elements already in document
      final plan = c.document['plan1'];
      expect(plan, isNotNull);
      final els = (plan!.payload['elements'] as List);
      expect(els.length, 1);
      expect(plan.payload['complete'], isFalse);
    });

    test('stops when the svg illustration arrives (and reveals instantly)', () {
      final c = BlackboardController(frameDriverFactory: (_) => _NoopDriver());
      addTearDown(c.dispose);
      c.notifyDrawingRequested(
        requestId: 'r1',
        region: const BoardRect(0.1, 0.1, 0.5, 0.5),
      );
      expect(c.waitingPenRegion, isNotNull);
      expect(c.animations.isAmbient, isTrue);
      c.enqueue(_event('svg_illustration', elementId: 'svg1', payload: {
        'svg': '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">'
            '<rect x="1" y="1" width="8" height="8" fill="white"/></svg>',
        'position': {'x': 0.1, 'y': 0.1},
        'size': {'w': 0.4, 'h': 0.3},
        'title': 'Triangle',
      }));
      expect(c.waitingPenRegion, isNull,
          reason: 'shimmer must retire as soon as the diagram lands');
      expect(c.animations.isAmbient, isFalse,
          reason: 'no ambient ticker may keep running');
      expect(c.document['svg1'], isNotNull);
      // Zero-duration reveal: the element is fully visible immediately.
      expect(
        BoardAnimationScheduler.defaultDurationFor(
            BoardEventType.svgIllustration),
        Duration.zero,
      );
    });

    test('ambient stops after a draw plan finishes revealing', () {
      final c = BlackboardController(frameDriverFactory: (_) => _NoopDriver());
      addTearDown(c.dispose);
      c.enqueue(_event('draw_plan', elementId: 'plan1', payload: {
        'protocol': 'clasrum.drawing',
        'version': 1,
        'title': 't',
        'elements': [
          {
            'id': 'a',
            'kind': 'rectangle',
            'geometry': {
              'position': {'x': 0.1, 'y': 0.1},
              'size': {'w': 0.2, 'h': 0.2},
            },
            'animation': {'duration_ms': 200},
          }
        ],
        'batch_index': 1,
      }));
      c.debugTick(const Duration(seconds: 5));
      expect(c.animations.isAmbient, isFalse,
          reason: 'draw-plan motion ticker must not leak after completion');
    });

    test('waiting pen disappears on cancellation and failure', () {
      final c = BlackboardController(frameDriverFactory: (_) => _NoopDriver());
      addTearDown(c.dispose);
      c.notifyDrawingRequested(region: const BoardRect(0, 0, 1, 1));
      c.notifyDrawingCancelled();
      expect(c.waitingPenRegion, isNull);

      c.notifyDrawingRequested(region: const BoardRect(0, 0, 1, 1));
      c.notifyDrawingFailed();
      expect(c.waitingPenFailed, isTrue);
      expect(c.waitingPenRegion, isNotNull,
          reason: 'subtle error state inside region');
      // not blocking the lesson: no reveal held
      expect(c.animations.isAnimating, isFalse);
    });
  });

  group('handwriting pen (requirement 3)', () {
    final transform = BoardTransform.fromSize(const Size(800, 600));
    final engine = ChalkTextEngine();
    final bounds = BoardBoundsRegistry();

    test('follows text', () {
      final el = _textElement('hello world');
      final a = WritingPenResolver.resolve(
        element: el,
        position: const BoardPoint(0.1, 0.1),
        progress: 0.1,
        transform: transform,
        textEngine: engine,
        bounds: bounds,
        narrow: false,
        textForElement: (e) => 'hello world',
        styleForType: (t) => 'body',
        headingLevel: (e) => 1,
        textWrapWidthPx: (t, p, o, n) => 200,
      );
      final b = WritingPenResolver.resolve(
        element: el,
        position: const BoardPoint(0.1, 0.1),
        progress: 0.8,
        transform: transform,
        textEngine: engine,
        bounds: bounds,
        narrow: false,
        textForElement: (e) => 'hello world',
        styleForType: (t) => 'body',
        headingLevel: (e) => 1,
        textWrapWidthPx: (t, p, o, n) => 200,
      );
      expect(a, isNotNull);
      expect(b, isNotNull);
      expect(b!.dx, greaterThan(a!.dx));
    });

    test('follows wrapped text to next line', () {
      final el =
          _textElement('one two three four five six seven eight nine ten');
      final early = WritingPenResolver.resolve(
        element: el,
        position: const BoardPoint(0.05, 0.1),
        progress: 0.15,
        transform: transform,
        textEngine: engine,
        bounds: bounds,
        narrow: false,
        textForElement: (e) =>
            'one two three four five six seven eight nine ten',
        styleForType: (t) => 'body',
        headingLevel: (e) => 1,
        textWrapWidthPx: (t, p, o, n) => 90,
      );
      final late = WritingPenResolver.resolve(
        element: el,
        position: const BoardPoint(0.05, 0.1),
        progress: 0.7,
        transform: transform,
        textEngine: engine,
        bounds: bounds,
        narrow: false,
        textForElement: (e) =>
            'one two three four five six seven eight nine ten',
        styleForType: (t) => 'body',
        headingLevel: (e) => 1,
        textWrapWidthPx: (t, p, o, n) => 90,
      );
      expect(early, isNotNull);
      expect(late, isNotNull);
      // wrapped text: later progress reaches lower lines; not parked at block end early
      expect(late!.dy, greaterThanOrEqualTo(early!.dy));
    });

    test('follows equations', () {
      final el = BoardElement(
        elementId: 'eq',
        type: 'write_equation',
        level: 3,
        payload: {'text': 'x^2 + y^2 = z^2'},
        position: const BoardPoint(0.2, 0.3),
        size: const BoardSize(0.3, 0.1),
        createdSequence: 1,
      );
      final a = WritingPenResolver.resolve(
        element: el,
        position: const BoardPoint(0.2, 0.3),
        progress: 0.25,
        transform: transform,
        textEngine: engine,
        bounds: bounds,
        narrow: false,
        textForElement: (e) => null,
        styleForType: (t) => 'body',
        headingLevel: (e) => 1,
        textWrapWidthPx: (t, p, o, n) => 200,
      );
      final b = WritingPenResolver.resolve(
        element: el,
        position: const BoardPoint(0.2, 0.3),
        progress: 0.75,
        transform: transform,
        textEngine: engine,
        bounds: bounds,
        narrow: false,
        textForElement: (e) => null,
        styleForType: (t) => 'body',
        headingLevel: (e) => 1,
        textWrapWidthPx: (t, p, o, n) => 200,
      );
      expect(a, isNotNull);
      expect(b, isNotNull);
      expect(b!.dx, greaterThan(a!.dx));
    });

    test('drawing pen follows paths', () {
      final el = BoardElement(
        elementId: 'p',
        type: 'draw_path',
        level: 4,
        payload: {
          'points': [
            {'x': 0.1, 'y': 0.1},
            {'x': 0.5, 'y': 0.1},
            {'x': 0.5, 'y': 0.5}
          ]
        },
        createdSequence: 1,
      );
      final a = WritingPenResolver.resolve(
        element: el,
        position: BoardPoint.zero,
        progress: 0.1,
        transform: transform,
        textEngine: engine,
        bounds: bounds,
        narrow: false,
        textForElement: (e) => null,
        styleForType: (t) => 'body',
        headingLevel: (e) => 1,
        textWrapWidthPx: (t, p, o, n) => 200,
      );
      final b = WritingPenResolver.resolve(
        element: el,
        position: BoardPoint.zero,
        progress: 0.9,
        transform: transform,
        textEngine: engine,
        bounds: bounds,
        narrow: false,
        textForElement: (e) => null,
        styleForType: (t) => 'body',
        headingLevel: (e) => 1,
        textWrapWidthPx: (t, p, o, n) => 200,
      );
      expect(a, isNotNull);
      expect(b, isNotNull);
      expect((a! - b!).distance, greaterThan(1.0));
    });

    test('pen disappears after animation completes', () {
      final c = BlackboardController(frameDriverFactory: (_) => _NoopDriver());
      addTearDown(c.dispose);
      c.enqueue(_event('write_text', elementId: 't1', payload: {
        'text': 'hi',
        'position': {'x': 0.1, 'y': 0.1}
      }));
      expect(c.writingPenElementId, 't1');
      // drive scheduler to completion
      c.debugTick(const Duration(seconds: 5));
      expect(c.writingPenElementId, isNull);
    });
  });

  group('scrolling and zooming during animations', () {
    test('pen tip tracks live transform under pan/zoom', () {
      final base = BoardTransform.fromSize(const Size(800, 600));
      final el = BoardElement(
        elementId: 't',
        type: 'write_text',
        level: 2,
        payload: {
          'text': 'hello world',
          'position': {'x': 0.2, 'y': 0.2}
        },
        position: const BoardPoint(0.2, 0.2),
        createdSequence: 1,
      );
      ui.Offset? resolve(BoardTransform t) => WritingPenResolver.resolve(
            element: el,
            position: const BoardPoint(0.2, 0.2),
            progress: 0.5,
            transform: t,
            textEngine: ChalkTextEngine(),
            bounds: BoardBoundsRegistry(),
            narrow: false,
            textForElement: (e) => 'hello world',
            styleForType: (s) => 'body',
            headingLevel: (e) => 1,
            textWrapWidthPx: (a, b, c, d) => 200,
          );
      final normal = resolve(base);
      // zoom in 2x
      final zoomed =
          resolve(base.withViewport(offset: ui.Offset.zero, scale: 2.0));
      expect(normal, isNotNull);
      expect(zoomed, isNotNull);
      expect(zoomed!.dx, isNot(closeTo(normal!.dx, 0.01)));
      // no crash; pen recomputed against current transform
      final scrolled = resolve(
          base.withViewport(offset: const ui.Offset(0, 0.1), scale: 1.0));
      expect(scrolled, isNotNull);
    });
  });

  group('scheduler ambient', () {
    test('ambient does not block idle', () {
      final s = BoardAnimationScheduler(driverFactory: (_) => _NoopDriver());
      addTearDown(s.dispose);
      s.startAmbient();
      expect(s.isAmbient, isTrue);
      expect(s.isAnimating, isFalse);
      expect(s.isIdle, isTrue);
      s.debugAdvanceClock(const Duration(milliseconds: 500));
      expect(s.animationClock.inMilliseconds, 500);
      s.stopAmbient();
      expect(s.isAmbient, isFalse);
    });
  });
}

class _NoopDriver implements BoardFrameDriver {
  @override
  void start() {}
  @override
  void stop() {}
  @override
  bool get isTicking => false;
  @override
  void dispose() {}
}

BoardElement _textElement(String text) => BoardElement(
      elementId: 't',
      type: 'write_text',
      level: 2,
      payload: {
        'text': text,
        'position': {'x': 0.1, 'y': 0.1}
      },
      position: const BoardPoint(0.1, 0.1),
      createdSequence: 1,
    );
