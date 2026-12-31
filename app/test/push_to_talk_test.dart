import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/features/live/push_to_talk.dart';

void main() {
  group('push-to-talk lifecycle', () {
    test('microphone opens only after unlock and activation', () {
      final ptt = PushToTalkController();
      expect(ptt.activate(), isNull, reason: 'locked mic cannot open');
      ptt.unlock('req_1');
      expect(ptt.state, PttState.idle,
          reason: 'unlock alone does not open mic');
      final activation = ptt.activate();
      expect(activation, isNotNull);
      expect(activation!.requestId, 'req_1');
      expect(activation.bargeIn, isTrue,
          reason: 'pressing mic interrupts tutor');
      expect(ptt.isActive, isTrue);
    });

    test('only frames captured while active are counted', () {
      final ptt = PushToTalkController()..unlock('req_1');
      ptt.registerBytes(800); // before activation: ignored
      expect(ptt.capturedBytes, 0);
      ptt.activate();
      ptt.registerBytes(900);
      expect(ptt.capturedBytes, 900);
    });

    test('release commits audio once', () {
      final ptt = PushToTalkController(minSubmitBytes: 1600)
        ..unlock('req_1')
        ..activate();
      ptt.registerBytes(3200);
      expect(ptt.release(), PttReleaseAction.commit);
      expect(ptt.release(), PttReleaseAction.none, reason: 'duplicate release');
      ptt.markCommitted();
      expect(ptt.state, PttState.submitting);
      ptt.complete();
      expect(ptt.unlocked, isFalse);
    });

    test('empty submission is discarded, never committed', () {
      final ptt = PushToTalkController(minSubmitBytes: 1600)
        ..unlock('req_1')
        ..activate();
      ptt.registerBytes(200);
      expect(ptt.release(), PttReleaseAction.discard);
      // The answer window stays open for a retry.
      expect(ptt.unlocked, isTrue);
      expect(ptt.activate(), isNotNull);
    });

    test('repeated activation cannot open a second turn', () {
      final ptt = PushToTalkController()..unlock('req_1');
      final first = ptt.activate();
      final second = ptt.activate();
      expect(first, isNotNull);
      expect(second, isNull);
      expect(ptt.generation, 1);
    });

    test('interruption invalidates stale activation', () {
      final ptt = PushToTalkController()..unlock('req_1');
      final activation = ptt.activate()!;
      expect(ptt.isCurrent(activation.generation), isTrue);
      ptt.lock(); // interrupt / mic.lock from backend
      expect(ptt.isCurrent(activation.generation), isFalse);
      expect(ptt.unlocked, isFalse);
      expect(ptt.activate(), isNull);
    });

    test('aborted start recovery: cancelTurn re-enables activation', () {
      // Regression: an aborted _startListening (permission denied, playback
      // still active, capture failure) left the controller in `active`;
      // every later tap returned null from activate() and the button looked
      // dead. cancelTurn (called on those abort paths) must restore idle
      // while keeping the answer window open.
      final ptt = PushToTalkController()..unlock('req_1');
      expect(ptt.activate(), isNotNull);
      expect(ptt.activate(), isNull,
          reason: 'stuck active: tap silently ignored');
      ptt.cancelTurn();
      expect(ptt.state, PttState.idle);
      expect(ptt.unlocked, isTrue, reason: 'window/root request preserved');
      expect(ptt.activate(), isNotNull,
          reason: 'tap works again after recovery');
    });

    test('barge-in turn minted outside an answer window can activate', () {
      final ptt = PushToTalkController();
      expect(ptt.activate(), isNull, reason: 'no window yet');
      ptt.unlockForBargeIn('barge_42');
      expect(ptt.isBargeInTurn, isTrue);
      final activation = ptt.activate();
      expect(activation, isNotNull);
      expect(activation!.requestId, 'barge_42');
      expect(activation.bargeIn, isTrue);
      ptt.registerBytes(3200);
      expect(ptt.release(), PttReleaseAction.commit);
      ptt.markCommitted();
      ptt.complete();
      expect(ptt.isBargeInTurn, isFalse, reason: 'locking clears origin');
      // A server answer window is not a barge-in turn.
      ptt.unlock('req_9');
      expect(ptt.isBargeInTurn, isFalse);
    });

    test('late result after new unlock cannot commit old bytes', () {
      final ptt = PushToTalkController(minSubmitBytes: 1600)
        ..unlock('req_1')
        ..activate();
      ptt.registerBytes(3200);
      ptt.lock();
      ptt.unlock('req_2');
      expect(ptt.capturedBytes, 0);
      ptt.activate();
      expect(ptt.capturedBytes, 0, reason: 'old turn audio is discarded');
    });
  });
}
