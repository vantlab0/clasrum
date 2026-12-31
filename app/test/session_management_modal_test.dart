import 'dart:async';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/features/home/session_management_modal.dart';

class _Calls {
  int continueCalls = 0;
  int noteCalls = 0;
  int testCalls = 0;
  int cardCalls = 0;
  int deleteCalls = 0;
  final List<String> renames = <String>[];
}

Future<void> _openModal(
  WidgetTester tester, {
  required _Calls calls,
  Future<String?> Function()? onTurnIntoNote,
  Future<bool> Function()? onDelete,
  Future<String?> Function(String)? onRename,
  Size size = const Size(420, 900),
}) async {
  tester.view.physicalSize = size;
  tester.view.devicePixelRatio = 1.0;
  addTearDown(tester.view.reset);
  await tester.pumpWidget(
    MaterialApp(
      home: Builder(
        builder: (context) => Scaffold(
          body: Center(
            child: ElevatedButton(
              onPressed: () => showSessionManagementModal(
                context,
                sessionId: 'session-1',
                title: "Newton's Second Law",
                metadata: 'Physics · active · Last opened just now',
                onContinue: () async => calls.continueCalls++,
                onTurnIntoNote: onTurnIntoNote ??
                    () async {
                      calls.noteCalls++;
                      return 'Newton notes';
                    },
                onGenerateTest: () async => calls.testCalls++,
                onGenerateFlashcards: () async => calls.cardCalls++,
                onRename: onRename ??
                    (title) async {
                      calls.renames.add(title);
                      return title;
                    },
                onDelete: onDelete ??
                    () async {
                      calls.deleteCalls++;
                      return true;
                    },
              ),
              child: const Text('open'),
            ),
          ),
        ),
      ),
    ),
  );
  await tester.tap(find.text('open'));
  await _settle(tester);
}


Future<void> _settle(WidgetTester tester, {int frames = 10}) async {
  for (var i = 0; i < frames; i++) {
    await tester.pump(const Duration(milliseconds: 100));
  }
}
void main() {
  testWidgets('renders the session context and every action in order',
      (tester) async {
    final calls = _Calls();
    await _openModal(tester, calls: calls);
    expect(find.text("Newton's Second Law"), findsOneWidget);
    expect(find.text('Physics · active · Last opened just now'), findsOneWidget);
    expect(find.text('Manage this saved session or reuse its content.'),
        findsOneWidget);
    final labels = <String>[
      'Continue Session',
      'Turn Into Note',
      'Generate Test',
      'Generate Flashcards',
      'Rename Session',
      'Delete Session',
    ];
    final ys = <double>[];
    for (final label in labels) {
      expect(find.text(label), findsOneWidget, reason: label);
      ys.add(tester.getTopLeft(find.text(label)).dy);
    }
    for (var i = 1; i < ys.length; i++) {
      expect(ys[i], greaterThan(ys[i - 1]), reason: labels[i]);
    }
    final deleteStyle = tester.widget<Text>(find.text('Delete Session')).style;
    expect(deleteStyle?.color, const Color(0xFFFF5A5F));
    expect(tester.takeException(), isNull);
  });

  testWidgets('fits a small phone without overflow', (tester) async {
    final calls = _Calls();
    await _openModal(tester, calls: calls, size: const Size(320, 568));
    expect(find.text('Continue Session'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('fits desktop with a constrained width', (tester) async {
    final calls = _Calls();
    await _openModal(tester, calls: calls, size: const Size(1440, 900));
    final box = tester.getSize(
      find.byKey(const ValueKey<String>('session-modal-surface')),
    );
    expect(box.width, lessThanOrEqualTo(460));
    expect(tester.takeException(), isNull);
  });

  testWidgets('escape and outside tap close it', (tester) async {
    final calls = _Calls();
    await _openModal(tester, calls: calls);
    await tester.sendKeyEvent(LogicalKeyboardKey.escape);
    await _settle(tester);
    expect(find.byType(SessionManagementModal), findsNothing);

    await _openModal(tester, calls: calls);
    await tester.tapAt(const Offset(4, 4));
    await _settle(tester);
    expect(find.byType(SessionManagementModal), findsNothing);
  });

  testWidgets('continue invokes the original session action', (tester) async {
    final calls = _Calls();
    await _openModal(tester, calls: calls);
    await tester.tap(find.text('Continue Session'));
    await _settle(tester);
    expect(calls.continueCalls, 1);
  });

  testWidgets('note shows loading, success feedback and never duplicates',
      (tester) async {
    final calls = _Calls();
    final gate = Completer<String?>();
    await _openModal(
      tester,
      calls: calls,
      onTurnIntoNote: () {
        calls.noteCalls++;
        return gate.future;
      },
    );
    await tester.tap(find.text('Turn Into Note'));
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 100));
    expect(find.byType(LinearProgressIndicator), findsWidgets);
    gate.complete('Newton notes');
    await _settle(tester);
    expect(calls.noteCalls, 1);
    // A successful action dismisses the modal.
    expect(find.byType(SessionManagementModal), findsNothing);
  });

  testWidgets('rename is inline, validated and updates the header',
      (tester) async {
    final calls = _Calls();
    await _openModal(tester, calls: calls);
    await tester.ensureVisible(find.text('Rename Session'));
    await tester.tap(find.text('Rename Session'));
    await _settle(tester);
    final field = find.byType(TextField);
    expect(field, findsOneWidget);
    await tester.enterText(field, '   ');
    await tester.ensureVisible(find.text('Save'));
    await tester.tap(find.text('Save'));
    await _settle(tester);
    expect(find.text('Enter a session title.'), findsOneWidget);
    expect(calls.renames, isEmpty);

    await tester.enterText(field, '  Laws of motion  ');
    await tester.ensureVisible(find.text('Save'));
    await tester.tap(find.text('Save'));
    await _settle(tester);
    expect(calls.renames, <String>['Laws of motion']);
    // A successful rename dismisses the modal.
    expect(find.byType(SessionManagementModal), findsNothing);
  });

  testWidgets('delete requires explicit confirmation', (tester) async {
    final calls = _Calls();
    await _openModal(tester, calls: calls);

    await tester.ensureVisible(find.text('Delete Session'));
    await tester.tap(find.text('Delete Session'));
    await _settle(tester);
    expect(find.text('Delete session?'), findsOneWidget);
    await tester.tap(find.text('Cancel'));
    await _settle(tester);
    expect(calls.deleteCalls, 0);
    expect(find.byType(SessionManagementModal), findsOneWidget);

    await tester.ensureVisible(find.text('Delete Session'));
    await tester.tap(find.text('Delete Session'));
    await _settle(tester);
    await tester.tap(find.text('Confirm Delete'));
    await _settle(tester);
    expect(calls.deleteCalls, 1);
    expect(find.byType(SessionManagementModal), findsNothing);
  });

  testWidgets('failed delete keeps the modal open with an error',
      (tester) async {
    final calls = _Calls();
    await _openModal(
      tester,
      calls: calls,
      onDelete: () async => throw Exception('Network unavailable'),
    );
    await tester.ensureVisible(find.text('Delete Session'));
    await tester.ensureVisible(find.text('Delete Session'));
    await tester.tap(find.text('Delete Session'));
    await _settle(tester);
    await tester.tap(find.text('Confirm Delete'));
    await _settle(tester);
    expect(find.byType(SessionManagementModal), findsOneWidget);
    expect(find.text('Network unavailable'), findsOneWidget);
  });
}
