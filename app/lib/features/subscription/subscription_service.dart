import 'dart:async';
import 'dart:convert';

import 'package:http/http.dart' as http;

import '../../core/config.dart';
import '../../core/errors.dart';
import '../../core/storage.dart';

/// Clasrum Unlimited subscription client.
///
/// The backend owns all money movement: creating a checkout returns a
/// hosted Bachs URL, and access is granted only when Bachs'
/// `customer.subscription.created` webhook confirms the subscription
/// server-side. This service never treats a client-side redirect as
/// payment proof — it polls the overview until the backend reports the
/// subscription active.
class SubscriptionServiceException implements Exception {
  const SubscriptionServiceException(this.message, {this.unauthorized = false});

  final String message;
  final bool unauthorized;

  @override
  String toString() => message;
}

class SubscriptionOverview {
  const SubscriptionOverview({
    required this.status,
    required this.entitled,
    required this.paymentsEnabled,
    this.priceUsd = '29.00',
    this.dailyMinutesLimit = 30,
    this.dailyMinutesRemaining = 0,
    this.currentPeriodEnd,
    this.cancelAtPeriodEnd = false,
  });

  /// none | trialing | active | past_due | unpaid | canceled | paused
  final String status;
  final bool entitled;
  final bool paymentsEnabled;
  final String priceUsd;
  final int dailyMinutesLimit;
  final int dailyMinutesRemaining;
  final String? currentPeriodEnd;
  final bool cancelAtPeriodEnd;

  bool get isActive => entitled;

  factory SubscriptionOverview.fromJson(Map<String, dynamic> json) {
    return SubscriptionOverview(
      status: json['status'] as String? ?? 'none',
      entitled: json['entitled'] == true,
      paymentsEnabled: json['payments_enabled'] == true,
      priceUsd: json['price_usd'] as String? ?? '29.00',
      dailyMinutesLimit: (json['daily_minutes_limit'] as num?)?.toInt() ?? 30,
      dailyMinutesRemaining:
          (json['daily_minutes_remaining'] as num?)?.toInt() ?? 0,
      currentPeriodEnd: json['current_period_end'] as String?,
      cancelAtPeriodEnd: json['cancel_at_period_end'] == true,
    );
  }
}

class SubscriptionCheckout {
  const SubscriptionCheckout({required this.checkoutUrl});

  final String checkoutUrl;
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

  Future<SubscriptionOverview> fetchOverview() async {
    final response = await _http.get(
      config.apiUri('/subscription/overview'),
      headers: _headers,
    );
    final body = _decodeObject(response);
    if (response.statusCode != 200) throw _errorFor(response, body);
    return SubscriptionOverview.fromJson(body);
  }

  /// Starts the Bachs subscription checkout ($29/month USD card).
  Future<SubscriptionCheckout> createCheckout() async {
    final response = await _http.post(
      config.apiUri('/subscription/checkout'),
      headers: _headers,
      body: jsonEncode(<String, dynamic>{}),
    );
    final body = _decodeObject(response);
    if (response.statusCode != 200) throw _errorFor(response, body);
    final url = body['checkout_url'] as String?;
    if (url == null || url.isEmpty) {
      throw const SubscriptionServiceException(
        'Could not start the subscription checkout. Please try again.',
      );
    }
    return SubscriptionCheckout(checkoutUrl: url);
  }

  /// Schedules cancellation at the end of the paid period.
  Future<SubscriptionOverview> cancel() async {
    final response = await _http.post(
      config.apiUri('/subscription/cancel'),
      headers: _headers,
      body: jsonEncode(<String, dynamic>{}),
    );
    final body = _decodeObject(response);
    if (response.statusCode != 200) throw _errorFor(response, body);
    return SubscriptionOverview.fromJson(body);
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
