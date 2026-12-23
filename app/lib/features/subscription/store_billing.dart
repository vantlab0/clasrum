import 'dart:async';

import 'package:in_app_purchase/in_app_purchase.dart';

/// Injectable boundary around Google Play Billing.
///
/// The backend verifies every purchase token; this client only drives the Play
/// purchase UI and forwards the resulting token. Tests replace it with a fake.
/// Google Play billing is disabled: there is no Play account to collect
/// payments with, so every purchase goes through the Bachs web checkout.
/// Flip to true when Play billing is configured again.
const bool kGooglePlayBillingEnabled = false;

/// No-op store used while Google Play billing is disabled.
class DisabledStoreBilling implements StoreBilling {
  @override
  Future<bool> isAvailable() async => false;

  @override
  Future<List<ProductDetails>> loadProducts(Set<String> ids) async =>
      const <ProductDetails>[];

  @override
  Stream<List<PurchaseDetails>> get purchaseStream =>
      const Stream<List<PurchaseDetails>>.empty();

  @override
  Future<bool> buy(ProductDetails details, {required bool consumable}) async =>
      false;

  @override
  Future<void> complete(PurchaseDetails purchase) async {}

  @override
  Future<void> restorePurchases() async {}

  @override
  void dispose() {}
}

abstract class StoreBilling {
  Future<bool> isAvailable();

  Future<List<ProductDetails>> loadProducts(Set<String> ids);

  Stream<List<PurchaseDetails>> get purchaseStream;

  Future<bool> buy(ProductDetails details, {required bool consumable});

  Future<void> complete(PurchaseDetails purchase);

  Future<void> restorePurchases();

  void dispose();
}

class GooglePlayBilling implements StoreBilling {
  GooglePlayBilling({InAppPurchase? iap}) : _iap = iap ?? InAppPurchase.instance;

  final InAppPurchase _iap;

  @override
  Future<bool> isAvailable() => _iap.isAvailable();

  @override
  Future<List<ProductDetails>> loadProducts(Set<String> ids) async {
    if (ids.isEmpty) return const <ProductDetails>[];
    final response = await _iap.queryProductDetails(ids);
    return response.productDetails;
  }

  @override
  Stream<List<PurchaseDetails>> get purchaseStream => _iap.purchaseStream;

  @override
  Future<bool> buy(ProductDetails details, {required bool consumable}) {
    final param = PurchaseParam(productDetails: details);
    return consumable
        ? _iap.buyConsumable(purchaseParam: param, autoConsume: false)
        : _iap.buyNonConsumable(purchaseParam: param);
  }

  @override
  Future<void> complete(PurchaseDetails purchase) async {
    if (purchase.pendingCompletePurchase) {
      await _iap.completePurchase(purchase);
    }
  }

  @override
  Future<void> restorePurchases() => _iap.restorePurchases();

  @override
  void dispose() {
    // InAppPurchase.instance is a singleton owned by the plugin; nothing to
    // close here. The screen cancels its own stream subscription.
  }
}
