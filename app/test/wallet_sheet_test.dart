import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pwony/core/config.dart';
import 'package:pwony/core/storage.dart';
import 'package:pwony/features/wallet/wallet_screen.dart';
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

  http.Client fakeClient() {
    return MockClient((request) async {
      final path = request.url.path;
      if (path.endsWith('/wallet/overview')) {
        return http.Response(
          jsonEncode(<String, dynamic>{
            'balance_ngn': '492.50',
            'balance_kobo': 49250,
            'currency': 'NGN',
            'price_per_minute_ngn': '35.00',
            'lesson_price_ngn': '35.00',
            'payments_enabled': true,
            'configured': true,
          }),
          200,
          headers: <String, String>{'content-type': 'application/json'},
        );
      }
      if (path.endsWith('/wallet/transactions')) {
        return http.Response(
          jsonEncode(<String, dynamic>{
            'items': <dynamic>[
              <String, dynamic>{
                'id': 'txn1',
                'type': 'topup_credit',
                'amount_ngn': '492.50',
                'balance_after_ngn': '492.50',
                'reference': 'topup:1',
                'lesson_id': null,
                'created_at': '2026-12-13T10:00:00.000Z',
              },
            ],
            'total': 1,
            'limit': 50,
            'offset': 0,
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
        body: WalletSheet(config: config, storage: storage, httpClient: client),
      ),
    );
  }

  testWidgets('sheet shows balance, lesson price and top-up presets',
      (tester) async {
    tester.view.physicalSize = const Size(420, 900);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    await tester.pumpWidget(harness(fakeClient()));
    await tester.pumpAndSettle();

    expect(find.text('Wallet'), findsOneWidget);
    expect(find.text('₦492.50'), findsOneWidget);
    expect(find.text('₦35.00 per minute'), findsOneWidget);
    expect(find.text('Covers 14 minutes'), findsOneWidget);
    expect(find.text('₦500'), findsOneWidget);
    expect(find.textContaining('by bank transfer'), findsWidgets);
    expect(find.text('Top-up received'), findsOneWidget);
    expect(find.text('+₦492.50'), findsOneWidget);
  });

  testWidgets('opens as a modal bottom sheet and closes from its header',
      (tester) async {
    tester.view.physicalSize = const Size(420, 900);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    await tester.pumpWidget(
      MaterialApp(
        home: Builder(
          builder: (context) => Scaffold(
            body: Center(
              child: ElevatedButton(
                onPressed: () => showWalletBottomSheet(
                  context,
                  config: config,
                  storage: storage,
                ),
                child: const Text('Open wallet'),
              ),
            ),
          ),
        ),
      ),
    );

    await tester.tap(find.text('Open wallet'));
    await tester.pumpAndSettle();

    // Presented as a bottom sheet route, above the underlying page. The
    // sheet content itself loads with the real HTTP client, which the test
    // binding answers with an error state — the header must still render.
    expect(find.byType(WalletSheet), findsOneWidget);
    expect(find.byTooltip('Close wallet'), findsOneWidget);

    await tester.tap(find.byTooltip('Close wallet'));
    await tester.pumpAndSettle();
    expect(find.byType(WalletSheet), findsNothing);
  });

  testWidgets('insufficient balance dialog offers top-up and end session',
      (tester) async {
    tester.view.physicalSize = const Size(420, 900);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    var tapped = '';
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: InsufficientBalanceDialog(
            balanceNgn: '12.00',
            pricePerMinuteNgn: '35.00',
            onTopUp: () => tapped = 'topup',
            onEndSession: () => tapped = 'end',
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();

    expect(find.text('Out of minutes'), findsOneWidget);
    expect(find.text('Balance ₦12.00'), findsOneWidget);
    expect(find.text('₦35.00 / minute'), findsOneWidget);

    await tester.tap(find.text('Top up wallet'));
    await tester.pump();
    expect(tapped, 'topup');
  });
}
