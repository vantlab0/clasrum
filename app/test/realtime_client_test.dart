import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/blackboard/model/board_geometry.dart';
import 'package:pwony/services/realtime_client.dart';

void main() {
  group('RealtimeClient.parseType', () {
    test('recognizes connected acknowledgement', () {
      expect(
          RealtimeClient.parseType('connected'), RealtimeMessageType.connected);
    });

    test('recognizes session.ready', () {
      expect(RealtimeClient.parseType('session.ready'),
          RealtimeMessageType.sessionReady);
    });

    test('recognizes user.speech_started as the barge-in signal', () {
      expect(RealtimeClient.parseType('user.speech_started'),
          RealtimeMessageType.userSpeechStarted);
    });

    test('speech_started interruption payload exposes response + item ids', () {
      final message = RealtimeMessage(
        type: RealtimeMessageType.userSpeechStarted,
        payload: <String, dynamic>{
          'type': 'user.speech_started',
          'source': 'qwen',
          'response_id': 'r_tutor',
          'interrupt': true,
          'item_id': 'item_student_1',
        },
      );
      expect(message.responseId, 'r_tutor');
      expect(message.payload['interrupt'], isTrue);
      expect(message.payload['item_id'], 'item_student_1');
    });

    test('recognizes manual-mode microphone gate messages', () {
      expect(RealtimeClient.parseType('mic.unlock'),
          RealtimeMessageType.micUnlock);
      expect(RealtimeClient.parseType('mic.lock'), RealtimeMessageType.micLock);
    });

    test('recognizes per-minute billing messages and payload fields', () {
      expect(RealtimeClient.parseType('billing.tick'),
          RealtimeMessageType.billingTick);
      expect(RealtimeClient.parseType('billing.exhausted'),
          RealtimeMessageType.billingExhausted);

      final exhausted = RealtimeMessage(
        type: RealtimeMessageType.billingExhausted,
        payload: <String, dynamic>{
          'type': 'billing.exhausted',
          'reason': 'daily_limit',
          'subscription_status': 'active',
          'daily_limit_minutes': 30,
          'daily_minutes_remaining': 0,
          'period_end': '2027-01-15T12:00:00.000Z',
        },
      );
      expect(exhausted.billingReason, 'daily_limit');
      expect(exhausted.billingSubscriptionStatus, 'active');
      expect(exhausted.billingDailyLimitMinutes, 30);
      expect(exhausted.billingDailyMinutesRemaining, 0);
      expect(exhausted.billingPeriodEnd, '2027-01-15T12:00:00.000Z');

      final tick = RealtimeMessage(
        type: RealtimeMessageType.billingTick,
        payload: <String, dynamic>{
          'type': 'billing.tick',
          'minute_index': 3,
          'daily_limit_minutes': 30,
          'daily_minutes_remaining': 27,
        },
      );
      expect(tick.billingMinuteIndex, 3);
      expect(tick.billingDailyMinutesRemaining, 27);
    });

    test('recognizes session.error as error', () {
      expect(
          RealtimeClient.parseType('session.error'), RealtimeMessageType.error);
    });

    test('treats unknown message as unknown (not fatal error)', () {
      expect(RealtimeClient.parseType('some.future.message'),
          RealtimeMessageType.unknown);
    });

    test('treats null as unknown', () {
      expect(RealtimeClient.parseType(null), RealtimeMessageType.unknown);
    });
  });

  group('RealtimeClient manual-mode payloads', () {
    test('barge-in keeps the answer window open on mic press', () {
      final plain = RealtimeClient.interruptPayload();
      expect(plain, <String, dynamic>{'type': 'session.interrupt'});
      final ptt = RealtimeClient.interruptPayload(keepMicUnlocked: true);
      expect(ptt['type'], 'session.interrupt');
      expect(ptt['keep_mic_unlocked'], isTrue);
    });

    test('audio.start carries the explicit answer request id', () {
      final payload = RealtimeClient.audioStartPayload(requestId: 'req_42');
      expect(payload['type'], 'audio.start');
      expect(payload['sample_rate'], 16000);
      expect(payload['format'], 'pcm16');
      expect(payload['reason'], 'answer');
      expect(payload['request_id'], 'req_42');
    });

    test('audio.start barge_in reason opens a student-initiated turn', () {
      final payload = RealtimeClient.audioStartPayload(
        requestId: 'barge_7',
        reason: 'barge_in',
      );
      expect(payload['type'], 'audio.start');
      expect(payload['reason'], 'barge_in');
      expect(payload['request_id'], 'barge_7');
      // Default remains the answer-window reason.
      expect(
        RealtimeClient.audioStartPayload(requestId: 'r1')['reason'],
        'answer',
      );
    });

    test('audio.stop distinguishes submit from cancel and keeps request id',
        () {
      final submitted =
          RealtimeClient.audioStopPayload(submitted: true, requestId: 'req_42');
      expect(submitted['type'], 'audio.stop');
      expect(submitted['submitted'], isTrue);
      expect(submitted['request_id'], 'req_42');

      final cancelled = RealtimeClient.audioStopPayload(
        submitted: false,
        requestId: 'req_42',
      );
      expect(cancelled['submitted'], isFalse);
      expect(cancelled['request_id'], 'req_42');

      final noId = RealtimeClient.audioStopPayload(submitted: false);
      expect(noId.containsKey('request_id'), isFalse);
    });

    test('board.clear carries a client sequence for idempotency', () {
      expect(
        RealtimeClient.boardClearPayload(sequence: 12),
        <String, dynamic>{'type': 'board.clear', 'sequence': 12},
      );
      expect(RealtimeClient.boardClearPayload(sequence: -1)['sequence'], 0);
    });

    test('page transition request carries idempotent transition id', () {
      final payload = RealtimeClient.pageTransitionRequestPayload(
        transitionId: 'pt-9',
        atSequence: 42,
        currentPage: 1,
      );
      expect(payload, <String, dynamic>{
        'type': 'board.page_transition_request',
        'transition_id': 'pt-9',
        'at_sequence': 42,
        'current_page': 1,
        'reason': 'client_full',
      });
      expect(
        RealtimeClient.pageTransitionRequestPayload(
          transitionId: 'pt-9',
          atSequence: -2,
        )['at_sequence'],
        0,
      );
    });

    test('viewport_full report is clamped and carries measured rect', () {
      final payload = RealtimeClient.viewportFullPayload(
        sequence: -3,
        coverage: 1.4,
        visibleRect: const BoardRect(0.1, 0.2, 0.8, 0.7),
        scale: 9.0,
        offset: const Offset(0.25, 0.5),
        narrow: true,
        contentExtent: 2.4,
        reason: 'scroll_bottom',
      );
      expect(payload['type'], 'board.viewport_full');
      expect(payload['sequence'], 0);
      expect(payload['coverage'], 1.0);
      expect(payload['scale'], 2.0);
      expect(payload['visible_rect'],
          <String, dynamic>{'x': 0.1, 'y': 0.2, 'w': 0.8, 'h': 0.7});
      expect(payload['offset'], <String, dynamic>{'x': 0.25, 'y': 0.5});
      expect(payload['layout_mode'], 'mobile');
      expect(payload['content_extent'], 2.4);
      expect(payload['reason'], 'scroll_bottom');
    });
  });

  group('RealtimeMessage microphone gate', () {
    test('mic.unlock exposes request id, reason and answer requirement', () {
      final message = RealtimeMessage(
        type: RealtimeMessageType.micUnlock,
        payload: <String, dynamic>{
          'type': 'mic.unlock',
          'lesson_id': 'lesson-1',
          'request_id': 'req_7',
          'reason': 'wait_for_student',
          'requires_answer': true,
          'turn_detection': 'manual',
        },
      );
      expect(message.type, RealtimeMessageType.micUnlock);
      expect(message.micRequestId, 'req_7');
      expect(message.micReason, 'wait_for_student');
      expect(message.micRequiresAnswer, isTrue);
      expect(message.micTurnDetection, 'manual');
      expect(message.micServerVadEnabled, isFalse);
    });

    test('mic.unlock reports negotiated semantic VAD', () {
      final message = RealtimeMessage(
        type: RealtimeMessageType.micUnlock,
        payload: <String, dynamic>{
          'type': 'mic.unlock',
          'request_id': 'req_8',
          'requires_answer': true,
          'turn_detection': 'semantic_vad',
        },
      );
      expect(message.micTurnDetection, 'semantic_vad');
      expect(message.micServerVadEnabled, isTrue);
    });

    test('mic.lock carries reason without an answer requirement', () {
      final message = RealtimeMessage(
        type: RealtimeMessageType.micLock,
        payload: <String, dynamic>{
          'type': 'mic.lock',
          'reason': 'answer_submitted',
          'requires_answer': false,
        },
      );
      expect(message.type, RealtimeMessageType.micLock);
      expect(message.micReason, 'answer_submitted');
      expect(message.micRequiresAnswer, isFalse);
    });
  });
}
