import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/features/mingpt/mini_gpt_input_bar.dart';
import 'package:pwony/features/mingpt/widgets/mini_gpt_chrome.dart';

Widget _app({
  required VoidCallback onNewChat,
  required ValueChanged<String> onSelectChat,
  required ValueChanged<String> onSend,
  required VoidCallback onVoiceMode,
  required VoidCallback onDictation,
  required ValueChanged<String> onAttachment,
  required ValueChanged<String> onMenuAction,
  VoidCallback? onVoiceEnd,
  List<PendingAttachment> pendingAttachments = const <PendingAttachment>[],
  ValueChanged<PendingAttachment>? onRemoveAttachment,
}) {
  return MaterialApp(
    home: MiniGptChrome(
      recentChats: const <MiniGptChatItem>[
        MiniGptChatItem(id: 'c1', title: 'First chat'),
      ],
      activeChatId: 'c1',
      pendingAttachments: pendingAttachments,
      onRemoveAttachment: onRemoveAttachment,
      onNewChat: onNewChat,
      onSelectChat: onSelectChat,
      onSend: onSend,
      onVoiceMode: onVoiceMode,
      onDictation: onDictation,
      onAttachment: onAttachment,
      onMenuAction: onMenuAction,
      onVoiceEnd: onVoiceEnd,
      child: const SizedBox(),
    ),
  );
}

void main() {
  testWidgets('composer sends trimmed text; empty triggers voice mode',
      (tester) async {
    final sent = <String>[];
    var voice = 0;

    await tester.pumpWidget(_app(
      onNewChat: () {},
      onSelectChat: (_) {},
      onSend: sent.add,
      onVoiceMode: () => voice++,
      onDictation: () {},
      onAttachment: (_) {},
      onMenuAction: (_) {},
    ));

    expect(find.text('Reply to MiniGpt'), findsOneWidget);

    // Typed text + send still works.
    await tester.enterText(find.byType(TextField), '  hello  ');
    await tester.pump();
    await tester.testTextInput.receiveAction(TextInputAction.send);
    await tester.pump();
    expect(sent, contains('hello'));

    // Empty composer: blue waveform button starts live voice.
    await tester.tap(find.byIcon(Icons.mic_none));
    await tester.pump();
    expect(voice, 1);
  });

  testWidgets('empty blue waveform button enters voice UI', (tester) async {
    var voice = 0;
    var voiceEnd = 0;

    await tester.pumpWidget(_app(
      onNewChat: () {},
      onSelectChat: (_) {},
      onSend: (_) {},
      onVoiceMode: () => voice++,
      onDictation: () {},
      onAttachment: (_) {},
      onMenuAction: (_) {},
      onVoiceEnd: () => voiceEnd++,
    ));

    // Empty composer: the blue send/waveform circle shows _WaveformPainter.
    // Tapping it starts live voice (same as the mic icon).
    await tester.tap(find.byIcon(Icons.mic_none));
    await tester.pump();
    expect(voice, 1);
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

  testWidgets('queued image attachment shows pill preview above composer',
      (tester) async {
    tester.view.physicalSize = const Size(420, 900);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    final removed = <PendingAttachment>[];
    final attachment = PendingAttachment(
      localPath: '',
      name: 'board-photo.png',
      mimeType: 'image/png',
      isImage: true,
      bytes: Uint8List.fromList(base64Decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1sAAAAASUVORK5CYII=',
      )),
      uploadedUrl: '/api/v1/uploads/upload-1',
      uploadId: 'upload-1',
    );

    await tester.pumpWidget(_app(
      onNewChat: () {},
      onSelectChat: (_) {},
      onSend: (_) {},
      onVoiceMode: () {},
      onDictation: () {},
      onAttachment: (_) {},
      onMenuAction: (_) {},
      pendingAttachments: <PendingAttachment>[attachment],
      onRemoveAttachment: removed.add,
    ));
    await tester.pumpAndSettle();

    expect(find.text('board-photo.png'), findsOneWidget);
    expect(find.text('Ready to send'), findsOneWidget);
    expect(find.byType(Image), findsWidgets);

    // The pill's remove button is the first close icon in tree order
    // (the off-canvas sidebar carries later ones).
    await tester.tap(find.byIcon(Icons.close).first);
    await tester.pump();
    expect(removed, <PendingAttachment>[attachment]);
  });
}
