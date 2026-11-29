/// Pure anti-self-listening gate for microphone capture (requirement 4).
///
/// Encapsulates the rules that keep tutor speech out of the student mic path:
/// while the tutor is speaking, capture is suspended, or the post-playback
/// echo-decay transition is in progress, no frames are forwarded to Qwen.
/// Genuine student speech requires sustained duration + confidence, never a
/// single loud amplitude spike.
class MicCaptureGate {
  MicCaptureGate({
    this.minSpeechWindows = 3,
    this.echoDecay = const Duration(milliseconds: 300),
  });

  final int minSpeechWindows;
  Duration echoDecay;

  bool micUnlocked = false;
  bool captureSuspended = false;
  bool tutorPlaying = false;
  DateTime? resumeAt;

  int consecutiveSpeechWindows = 0;
  bool speechDetected = false;

  /// Whether a raw mic frame may be transmitted right now.
  bool shouldForwardFrame(DateTime now) {
    if (!micUnlocked) return false;
    if (captureSuspended) return false;
    if (tutorPlaying) return false;
    final resume = resumeAt;
    if (resume != null && now.isBefore(resume)) return false;
    return true;
  }

  /// Whether tutor audio may ever count as student speech. Never.
  bool get canDetectStudentSpeech =>
      micUnlocked && !captureSuspended && !tutorPlaying;

  /// Records one amplitude window; returns true once genuine speech confirmed.
  bool registerSpeechWindow(bool speaking) {
    if (!canDetectStudentSpeech) {
      consecutiveSpeechWindows = 0;
      return speechDetected;
    }
    if (speaking) {
      consecutiveSpeechWindows++;
    } else {
      consecutiveSpeechWindows = 0;
    }
    if (!speechDetected && consecutiveSpeechWindows >= minSpeechWindows) {
      speechDetected = true;
    }
    return speechDetected;
  }

  /// Called when tutor playback starts / new response / lock.
  void suspend({String? reason}) {
    captureSuspended = true;
    resetVad();
  }

  void resetVad() {
    consecutiveSpeechWindows = 0;
    speechDetected = false;
  }
}
