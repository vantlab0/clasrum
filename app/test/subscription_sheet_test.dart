import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:in_app_purchase/in_app_purchase.dart';
import 'package:pwony/core/config.dart';
import 'package:pwony/core/storage.dart';
import 'package:pwony/features/subscription/store_billing.dart';
import 'package:pwony/features/subscription/subscription_screen.dart';
import 'package:shared_preferences/shared_preferences.dart';

class _FakeStoreBilling implements StoreBilling {
  _FakeStoreBilling() : _controller = StreamController<List<PurchaseDetails>>.broadcast();

  final StreamController<List<PurchaseDetails>> _controller;

  @override
  Future<bool> isAvailable() async => false;

  @override
  Future<List<ProductDetails>> loadProducts(Set<String> ids) async =>
      const <ProductDetails>[];

  @override
  Stream<List<PurchaseDetails>> get purchaseStream => _controller.stream;

  @override
  Future<bool> buy(ProductDetails details, {required bool consumable}) async =>
      false;

  @override
  Future<void> complete(PurchaseDetails purchase) async {}

  @override
  Future<void> restorePurchases() async {}

  @override
  void dispose() {
    _controller.close();
  }
}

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

  Map<String, dynamic> overviewJson({
    int totalSeconds = 5400,
    int subscriptionSeconds = 3600,
    int prepaidSeconds = 1800,
    bool withMembership = true,
    bool checkoutAvailable = true,
  }) =>
      <String, dynamic>{
        'wallet': <String, dynamic>{
          'subscription_seconds': subscriptionSeconds,
          'prepaid_seconds': prepaidSeconds,
          'total_seconds': totalSeconds,
          'next_expiration': '2027-03-20T12:00:00.000Z',
          'active_session_id': null,
        },
        'subscription': withMembership
            ? <String, dynamic>{
                'plan_code': 'pro',
                'status': 'active',
                'provider': 'paddle',
                'entitled': true,
                'allowance_seconds': 14400,
                'current_period_end': '2027-01-15T12:00:00.000Z',
                'cancel_at_period_end': false,
                'price_minor': 3999,
                'currency': 'USD',
              }
            : null,
        'consumed_seconds': 1200,
        'products': <String, dynamic>{
          'credit_packs': <Map<String, dynamic>>[
            <String, dynamic>{
              'code': 'hour_single',
              'kind': 'credit_pack',
              'name': 'Single hour',
              'description': '60 minutes',
              'minutes': 60,
              'price_minor': 1299,
              'currency': 'USD',
            },
          ],
          'subscriptions': <Map<String, dynamic>>[
            <String, dynamic>{
              'code': 'student',
              'kind': 'subscription',
              'name': 'Student',
              'minutes': 120,
              'price_minor': 1999,
              'currency': 'USD',
            },
            <String, dynamic>{
              'code': 'pro',
              'kind': 'subscription',
              'name': 'Pro',
              'minutes': 240,
              'price_minor': 3999,
              'currency': 'USD',
            },
          ],
          'topups': <Map<String, dynamic>>[
            <String, dynamic>{
              'code': 'topup_30',
              'kind': 'topup',
              'name': '30 minutes',
              'minutes': 30,
              'price_minor': 499,
              'currency': 'USD',
            },
          ],
        },
        'history': <Map<String, dynamic>>[
          <String, dynamic>{
            'id': 'pay_1',
            'provider': 'paddle',
            'kind': 'credit_pack',
            'plan_code': 'hour_single',
            'amount_minor': 1299,
            'currency': 'USD',
            'status': 'paid',
            'paid_at': '2026-12-01T10:00:00.000Z',
            'created_at': '2026-12-01T10:00:00.000Z',
          },
        ],
        'providers': <String, bool>{
          'paddle': checkoutAvailable,
          'google_play': false,
          'bachs': false,
        },
        'enforced': true,
        'currency': 'USD',
        'region': 'US',
        'server_time': '2026-12-20T12:00:00.000Z',
      };

  http.Client fakeClient({
    int totalSeconds = 5400,
    bool withMembership = true,
    bool checkoutAvailable = true,
    Map<String, dynamic>? checkoutResponse,
  }) {
    return MockClient((request) async {
      final path = request.url.path;
      if (path.endsWith('/billing/overview')) {
        return http.Response(
          jsonEncode(overviewJson(
            totalSeconds: totalSeconds,
            withMembership: withMembership,
            checkoutAvailable: checkoutAvailable,
          )),
          200,
          headers: <String, String>{'content-type': 'application/json'},
        );
      }
      if (path.endsWith('/billing/checkout')) {
        return http.Response(
          jsonEncode(checkoutResponse ??
              <String, dynamic>{
                'provider': 'google_play',
                'product_id': 'clasrum_hour',
                'kind': 'credit_pack',
                'plan_code': 'hour_single',
                'allowance_seconds': 3600,
                'price_minor': 1299,
                'currency': 'USD',
              }),
          200,
          headers: <String, String>{'content-type': 'application/json'},
        );
      }
      return http.Response('{}', 404);
    });
  }

  Widget harness(http.Client client, {StoreBilling? storeBilling}) {
    return MaterialApp(
      home: Scaffold(
        body: SubscriptionSheet(
          config: config,
          storage: storage,
          httpClient: client,
          storeBilling: storeBilling ?? _FakeStoreBilling(),
        ),
      ),
    );
  }

  testWidgets('shows tutoring time first, then plans, packs, top-ups and history',
      (tester) async {
    tester.view.physicalSize = const Size(420, 1200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    await tester.pumpWidget(harness(fakeClient()));
    await tester.pumpAndSettle();

    expect(find.text('Tutoring time'), findsOneWidget);
    expect(find.text('1h 30m'), findsOneWidget);
    expect(find.text('Membership 1h 0m  •  Prepaid 30m'), findsOneWidget);
    expect(find.text('Renews Jan 15, 2027'), findsWidgets);
    expect(find.text('Memberships'), findsOneWidget);
    expect(find.text('Prepaid packages'), findsOneWidget);
    expect(find.text('Top-ups'), findsOneWidget);
    expect(find.textContaining('expires 90 days'), findsOneWidget);
    expect(find.text('Purchase history'), findsOneWidget);
    expect(find.textContaining('VAT'), findsOneWidget);
    expect(find.text('Student'), findsOneWidget);
    expect(find.text('Pro'), findsOneWidget);
    expect(find.text(r'$19.99'), findsOneWidget);
    expect(find.text(r'$12.99'), findsWidgets);
  });

  testWidgets('low time shows an explicit warning', (tester) async {
    tester.view.physicalSize = const Size(420, 1200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    await tester.pumpWidget(harness(fakeClient(totalSeconds: 240)));
    await tester.pumpAndSettle();
    expect(find.textContaining('Low tutoring time'), findsOneWidget);
  });

  testWidgets('no membership still shows packs and top-ups', (tester) async {
    tester.view.physicalSize = const Size(420, 1200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);

    await tester.pumpWidget(harness(fakeClient(withMembership: false)));
    await tester.pumpAndSettle();
    expect(find.text('Prepaid packages'), findsOneWidget);
    expect(find.text('Renews Jan 15, 2027'), findsNothing);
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
                child: const Text('Open billing'),
              ),
            ),
          ),
        ),
      ),
    );
    await tester.tap(find.text('Open billing'));
    await tester.pumpAndSettle();
    expect(find.byType(SubscriptionSheet), findsOneWidget);
    await tester.tap(find.byTooltip('Close'));
    await tester.pumpAndSettle();
    expect(find.byType(SubscriptionSheet), findsNothing);
  });

  testWidgets('buying a store product on a non-Android target explains the platform',
      (tester) async {
    tester.view.physicalSize = const Size(420, 1200);
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
    debugDefaultTargetPlatformOverride = TargetPlatform.linux;
    addTearDown(() => debugDefaultTargetPlatformOverride = null);

    await tester.pumpWidget(harness(fakeClient()));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Buy').first);
    await tester.pumpAndSettle();
    expect(find.textContaining('Android app'), findsOneWidget);
  });

  testWidgets('required dialog offers more time', (tester) async {
    var tapped = '';
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SubscriptionRequiredDialog(
            onSubscribe: () => tapped = 'subscribe',
            onDone: () => tapped = 'done',
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.text('Tutoring time ended'), findsOneWidget);
    await tester.tap(find.text('Get more time'));
    await tester.pump();
    expect(tapped, 'subscribe');
  });

  testWidgets('expired allowance dialog shows the reset date', (tester) async {
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SubscriptionRequiredDialog(
            reason: 'period_limit',
            periodEnd: '2027-01-15T12:00:00.000Z',
            onSubscribe: () {},
            onDone: () {},
          ),
        ),
      ),
    );
    await tester.pumpAndSettle();
    expect(find.textContaining('resets on Jan 15, 2027'), findsOneWidget);
  });
}
