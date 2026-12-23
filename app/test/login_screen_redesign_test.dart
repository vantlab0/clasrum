import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/features/auth/login_screen.dart';
import 'package:pwony/features/auth/register_screen.dart';

Future<void> _pumpLogin(
  WidgetTester tester,
  Size size, {
  double keyboardInset = 0,
}) async {
  tester.view.physicalSize = size;
  tester.view.devicePixelRatio = 1.0;
  if (keyboardInset > 0) {
    tester.view.viewInsets = FakeViewPadding(bottom: keyboardInset);
  }
  addTearDown(tester.view.resetPhysicalSize);
  addTearDown(tester.view.resetDevicePixelRatio);
  addTearDown(tester.view.resetViewInsets);
  await tester.pumpWidget(
    const MaterialApp(home: LoginScreen()),
  );
  await tester.pumpAndSettle();
}

void main() {
  const sizes = <Size>[
    Size(320, 568), // small Android phone
    Size(360, 640), // common Android phone
    Size(390, 844), // standard phone
    Size(430, 932), // large phone
    Size(768, 1024), // tablet portrait
    Size(844, 390), // phone landscape
  ];

  for (final size in sizes) {
    testWidgets(
        'login redesign renders without overflow at ${size.width.toInt()}x${size.height.toInt()}',
        (tester) async {
      await _pumpLogin(tester, size);
      expect(find.text('Learn smarter.\nUnderstand everything.'), findsOneWidget);
      expect(find.byType(TextFormField), findsNWidgets(2));
      expect(find.text('Continue'), findsOneWidget);
      // Google sign-in is intentionally disabled for now.
      expect(find.text('Continue with Google'), findsNothing);
      expect(find.textContaining('By continuing'), findsOneWidget);
      expect(find.text('Create account'), findsOneWidget);
      expect(find.text('Forgot password?'), findsOneWidget);
      expect(tester.takeException(), isNull);
    });
  }

  testWidgets('keyboard inset keeps the form reachable without overflow',
      (tester) async {
    await _pumpLogin(tester, const Size(390, 844), keyboardInset: 320);
    expect(find.text('Continue'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('empty submission keeps existing validation messages',
      (tester) async {
    await _pumpLogin(tester, const Size(390, 844));
    await tester.tap(find.text('Continue'));
    await tester.pumpAndSettle();
    expect(find.text('Enter your email address.'), findsOneWidget);
    expect(find.text('Enter your password.'), findsOneWidget);
  });

  testWidgets('invalid email keeps the existing email validation',
      (tester) async {
    await _pumpLogin(tester, const Size(390, 844));
    await tester.enterText(find.byType(TextFormField).first, 'not-an-email');
    await tester.tap(find.text('Continue'));
    await tester.pumpAndSettle();
    expect(find.text('Enter a valid email address.'), findsOneWidget);
  });

  testWidgets('submission without AuthScope preserves the unavailable error',
      (tester) async {
    await _pumpLogin(tester, const Size(390, 844));
    await tester.enterText(find.byType(TextFormField).first, 'student@example.com');
    await tester.enterText(find.byType(TextFormField).last, 'secret123');
    await tester.tap(find.text('Continue'));
    await tester.pumpAndSettle();
    expect(
      find.text('Authentication is unavailable. Please try again.'),
      findsOneWidget,
    );
  });

  testWidgets('create-account navigation still opens RegisterScreen',
      (tester) async {
    await _pumpLogin(tester, const Size(390, 844));
    await tester.ensureVisible(find.text('Create account'));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Create account'));
    await tester.pumpAndSettle();
    expect(find.byType(RegisterScreen), findsOneWidget);
  });

  testWidgets('password visibility toggle still works', (tester) async {
    await _pumpLogin(tester, const Size(390, 844));
    expect(
      tester.widget<EditableText>(find.byType(EditableText).last).obscureText,
      isTrue,
    );
    await tester.tap(find.byTooltip('Show password'));
    await tester.pumpAndSettle();
    expect(
      tester.widget<EditableText>(find.byType(EditableText).last).obscureText,
      isFalse,
    );
  });
}
