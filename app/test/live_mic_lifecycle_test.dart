import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

/// Source-level regression guards for the live-tutorial mic lifecycle that
/// cannot be exercised without a device microphone / Qwen socket. These
/// lock in the wiring decisions: the mic is enabled whenever connected
/// (barge-in), audio.start distinguishes barge-in from answer windows,
/// permission is checked before interrupting the tutor, and the avatar
/// keeps its upward position while following playback level.
void main() {
  final liveScreen =
      File('lib/features/live/live_screen.dart').readAsStringSync();
  final avatarJs = File('assets/avatar/avatar.js').readAsStringSync();

  test('mic is hands-free: passive listen plus barge-in fallback', () {
    // No persistent mic button: the one-time gesture modal opens passive
    // listening; detected speech falls back to an interrupting barge-in.
    expect(liveScreen, contains('Enable microphone'));
    expect(liveScreen, contains('unlockForBargeIn'));
    expect(liveScreen, contains("? 'listen'"));
    expect(liveScreen, contains("_micBargeInTurn ? 'barge_in' : 'answer'"));
    expect(liveScreen, contains('_activateMic(passive: _serverVadEnabled)'));
  });

  test('permission is verified before the tutor is interrupted', () {
    final activateStart = liveScreen.indexOf('Future<void> _activateMic({');
    final permissionAt =
        liveScreen.indexOf('await _recorder.hasPermission()', activateStart);
    final interruptAt = liveScreen.indexOf(
      'await widget.client.interrupt(keepMicUnlocked: true)',
      activateStart,
    );
    expect(permissionAt, greaterThan(activateStart));
    expect(interruptAt, greaterThan(permissionAt),
        reason: 'a denied mic must not cancel a healthy tutor turn');
    expect(liveScreen, contains('Microphone permission is required to speak.'));
  });

  test('full board continues the continuous world instead of paging', () {
    // The teaching experience is one endless horizontal canvas: fullness no
    // longer asks the server for a fresh page nor slides to a page index.
    expect(liveScreen, isNot(contains('_requestFreshPage')));
    expect(liveScreen, isNot(contains('requestPageTransition(')));
    expect(liveScreen, isNot(contains('animateToPage(')));
    expect(liveScreen, contains('worldExtent'));
    expect(liveScreen, contains('followLatestContent('));
    expect(liveScreen, contains('panByPixels('));
    expect(liveScreen, isNot(contains('canvasMode:')));
  });

  test('viewport follows on every screen size without self-suspending', () {
    // Desktop/web used to sit above the mobile breakpoint, where follow and
    // focus silently no-op. Board-driven extent/bounds updates and their
    // animations notify the viewport too; those notifications must not be
    // mistaken for the student panning away and cancel following.
    expect(liveScreen, contains('BoardViewportController(tickerProvider: this)'));
    expect(liveScreen, isNot(contains('forceAutoPan')));
    expect(liveScreen, contains('_syncingBoardLayout'));
    expect(
      liveScreen,
      contains(
        'if (_syncingBoardLayout || _viewportController.isAnimating) return;',
      ),
    );
  });

  test('wave bars show only while listening, mic icon otherwise', () {
    expect(liveScreen, contains('final showingWave = listening;'));
    expect(liveScreen, isNot(contains('idleWaveLevels')));
  });

  test('mic lifecycle is serialized with generation-invalidated callbacks', () {
    // Concurrent stop/start races reached the browser worklet twice
    // (flush/process uncaught errors). Start/stop now run through one
    // queue and stream callbacks carry a generation token.
    expect(liveScreen, contains('_enqueueMicOp'));
    expect(liveScreen, contains('_micGeneration'));
    expect(liveScreen, contains('micGen != _micGeneration'));
    expect(liveScreen, contains('Future<void> _stopMicNow('));
    expect(liveScreen, contains('microphone start failed'));
    expect(liveScreen, contains('chunk.length.isOdd'));
    // Suspend joins the same serialized chain and invalidates callbacks
    // synchronously, so a worklet flush can never land in a torn-down
    // recorder; the recorder is disposed with the screen.
    final suspendStart = liveScreen.indexOf('Future<void> _suspendMicCapture(');
    expect(suspendStart, greaterThan(0));
    final suspendBody =
        liveScreen.substring(suspendStart, suspendStart + 900);
    expect(suspendBody, contains('_enqueueMicOp'));
    expect(suspendBody, contains('_micGeneration++'));
    expect(liveScreen, contains('_recorder.dispose()'));
  });

  test('silent release is discarded instead of committing rejected audio', () {
    expect(liveScreen, contains('_micGate.peakLevel < 0.08'));
    expect(liveScreen, contains('Silent release discarded'));
  });

  test('barge-in capture is echo-gated without delaying the recorder', () {
    expect(liveScreen, contains('bargeInEchoDecay'));
    expect(liveScreen,
        contains('_micResumeAt = DateTime.now().add(effectiveDecay)'));
    expect(liveScreen, isNot(contains('await Future<void>.delayed(echoDecay)')),
        reason: 'recorder must start immediately; decay gates frames instead');
  });

  test('avatar position preserved and JS holds level while speaking', () {
    // Current upward position (bottom padding + 48) must not move.
    expect(liveScreen,
        contains('bottom: MediaQuery.of(context).padding.bottom + 48'));
    expect(liveScreen, contains('TutorAvatarOverlay'));
    expect(avatarJs, contains('state.speaking'));
    expect(avatarJs, contains('state.externalLevel * 0.995'),
        reason: 'mouth follows the last fed playback slice while speaking');
  });
}
