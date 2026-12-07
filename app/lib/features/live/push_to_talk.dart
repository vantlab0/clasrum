/// Portable push-to-talk state machine for the live tutorial.
///
/// Ported from Avelut's microphone lifecycle (protocol behaviour only — no
/// browser WebAudio): pressing the mic immediately barges in and opens an
/// answer turn; releasing commits audio at most once; stale bytes and repeated
/// activations are ignored. Audio transport itself stays in LiveScreen.
enum PttState { idle, active, committing, submitting }

enum PttReleaseAction { none, discard, commit }

class PttActivation {
  const PttActivation({
    required this.requestId,
    required this.generation,
    required this.bargeIn,
  });

  final String requestId;
  final int generation;

  /// Activation always interrupts tutor playback, whether or not audio is
  /// currently streaming: that is what makes barge-in immediate.
  final bool bargeIn;
}

/// Pure guards around one student answer turn.
class PushToTalkController {
  PushToTalkController({this.minSubmitBytes = 1600});

  /// A manual tap must contain at least ~50 ms of PCM16 mono audio to commit.
  final int minSubmitBytes;

  PttState state = PttState.idle;
  String? requestId;
  bool unlocked = false;
  int generation = 0;
  int capturedBytes = 0;
  bool _commitIssued = false;

  /// True when the open turn was minted locally by a barge-in press (student
  /// interrupted teaching) rather than granted by mic.unlock for a question.
  bool isBargeInTurn = false;

  /// Backend granted an answer window (mic.unlock). The mic stays closed until
  /// the student actually presses it.
  void unlock(String id) {
    generation++;
    unlocked = true;
    requestId = id;
    state = PttState.idle;
    capturedBytes = 0;
    _commitIssued = false;
    isBargeInTurn = false;
  }

  /// Student pressed the mic outside an answer window: mint a barge-in turn
  /// locally. Activation still requires [activate], which barges in; the
  /// backend opens the matching capture on audio.start(reason: barge_in) and
  /// a committed release submits it like any answer.
  void unlockForBargeIn(String id) {
    unlock(id);
    isBargeInTurn = true;
  }

  /// Answer committed/cancelled/expired: reject any late asynchronous result.
  void lock() {
    generation++;
    unlocked = false;
    requestId = null;
    state = PttState.idle;
    capturedBytes = 0;
    _commitIssued = false;
    isBargeInTurn = false;
  }

  /// Open the mic for this turn. Repeated presses while active/committing are
  /// ignored so a double tap cannot barge in twice or commit twice.
  PttActivation? activate() {
    if (!unlocked) return null;
    final id = requestId;
    if (id == null || id.isEmpty) return null;
    if (state != PttState.idle) return null;
    state = PttState.active;
    capturedBytes = 0;
    _commitIssued = false;
    return PttActivation(
      requestId: id,
      generation: generation,
      bargeIn: true,
    );
  }

  /// Counts only frames forwarded while the mic is actually active.
  void registerBytes(int count) {
    if (state != PttState.active || count <= 0) return;
    capturedBytes += count;
  }

  /// Release the mic. The first valid release either commits or discards;
  /// every later release is a no-op.
  PttReleaseAction release({bool manual = true}) {
    if (state != PttState.active) return PttReleaseAction.none;
    if (!unlocked || requestId == null || requestId!.isEmpty) {
      state = PttState.idle;
      return PttReleaseAction.none;
    }
    final minimum = manual ? minSubmitBytes : (minSubmitBytes * 2);
    if (capturedBytes < minimum) {
      state = PttState.idle;
      return PttReleaseAction.discard;
    }
    if (_commitIssued) {
      // Defensive: never send two commits for a single press/release cycle.
      state = PttState.idle;
      return PttReleaseAction.none;
    }
    _commitIssued = true;
    state = PttState.committing;
    return PttReleaseAction.commit;
  }

  /// Call after the commit has been handed to the transport.
  void markCommitted() {
    if (state == PttState.committing) state = PttState.submitting;
  }

  /// Cancelled press (long press): keep the answer window open for a retry but
  /// invalidate anything captured in this turn.
  void cancelTurn() {
    generation++;
    state = PttState.idle;
    capturedBytes = 0;
    _commitIssued = false;
  }

  /// The student's answer has been submitted; the answer window closes.
  void complete() {
    if (state == PttState.submitting || state == PttState.committing) {
      lock();
    }
  }

  bool isCurrent(int turnGeneration) => turnGeneration == generation;
  bool get isActive => state == PttState.active;
}
