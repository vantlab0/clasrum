import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/services/conversation_voice_client.dart';

void main() {
  group('ConversationVoiceClient.parseType', () {
    test('recognizes connected acknowledgement', () {
      expect(
          ConversationVoiceClient.parseType('connected'),
          ConversationVoiceMessageType.connected);
    });

    test('recognizes session.ready', () {
      expect(
          ConversationVoiceClient.parseType('session.ready'),
          ConversationVoiceMessageType.sessionReady);
    });

    test('recognizes audio.delta', () {
      expect(
          ConversationVoiceClient.parseType('audio.delta'),
          ConversationVoiceMessageType.audioDelta);
    });

    test('recognizes audio.done', () {
      expect(
          ConversationVoiceClient.parseType('audio.done'),
          ConversationVoiceMessageType.audioDone);
    });

    test('recognizes transcript.entry', () {
      expect(
          ConversationVoiceClient.parseType('transcript.entry'),
          ConversationVoiceMessageType.transcriptEntry);
    });

    test('recognizes teacher.state', () {
      expect(
          ConversationVoiceClient.parseType('teacher.state'),
          ConversationVoiceMessageType.teacherState);
    });

    test('recognizes session.ended', () {
      expect(
          ConversationVoiceClient.parseType('session.ended'),
          ConversationVoiceMessageType.sessionEnded);
    });

    test('recognizes session.interrupted', () {
      expect(
          ConversationVoiceClient.parseType('session.interrupted'),
          ConversationVoiceMessageType.sessionInterrupted);
    });

    test('recognizes error', () {
      expect(
          ConversationVoiceClient.parseType('error'),
          ConversationVoiceMessageType.error);
    });

    test('treats unknown message as unknown (not fatal error)', () {
      expect(
          ConversationVoiceClient.parseType('some.future.message'),
          ConversationVoiceMessageType.unknown);
    });

    test('treats null as unknown', () {
      expect(
          ConversationVoiceClient.parseType(null),
          ConversationVoiceMessageType.unknown);
    });
  });

  group('ConversationVoiceClient message payloads', () {
    test('session.end carries reason', () {
      final p = ConversationVoiceClient.sessionEndPayload(reason: 'student');
      expect(p['type'], 'session.end');
      expect(p['reason'], 'student');
    });

    test('session.interrupt is barge-in', () {
      final p = ConversationVoiceClient.interruptPayload();
      expect(p, <String, dynamic>{'type': 'session.interrupt'});
    });

    test('ping carries timestamp', () {
      final p = ConversationVoiceClient.pingPayload();
      expect(p['type'], 'ping');
      expect(p['t'], isA<int>());
    });
  });
}
