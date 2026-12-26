import 'dart:async';
import 'dart:convert';
import 'dart:ui' show PlatformDispatcher;

import 'package:http/http.dart' as http;

import '../../core/config.dart';
import '../../core/errors.dart';
import '../../core/storage.dart';

/// Tutoring-time billing client.
///
/// The backend owns all money and time movement: the client only displays the
/// server-authoritative wallet and asks for a provider checkout. A redirect or
/// a purchase callback is never treated as proof of payment -- the wallet is
/// re-read from the backend after the provider confirms it.
class SubscriptionServiceException implements Exception {
  const SubscriptionServiceException(this.message, {this.unauthorized = false});

  final String message;
  final bool unauthorized;

  @override
  String toString() => message;
}

class TutoringWallet {
  const TutoringWallet({
    required this.subscriptionSeconds,
    required this.prepaidSeconds,
    required this.totalSeconds,
    this.nextExpiration,
    this.activeSessionId,
  });

  final int subscriptionSeconds;
  final int prepaidSeconds;
  final int totalSeconds;
  final String? nextExpiration;
  final String? activeSessionId;

  int get totalMinutes => totalSeconds ~/ 60;

  factory TutoringWallet.fromJson(Map<String, dynamic> json) => TutoringWallet(
        subscriptionSeconds: (json['subscription_seconds'] as num?)?.toInt() ?? 0,
        prepaidSeconds: (json['prepaid_seconds'] as num?)?.toInt() ?? 0,
        totalSeconds: (json['total_seconds'] as num?)?.toInt() ?? 0,
        nextExpiration: json['next_expiration'] as String?,
        activeSessionId: json['active_session_id'] as String?,
      );
}

class MembershipSnapshot {
  const MembershipSnapshot({
    required this.planCode,
    required this.status,
    required this.entitled,
    required this.allowanceSeconds,
    required this.cancelAtPeriodEnd,
    this.currentPeriodEnd,
    this.currentPeriodStart,
    this.provider = '',
    this.priceMinor = 0,
    this.currency = 'USD',
  });

  final String planCode;
  final String status;
  final bool entitled;
  final int allowanceSeconds;
  final bool cancelAtPeriodEnd;
  final String? currentPeriodEnd;
  final String? currentPeriodStart;
  final String provider;
  final int priceMinor;
  final String currency;

  factory MembershipSnapshot.fromJson(Map<String, dynamic> json) =>
      MembershipSnapshot(
        planCode: json['plan_code'] as String? ?? '',
        status: json['status'] as String? ?? 'none',
        entitled: json['entitled'] == true,
        allowanceSeconds: (json['allowance_seconds'] as num?)?.toInt() ?? 0,
        cancelAtPeriodEnd: json['cancel_at_period_end'] == true,
        currentPeriodEnd: json['current_period_end'] as String?,
        currentPeriodStart: json['current_period_start'] as String?,
        provider: json['provider'] as String? ?? '',
        priceMinor: (json['price_minor'] as num?)?.toInt() ?? 0,
        currency: json['currency'] as String? ?? 'USD',
      );
}

class TutoringProduct {
  const TutoringProduct({
    required this.code,
    required this.kind,
    required this.name,
    required this.description,
    required this.minutes,
    required this.priceMinor,
    required this.currency,
    this.validityDays,
    this.providerPriceId,
    this.provider = 'default',
    this.billingInterval,
  });

  final String code;
  final String kind; // credit_pack | subscription | topup
  final String name;
  final String description;
  final int minutes;
  final int priceMinor;
  final String currency;
  final int? validityDays;
  final String? providerPriceId;
  final String provider;
  final String? billingInterval; // month | year | null

  bool get isYearly => billingInterval == 'year';
  bool get isMonthly => billingInterval == 'month';

  factory TutoringProduct.fromJson(Map<String, dynamic> json) =>
      TutoringProduct(
        code: json['code'] as String? ?? '',
        kind: json['kind'] as String? ?? 'credit_pack',
        name: json['name'] as String? ?? '',
        description: json['description'] as String? ?? '',
        minutes: (json['minutes'] as num?)?.toInt() ?? 0,
        priceMinor: (json['price_minor'] as num?)?.toInt() ?? 0,
        currency: json['currency'] as String? ?? 'USD',
        validityDays: (json['validity_days'] as num?)?.toInt(),
        providerPriceId: json['provider_price_id'] as String?,
        provider: json['provider'] as String? ?? 'default',
        billingInterval: json['billing_interval'] as String?,
      );
}

class PaymentRecord {
  const PaymentRecord({
    required this.id,
    required this.provider,
    required this.kind,
    required this.amountMinor,
    required this.currency,
    required this.status,
    this.planCode,
    this.paidAt,
    this.createdAt,
  });

  final String id;
  final String provider;
  final String kind;
  final int amountMinor;
  final String currency;
  final String status;
  final String? planCode;
  final String? paidAt;
  final String? createdAt;

  factory PaymentRecord.fromJson(Map<String, dynamic> json) => PaymentRecord(
        id: json['id'] as String? ?? '',
        provider: json['provider'] as String? ?? '',
        kind: json['kind'] as String? ?? '',
        amountMinor: (json['amount_minor'] as num?)?.toInt() ?? 0,
        currency: json['currency'] as String? ?? 'USD',
        status: json['status'] as String? ?? '',
        planCode: json['plan_code'] as String?,
        paidAt: json['paid_at'] as String?,
        createdAt: json['created_at'] as String?,
      );
}

class BillingOverview {
  const BillingOverview({
    required this.wallet,
    required this.consumedSeconds,
    required this.creditPacks,
    required this.memberships,
    required this.topups,
    required this.history,
    required this.providers,
    required this.currency,
    required this.region,
    required this.enforced,
    this.subscription,
  });

  final TutoringWallet wallet;
  final MembershipSnapshot? subscription;
  final int consumedSeconds;
  final List<TutoringProduct> creditPacks;
  final List<TutoringProduct> memberships;
  final List<TutoringProduct> topups;
  final List<PaymentRecord> history;
  final Map<String, bool> providers;
  final String currency;
  final String region;
  final bool enforced;

  bool get hasTime => wallet.totalSeconds > 0;

  factory BillingOverview.fromJson(Map<String, dynamic> json) {
    final walletJson = json['wallet'];
    final products = json['products'] is Map
        ? Map<String, dynamic>.from(json['products'] as Map)
        : const <String, dynamic>{};
    List<TutoringProduct> list(String key) {
      final raw = products[key];
      if (raw is! List) return const <TutoringProduct>[];
      return raw
          .whereType<Map<String, dynamic>>()
          .map((item) => TutoringProduct.fromJson(Map<String, dynamic>.from(item)))
          .toList(growable: false);
    }

    return BillingOverview(
      wallet: TutoringWallet.fromJson(
        walletJson is Map ? Map<String, dynamic>.from(walletJson) : const {},
      ),
      subscription: json['subscription'] is Map
          ? MembershipSnapshot.fromJson(
              Map<String, dynamic>.from(json['subscription'] as Map))
          : null,
      consumedSeconds: (json['consumed_seconds'] as num?)?.toInt() ?? 0,
      creditPacks: list('credit_packs'),
      memberships: list('subscriptions'),
      topups: list('topups'),
      history: (json['history'] is List)
          ? (json['history'] as List)
              .whereType<Map<String, dynamic>>()
              .map((item) => PaymentRecord.fromJson(Map<String, dynamic>.from(item)))
              .toList(growable: false)
          : const <PaymentRecord>[],
      providers: (json['providers'] is Map)
          ? Map<String, bool>.fromEntries(
              (json['providers'] as Map).entries.map(
                (e) => MapEntry(e.key.toString(), e.value == true),
              ),
            )
          : const <String, bool>{},
      currency: json['currency'] as String? ?? 'USD',
      region: json['region'] as String? ?? 'US',
      enforced: json['enforced'] == true,
    );
  }
}

/// What the app must do to complete a purchase.
class CheckoutIntent {
  const CheckoutIntent({
    required this.provider,
    this.checkoutUrl,
    this.storeProductId,
    this.planCode,
    this.allowanceSeconds = 0,
    this.priceMinor = 0,
    this.currency = 'USD',
    this.kind = 'credit_pack',
  });

  final String provider;
  final String? checkoutUrl;
  final String? storeProductId;
  final String? planCode;
  final int allowanceSeconds;
  final int priceMinor;
  final String currency;
  final String kind;

  bool get isWebCheckout => checkoutUrl != null && checkoutUrl!.isNotEmpty;
  bool get isStoreCheckout => storeProductId != null && storeProductId!.isNotEmpty;

  factory CheckoutIntent.fromJson(Map<String, dynamic> json) => CheckoutIntent(
        provider: json['provider'] as String? ?? '',
        checkoutUrl: json['checkout_url'] as String?,
        storeProductId: json['product_id'] as String?,
        planCode: json['plan_code'] as String?,
        allowanceSeconds: (json['allowance_seconds'] as num?)?.toInt() ?? 0,
        priceMinor: (json['price_minor'] as num?)?.toInt() ?? 0,
        currency: json['currency'] as String? ?? 'USD',
        kind: json['kind'] as String? ?? 'credit_pack',
      );
}

class SubscriptionService {
  SubscriptionService({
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

  /// Best-effort region/currency hint from the device locale.
  /// The backend remains authoritative and falls back safely.
  static String? get defaultRegionHint {
    final code = PlatformDispatcher.instance.locale.countryCode?.toUpperCase();
    if (code == null || code.isEmpty) return null;
    return code;
  }

  static String? get defaultCurrencyHint {
    switch (defaultRegionHint) {
      case 'GB':
        return 'GBP';
      case 'IE':
      case 'DE':
      case 'FR':
      case 'ES':
      case 'IT':
      case 'NL':
      case 'BE':
      case 'PT':
      case 'AT':
      case 'FI':
        return 'EUR';
      case 'US':
        return 'USD';
      default:
        return null;
    }
  }

  Future<BillingOverview> fetchOverview({String? currency, String? region}) async {
    final resolvedRegion = (region != null && region.isNotEmpty)
        ? region
        : defaultRegionHint;
    final resolvedCurrency = (currency != null && currency.isNotEmpty)
        ? currency
        : defaultCurrencyHint;
    final query = <String, String>{
      if (resolvedCurrency != null && resolvedCurrency.isNotEmpty)
        'currency': resolvedCurrency,
      if (resolvedRegion != null && resolvedRegion.isNotEmpty)
        'region': resolvedRegion,
    };
    final uri = config
        .apiUri('/billing/overview')
        .replace(queryParameters: query.isEmpty ? null : query);
    final response = await _http.get(uri, headers: _headers);
    final body = _decodeObject(response);
    if (response.statusCode != 200) throw _errorFor(response, body);
    return BillingOverview.fromJson(body);
  }

  Future<CheckoutIntent> createWalletTopup(
    double amountUsd, {
    String currency = 'USD',
  }) async {
    final response = await _http.post(
      config.apiUri('/billing/wallet/topup'),
      headers: _headers,
      body: jsonEncode(<String, dynamic>{
        'amount_usd': amountUsd,
        'currency': currency,
      }),
    );
    final body = _decodeObject(response);
    if (response.statusCode != 200) throw _errorFor(response, body);
    return CheckoutIntent.fromJson(body);
  }

  Future<CheckoutIntent> createCheckout(
    String productCode, {
    String? provider,
    String? currency,
    String? region,
  }) async {
    final resolvedRegion = (region != null && region.isNotEmpty)
        ? region
        : defaultRegionHint;
    final resolvedCurrency = (currency != null && currency.isNotEmpty)
        ? currency
        : defaultCurrencyHint;
    final response = await _http.post(
      config.apiUri('/billing/checkout'),
      headers: _headers,
      body: jsonEncode(<String, dynamic>{
        'product_code': productCode,
        if (provider != null) 'provider': provider,
        if (resolvedCurrency != null && resolvedCurrency.isNotEmpty)
          'currency': resolvedCurrency,
        if (resolvedRegion != null && resolvedRegion.isNotEmpty)
          'region': resolvedRegion,
        if (resolvedRegion != null && resolvedRegion.isNotEmpty)
          'country': resolvedRegion,
      }),
    );
    final body = _decodeObject(response);
    if (response.statusCode != 200) throw _errorFor(response, body);
    return CheckoutIntent.fromJson(body);
  }

  Future<Map<String, dynamic>> verifyGooglePlay({
    required String productId,
    required String purchaseToken,
    required bool subscription,
  }) async {
    final response = await _http.post(
      config.apiUri('/billing/google-play/verify'),
      headers: _headers,
      body: jsonEncode(<String, dynamic>{
        'product_id': productId,
        'purchase_token': purchaseToken,
        'subscription': subscription,
      }),
    );
    final body = _decodeObject(response);
    if (response.statusCode != 200) throw _errorFor(response, body);
    return body;
  }

  Future<List<PaymentRecord>> fetchHistory({int limit = 50}) async {
    final response = await _http.get(
      config.apiUri('/billing/history?limit=$limit'),
      headers: _headers,
    );
    final body = _decodeObject(response);
    if (response.statusCode != 200) throw _errorFor(response, body);
    final items = body['items'];
    if (items is! List) return const <PaymentRecord>[];
    return items
        .whereType<Map<String, dynamic>>()
        .map((item) => PaymentRecord.fromJson(Map<String, dynamic>.from(item)))
        .toList(growable: false);
  }

  /// Cancels the legacy Bachs-managed membership (provider portal otherwise).
  Future<void> cancelLegacySubscription() async {
    final response = await _http.post(
      config.apiUri('/subscription/cancel'),
      headers: _headers,
      body: jsonEncode(<String, dynamic>{}),
    );
    if (response.statusCode != 200) throw _errorFor(response, _decodeObject(response));
  }

  Map<String, dynamic> _decodeObject(http.Response response) {
    if (response.bodyBytes.isEmpty) return <String, dynamic>{};
    try {
      final decoded = jsonDecode(utf8.decode(response.bodyBytes));
      if (decoded is Map) return Map<String, dynamic>.from(decoded);
      return <String, dynamic>{};
    } catch (_) {
      return <String, dynamic>{};
    }
  }

  SubscriptionServiceException _errorFor(
      http.Response response, Map<String, dynamic> body) {
    final exception = ApiException.fromEnvelope(
      statusCode: response.statusCode,
      body: body,
    );
    return SubscriptionServiceException(
      exception.friendlyMessage,
      unauthorized: exception.isAuthFailure,
    );
  }

  void close() {
    _http.close();
  }
}
