import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/app_shell.dart';
import 'package:pwony/core/config.dart';
import 'package:pwony/core/storage.dart';
import 'package:pwony/core/theme.dart';
import 'package:pwony/core/widgets/glass_widgets.dart';
import 'package:pwony/features/flashcards/flashcards_screen.dart';
import 'package:pwony/features/home/home_screen.dart';
import 'package:pwony/features/mingpt/mingpt_chat_screen.dart';
import 'package:pwony/features/profile/profile_screen.dart';
import 'package:pwony/features/test_yourself/test_yourself_screen.dart';
import 'package:pwony/features/topics/topics_bottom_drawer.dart';
import 'package:pwony/features/videos/videos_screen.dart';
import 'package:shared_preferences/shared_preferences.dart';

Widget _app(AppStorage storage) {
  final config = AppConfig(
    apiBaseUrl: 'http://localhost',
    supabaseUrl: '',
    supabaseAnonKey: '',
  );
  return MaterialApp(
    theme: AppTheme.dark(),
    home: AppShell(config: config, storage: storage),
  );
}

Future<void> _dismissSheet(WidgetTester tester) async {
  final navigator = tester.state<NavigatorState>(find.byType(Navigator));
  navigator.pop();
  await tester.pumpAndSettle();
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('feature sheets still work; MiniGPT + Topics destinations',
      (tester) async {
    SharedPreferences.setMockInitialValues({});
    final storage = AppStorage(await SharedPreferences.getInstance());
    await tester.pumpWidget(_app(storage));
    await tester.pumpAndSettle();

    expect(find.byType(HomeScreen), findsOneWidget);
    expect(find.text('What do you want to learn today?'), findsOneWidget);

    // PHASE 3: MiniGPT is a dedicated full-screen page, NOT a bottom sheet.
    await tester.tap(find.text('MinGPT'));
    await tester.pumpAndSettle();
    expect(find.byType(MinGptChatScreen), findsOneWidget);
    expect(
      find.ancestor(
          of: find.byType(MinGptChatScreen),
          matching: find.byType(BottomSheet)),
      findsNothing,
    );
    expect(find.byType(Scaffold), findsWidgets); // full-screen Scaffold
    // pop back
    tester.state<NavigatorState>(find.byType(Navigator)).pop();
    await tester.pumpAndSettle();

    // PHASE 1: Topics replaces Profile in bottom navigation; single sheet.
    expect(find.text('Topics'), findsWidgets);
    expect(find.text('Profile'), findsNothing);
    await tester.tap(find.text('Topics'));
    await tester.pumpAndSettle();
    expect(find.byType(TopicsBottomDrawer), findsOneWidget);
    expect(find.text('Your Courses'), findsOneWidget);
    // only one sheet
    expect(find.byType(BottomSheet), findsOneWidget);
    await _dismissSheet(tester);

    // The orb opens a sheet menu, whose actions open their own sheets.
    await tester.tap(find.byWidgetPredicate(
      (widget) =>
          widget is Semantics && widget.properties.label == 'Open features',
    ));
    await tester.pumpAndSettle();
    for (final label in <String>[
      'Flashcards',
      'Discover Videos',
      'Test Yourself'
    ]) {
      expect(find.text(label), findsOneWidget, reason: label);
    }

    await tester.tap(find.text('Flashcards'));
    await tester.pumpAndSettle();
    expect(find.byType(FlashcardsScreen), findsOneWidget);
    expect(
      find.ancestor(
          of: find.byType(FlashcardsScreen),
          matching: find.byType(BottomSheet)),
      findsOneWidget,
    );
    expect(find.text('TOPIC'), findsOneWidget);
    expect(find.text('CARDS'), findsOneWidget);
    expect(find.text('LEARNING CONTEXT'), findsOneWidget);
    expect(find.text('Generate Flashcards'), findsOneWidget);
    expect(_semantics('Generate learning description with AI'), findsOneWidget);
    await _dismissSheet(tester);

    await tester.tap(_semantics('Open features'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Test Yourself'));
    await tester.pumpAndSettle();
    expect(find.byType(TestYourselfScreen), findsOneWidget);
    expect(find.text('QUESTIONS'), findsOneWidget);
    expect(find.text('Start Test'), findsOneWidget);
    await _dismissSheet(tester);

    await tester.tap(_semantics('Open features'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Discover Videos').last);
    await tester.pumpAndSettle();
    expect(find.byType(VideosScreen), findsOneWidget);
    await _dismissSheet(tester);

    // Home remains the single embedded destination throughout.
    expect(find.byType(HomeScreen), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('Profile screen still reachable (route preserved)',
      (tester) async {
    SharedPreferences.setMockInitialValues({});
    final storage = AppStorage(await SharedPreferences.getInstance());
    final config = AppConfig(
        apiBaseUrl: 'http://localhost', supabaseUrl: '', supabaseAnonKey: '');
    await tester.pumpWidget(MaterialApp(
      theme: AppTheme.dark(),
      home: ProfileScreen(config: config, storage: storage),
    ));
    await tester.pumpAndSettle();
    expect(find.byType(ProfileScreen), findsOneWidget);
  });

  test('AppColors.primary is CLASRUM #2B3E5C', () {
    expect(AppColors.primary.toARGB32(), 0xFF2B3E5C);
  });
}

Finder _semantics(String label) => find.byWidgetPredicate(
      (widget) => widget is Semantics && widget.properties.label == label,
    );
