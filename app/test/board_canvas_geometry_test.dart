import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/blackboard/blackboard.dart';
import 'package:pwony/blackboard/runtime/blackboard_controller.dart';

BoardEvent _event({
  required int sequence,
  required String type,
  String? elementId,
  Map<String, dynamic> payload = const <String, dynamic>{},
}) =>
    BoardEvent.fromJson(<String, dynamic>{
      'event_id': 'world_$sequence',
      'session_id': 'sess_world_paint',
      'sequence': sequence,
      'type': type,
      'element_id': elementId,
      'payload': payload,
      'created_at': '2026-12-17T00:00:00.000Z',
      'board_revision': sequence,
      'animate': false,
    });

void main() {
  testWidgets(
      'geometry-only elements paint at their workspace origin, not page 0',
      (tester) async {
    var document = BoardDocument.empty(sessionId: 'sess_world_paint');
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
          'world_origin_x': 2.0,
          'transition_id': 'world_paint_transition',
        },
      ),
      // A line carries absolute page-local geometry and no position; in
      // canvas mode it must be translated by workspace 1's origin.
      _event(
        sequence: 3,
        type: 'draw_line',
        elementId: 'el_line',
        payload: <String, dynamic>{
          'start': <String, dynamic>{'x': 0.1, 'y': 0.3},
          'end': <String, dynamic>{'x': 0.3, 'y': 0.3},
        },
      ),
    ]);
    final controller = BlackboardController(
      animationsEnabled: false,
      initialDocument: document,
    );
    addTearDown(controller.dispose);

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 800,
          height: 600,
          child: BlackboardView(controller: controller, canvasMode: true),
        ),
      ),
    ));
    await tester.pump();

    final lineBounds = controller.renderCache.bounds['el_line'];
    expect(lineBounds, isNotNull);
    expect(
      lineBounds!.x,
      greaterThanOrEqualTo(2.0),
      reason: 'page-1 geometry must be shifted by the workspace origin',
    );
    final pageZeroBounds = controller.renderCache.bounds['el_p0'];
    expect(pageZeroBounds, isNotNull);
    expect(pageZeroBounds!.x, lessThan(1.0));
  });
}
