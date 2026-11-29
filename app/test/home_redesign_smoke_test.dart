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

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  testWidgets('home renders and config sheet stays synchronized', (tester) async {
    SharedPreferences.setMockInitialValues({});
    final storage = AppStorage(await SharedPreferences.getInstance());
    await tester.pumpWidget(_app(storage));
    await tester.pumpAndSettle();

    expect(tester.takeException(), isNull);
    expect(find.text('What do you want to learn today?'), findsOneWidget);
    expect(find.text('Recent sessions'), findsOneWidget);
    expect(find.text('30 min'), findsOneWidget);
    expect(find.text('Beginner'), findsOneWidget);

    await tester.tap(find.bySemanticsLabel(RegExp(r'Duration')));
    await tester.pumpAndSettle();
    expect(find.text('Lesson setup'), findsOneWidget);
    await tester.tap(find.text('45 min'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Done'));
    await tester.pumpAndSettle();

    expect(find.text('45 min'), findsOneWidget);
    // Persistence still happens in _createLesson(), exactly as before.
    expect(storage.defaultDurationMinutes, isNull);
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
