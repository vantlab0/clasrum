import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/services/realtime_client.dart';

void main() {
  group('segment teaching events', () {
    test('all teaching envelope types parse to teachingEvent', () {
      for (final type in <String>[
        'lesson.plan.ready',
        'lesson.segment.ready',
        'lesson.segment.started',
        'speech.started',
        'speech.audio.delta',
        'speech.completed',
        'speech.cancelled',
        'board.operation.pending',
        'board.write',
        'board.svg.ready',
        'board.operation.completed',
        'board.operation.failed',
        'student.transcript',
        'tutor.interrupted',
        'tutor.answer.started',
        'tutor.resumed',
        'lesson.paused',
        'lesson.resumed',
        'lesson.completed',
        'session.recovering',
        'session.restored',
      ]) {
        expect(
            RealtimeClient.parseType(type), RealtimeMessageType.teachingEvent,
            reason: type);
      }
    });

    test('envelope fields are exposed to the live screen', () {
      final message = RealtimeMessage(
        type: RealtimeMessageType.teachingEvent,
        payload: <String, dynamic>{
          'type': 'board.operation.pending',
          'event': <String, dynamic>{
            'event_id': 'tev_1',
            'schema_version': '1.0',
            'event_type': 'board.operation.pending',
            'lesson_id': 'lesson_1',
            'segment_id': 'seg_1',
            'operation_id': 'op_1',
            'sequence': 7,
            'timestamp': '2026-12-16T00:00:00.000Z',
            'payload': <String, dynamic>{
              'tool': 'draw',
              'region': <String, dynamic>{
                'x': 0.5,
                'y': 0.5,
                'w': 0.4,
                'h': 0.3
              },
            },
          },
        },
      );
      expect(message.teachingEventType, 'board.operation.pending');
      expect(message.teachingEventId, 'tev_1');
      expect(message.teachingEventSequence, 7);
      expect(message.teachingOperationId, 'op_1');
      expect(message.teachingSegmentId, 'seg_1');
      expect(message.teachingEventPayload['tool'], 'draw');
      expect(
          message.teachingEventPayload['region'], isA<Map<String, dynamic>>());
    });

    test('board operation acknowledgement carries backend-owned ids only', () {
      final payload = RealtimeClient.boardOperationAckPayload(
        operationId: 'op_1',
        eventId: 'evt_1',
        sequence: 4,
      );
      expect(payload, <String, dynamic>{
        'type': 'board.operation.ack',
        'operation_id': 'op_1',
        'event_id': 'evt_1',
        'sequence': 4,
        'status': 'rendered',
      });
      expect(
        RealtimeClient.boardOperationAckPayload(
          operationId: 'op_2',
          eventId: 'evt_2',
          sequence: -3,
          status: 'failed',
          error: 'decode error',
        )['sequence'],
        0,
      );
    });
  });
}
