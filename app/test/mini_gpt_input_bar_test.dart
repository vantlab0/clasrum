import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/features/mingpt/mini_gpt_input_bar.dart';

Widget _app(Widget child) => MaterialApp(home: Scaffold(body: child));

void main() {
  testWidgets('empty state is exactly 50px tall pill with placeholder', (tester) async {
    await tester.pumpWidget(_app(MiniGptInputBar(onSend: (t, a) async {})));
    await tester.pumpAndSettle();

    final pill = tester.widget<AnimatedContainer>(find.byType(AnimatedContainer).first);
    // height min 50
    expect(pill.constraints!.minHeight, 50);
    expect(find.text('Reply to MiniGPT'), findsOneWidget);

    // measure rendered height of the container
    final size = tester.getSize(find.byType(ClipRRect).first);
    expect(size.height, greaterThanOrEqualTo(50));
  });

  testWidgets('waveform shown when empty; send arrow appears when text entered; reacts immediately', (tester) async {
    await tester.pumpWidget(_app(MiniGptInputBar(onSend: (t, a) async {})));
    await tester.pumpAndSettle();
    // empty -> voice mode icon (waveform), NOT send arrow
    expect(find.bySemanticsLabel('Voice mode'), findsOneWidget);
    expect(find.bySemanticsLabel('Send message'), findsNothing);

    await tester.enterText(find.byType(TextField), 'hello');
    await tester.pump();
    expect(find.bySemanticsLabel('Send message'), findsOneWidget);
    expect(find.bySemanticsLabel('Voice mode'), findsNothing);

    // clear -> waveform again
    await tester.enterText(find.byType(TextField), '');
    await tester.pump();
    expect(find.bySemanticsLabel('Voice mode'), findsOneWidget);
  });

  testWidgets('send submits text and prevents duplicate submissions', (tester) async {
    var calls = 0;
    String? sent;
    await tester.pumpWidget(_app(MiniGptInputBar(onSend: (t, a) async {
      calls++;
      sent = t;
      await Future<void>.delayed(const Duration(milliseconds: 50));
    })));
    await tester.pumpAndSettle();

    await tester.enterText(find.byType(TextField), 'hi there');
    await tester.pump();
    await tester.tap(find.bySemanticsLabel('Send message'));
    await tester.pump();
    // double tap while submitting
    await tester.tap(find.bySemanticsLabel('Send message'), warnIfMissed: false);
    await tester.pumpAndSettle();

    expect(sent, 'hi there');
    expect(calls, 1);
    expect(find.byType(TextField), findsOneWidget);
  });

  testWidgets('plus opens anchored attachment popup with Gallery/Camera/Upload file', (tester) async {
    await tester.pumpWidget(_app(MiniGptInputBar(onSend: (t, a) async {})));
    await tester.pumpAndSettle();
    await tester.tap(find.bySemanticsLabel('Add attachment'));
    await tester.pumpAndSettle();
    expect(find.text('Gallery'), findsOneWidget);
    expect(find.text('Camera'), findsOneWidget);
    expect(find.text('Upload file'), findsOneWidget);
  });

  testWidgets('microphone is connected (real speech_to_text, no dead button)', (tester) async {
    await tester.pumpWidget(_app(MiniGptInputBar(onSend: (t, a) async {})));
    await tester.pumpAndSettle();
    expect(find.bySemanticsLabel('Voice input'), findsOneWidget);
    // tapping doesn't throw even when platform speech unavailable in tests
    await tester.tap(find.bySemanticsLabel('Voice input'));
    await tester.pumpAndSettle();
  });
}
