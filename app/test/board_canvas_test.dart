import 'dart:ui' show Offset, Size;

import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/blackboard/blackboard.dart';
import 'package:pwony/blackboard/model/board_transform.dart';

BoardEvent _event({
  required int sequence,
  required String type,
  String? elementId,
  Map<String, dynamic> payload = const <String, dynamic>{},
}) =>
    BoardEvent.fromJson(<String, dynamic>{
      'event_id': 'canvas_$sequence',
      'session_id': 'sess_canvas',
      'sequence': sequence,
      'type': type,
      'element_id': elementId,
      'payload': payload,
      'created_at': '2026-12-17T00:00:00.000Z',
      'board_revision': sequence,
    });

BoardDocument _twoPageDocument() {
  var document = BoardDocument.empty(sessionId: 'sess_canvas');
  document = document.applyAll(<BoardEvent>[
    _event(
      sequence: 1,
      type: 'write_text',
      elementId: 'el_p0',
      payload: <String, dynamic>{
        'text': 'page zero',
        'position': <String, dynamic>{'x': 0.1, 'y': 0.1},
        'size': <String, dynamic>{'w': 0.4, 'h': 0.1},
      },
    ),
    _event(
      sequence: 2,
      type: 'clear',
      payload: <String, dynamic>{
        'scope': 'all',
        'page_transition': true,
        'from_page': 0,
        'to_page': 1,
        'page_id': 'page_1',
        'transition_id': 'canvas_transition',
      },
    ),
    _event(
      sequence: 3,
      type: 'write_text',
      elementId: 'el_p1',
      payload: <String, dynamic>{
        'text': 'page one',
        'position': <String, dynamic>{'x': 0.1, 'y': 0.1},
        'size': <String, dynamic>{'w': 0.4, 'h': 0.1},
      },
    ),
  ]);
  return document;
}

void main() {
  test('canvas mode keeps every workspace on one continuous world axis', () {
    final document = _twoPageDocument();
    expect(document.activePage, 1);
    final canvas = document.asCanvas();
    final paint = canvas.elementsInPaintOrder;
    expect(paint.map((element) => element.elementId),
        containsAll(<String>['el_p0', 'el_p1']));
    final pageZero = paint.firstWhere((element) => element.elementId == 'el_p0');
    final pageOne = paint.firstWhere((element) => element.elementId == 'el_p1');
    // The second workspace starts after the real content of the first one,
    // not at a fixed page multiple.
    expect(
      pageOne.position!.x,
      greaterThanOrEqualTo(pageZero.position!.x + 0.4),
    );
    expect(
      document.worldOriginOf(1),
      greaterThan(document.worldOriginOf(0)),
    );
    expect(canvas.visibleElements.length, 2);
    expect(canvas.worldExtent, greaterThan(1.0));
    // Raw document still filters to the active page.
    expect(document.visibleElements.map((e) => e.elementId), <String>['el_p1']);
  });

  test('persisted workspace origins win over packed migration', () {
    var document = BoardDocument.empty(sessionId: 'sess_canvas');
    document = document.applyAll(<BoardEvent>[
      _event(
        sequence: 1,
        type: 'write_text',
        elementId: 'el_p0',
        payload: <String, dynamic>{
          'text': 'page zero',
          'position': <String, dynamic>{'x': 0.1, 'y': 0.1},
          'size': <String, dynamic>{'w': 0.4, 'h': 0.1},
        },
      ),
      _event(
        sequence: 2,
        type: 'clear',
        payload: <String, dynamic>{
          'scope': 'all',
          'page_transition': true,
          'from_page': 0,
          'to_page': 1,
          'page_id': 'page_1',
          'world_origin_x': 3.5,
          'transition_id': 'canvas_transition',
        },
      ),
    ]);
    expect(document.worldOriginOf(1), 3.5);
    expect(document.worldOriginOf(1), greaterThan(document.worldOriginOf(0)));
  });

  test('canvas bounds and snapshot restore preserve horizontal offsets', () {
    final canvas = _twoPageDocument().asCanvas();
    final bounds = canvas.boundsOf(<String>['el_p1']);
    expect(bounds, isNotNull);
    expect(bounds!.x, greaterThanOrEqualTo(0.5));
    final restored = BoardDocument.fromJson(canvas.toJson()).asCanvas();
    final restoredBounds = restored.boundsOf(<String>['el_p1']);
    expect(restoredBounds, isNotNull);
    expect(restoredBounds!.x, closeTo(bounds.x, 1e-6));
  });

  test('transform clamps and exposes a horizontal canvas extent', () {
    final transform = BoardTransform.fromSize(
      const Size(800, 600),
      horizontalExtent: 3,
    );
    final clamped = BoardTransform.clampOffset(
      const Offset(2.5, 0),
      scale: 1.0,
      logicalExtent: 1.0,
      horizontalExtent: 3.0,
    );
    expect(clamped, const Offset(2.0, 0.0));
    final viewport = transform.withViewport(
      offset: const Offset(2, 0),
      scale: 1,
      horizontalExtent: 3,
    );
    expect(viewport.visibleLogicalRect.x, 2.0);
    expect(viewport.horizontalExtent, 3.0);
  });
}
