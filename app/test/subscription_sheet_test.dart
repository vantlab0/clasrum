import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pwony/core/config.dart';
import 'package:pwony/core/storage.dart';
import 'package:pwony/features/subscription/subscription_screen.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late AppConfig config;
  late AppStorage storage;

  setUp(() async {
    SharedPreferences.setMockInitialValues(<String, Object>{
      'auth.token': 'test-token',
    });
    storage = await AppStorage.open();
    config = AppConfig(
      apiBaseUrl: 'http://testserver',
      supabaseUrl: '',
      supabaseAnonKey: '',
    );
  });

  http.Client fakeClient({required bool entitled, int minutesRemaining = 0}) {
    return MockClient((request) async {
      final path = request.url.path;
      if (path.endsWith('/subscription/overview')) {
        return http.Response(
          jsonEncode(<String, dynamic>{
            'status': entitled ? 'active' : 'none',
            'entitled': entitled,
            'price_usd': '29.00',
            'price_usd_cents': 2900,
            'period_minutes_limit': 900,
            'period_seconds_limit': 54000,
            'period_seconds_used': 0,
            'period_minutes_remaining': 900,
            'current_period_start': '2026-12-15T12:00:00.000Z',
            'current_period_end': '2027-01-15T12:00:00.000Z',
            'next_billed_at': '2027-01-15T12:00:00.000Z',
            'cancel_at_period_end': false,
            'payments_enabled': true,
            'configured': true,
          }),
          200,
          headers: <String, String>{'content-type': 'application/json'},
        );
      }
      return http.Response('{}', 404);
    });
  }

  Widget harness(http.Client client) {
    return MaterialApp(
      home: Scaffold(
        body: SubscriptionSheet(
            config: config, storage: storage, httpClient: client),
      ),
    );
  }

  testWidgets('shows clean white plan with one central subscribe button',
      (tester) async {
    tester.view.physicalSize = const Size(420, 900);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    await tester.pumpWidget(harness(fakeClient(entitled: false)));
    await tester.pumpAndSettle();

    expect(find.text('Learn without limits'), findsOneWidget);
    expect(find.text('Unlimited'), findsOneWidget);
    expect(find.text('Unlimited live lessons'), findsOneWidget);
    expect(find.text('Step-by-step solutions written on the board'),
        findsOneWidget);
    expect(find.text('\$29'), findsOneWidget);
    expect(find.text('/month'), findsOneWidget);
    expect(find.text('Secure checkout · Cancel anytime'), findsOneWidget);
    expect(find.textContaining('minutes every'), findsNothing);
    expect(find.byKey(const ValueKey<String>('subscription-subscribe-button')),
        findsOneWidget);
    // No wallet/top-up remnants.
    expect(find.textContaining('Wallet'), findsNothing);
    expect(find.textContaining('Top up'), findsNothing);
  });

  testWidgets('active subscription shows minutes left today', (tester) async {
    tester.view.physicalSize = const Size(420, 900);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    await tester
        .pumpWidget(harness(fakeClient(entitled: true, minutesRemaining: 17)));
    await tester.pumpAndSettle();

    expect(find.text('Unlimited'), findsOneWidget);
    expect(find.text('Clasrum Unlimited'), findsOneWidget);
    expect(find.text('ACTIVE'), findsOneWidget);
    expect(find.textContaining('min left'), findsNothing);
    expect(find.text('Renews Jan 15, 2027'), findsOneWidget);
    expect(find.byKey(const ValueKey<String>('subscription-cancel-button')),
        findsOneWidget);
    expect(find.byKey(const ValueKey<String>('subscription-subscribe-button')),
        findsNothing);
  });

  testWidgets('opens as a modal bottom sheet and closes', (tester) async {
    tester.view.physicalSize = const Size(420, 900);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    await tester.pumpWidget(
      MaterialApp(
        home: Builder(
          builder: (context) => Scaffold(
            body: Center(
              child: ElevatedButton(
                onPressed: () => showSubscriptionBottomSheet(
                  context,
                  config: config,
                  storage: storage,
                ),
                child: const Text('Open subscription'),
              ),
            ),
          ),
        ),
      ),
    );

    await tester.tap(find.text('Open subscription'));
    await tester.pumpAndSettle();

    expect(find.byType(SubscriptionSheet), findsOneWidget);
    expect(find.byTooltip('Close'), findsOneWidget);

    await tester.tap(find.byTooltip('Close'));
    await tester.pumpAndSettle();
    expect(find.byType(SubscriptionSheet), findsNothing);
  });

  testWidgets('required dialog offers subscribe when no subscription',
      (tester) async {
    tester.view.physicalSize = const Size(420, 900);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    var tapped = '';
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SubscriptionRequiredDialog(
            reason: 'no_subscription',
            onSubscribe: () => tapped = 'subscribe',
            onDone: () => tapped = 'done',
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('Subscribe to continue'), findsOneWidget);
    await tester.tap(find.text('Subscribe'));
    await tester.pump();
    expect(tapped, 'subscribe');
  });

  testWidgets('monthly limit dialog only offers done', (tester) async {
    tester.view.physicalSize = const Size(420, 900);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    var tapped = '';
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SubscriptionRequiredDialog(
            reason: 'period_limit',
            periodEnd: '2027-01-15T12:00:00.000Z',
            onSubscribe: () => tapped = 'subscribe',
            onDone: () => tapped = 'done',
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('Monthly limit reached'), findsOneWidget);
    expect(find.textContaining('resets Jan 15, 2027'), findsOneWidget);
    expect(find.text('Subscribe'), findsNothing);
    await tester.tap(find.text('Done'));
    await tester.pump();
    expect(tapped, 'done');
  });
}
