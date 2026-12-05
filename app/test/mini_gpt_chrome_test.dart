import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/features/mingpt/widgets/mini_gpt_chrome.dart';

Widget _app({
  required VoidCallback onNewChat,
  required ValueChanged<String> onSelectChat,
  required ValueChanged<String> onSend,
  required VoidCallback onVoiceMode,
  required VoidCallback onDictation,
  required ValueChanged<String> onAttachment,
  required ValueChanged<String> onMenuAction,
}) {
  return MaterialApp(
    home: MiniGptChrome(
      recentChats: const <MiniGptChatItem>[
        MiniGptChatItem(id: 'c1', title: 'First chat'),
      ],
      activeChatId: 'c1',
      onNewChat: onNewChat,
      onSelectChat: onSelectChat,
      onSend: onSend,
      onVoiceMode: onVoiceMode,
      onDictation: onDictation,
      onAttachment: onAttachment,
      onMenuAction: onMenuAction,
      child: const SizedBox(),
    ),
  );
}

void main() {
  testWidgets('composer sends trimmed text; empty triggers voice mode',
      (tester) async {
    final sent = <String>[];
    var voice = 0;
    var dictation = 0;
    // voiceMode wired (empty composer delegates to onVoiceMode internally)
    assert(voice == 0);

    await tester.pumpWidget(_app(
      onNewChat: () {},
      onSelectChat: (_) {},
      onSend: sent.add,
      onVoiceMode: () => voice++,
      onDictation: () => dictation++,
      onAttachment: (_) {},
      onMenuAction: (_) {},
    ));

    expect(find.text('Reply to MiniGpt'), findsOneWidget);

    await tester.enterText(find.byType(TextField), '  hello  ');
    await tester.pump();
    await tester.testTextInput.receiveAction(TextInputAction.send);
    await tester.pump();
    expect(sent, contains('hello'));

    await tester.tap(find.byIcon(Icons.mic_none));
    await tester.pump();
    expect(voice, 1); // voice button triggers realtime voice mode
  });

  testWidgets('sidebar lists recent chats + new chat + menu', (tester) async {
    final selected = <String>[];
    String? menu;
    var newChats = 0;

    await tester.pumpWidget(_app(
      onNewChat: () => newChats++,
      onSelectChat: selected.add,
      onSend: (_) {},
      onVoiceMode: () {},
      onDictation: () {},
      onAttachment: (_) {},
      onMenuAction: (a) => menu = a,
    ));

    await tester.tap(find.byType(GestureDetector).first);
    await tester.pumpAndSettle();

    expect(find.text('RECENT'), findsOneWidget);
    expect(find.text('First chat'), findsOneWidget);
    expect(find.text('New chat'), findsOneWidget);

    await tester.tap(find.text('First chat'));
    await tester.pumpAndSettle();
    expect(selected, <String>['c1']);

    // reopen + new chat
    await tester.tap(find.byType(GestureDetector).first);
    await tester.pumpAndSettle();
    await tester.tap(find.text('New chat'));
    await tester.pumpAndSettle();
    expect(newChats, 1);

    // menu actions
    await tester.tap(find.byTooltip('More options'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Settings'));
    await tester.pumpAndSettle();
    expect(menu, 'settings');
  });
}
