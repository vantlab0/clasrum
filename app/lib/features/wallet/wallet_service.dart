import 'dart:async';
import 'dart:convert';

import 'package:http/http.dart' as http;

import '../../core/config.dart';
import '../../core/errors.dart';
import '../../core/storage.dart';

/// Wallet balance + Bachs top-up client (Option C: bank-transfer checkout).
///
/// The backend owns all money movement: creating a top-up returns a hosted
/// Bachs checkout URL, and the wallet is only credited when Bachs'
/// `collection.succeeded` webhook confirms settlement server-side. This
/// service never treats a client-side redirect as payment proof — it polls
/// the top-up until the backend reports it credited.
class WalletServiceException implements Exception {
  const WalletServiceException(this.message, {this.unauthorized = false});

  final String message;
  final bool unauthorized;

  @override
  String toString() => message;
}

class WalletOverview {
  const WalletOverview({
    required this.balanceNgn,
    required this.pricePerMinuteNgn,
    required this.paymentsEnabled,
    this.balanceUsd = '0.00',
    this.pricePerMinuteUsd = '0.00',
  });

  final String balanceNgn;
  final String pricePerMinuteNgn;
  final bool paymentsEnabled;
  final String balanceUsd;
  final String pricePerMinuteUsd;

  /// Backwards-compatible alias (older builds called it the lesson price).
  String get lessonPriceNgn => pricePerMinuteNgn;

  factory WalletOverview.fromJson(Map<String, dynamic> json) {
    return WalletOverview(
      balanceNgn: json['balance_ngn'] as String? ?? '0.00',
      pricePerMinuteNgn: (json['price_per_minute_ngn'] ??
              json['lesson_price_ngn']) as String? ??
          '0.00',
      paymentsEnabled: json['payments_enabled'] == true,
      balanceUsd: json['balance_usd'] as String? ?? '0.00',
      pricePerMinuteUsd: json['price_per_minute_usd'] as String? ?? '0.00',
    );
  }
}

class WalletTopup {
  const WalletTopup({
    required this.id,
    required this.status,
    this.checkoutUrl,
    this.creditedAmountNgn,
    this.creditedAmountUsd,
    this.currency = 'NGN',
  });

  final String id;
  final String status;
  final String? checkoutUrl;
  final String? creditedAmountNgn;
  final String? creditedAmountUsd;
  final String currency;

  bool get isCredited => status == 'credited';

  factory WalletTopup.fromJson(Map<String, dynamic> json) {
    return WalletTopup(
      id: json['id'] as String? ?? '',
      status: json['status'] as String? ?? 'pending',
      checkoutUrl: json['checkout_url'] as String?,
      creditedAmountNgn: json['credited_amount_ngn'] as String?,
      creditedAmountUsd: json['credited_amount_usd'] as String?,
      currency: json['currency'] as String? ?? 'NGN',
    );
  }
}

class WalletTransactionEntry {
  const WalletTransactionEntry({
    required this.type,
    required this.amountNgn,
    required this.balanceAfterNgn,
    required this.createdAt,
    this.currency = 'NGN',
    this.amountUsd,
    this.balanceAfterUsd,
  });

  final String type;
  final String amountNgn;
  final String balanceAfterNgn;
  final String createdAt;
  final String currency;
  final String? amountUsd;
  final String? balanceAfterUsd;

  /// Display amount in the entry's own currency (sign included).
  String get displayAmount => currency == 'USD' && amountUsd != null
      ? amountUsd!
      : amountNgn;
  String get currencySymbol => currency == 'USD' ? r'$' : '₦';

  factory WalletTransactionEntry.fromJson(Map<String, dynamic> json) {
    return WalletTransactionEntry(
      type: json['type'] as String? ?? '',
      amountNgn: json['amount_ngn'] as String? ?? '0.00',
      balanceAfterNgn: json['balance_after_ngn'] as String? ?? '0.00',
      createdAt: json['created_at'] as String? ?? '',
      currency: json['currency'] as String? ?? 'NGN',
      amountUsd: json['amount_usd'] as String?,
      balanceAfterUsd: json['balance_after_usd'] as String?,
    );
  }
}

class WalletService {
  WalletService({
    required this.config,
    required this.storage,
    http.Client? httpClient,
  }) : _http = httpClient ?? http.Client();

  final AppConfig config;
  final AppStorage storage;
  final http.Client _http;

  Map<String, String> get _headers {
    final token = storage.token;
    return <String, String>{
      'Content-Type': 'application/json',
      if (token != null && token.isNotEmpty) 'Authorization': 'Bearer $token',
    };
  }

  Future<WalletOverview> fetchOverview() async {
    final response = await _http.get(
      config.apiUri('/wallet/overview'),
      headers: _headers,
    );
    final body = _decodeObject(response);
    if (response.statusCode != 200) throw _errorFor(response, body);
    return WalletOverview.fromJson(body);
  }

  Future<List<WalletTransactionEntry>> fetchTransactions() async {
    final response = await _http.get(
      config.apiUri('/wallet/transactions'),
      headers: _headers,
    );
    final body = _decodeObject(response);
    if (response.statusCode != 200) throw _errorFor(response, body);
    final rawItems = body['items'];
    if (rawItems is! List) return const <WalletTransactionEntry>[];
    return rawItems
        .whereType<Map<String, dynamic>>()
        .map(WalletTransactionEntry.fromJson)
        .toList(growable: false);
  }

  /// Starts a Bachs checkout for [amount] in [currency] ("NGN" bank
  /// transfer, e.g. "500.00"; "USD" card, e.g. "25.00").
  Future<WalletTopup> createTopup(String amount, {String currency = 'NGN'}) async {
    final isUsd = currency.toUpperCase() == 'USD';
    final response = await _http.post(
      config.apiUri('/wallet/topups'),
      headers: _headers,
      body: jsonEncode(<String, dynamic>{
        'currency': isUsd ? 'USD' : 'NGN',
        if (isUsd) 'amount_usd': amount else 'amount_ngn': amount,
      }),
    );
    final body = _decodeObject(response);
    if (response.statusCode != 200) throw _errorFor(response, body);
    return WalletTopup.fromJson(body);
  }

  Future<WalletTopup> fetchTopup(String topupId) async {
    final response = await _http.get(
      config.apiUri('/wallet/topups/$topupId'),
      headers: _headers,
    );
    final body = _decodeObject(response);
    if (response.statusCode != 200) throw _errorFor(response, body);
    return WalletTopup.fromJson(body);
  }

  Map<String, dynamic> _decodeObject(http.Response response) {
    if (response.bodyBytes.isEmpty) return <String, dynamic>{};
    try {
      final decoded = jsonDecode(utf8.decode(response.bodyBytes));
      if (decoded is Map<String, dynamic>) return decoded;
      final Map<dynamic, dynamic> map = decoded as Map<dynamic, dynamic>;
      return Map<String, dynamic>.from(map);
    } catch (_) {
      return <String, dynamic>{};
    }
  }

  WalletServiceException _errorFor(
      http.Response response, Map<String, dynamic> body) {
    final exception = ApiException.fromEnvelope(
      statusCode: response.statusCode,
      body: body,
    );
    return WalletServiceException(
      exception.friendlyMessage,
      unauthorized: exception.isAuthFailure,
    );
  }

  void close() {
    _http.close();
  }
}
