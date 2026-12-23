import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/core/config.dart';
import 'package:pwony/core/storage.dart';
import 'package:pwony/core/theme.dart';
import 'package:pwony/features/home/home_screen.dart';
import 'package:shared_preferences/shared_preferences.dart';

Widget _app(AppStorage storage) {
  final config = AppConfig(
    apiBaseUrl: 'http://localhost',
    supabaseUrl: '',
    supabaseAnonKey: '',
  );
  return MaterialApp(
    theme: AppTheme.dark(),
    home: HomeScreen(
      config: config,
      storage: storage,
      onStartLesson: (_) {},
    ),
  );
}

Finder _semantics(String label) => find.byWidgetPredicate(
      (widget) => widget is Semantics && widget.properties.label == label,
    );

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('home keeps a minimal input bar and dedicated setup sheet',
      (tester) async {
    SharedPreferences.setMockInitialValues({});
    final storage = AppStorage(await SharedPreferences.getInstance());
    await tester.pumpWidget(_app(storage));
    await tester.pumpAndSettle();

    expect(tester.takeException(), isNull);
    expect(find.text('What do you want to learn today?'), findsOneWidget);
    expect(find.text('Recent sessions'), findsOneWidget);
    // The inline bar no longer carries level or duration controls.
    expect(find.text('Beginner'), findsNothing);
    expect(find.text('30 min'), findsNothing);

    // The inline plus opens a translucent image source menu.
    await tester.tap(_semantics('Add image for AI'));
    await tester.pumpAndSettle();
    expect(find.text('Add a picture for the AI'), findsOneWidget);
    expect(find.text('Camera'), findsOneWidget);
    expect(find.text('Gallery'), findsOneWidget);
    await tester.tapAt(Offset.zero); // dismiss without picking a file
    await tester.pumpAndSettle();

    await tester.tap(find.text('Start'));
    await tester.pumpAndSettle();
    expect(find.text('Lesson setup'), findsOneWidget);
    // The setup is now a phased wizard: first step is the topic.
    expect(find.text('Step 1 of 5'), findsOneWidget);
    expect(find.text('What do you want to learn?'), findsOneWidget);
    expect(find.text('Continue'), findsOneWidget);
    // No manual duration picker: the server estimates lesson length.
    expect(find.text('DURATION'), findsNothing);

    await tester.tap(_semantics('Close Lesson setup'));
    await tester.pumpAndSettle();
    // Persistence still happens in _createLesson(), exactly as before.
    expect(storage.defaultDurationMinutes, isNull);
    expect(tester.takeException(), isNull);
  });

  testWidgets('inline Start opens lesson setup with the typed topic',
      (tester) async {
    SharedPreferences.setMockInitialValues({});
    final storage = AppStorage(await SharedPreferences.getInstance());
    await tester.pumpWidget(_app(storage));
    await tester.pumpAndSettle();

    await tester.enterText(find.byType(TextField).first, 'Quantum Mechanics');
    await tester.tap(find.text('Start'));
    await tester.pumpAndSettle();

    expect(find.text('Lesson setup'), findsOneWidget);
    expect(
      find.descendant(
        of: find.byType(BottomSheet),
        matching: find.text('Quantum Mechanics'),
      ),
      findsOneWidget,
    );
    expect(tester.takeException(), isNull);
  });

  testWidgets('setup sheet teaching-mode pills switch solution/detailed',
      (tester) async {
    SharedPreferences.setMockInitialValues({});
    final storage = AppStorage(await SharedPreferences.getInstance());
    await tester.pumpWidget(_app(storage));
    await tester.pumpAndSettle();

    await tester.enterText(find.byType(TextField).first, 'Fractions');
    await tester.tap(find.text('Start'));
    await tester.pumpAndSettle();

    // Walk the wizard to the final style step. The teaching catalog cannot
    // load in the widget test (no network), and that must not block the flow.
    for (var step = 0; step < 4; step++) {
      await tester.tap(find.text('Continue'));
      await tester.pumpAndSettle();
    }
    expect(find.text('Step 5 of 5'), findsOneWidget);
    expect(find.text('Solution only'), findsOneWidget);
    expect(find.text('Detailed explanation'), findsOneWidget);
    // Default is detailed: greeting + full explanation hint.
    expect(find.textContaining('A greeting by name first'), findsOneWidget);
    expect(_semantics('Generate learning description with AI'), findsOneWidget);
    expect(find.text('Start Learning'), findsOneWidget);

    await tester.ensureVisible(find.text('Solution only'));
    await tester.tap(find.text('Solution only'));
    await tester.pumpAndSettle();
    expect(
      find.textContaining('Straight to the solution'),
      findsOneWidget,
    );

    await tester.ensureVisible(find.text('Detailed explanation'));
    await tester.tap(find.text('Detailed explanation'));
    await tester.pumpAndSettle();
    expect(find.textContaining('A greeting by name first'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('home fits a narrow viewport without overflow', (tester) async {
    tester.view.physicalSize = const Size(320, 640);
    tester.view.devicePixelRatio = 1;
    addTearDown(() => tester.view.resetPhysicalSize());
    SharedPreferences.setMockInitialValues({});
    final storage = AppStorage(await SharedPreferences.getInstance());
    await tester.pumpWidget(_app(storage));
    await tester.pumpAndSettle();
    expect(tester.takeException(), isNull);
    expect(find.text('Start'), findsOneWidget);
  });
}
