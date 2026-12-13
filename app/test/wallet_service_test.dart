import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pwony/core/config.dart';
import 'package:pwony/core/storage.dart';
import 'package:pwony/features/wallet/wallet_service.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  late AppStorage storage;
  late AppConfig config;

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

  test('fetchOverview parses balance, price and enabled flag', () async {
    final service = WalletService(
      config: config,
      storage: storage,
      httpClient: MockClient((request) async {
        expect(request.url.path, endsWith('/wallet/overview'));
        expect(request.headers['Authorization'], 'Bearer test-token');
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
      }),
    );

    final overview = await service.fetchOverview();
    expect(overview.balanceNgn, '492.50');
    expect(overview.pricePerMinuteNgn, '35.00');
    expect(overview.lessonPriceNgn, '35.00');
    expect(overview.paymentsEnabled, isTrue);
  });

  test('createTopup posts amount and returns checkout url', () async {
    String? sentBody;
    final service = WalletService(
      config: config,
      storage: storage,
      httpClient: MockClient((request) async {
        sentBody = request.body;
        expect(request.url.path, endsWith('/wallet/topups'));
        return http.Response(
          jsonEncode(<String, dynamic>{
            'id': 'topup1',
            'reference': 'clasrum-topup-abc',
            'amount_ngn': '500.00',
            'status': 'pending',
            'checkout_id': 'chk_1',
            'checkout_url': 'https://checkout.bachs.io/c/abc',
          }),
          200,
          headers: <String, String>{'content-type': 'application/json'},
        );
      }),
    );

    final topup = await service.createTopup('500.00');
    expect(jsonDecode(sentBody!), <String, dynamic>{'amount_ngn': '500.00'});
    expect(topup.status, 'pending');
    expect(topup.checkoutUrl, 'https://checkout.bachs.io/c/abc');
    expect(topup.isCredited, isFalse);
  });

  test('402 insufficient_funds surfaces the top-up guidance message', () async {
    final service = WalletService(
      config: config,
      storage: storage,
      httpClient: MockClient((request) async {
        return http.Response(
          jsonEncode(<String, dynamic>{
            'error': <String, dynamic>{
              'code': 'insufficient_funds',
              'message': 'Insufficient wallet balance for a live tutorial.',
              'details': <String, dynamic>{'lesson_price_ngn': '200.00'},
              'retryable': false,
            },
          }),
          402,
          headers: <String, String>{'content-type': 'application/json'},
        );
      }),
    );

    await expectLater(
      service.fetchOverview(),
      throwsA(
        isA<WalletServiceException>().having(
          (e) => e.message,
          'message',
          contains('Not enough wallet balance'),
        ),
      ),
    );
  });
}
