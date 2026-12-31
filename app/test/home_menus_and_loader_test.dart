import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/core/widgets/translucent_popup.dart';

/// Regression guards for:
/// * the connecting loader staying up until the first AI response
///   (live_screen.dart cannot be driven without a real socket/device);
/// * the home card three-dot menu being an anchored popup positioned above
///   its button (clamped to the screen, flipped below when there is no room)
///   with Rename / Delete / Share in that order (shared popup widget is
///   widget-tested separately).
void main() {
  final liveScreen =
      File('lib/features/live/live_screen.dart').readAsStringSync();
  final homeScreen =
      File('lib/features/home/home_screen.dart').readAsStringSync();
  final appShell = File('lib/app_shell.dart').readAsStringSync();

  test('loader clears only on first AI response, not on session.ready', () {
    expect(liveScreen, contains('void _markFirstAiResponse()'));
    // First tutor audio delta clears the loader...
    final audioCase =
        liveScreen.indexOf('case RealtimeMessageType.audioDelta:');
    final audioMark = liveScreen.indexOf('_markFirstAiResponse()', audioCase);
    final nextCase =
        liveScreen.indexOf('case RealtimeMessageType.', audioCase + 10);
    expect(audioMark, greaterThan(audioCase));
    expect(audioMark, lessThan(nextCase));
    // ...and so does the first live board event.
    final boardCase =
        liveScreen.indexOf('case RealtimeMessageType.boardEvent:');
    expect(liveScreen.indexOf('_markFirstAiResponse()', boardCase),
        lessThan(boardCase + 200));
    // The connected state must keep the loader until then.
    final connectedAt = liveScreen.indexOf('case ConnectionState.connected:',
        liveScreen.indexOf('void _syncConnectionUi'));
    final interruptedAt =
        liveScreen.indexOf('case ConnectionState.interrupted:', connectedAt);
    final connectedBody = liveScreen.substring(connectedAt, interruptedAt);
    expect(connectedBody, contains('_firstAiResponseReceived'));
    expect(connectedBody, isNot(contains('_loaderActive = false')));
    // Overlay is driven by the loader flag, not the transport state.
    expect(liveScreen, contains('if (_loaderActive && _error == null)'));
  });

  test('session cards open the centered management modal, no three-dot menu', () {
    expect(homeScreen, isNot(contains('_SessionPopupMenu')));
    expect(homeScreen, isNot(contains('_SessionMenuAction')));
    expect(homeScreen, isNot(contains('moreOptions')));
    expect(homeScreen, contains('showSessionManagementModal('));
    expect(homeScreen, contains('_openSessionModal'));
    expect(homeScreen, contains('_openSessionModal(lesson)'));
    // Real session operations replace local-only rename/delete.
    expect(homeScreen, contains('/lessons/\$id'));
    expect(homeScreen, contains('http.patch('));
    expect(homeScreen, contains('http.delete('));
  });

  test('bottom nav is one three-destination dock without a menu orb', () {
    for (final label in <String>['Home', 'Notes', 'Profile']) {
      expect(appShell, contains("LiquidNavItem(label: '$label'"));
    }
    expect(appShell, isNot(contains("LiquidNavItem(label: 'Activity'")));
    expect(appShell, isNot(contains('_buildMenuOrb')));
    expect(appShell, isNot(contains('showTranslucentMenuAnchored')));
  });
}
