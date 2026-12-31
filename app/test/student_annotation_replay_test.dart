import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/blackboard/blackboard.dart';

/// Exact `board.event` envelope the production server sends back for the
/// student's own ink annotation (captured live on 2026-12-22).
const String _studentInkEnvelope = '{"event_id": "evt_student_ink-1797967910182000-0", "session_id": "b3a104be-ba17-4440-9095-b6cecac35388", "sequence": 3, "type": "draw_path", "element_id": "el_6096a4ca1b5e4dac96d807f2", "payload": {"owner": "student", "coordinate_space": "world", "client_op_id": "ink-1797967910182000-0", "points": [{"x": 0.4591, "y": 0.4154}, {"x": 0.4809, "y": 0.4318}, {"x": 0.5027, "y": 0.4482}, {"x": 0.5245, "y": 0.4645}, {"x": 0.5464, "y": 0.4755}, {"x": 0.5682, "y": 0.4836}, {"x": 0.59, "y": 0.4864}, {"x": 0.6118, "y": 0.4864}, {"x": 0.6337, "y": 0.4809}, {"x": 0.6555, "y": 0.47}, {"x": 0.6773, "y": 0.4591}, {"x": 0.6991, "y": 0.4427}, {"x": 0.7209, "y": 0.4264}, {"x": 0.7428, "y": 0.4073}, {"x": 0.7646, "y": 0.3909}, {"x": 0.7864, "y": 0.3745}, {"x": 0.8082, "y": 0.3609}, {"x": 0.8301, "y": 0.3527}, {"x": 0.8519, "y": 0.3472}, {"x": 0.8737, "y": 0.3445}, {"x": 0.8955, "y": 0.3472}, {"x": 0.9173, "y": 0.3554}, {"x": 0.9392, "y": 0.3663}, {"x": 0.961, "y": 0.38}, {"x": 0.9828, "y": 0.3963}, {"x": 1.0046, "y": 0.4127}], "closed": false, "smooth": true, "color": "#F2F0E8", "stroke_width": 2.4, "opacity": 1.0, "position": {"x": 0.4591, "y": 0.3445}, "size": {"w": 0.5454999999999999, "h": 0.14190000000000003}}, "created_at": "2026-12-22T19:31:50.222Z", "board_revision": 3, "depends_on": [], "source": "student", "animate": false}';

void main() {
  test('student ink event applies to the board document', () {
    final json = jsonDecode(_studentInkEnvelope) as Map<String, dynamic>;
    final event = BoardEvent.fromJson(json);
    // ignore: avoid_print
    print('kind=${event.kind} creates=${event.createsElement} valid=${event.payloadParsed.isValid} layer=${event.layer} seq=${event.sequence} pos=${event.position} size=${event.size}');
    final document = BoardDocument.empty(sessionId: event.sessionId).apply(event);
    // ignore: avoid_print
    print('warnings=${document.warnings}');

    expect(document.elements, hasLength(1));
    final element = document.elements.values.single;
    expect(element.isStudentOwned, isTrue);
    expect(element.kind, BoardEventType.drawPath);
  });
}
