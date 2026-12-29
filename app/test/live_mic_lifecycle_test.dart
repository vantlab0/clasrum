import 'dart:io';

import 'package:flutter_test/flutter_test.dart';

/// Source-level regression guards for the live-tutorial mic lifecycle.
///
/// These lock in the always-on mic + provider-VAD contract without needing a
/// device microphone / live socket:
/// - mic capture is continuous while unmuted (no tutor-playback teardown)
/// - provider turn detection is honoured (not local fake VAD)
/// - unexpected stream end/failure is surfaced honestly (no false unmuted)
/// - recovery is single-flight and never duplicates the recorder
void main() {
  final liveScreen =
      File('lib/features/live/live_screen.dart').readAsStringSync();

  test('mic is hands-free: passive listen plus barge-in fallback', () {
    // Mic is muted by default; unmute starts passive capture. Barge-in
    // turn is only marked for explicit (non-passive) barge-ins.
    expect(liveScreen, contains('unlockForBargeIn'));
    expect(liveScreen, contains("? 'listen'"));
    expect(liveScreen, contains("_micBargeInTurn ? 'barge_in' : 'answer'"));
    expect(liveScreen, contains('_activateMic(passive: true)'));
    expect(liveScreen, contains('bool _micMuted = true;'));
  });

  test('unmuting starts physical recorder; explicit mute stops it', () {
    // Toggle to unmuted activates capture (gesture-enabled, passive start).
    expect(liveScreen, contains("if (_micPhase == _MicPhase.idle && !_submittingTurn) {"));
    expect(liveScreen, contains('unawaited(_activateMic(passive: true));'));
    // Explicit mute stops the recorder and reports muted state.
    final toggle = liveScreen.indexOf('Future<void> _toggleMicMute() async {');
    final muteBranch = liveScreen.indexOf('if (next) {', toggle);
    final stopAt = liveScreen.indexOf('_stopMic(discard: true, silent: true, notifyServer: false)', muteBranch);
    final idleAt = liveScreen.indexOf('_micPhase = _MicPhase.idle', muteBranch);
    expect(stopAt, greaterThan(muteBranch));
    expect(idleAt, greaterThan(stopAt));
  });

  test('tutor playback never stops or restarts the recorder', () {
    // No automatic recorder teardown path may exist for tutor playback.
    expect(liveScreen, isNot(contains('_suspendMicCapture')));
    expect(liveScreen, isNot(contains('_resumeMicAfterTutor')));
    expect(liveScreen, isNot(contains('_autoMicRestartTimer')));

    // Audio deltas / playback start must not touch the recorder.
    final handleDelta = liveScreen.indexOf('void _handleAudioDelta(');
    final deltaBody = liveScreen.substring(handleDelta, handleDelta + 500);
    expect(deltaBody, isNot(contains('_stopMic')));
    expect(deltaBody, isNot(contains('_recorder.stop()')));
    expect(deltaBody, isNot(contains('unawaited(_suspendMicCapture')));

    final onPlayback = liveScreen.indexOf('void _onPlaybackChanged()');
    final playbackBody = liveScreen.substring(onPlayback, liveScreen.indexOf('void _resetVadState()'));
    expect(playbackBody, contains('Tutor playback must NEVER stop the recorder'));
    expect(playbackBody, isNot(contains('_suspendMicCapture')));
    expect(playbackBody, isNot(contains('_resumeMicAfterTutor')));
    expect(playbackBody, isNot(contains('_startAlwaysOnMic()')));
  });

  test('provider VAD keeps forwarding audio during tutor playback (continuous capture)', () {
    // Forwarding is gated by transmission state, not by stopping capture.
    expect(liveScreen, contains('shouldForwardFrameContinuous()'));
    expect(liveScreen, contains('_micGate.captureSuspended =\n              _micCaptureSuspended || (!_serverVadEnabled && tutorActive);'));
    // Continuous mode does not locally suspend hardware for playback.
    expect(liveScreen, contains('bool _micCaptureSuspended = false;'));
  });

  test('stream completion/error is detected and never leaves a fake listening state', () {
    expect(liveScreen, contains('onDone: () {'));
    expect(liveScreen, contains('_handleMicStreamEnded'));
    expect(liveScreen, contains('_MicPhase.interrupted'));
    expect(liveScreen, contains('_MicPhase.failed'));
    // Recovery/failure paths mark muted+failed rather than silent "listening".
    expect(liveScreen, contains("Microphone capture failed. Tap the mic to unmute and retry."));
  });

  test('recovery is single-flight and does not duplicate an active recorder', () {
    expect(liveScreen, contains('_micRecoveryInProgress'));
    expect(liveScreen, contains('_micPhase == _MicPhase.listening'));
    expect(liveScreen, contains('_micPhase == _MicPhase.starting'));
    expect(liveScreen, contains('_micPhase == _MicPhase.submitting'));
    // Reconnect only recovers when interrupted/idle, never over a live stream.
    expect(liveScreen, contains('_micPhase == _MicPhase.interrupted'));
    expect(liveScreen, contains("||\n              _micPhase == _MicPhase.idle)) {"));
    final recover = liveScreen.indexOf('Future<void> _recoverInterruptedMic() async {');
    final body = liveScreen.substring(recover, liveScreen.indexOf('void _diag(String event,'));
    expect(body, contains('if (_micRecoveryInProgress) return;'));
    expect(body, contains('return;'));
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
    expect(liveScreen, contains('Microphone permission is required. Tap mic to unmute and retry.'));
  });

  test('mic lifecycle is serialized with generation-invalidated callbacks', () {
    expect(liveScreen, contains('_enqueueMicOp'));
    expect(liveScreen, contains('_micGeneration'));
    expect(liveScreen, contains('micGen != _micGeneration'));
    expect(liveScreen, contains('Future<void> _stopMicNow('));
    expect(liveScreen, contains('microphone start failed'));
    expect(liveScreen, contains('chunk.length.isOdd'));
    // Recorder is still disposed with the screen (no leaked handle).
    expect(liveScreen, contains('_recorder.dispose()'));
  });

  test('barge-in rebinds turn on the same continuous stream (no recorder restart)', () {
    final flush = liveScreen.indexOf('Future<void> _flushPlaybackForLocalSpeech(');
    final flushBody = liveScreen.substring(flush, liveScreen.indexOf('/// Speech detected while the tutor is speaking'));
    expect(flushBody, contains('await widget.client.interrupt(keepMicUnlocked: true);'));
    expect(flushBody, contains('await _reopenPassiveListenNow();'));
    expect(flushBody, isNot(contains('_stopMic(')));
    expect(flushBody, isNot(contains('_startListening(')));

    final reopen = liveScreen.indexOf('Future<void> _reopenPassiveListenNow() async {');
    final reopenBody = liveScreen.substring(reopen, liveScreen.indexOf('Future<void> _lockMicLocally() async {'));
    expect(reopenBody, contains("if (_micPhase != _MicPhase.listening) return;"));
    expect(reopenBody, contains("widget.client.audioStart(requestId: id, reason: 'listen')"));
    expect(reopenBody, isNot(contains('startStream')));
  });

  test('full board continues the continuous world instead of paging', () {
    expect(liveScreen, isNot(contains('_requestFreshPage')));
    expect(liveScreen, isNot(contains('requestPageTransition(')));
    expect(liveScreen, isNot(contains('animateToPage(')));
    expect(liveScreen, contains('worldExtent'));
    expect(liveScreen, contains('followLatestContent('));
    expect(liveScreen, contains('panByPixels('));
  });

  test('viewport follows on every screen size without self-suspending', () {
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
}
