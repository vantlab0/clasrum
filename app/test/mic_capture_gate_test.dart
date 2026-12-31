import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/features/live/mic_capture_gate.dart';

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

  test('Avelut: near-floor peaks during tutor output are speaker echo', () {
    final g = MicCaptureGate()..micUnlocked = true;
    final now = DateTime.fromMillisecondsSinceEpoch(200000);
    g.tutorPlaying = true;
    g.registerPeakLevel(0.04, now); // below echoIgnorePeak 0.08
    expect(g.isLikelySpeakerEcho(now), isTrue);
    expect(g.shouldForwardFrame(now), isFalse);
  });

  test('Avelut: loud peak is real speech even mid tutor playback classification', () {
    final g = MicCaptureGate()..micUnlocked = true;
    final now = DateTime.fromMillisecondsSinceEpoch(300000);
    g.tutorPlaying = true;
    g.registerPeakLevel(0.25, now); // above realSpeechPeak 0.12
    expect(g.isLikelySpeakerEcho(now), isFalse);
    // Frames still blocked while tutorPlaying; classification alone is not enough.
    expect(g.shouldForwardFrame(now), isFalse);
  });

  test('onTutorDrained starts echo-decay window', () {
    final g = MicCaptureGate()..micUnlocked = true;
    final now = DateTime.fromMillisecondsSinceEpoch(400000);
    g.suspend(reason: 'play');
    g.onTutorDrained(now);
    expect(g.tutorPlaying, isFalse);
    expect(g.shouldForwardFrame(now), isFalse); // still suspended / decay
    g.resumeCapture();
    expect(g.shouldForwardFrame(now), isFalse); // decay not elapsed
    expect(g.shouldForwardFrame(now.add(g.echoDecay)), isTrue);
  });

  test('residual bleed band after drain is echo until decay elapses', () {
    final g = MicCaptureGate()..micUnlocked = true;
    final t0 = DateTime.fromMillisecondsSinceEpoch(500000);
    g.suspend(reason: 'play');
    g.onTutorDrained(t0);
    g.resumeCapture();
    // Bleed peak in the 0.08-0.12 band during the decay window.
    g.registerPeakLevel(0.10, t0);
    expect(g.isLikelySpeakerEcho(t0), isTrue);
    expect(g.shouldForwardFrame(t0), isFalse);
    for (var i = 0; i < 5; i++) {
      expect(g.registerSpeechWindow(true, peak01: 0.10, now: t0), isFalse,
          reason: 'speaker bleed must never confirm student speech');
    }
    // A genuinely loud peak is real speech even inside the window.
    g.registerPeakLevel(0.30, t0);
    expect(g.isLikelySpeakerEcho(t0), isFalse);
    // After decay, normal forwarding resumes.
    final later = t0.add(g.echoDecay);
    expect(g.isLikelySpeakerEcho(later), isFalse);
    expect(g.shouldForwardFrame(later), isTrue);
  });
}

void bargeInThresholdTests() {
  test('barge-in peak floor follows the tutor output level', () {
    final g = MicCaptureGate();
    expect(g.bargeInPeakThreshold(tutorLevel: 0, serverVad: true), 0.4);
    expect(
      g.bargeInPeakThreshold(tutorLevel: 0.8, serverVad: true),
      closeTo(0.72, 1e-9),
    );
    expect(
      g.bargeInPeakThreshold(tutorLevel: 0.8, serverVad: false),
      closeTo(0.52, 1e-9),
    );
    expect(g.bargeInPeakThreshold(tutorLevel: 0.2, serverVad: false), 0.18);
    expect(
      g.bargeInPeakThreshold(tutorLevel: double.nan, serverVad: true),
      0.4,
    );
  });
  bargeInThresholdTests();
}
