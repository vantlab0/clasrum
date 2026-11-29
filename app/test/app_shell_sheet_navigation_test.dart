import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/app_shell.dart';
import 'package:pwony/core/config.dart';
import 'package:pwony/core/storage.dart';
import 'package:pwony/core/theme.dart';
import 'package:pwony/core/widgets/glass_widgets.dart';
import 'package:pwony/features/flashcards/flashcards_screen.dart';
import 'package:pwony/features/home/home_screen.dart';
import 'package:pwony/features/notes/notes_screen.dart';
import 'package:pwony/features/profile/profile_screen.dart';
import 'package:pwony/features/test_yourself/test_yourself_screen.dart';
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

  testWidgets('secondary tabs and feature menu open reusable bottom sheets',
      (tester) async {
    SharedPreferences.setMockInitialValues({});
    final storage = AppStorage(await SharedPreferences.getInstance());
    await tester.pumpWidget(_app(storage));
    await tester.pumpAndSettle();

    expect(find.byType(HomeScreen), findsOneWidget);
    expect(find.text('What do you want to learn today?'), findsOneWidget);

    // Notes and Profile are sheet destinations, not embedded tabs or pages.
    await tester.tap(find.text('Notes'));
    await tester.pumpAndSettle();
    expect(find.byType(NotesScreen), findsOneWidget);
    expect(
      find.ancestor(
        of: find.byType(NotesScreen),
        matching: find.byType(BottomSheet),
      ),
      findsOneWidget,
    );
    expect(
      find.descendant(
        of: find.byType(NotesScreen),
        matching: find.byType(Scaffold),
      ),
      findsNothing,
    );
    expect(
      find.descendant(
        of: find.byType(NotesScreen),
        matching: find.byWidgetPredicate(
          (widget) => widget is GlassContainer && widget.light,
        ),
      ),
      findsWidgets,
    );
    await _dismissSheet(tester);

    await tester.tap(find.text('Profile'));
    await tester.pumpAndSettle();
    expect(find.byType(ProfileScreen), findsOneWidget);
    expect(
      find.ancestor(
        of: find.byType(ProfileScreen),
        matching: find.byType(BottomSheet),
      ),
      findsOneWidget,
    );
    expect(
      find.descendant(
        of: find.byType(ProfileScreen),
        matching: find.byType(Scaffold),
      ),
      findsNothing,
    );
    expect(
      find.descendant(
        of: find.byType(ProfileScreen),
        matching: find.byWidgetPredicate(
          (widget) => widget is GlassContainer && widget.light,
        ),
      ),
      findsWidgets,
    );
    await _dismissSheet(tester);

    // The orb opens a sheet menu, whose actions open their own sheets.
    await tester.tap(find.byWidgetPredicate(
      (widget) =>
          widget is Semantics && widget.properties.label == 'Open features',
    ));
    await tester.pumpAndSettle();
    expect(find.text('Explore'), findsOneWidget);
    expect(find.text('Discover Videos'), findsOneWidget);

    await tester.tap(find.text('Flashcards'));
    await tester.pumpAndSettle();
    expect(find.byType(FlashcardsScreen), findsOneWidget);
    expect(
      find.ancestor(
        of: find.byType(FlashcardsScreen),
        matching: find.byType(BottomSheet),
      ),
      findsOneWidget,
    );
    expect(find.text('TOPIC'), findsOneWidget);
    expect(find.text('DURATION'), findsOneWidget);
    expect(find.text('LEARNING CONTEXT'), findsOneWidget);
    expect(find.text('Generate Flashcards'), findsOneWidget);
    expect(_semantics('Generate learning description with AI'), findsOneWidget);

    await _dismissSheet(tester);

    // Test Yourself uses the same sheet/input-card pattern.
    await tester.tap(_semantics('Open features'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Test Yourself'));
    await tester.pumpAndSettle();
    expect(find.byType(TestYourselfScreen), findsOneWidget);
    expect(
      find.ancestor(
        of: find.byType(TestYourselfScreen),
        matching: find.byType(BottomSheet),
      ),
      findsOneWidget,
    );
    expect(find.text('QUESTIONS'), findsOneWidget);
    expect(find.text('Start Test'), findsOneWidget);
    expect(_semantics('Generate learning description with AI'), findsOneWidget);
    await _dismissSheet(tester);

    // Discover Videos is a sheet too; playback stays a dedicated page.
    await tester.tap(_semantics('Open features'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Discover Videos').last);
    await tester.pumpAndSettle();
    expect(find.byType(VideosScreen), findsOneWidget);
    expect(
      find.ancestor(
        of: find.byType(VideosScreen),
        matching: find.byType(BottomSheet),
      ),
      findsOneWidget,
    );
    expect(
      find.descendant(
        of: find.byType(VideosScreen),
        matching: find.byType(Scaffold),
      ),
      findsNothing,
    );
    expect(
      find.descendant(
        of: find.byType(VideosScreen),
        matching: find.byWidgetPredicate(
          (widget) => widget is GlassContainer && widget.light,
        ),
      ),
      findsWidgets,
    );
    expect(find.byTooltip('Back'), findsNothing);
    await _dismissSheet(tester);

    // Home remains the single embedded destination throughout.
    expect(find.byType(HomeScreen), findsOneWidget);
    expect(tester.takeException(), isNull);
  });
}

Finder _semantics(String label) => find.byWidgetPredicate(
      (widget) => widget is Semantics && widget.properties.label == label,
    );
