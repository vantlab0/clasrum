/// Pure anti-self-listening gate for microphone capture (Avelut policy port).
///
/// Keeps tutor speech out of the student mic path:
/// - while the tutor is speaking / capture suspended / echo-decay: no frames
/// - near-noise-floor peaks during tutor output are treated as speaker echo
/// - genuine student speech needs sustained windows + confidence, never a
///   single loud amplitude spike
class MicCaptureGate {
  MicCaptureGate({
    this.minSpeechWindows = 3,
    this.echoDecay = const Duration(milliseconds: 300),
    /// Avelut: ignore as speaker echo when peak is near the noise floor.
    this.echoIgnorePeak = 0.08,
    /// Avelut: peak at/above this is always accepted as real student speech.
    this.realSpeechPeak = 0.12,
    this.peakWindow = const Duration(milliseconds: 300),
  });

  final int minSpeechWindows;
  Duration echoDecay;

  /// Peak level (0..1) below which energy during tutor playback is echo.
  final double echoIgnorePeak;

  /// Peak level (0..1) at/above which barge-in is treated as real speech.
  final double realSpeechPeak;

  final Duration peakWindow;

  bool micUnlocked = false;
  bool captureSuspended = false;
  bool tutorPlaying = false;
  DateTime? resumeAt;

  int consecutiveSpeechWindows = 0;
  bool speechDetected = false;

  final List<({double peak, DateTime t})> _peakWindow =
      <({double peak, DateTime t})>[];

  /// Rolling peak mic level over [peakWindow] (0..1).
  double get peakLevel {
    if (_peakWindow.isEmpty) return 0.0;
    var max = 0.0;
    for (final e in _peakWindow) {
      if (e.peak > max) max = e.peak;
    }
    return max;
  }

  /// Record one normalised peak sample (0..1) for the echo window.
  void registerPeakLevel(double peak, DateTime now) {
    final p = peak.clamp(0.0, 1.0);
    _peakWindow.add((peak: p, t: now));
    final cutoff = now.subtract(peakWindow);
    _peakWindow.removeWhere((e) => e.t.isBefore(cutoff));
  }

  /// Avelut echo classification: soft energy while tutor is active is echo.
  /// The residual decay window after tutor drain is active too: sub-real
  /// peaks there are speaker bleed, not student speech, even though
  /// [tutorPlaying] and [captureSuspended] have already cleared.
  bool isLikelySpeakerEcho(DateTime now) {
    final inDecay = resumeAt != null && now.isBefore(resumeAt!);
    if (!tutorPlaying && !captureSuspended && !inDecay) return false;
    final peak = peakLevel;
    if (peak >= realSpeechPeak) return false;
    if (inDecay && !tutorPlaying && !captureSuspended) return true;
    return peak < echoIgnorePeak;
  }

  /// Peak floor for a local barge-in while the tutor is audible.
  ///
  /// The speaker's own output always reaches the microphone. On a loud phone
  /// that bleed clears the generic barge-in threshold and the tutor
  /// interrupts itself: the response is then marked stale and its remaining
  /// audio is dropped while board writes continue (the "silent but still
  /// writing" pattern). Require the mic to be clearly louder than the output
  /// currently being fed instead of trusting a fixed threshold.
  double bargeInPeakThreshold({
    required double tutorLevel,
    required bool serverVad,
  }) {
    final base = serverVad ? 0.55 : 0.28;
    final level =
        tutorLevel.isFinite ? tutorLevel.clamp(0.0, 1.0) : 0.0;
    final echoFloor = level * (serverVad ? 1.0 : 0.75);
    return echoFloor > base ? echoFloor : base;
  }

  /// Whether a raw mic frame may be transmitted right now.
  bool shouldForwardFrame(DateTime now) {
    if (!micUnlocked) return false;
    if (captureSuspended) return false;
    if (tutorPlaying) return false;
    final resume = resumeAt;
    if (resume != null && now.isBefore(resume)) return false;
    // Near-floor residual after tutor audio still counts as echo.
    if (isLikelySpeakerEcho(now)) return false;
    return true;
  }

  /// Frame forwarding for hands-free barge-in.
  ///
  /// Unlike [shouldForwardFrame], this allows frames while the tutor is
  /// playing so provider semantic VAD can hear an interruption. Loud peaks are
  /// still classified by [isLikelySpeakerEcho], so quiet speaker bleed is
  /// dropped while genuine student speech passes through.
  bool shouldForwardFrameForBargeIn(DateTime now) {
    if (!micUnlocked || captureSuspended) return false;
    final resume = resumeAt;
    if (resume != null && now.isBefore(resume)) return false;
    if (isLikelySpeakerEcho(now)) return false;
    return true;
  }

  /// Continuous provider-VAD feeding (Grok docs): while `turn_detection` is
  /// enabled the client keeps appending audio *during* model responses; the
  /// server segments speech and interrupts (`interrupt_response`). No local
  /// echo/resume gating — browser AEC + provider semantic VAD filter bleed.
  /// Dropping quiet frames here delayed user speech until tutor playback
  /// drained (production `frame_dropped echo=True` spam).
  bool shouldForwardFrameContinuous() {
    return micUnlocked && !captureSuspended;
  }

  /// Whether tutor audio may ever count as student speech. Never.
  bool get canDetectStudentSpeech =>
      micUnlocked && !captureSuspended && !tutorPlaying;

  /// Records one amplitude window; returns true once genuine speech confirmed.
  ///
  /// When [peak01] is provided, applies the Avelut rolling-peak echo filter so
  /// soft speaker bleed never confirms speech.
  bool registerSpeechWindow(bool speaking, {double? peak01, DateTime? now}) {
    final t = now ?? DateTime.now();
    if (peak01 != null) {
      registerPeakLevel(peak01, t);
    }
    if (!canDetectStudentSpeech) {
      consecutiveSpeechWindows = 0;
      return speechDetected;
    }
    if (peak01 != null && isLikelySpeakerEcho(t)) {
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
    tutorPlaying = true;
    resetVad();
  }

  /// Tutor output fully drained; start echo-decay before capture may resume.
  void onTutorDrained(DateTime now) {
    tutorPlaying = false;
    resumeAt = now.add(echoDecay);
  }

  void resumeCapture() {
    captureSuspended = false;
  }

  void unlock() {
    micUnlocked = true;
  }

  void lock() {
    micUnlocked = false;
    captureSuspended = false;
    tutorPlaying = false;
    resumeAt = null;
    resetVad();
    _peakWindow.clear();
  }

  void resetVad() {
    consecutiveSpeechWindows = 0;
    speechDetected = false;
  }
}
