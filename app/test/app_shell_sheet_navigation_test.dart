import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/app_shell.dart';
import 'package:pwony/core/config.dart';
import 'package:pwony/core/storage.dart';
import 'package:pwony/core/theme.dart';
import 'package:pwony/features/flashcards/flashcards_screen.dart';
import 'package:pwony/features/home/home_screen.dart';
import 'package:pwony/features/notes/notes_screen.dart';
import 'package:pwony/features/profile/profile_screen.dart';
import 'package:pwony/features/test_yourself/test_yourself_screen.dart';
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

  testWidgets('remaining destinations work; removed features are gone',
      (tester) async {
    SharedPreferences.setMockInitialValues({});
    final storage = AppStorage(await SharedPreferences.getInstance());
    await tester.pumpWidget(_app(storage));
    await tester.pumpAndSettle();

    expect(find.byType(HomeScreen), findsOneWidget);
    expect(find.text('What do you want to learn today?'), findsOneWidget);

    // Removed features are absent from navigation.
    expect(find.text('MinGPT'), findsNothing);
    expect(find.text('Topics'), findsNothing);
    expect(find.text('Discover Videos'), findsNothing);

    // Notes is a real remaining destination.
    expect(find.text('Notes'), findsWidgets);
    await tester.tap(find.text('Notes').first);
    await tester.pump();
    await tester.pump(const Duration(milliseconds: 500));
    expect(find.byType(NotesScreen), findsOneWidget);
    await _dismissSheet(tester);

    // Profile remains reachable from the dock.
    await tester.tap(find.text('Profile').first);
    await tester.pumpAndSettle();
    expect(find.byType(ProfileScreen), findsOneWidget);
    await _dismissSheet(tester);

    // The orb menu lists only the surviving feature sheets.
    await tester.tap(find.byWidgetPredicate(
      (widget) =>
          widget is Semantics && widget.properties.label == 'Open features',
    ));
    await tester.pumpAndSettle();
    for (final label in <String>['Flashcards', 'Test Yourself']) {
      expect(find.text(label), findsOneWidget, reason: label);
    }
    expect(find.text('Discover Videos'), findsNothing);

    await tester.tap(find.text('Flashcards'));
    await tester.pumpAndSettle();
    expect(find.byType(FlashcardsScreen), findsOneWidget);
    expect(find.text('Generate Flashcards'), findsOneWidget);
    await _dismissSheet(tester);

    await tester.tap(find.byWidgetPredicate(
      (widget) =>
          widget is Semantics && widget.properties.label == 'Open features',
    ));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Test Yourself'));
    await tester.pumpAndSettle();
    expect(find.byType(TestYourselfScreen), findsOneWidget);
    expect(find.text('Start Test'), findsOneWidget);
    await _dismissSheet(tester);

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
