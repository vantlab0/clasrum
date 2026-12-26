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
  _FakeStoreBilling()
      : _controller = StreamController<List<PurchaseDetails>>.broadcast();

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

  Map<String, dynamic> product({
    required String code,
    required String kind,
    required String name,
    required int minutes,
    required int price,
    String? interval,
  }) =>
      <String, dynamic>{
        'code': code,
        'kind': kind,
        'name': name,
        'description': name,
        'minutes': minutes,
        'allowance_seconds': minutes * 60,
        'price_minor': price,
        'currency': 'USD',
        'provider': 'default',
        'billing_interval': interval,
        'active': true,
        'detail': <String, dynamic>{},
      };

  Map<String, dynamic> overviewJson({
    int totalSeconds = 5400,
    int subscriptionSeconds = 3600,
    int prepaidSeconds = 1800,
    bool withMembership = true,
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
            product(
              code: 'hour_single',
              kind: 'credit_pack',
              name: 'Single hour',
              minutes: 60,
              price: 1299,
            ),
          ],
          'subscriptions': <Map<String, dynamic>>[
            product(
              code: 'student',
              kind: 'subscription',
              name: 'Student',
              minutes: 120,
              price: 1999,
              interval: 'month',
            ),
            product(
              code: 'pro',
              kind: 'subscription',
              name: 'Pro',
              minutes: 240,
              price: 3999,
              interval: 'month',
            ),
            product(
              code: 'premium',
              kind: 'subscription',
              name: 'Premium',
              minutes: 540,
              price: 7999,
              interval: 'month',
            ),
            product(
              code: 'student_yearly',
              kind: 'subscription',
              name: 'Student',
              minutes: 1440,
              price: 19990,
              interval: 'year',
            ),
            product(
              code: 'pro_yearly',
              kind: 'subscription',
              name: 'Pro',
              minutes: 2880,
              price: 39990,
              interval: 'year',
            ),
            product(
              code: 'premium_yearly',
              kind: 'subscription',
              name: 'Premium',
              minutes: 6480,
              price: 79990,
              interval: 'year',
            ),
          ],
          'topups': <Map<String, dynamic>>[
            product(
              code: 'topup_30',
              kind: 'topup',
              name: '30 minutes',
              minutes: 30,
              price: 499,
            ),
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
          'paddle': true,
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
    Map<String, dynamic>? checkoutResponse,
  }) {
    return MockClient((request) async {
      final path = request.url.path;
      if (path.endsWith('/billing/overview')) {
        return http.Response(
          jsonEncode(overviewJson(
            totalSeconds: totalSeconds,
            withMembership: withMembership,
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

  Widget harness(http.Client client) {
    return MaterialApp(
      home: Scaffold(
        body: SubscriptionSheet(
          config: config,
          storage: storage,
          httpClient: client,
          storeBilling: _FakeStoreBilling(),
        ),
      ),
    );
  }

  void phone(WidgetTester tester, {Size size = const Size(420, 1000)}) {
    tester.view.physicalSize = size;
    tester.view.devicePixelRatio = 1.0;
    addTearDown(tester.view.reset);
  }

  testWidgets('renders the frosted plan structure from backend data',
      (tester) async {
    phone(tester);
    await tester.pumpWidget(harness(fakeClient()));
    await tester.pumpAndSettle();

    expect(find.text('The Ultimate AI Subscription'), findsOneWidget);
    expect(
      find.text('Available now: 1h 30m  ·  plan 1h 0m  ·  prepaid 30m'),
      findsOneWidget,
    );
    // Four tabs: three memberships plus the hourly pack.
    for (final label in <String>['Student', 'Pro', 'Premium', 'Single hour']) {
      expect(find.text(label), findsWidgets, reason: label);
    }
    expect(find.text('Everything in Student, and:'), findsOneWidget);
    expect(find.text('Most popular'), findsOneWidget);
    expect(find.text('2x'), findsOneWidget);
    expect(find.text('more tutoring time compared to Student'), findsOneWidget);
    expect(find.text('AI Benefits'), findsOneWidget);
    expect(find.text('Grok Live Voice tutor'), findsOneWidget);
    expect(find.text('Infinite native blackboard'), findsOneWidget);
    expect(find.text(r'$39.99'), findsOneWidget);
    expect(find.text(r'$399.90'), findsOneWidget);
    expect(find.text(r'Renews at $39.99 a month, cancel anytime'), findsOneWidget);
    expect(find.text('Start Pro monthly'), findsOneWidget);
    expect(find.textContaining('Pro membership · active'), findsOneWidget);
    expect(find.text('Subscription Terms'), findsOneWidget);
    expect(find.text('Privacy Policy'), findsOneWidget);
    expect(find.text('Cancel anytime'), findsOneWidget);
    expect(tester.takeException(), isNull);
  });

  testWidgets('switching tabs updates the hero, copy and CTA', (tester) async {
    phone(tester);
    await tester.pumpWidget(harness(fakeClient()));
    await tester.pumpAndSettle();

    await tester.tap(find.text('Premium').first);
    await tester.pumpAndSettle();
    expect(find.text('4.5x'), findsOneWidget);
    expect(find.text('Everything in Pro, and:'), findsOneWidget);
    expect(find.text('Start Premium monthly'), findsOneWidget);
    expect(find.text(r'Renews at $79.99 a month, cancel anytime'), findsOneWidget);

    await tester.tap(find.text('Single hour').first);
    await tester.pumpAndSettle();
    expect(find.text('60 min'), findsOneWidget);
    expect(find.text('Everything in Premium, and:'), findsOneWidget);
    expect(find.text('Get 60 tutoring minutes'), findsOneWidget);
    expect(find.textContaining('One-time purchase'), findsOneWidget);
  });

  testWidgets('selecting the second billing card updates notice and CTA',
      (tester) async {
    phone(tester);
    await tester.pumpWidget(harness(fakeClient()));
    await tester.pumpAndSettle();
    expect(find.text('Start Pro monthly'), findsOneWidget);
    await tester.tap(find.text('yearly'));
    await tester.pumpAndSettle();
    expect(find.text('Start Pro yearly'), findsOneWidget);
    expect(find.textContaining('Renews at \$399.90 a year'), findsOneWidget);
  });

  testWidgets('low time shows an explicit warning', (tester) async {
    phone(tester);
    await tester.pumpWidget(harness(fakeClient(totalSeconds: 240)));
    await tester.pumpAndSettle();
    expect(find.text('LOW TIME'), findsOneWidget);
    expect(find.text('top up to keep learning'), findsOneWidget);
  });

  testWidgets('no membership still renders the plan and packs', (tester) async {
    phone(tester);
    await tester.pumpWidget(harness(fakeClient(withMembership: false)));
    await tester.pumpAndSettle();
    expect(find.text('Single hour'), findsWidgets);
    expect(find.textContaining('membership ·'), findsNothing);
  });

  testWidgets('opens as a modal drawer and closes', (tester) async {
    phone(tester, size: const Size(420, 900));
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
    phone(tester);
    debugDefaultTargetPlatformOverride = TargetPlatform.linux;
    addTearDown(() => debugDefaultTargetPlatformOverride = null);
    await tester.pumpWidget(harness(fakeClient()));
    await tester.pumpAndSettle();
    await tester.tap(find.text('Start Pro monthly'));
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
