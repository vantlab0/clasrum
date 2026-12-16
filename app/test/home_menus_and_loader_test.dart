import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/core/widgets/translucent_popup.dart';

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

  test('home card menu is anchored at the three-dot button', () {
    expect(homeScreen,
        contains('Future<void> _showSessionMenu(BuildContext context)'));
    expect(homeScreen, contains('showGeneralDialog<_SessionMenuAction>'));
    expect(homeScreen, contains('_SessionPopupMenu('));
    expect(homeScreen, contains('onTap: () => _showSessionMenu(context)'));
    final menuAt = homeScreen.indexOf('class _SessionPopupMenu');
    expect(menuAt, greaterThan(0));
    final menuBody = homeScreen.substring(menuAt, menuAt + 1600);
    final renameAt = menuBody.indexOf('_SessionMenuAction.rename');
    final deleteAt = menuBody.indexOf('_SessionMenuAction.delete');
    final shareAt = menuBody.indexOf('_SessionMenuAction.share');
    expect(renameAt, greaterThan(0));
    expect(deleteAt, greaterThan(renameAt));
    expect(shareAt, greaterThan(deleteAt));
    // Anchored above the button, clamped to the screen, flipped below if needed.
    expect(homeScreen, contains('buttonOrigin.dy - menuHeight - 8'));
    expect(
        homeScreen, contains('clamp(10.0, screen.width - menuWidth - 10.0)'));
    expect(homeScreen, contains('buttonOrigin.dy + box.size.height + 8'));
  });

  test('hamburger menu anchors above the bottom-nav button', () {
    expect(appShell, contains('showTranslucentMenuAnchored<String>'));
    expect(appShell, contains('ValueChanged<BuildContext>? onMenuOpened'));
    expect(appShell, contains('_toggleMenu(buttonContext)'));
    expect(appShell, isNot(contains('showTranslucentMenu<String>(')));
  });

  testWidgets('anchored popup sits above its button with Delete last in red',
      (tester) async {
    _SessionMenuActionCapture.selected = null;
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: Align(
            alignment: Alignment.bottomRight,
            child: Builder(
              builder: (buttonContext) => ElevatedButton(
                onPressed: () async {
                  final value = await showTranslucentMenuAnchored<String>(
                    context: buttonContext,
                    items: const <TranslucentMenuItem>[
                      TranslucentMenuItem(label: 'Rename', value: 'rename'),
                      TranslucentMenuItem(label: 'Share', value: 'share'),
                      TranslucentMenuItem(
                        label: 'Delete',
                        value: 'delete',
                        destructive: true,
                      ),
                    ],
                  );
                  _SessionMenuActionCapture.selected = value;
                },
                child: const Text('dots'),
              ),
            ),
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    final buttonRect = tester.getRect(find.text('dots'));

    await tester.tap(find.text('dots'));
    await tester.pumpAndSettle();

    expect(find.text('Delete'), findsOneWidget);
    final renameRect = tester.getRect(find.text('Rename'));
    final shareRect = tester.getRect(find.text('Share'));
    final deleteRect = tester.getRect(find.text('Delete'));
    // Menu is above the button, items in reading order with Delete last.
    expect(deleteRect.bottom, lessThanOrEqualTo(buttonRect.top));
    expect(renameRect.top, lessThan(shareRect.top));
    expect(shareRect.top, lessThan(deleteRect.top));

    // Delete renders in red; Rename in the normal ink colour.
    final deleteStyle = tester.widget<Text>(find.text('Delete')).style;
    final renameStyle = tester.widget<Text>(find.text('Rename')).style;
    expect(deleteStyle?.color, Colors.redAccent);
    expect(renameStyle?.color, isNot(Colors.redAccent));

    await tester.tap(find.text('Delete'));
    await tester.pumpAndSettle();
    expect(_SessionMenuActionCapture.selected, 'delete');
  });
}

class _SessionMenuActionCapture {
  static String? selected;
}
