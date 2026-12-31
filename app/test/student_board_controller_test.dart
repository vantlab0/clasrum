import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/blackboard/blackboard.dart';
import 'package:clasrum/features/live/student_board_controller.dart';

void main() {
  test('server echo binds the created element and undo can erase it', () {
    final sent = <Map<String, dynamic>>[];
    final controller = StudentBoardController(
      sendOp: sent.add,
      document: () => BoardDocument.empty(sessionId: 'sess_student'),
    );

    controller.setTool(StudentTool.pen);
    controller.pointerDown(const Offset(0.2, 0.2));
    controller.pointerMove(const Offset(0.3, 0.25));
    controller.pointerUp();

    expect(sent, hasLength(1));
    final opId = sent.single['op_id'] as String;

    // The server echoes the persisted annotation with its element id. The
    // echo must bind to the local action without throwing (the action's
    // element id list used to be a const list).
    final event = BoardEvent.fromJson(<String, dynamic>{
      'event_id': 'evt_student_$opId',
      'session_id': 'sess_student',
      'sequence': 3,
      'type': 'draw_path',
      'element_id': 'el_student_1',
      'payload': <String, dynamic>{
        'owner': 'student',
        'client_op_id': opId,
        'points': <Map<String, double>>[
          {'x': 0.2, 'y': 0.2},
          {'x': 0.3, 'y': 0.25},
        ],
        'position': {'x': 0.2, 'y': 0.2},
        'size': {'w': 0.1, 'h': 0.05},
      },
      'animate': false,
    });
    expect(() => controller.onBoardEvent(event), returnsNormally);

    controller.undo();
    expect(sent, hasLength(2));
    expect(sent.last['op'], 'erase');
    expect(sent.last['element_ids'], contains('el_student_1'));
  });
}
