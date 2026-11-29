import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/features/live/mic_capture_gate.dart';

void main() {
  test('tutor playback prevents microphone transmission', () {
    final g = MicCaptureGate()..micUnlocked = true;
    expect(g.shouldForwardFrame(DateTime.now()), isTrue);
    g.tutorPlaying = true;
    expect(g.shouldForwardFrame(DateTime.now()), isFalse);
    g.tutorPlaying = false;
    g.captureSuspended = true;
    expect(g.shouldForwardFrame(DateTime.now()), isFalse);
  });

  test('microphone only opens after drain and echo-decay; transition discarded', () {
    final g = MicCaptureGate()..micUnlocked = true;
    final t0 = DateTime.fromMillisecondsSinceEpoch(100000);
    g.resumeAt = t0.add(g.echoDecay);
    expect(g.shouldForwardFrame(t0), isFalse, reason: 'transition frames discarded');
    expect(g.shouldForwardFrame(t0.add(g.echoDecay)), isTrue, reason: 'after echo-decay');
  });

  test('not forwarded when mic locked', () {
    final g = MicCaptureGate()..micUnlocked = false;
    expect(g.shouldForwardFrame(DateTime.now()), isFalse);
  });

  test('residual echo does not trigger student speech', () {
    final g = MicCaptureGate()..micUnlocked = true;
    // single loud spike while tutor speaking -> rejected
    g.tutorPlaying = true;
    expect(g.registerSpeechWindow(true), isFalse);
    g.tutorPlaying = false;
    // one isolated spike, not sustained
    expect(g.registerSpeechWindow(true), isFalse);
    expect(g.registerSpeechWindow(false), isFalse);
    expect(g.speechDetected, isFalse);
  });

  test('genuine student speech still works', () {
    final g = MicCaptureGate(minSpeechWindows: 3)..micUnlocked = true;
    expect(g.registerSpeechWindow(true), isFalse);
    expect(g.registerSpeechWindow(true), isFalse);
    expect(g.registerSpeechWindow(true), isTrue, reason: 'sustained speech confirmed');
    expect(g.speechDetected, isTrue);
  });

  test('tutor audio cannot be submitted as a student response', () {
    final g = MicCaptureGate()..micUnlocked = true;
    g.suspend(reason: 'tutor_response_started');
    for (var i = 0; i < 10; i++) {
      expect(g.registerSpeechWindow(true), isFalse);
    }
    expect(g.shouldForwardFrame(DateTime.now()), isFalse);
    expect(g.speechDetected, isFalse);
  });
}
