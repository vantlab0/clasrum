import 'dart:async';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import 'package:in_app_purchase/in_app_purchase.dart';
import 'package:url_launcher/url_launcher.dart';

import '../../core/config.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';
import '../../core/widgets/pwony_icons.dart';
import 'store_billing.dart';
import 'subscription_service.dart';

/// Tutoring-time billing sheet.
///
/// The wallet shown here is always the backend's; a checkout redirect or a
/// store callback only triggers a re-read. Access/time is granted exclusively
/// by verified provider webhooks on the server.
Future<void> showSubscriptionBottomSheet(
  BuildContext context, {
  required AppConfig config,
  required AppStorage storage,
}) {
  return showModalBottomSheet<void>(
    context: context,
    isScrollControlled: true,
    useSafeArea: true,
    isDismissible: true,
    enableDrag: true,
    backgroundColor: Colors.transparent,
    elevation: 0,
    showDragHandle: false,
    barrierColor: Colors.black.withValues(alpha: 0.45),
    shape: const RoundedRectangleBorder(
      borderRadius: BorderRadius.vertical(top: Radius.circular(AppRadius.sheet)),
    ),
    constraints: const BoxConstraints(maxWidth: 720),
    builder: (_) => SubscriptionSheet(config: config, storage: storage),
  );
}

/// Full-screen wrapper kept for page-route callers.
class SubscriptionScreen extends StatelessWidget {
  const SubscriptionScreen({
    super.key,
    required this.config,
    required this.storage,
  });

  final AppConfig config;
  final AppStorage storage;

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: AppColors.pureWhite,
      body: SafeArea(
        child: SubscriptionSheet(
          config: config,
          storage: storage,
          showCloseButton: false,
        ),
      ),
    );
  }
}

class SubscriptionSheet extends StatefulWidget {
  const SubscriptionSheet({
    super.key,
    required this.config,
    required this.storage,
    this.httpClient,
    this.showCloseButton = true,
    this.storeBilling,
  });

  final AppConfig config;
  final AppStorage storage;
  final http.Client? httpClient;
  final bool showCloseButton;
  final StoreBilling? storeBilling;

  @override
  State<SubscriptionSheet> createState() => _SubscriptionSheetState();
}

class _SubscriptionSheetState extends State<SubscriptionSheet> {
  late final SubscriptionService _service;
  late final StoreBilling _store;
  StreamSubscription<List<PurchaseDetails>>? _purchaseSub;

  BillingOverview? _overview;
  bool _loading = true;
  bool _busy = false;
  String? _error;
  String? _notice;
  String? _pendingStoreProduct;
  bool _pendingStoreConsumable = false;

  static const Duration _pollInterval = Duration(seconds: 2);
  static const int _pollAttempts = 30;

  @override
  void initState() {
    super.initState();
    _service = SubscriptionService(
      config: widget.config,
      storage: widget.storage,
      httpClient: widget.httpClient,
    );
    _store = widget.storeBilling ?? GooglePlayBilling();
    _purchaseSub = _store.purchaseStream.listen(_onStorePurchases);
    _load();
  }

  @override
  void dispose() {
    _purchaseSub?.cancel();
    _store.dispose();
    _service.close();
    super.dispose();
  }

  Future<void> _load() async {
    try {
      final overview = await _service.fetchOverview();
      if (!mounted) return;
      setState(() {
        _overview = overview;
        _loading = false;
        _error = null;
      });
    } on SubscriptionServiceException catch (error) {
      if (!mounted) return;
      setState(() {
        _error = error.message;
        _loading = false;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _error = 'Could not load your tutoring time. Please try again.';
        _loading = false;
      });
    }
  }

  Future<void> _purchase(TutoringProduct product) async {
    if (_busy) return;
    setState(() {
      _busy = true;
      _error = null;
      _notice = null;
    });
    try {
      final intent = await _service.createCheckout(
        product.code,
        currency: _overview?.currency,
        region: _overview?.region,
      );
      if (intent.isWebCheckout) {
        final uri = Uri.parse(intent.checkoutUrl!);
        final opened = await launchUrl(uri, mode: LaunchMode.externalApplication);
        if (!opened) {
          throw const SubscriptionServiceException(
            'Could not open the payment page. Please try again.',
          );
        }
        if (!mounted) return;
        setState(() {
          _notice = 'Complete the payment in your browser. '
              'Your time appears here once the provider confirms it.';
        });
        await _pollUntilGranted();
      } else if (intent.isStoreCheckout) {
        await _buyFromStore(intent);
      } else {
        throw const SubscriptionServiceException(
          'This package cannot be purchased right now.',
        );
      }
    } on SubscriptionServiceException catch (error) {
      if (!mounted) return;
      setState(() => _error = error.message);
    } catch (_) {
      if (!mounted) return;
      setState(() => _error = 'The purchase could not be started. Please try again.');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _buyFromStore(CheckoutIntent intent) async {
    final android = !kIsWeb && defaultTargetPlatform == TargetPlatform.android;
    if (!android) {
      if (!mounted) return;
      setState(() {
        _notice = 'Google Play purchases are available in the Android app. '
            'On the web, choose a package to pay by card.';
      });
      return;
    }
    if (!await _store.isAvailable()) {
      throw const SubscriptionServiceException(
        'Google Play Billing is not available on this device.',
      );
    }
    final products = await _store.loadProducts(<String>{intent.storeProductId!});
    if (products.isEmpty) {
      throw const SubscriptionServiceException(
        'This package is not available in Google Play yet.',
      );
    }
    _pendingStoreProduct = intent.storeProductId;
    _pendingStoreConsumable = intent.kind != 'subscription';
    if (!mounted) return;
    setState(() => _notice = 'Opening Google Play…');
    await _store.buy(
      products.first,
      consumable: _pendingStoreConsumable,
    );
  }

  bool get _isAndroid =>
      !kIsWeb && defaultTargetPlatform == TargetPlatform.android;

  Future<void> _restorePurchases() async {
    if (_busy || !_isAndroid) return;
    setState(() {
      _busy = true;
      _notice = 'Checking Google Play for previous purchases…';
    });
    try {
      await _store.restorePurchases();
    } catch (_) {
      if (mounted) setState(() => _error = 'Could not restore purchases.');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _onStorePurchases(List<PurchaseDetails> purchases) async {
    for (final purchase in purchases) {
      if (purchase.status == PurchaseStatus.purchased ||
          purchase.status == PurchaseStatus.restored) {
        final restored = purchase.status == PurchaseStatus.restored;
        if (!restored &&
            (_pendingStoreProduct == null ||
                purchase.productID != _pendingStoreProduct)) {
          continue;
        }
        try {
          Map<String, dynamic> result;
          try {
            result = await _service.verifyGooglePlay(
              productId: purchase.productID,
              purchaseToken: purchase.verificationData.serverVerificationData,
              subscription: restored ? true : !_pendingStoreConsumable,
            );
          } catch (_) {
            if (!restored) rethrow;
            result = await _service.verifyGooglePlay(
              productId: purchase.productID,
              purchaseToken: purchase.verificationData.serverVerificationData,
              subscription: false,
            );
          }
          await _store.complete(purchase);
          if (!mounted) return;
          setState(() {
            _notice = result['granted'] == true
                ? 'Tutoring time added.'
                : 'This purchase was already applied.';
          });
          await _load();
        } catch (error) {
          if (!mounted) return;
          setState(() => _error = 'Could not verify the purchase: $error');
        } finally {
          _pendingStoreProduct = null;
        }
      } else if (purchase.status == PurchaseStatus.error) {
        if (!mounted) return;
        setState(() => _error = purchase.error?.message ?? 'The purchase failed.');
        _pendingStoreProduct = null;
      } else if (purchase.status == PurchaseStatus.canceled) {
        _pendingStoreProduct = null;
      }
    }
  }

  Future<void> _pollUntilGranted() async {
    final before = _overview?.wallet.totalSeconds ?? 0;
    for (var i = 0; i < _pollAttempts; i++) {
      await Future<void>.delayed(_pollInterval);
      if (!mounted) return;
      try {
        final overview = await _service.fetchOverview();
        if (!mounted) return;
        setState(() => _overview = overview);
        if (overview.wallet.totalSeconds > before) {
          setState(() => _notice = 'Tutoring time added.');
          return;
        }
      } catch (_) {
        // Keep polling; the webhook may still be in flight.
      }
    }
  }

  Future<void> _cancelMembership() async {
    final membership = _overview?.subscription;
    if (membership == null || _busy) return;
    if (membership.provider != 'bachs') {
      setState(() {
        _notice = 'Manage this membership in the provider\'s customer portal.';
      });
      return;
    }
    setState(() => _busy = true);
    try {
      await _service.cancelLegacySubscription();
      await _load();
      if (mounted) setState(() => _notice = 'Membership cancels at the period end.');
    } on SubscriptionServiceException catch (error) {
      if (mounted) setState(() => _error = error.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  // ---------------------------------------------------------------- helpers --
  static String formatMoney(int minor, String currency) {
    const symbols = <String, String>{
      'USD': r'$',
      'GBP': '£',
      'EUR': '€',
      'NGN': '₦',
    };
    final symbol = symbols[currency] ?? '$currency ';
    final whole = minor.abs() ~/ 100;
    final cents = (minor.abs() % 100).toString().padLeft(2, '0');
    return '$symbol$whole.$cents';
  }

  static String formatTime(int seconds) {
    final total = seconds < 0 ? 0 : seconds;
    final hours = total ~/ 3600;
    final minutes = (total % 3600) ~/ 60;
    if (hours > 0) return '${hours}h ${minutes}m';
    if (minutes > 0) return '${minutes}m';
    return '${total}s';
  }

  String? _shortDate(String? iso) {
    final parsed = iso == null ? null : DateTime.tryParse(iso);
    if (parsed == null) return null;
    const months = <String>['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    return '${months[parsed.month - 1]} ${parsed.day}, ${parsed.year}';
  }

  bool get _lowTime {
    final wallet = _overview?.wallet;
    return wallet != null && wallet.totalSeconds < 600;
  }

  @override
  Widget build(BuildContext context) {
    final bottom = MediaQuery.of(context).viewInsets.bottom;
    return AnimatedPadding(
      duration: const Duration(milliseconds: 220),
      padding: EdgeInsets.only(bottom: bottom),
      child: Container(
        decoration: const BoxDecoration(
          color: AppColors.pureWhite,
          borderRadius: BorderRadius.vertical(top: Radius.circular(AppRadius.sheet)),
        ),
        child: SafeArea(
          top: false,
          child: _loading
              ? const SizedBox(
                  height: 360,
                  child: Center(child: CircularProgressIndicator()),
                )
              : _overview == null
                  ? _errorState()
                  : _body(_overview!),
        ),
      ),
    );
  }

  Widget _errorState() {
    return Padding(
      padding: const EdgeInsets.all(28),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          if (widget.showCloseButton)
            Align(
              alignment: Alignment.centerRight,
              child: IconButton(
                tooltip: 'Close',
                onPressed: () => Navigator.of(context).maybePop(),
                icon: const Icon(
                  Icons.close_rounded,
                  color: AppColors.mediumGraphite,
                  size: 20,
                ),
              ),
            ),
          const PwonyIcon(PwonyIconKind.info, size: 32, color: AppColors.primary),
          const SizedBox(height: 14),
          Text(
            _error ?? 'Could not load billing.',
            textAlign: TextAlign.center,
            style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 14),
          ),
          const SizedBox(height: 18),
          SizedBox(
            width: double.infinity,
            child: FilledButton(
              onPressed: () {
                setState(() => _loading = true);
                _load();
              },
              child: const Text('Try again'),
            ),
          ),
        ],
      ),
    );
  }

  Widget _body(BillingOverview overview) {
    return SingleChildScrollView(
      padding: EdgeInsets.fromLTRB(22, 14, 22, widget.showCloseButton ? 24 : 12),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          _header(),
          const SizedBox(height: 14),
          _balanceHero(overview),
          if (_lowTime) ...<Widget>[
            const SizedBox(height: 10),
            _lowTimeBanner(overview),
          ],
          if (overview.subscription != null) ...<Widget>[
            const SizedBox(height: 12),
            _membershipStatus(overview.subscription!),
          ],
          if (_notice != null) ...<Widget>[
            const SizedBox(height: 12),
            _banner(_notice!, tone: _BannerTone.info),
          ],
          if (_error != null) ...<Widget>[
            const SizedBox(height: 12),
            _banner(_error!, tone: _BannerTone.error),
          ],
          const SizedBox(height: 22),
          _sectionTitle('Memberships', 'Monthly tutoring time, reset each billing period'),
          const SizedBox(height: 10),
          for (final plan in overview.memberships) ...<Widget>[
            _planCard(plan, overview),
            const SizedBox(height: 10),
          ],
          const SizedBox(height: 12),
          _sectionTitle('Prepaid packages', 'Buy time once; no renewal'),
          const SizedBox(height: 10),
          Wrap(
            spacing: 10,
            runSpacing: 10,
            children: <Widget>[
              for (final pack in overview.creditPacks) _packCard(pack, overview),
            ],
          ),
          const SizedBox(height: 22),
          _sectionTitle('Top-ups', 'Add time whenever you run low'),
          const SizedBox(height: 10),
          for (final topup in overview.topups)
            _topupRow(topup, overview),
          if (overview.topups.isNotEmpty)
            const Padding(
              padding: EdgeInsets.only(top: 8),
              child: Text(
                'Top-up time expires 90 days after purchase. Unused top-up time is shown above.',
                style: TextStyle(color: AppColors.mediumGraphite, fontSize: 11.5, height: 1.4),
              ),
            ),
          const SizedBox(height: 22),
          _sectionTitle('Purchase history', null),
          const SizedBox(height: 8),
          if (overview.history.isEmpty)
            const Text(
              'No purchases yet.',
              style: TextStyle(color: AppColors.mediumGraphite, fontSize: 13),
            )
          else
            for (final item in overview.history.take(8)) _historyRow(item),
          if (_isAndroid) ...<Widget>[
            const SizedBox(height: 8),
            Align(
              alignment: Alignment.centerLeft,
              child: TextButton(
                onPressed: _busy ? null : _restorePurchases,
                style: TextButton.styleFrom(padding: EdgeInsets.zero),
                child: const Text(
                  'Restore purchases',
                  style: TextStyle(fontSize: 12),
                ),
              ),
            ),
          ],
          const SizedBox(height: 18),
          const Text(
            'Prices include applicable taxes where the payment provider adds them; '
            'VAT or sales tax is disclosed at checkout before payment. '
            'Membership allowances reset each billing period and do not roll over. '
            'Prepaid and top-up time stays in your wallet when a membership ends.',
            style: TextStyle(color: AppColors.mediumGraphite, fontSize: 11.5, height: 1.45),
          ),
        ],
      ),
    );
  }

  Widget _header() {
    return Row(
      children: <Widget>[
        const PwonyIcon(PwonyIconKind.resume, size: 20, color: AppColors.primary),
        const SizedBox(width: 8),
        const Expanded(
          child: Text(
            'Tutoring time',
            style: TextStyle(
              color: AppColors.pureBlack,
              fontSize: 20,
              fontWeight: FontWeight.w700,
              letterSpacing: -0.3,
            ),
          ),
        ),
        IconButton(
          tooltip: 'Refresh',
          onPressed: _busy
              ? null
              : () {
                  setState(() => _loading = false);
                  _load();
                },
          icon: const Icon(Icons.refresh_rounded, color: AppColors.mediumGraphite, size: 20),
        ),
        if (widget.showCloseButton)
          IconButton(
            tooltip: 'Close',
            onPressed: () => Navigator.of(context).maybePop(),
            icon: const Icon(Icons.close_rounded, color: AppColors.mediumGraphite, size: 20),
          ),
      ],
    );
  }

  Widget _balanceHero(BillingOverview overview) {
    final wallet = overview.wallet;
    return Container(
      padding: const EdgeInsets.fromLTRB(20, 18, 20, 18),
      decoration: BoxDecoration(
        gradient: const LinearGradient(
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
          colors: <Color>[AppColors.primary, Color(0xFF4F6B93)],
        ),
        borderRadius: BorderRadius.circular(AppRadius.xl),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          const Text(
            'AVAILABLE TUTORING TIME',
            style: TextStyle(
              color: Color(0xCCFFFFFF),
              fontSize: 10.5,
              fontWeight: FontWeight.w700,
              letterSpacing: 1.1,
            ),
          ),
          const SizedBox(height: 6),
          Text(
            formatTime(wallet.totalSeconds),
            style: const TextStyle(
              color: Colors.white,
              fontSize: 38,
              fontWeight: FontWeight.w700,
              letterSpacing: -1.0,
            ),
          ),
          const SizedBox(height: 4),
          Text(
            'Membership ${formatTime(wallet.subscriptionSeconds)}  •  '
            'Prepaid ${formatTime(wallet.prepaidSeconds)}',
            style: const TextStyle(color: Color(0xE6FFFFFF), fontSize: 12.5),
          ),
          const SizedBox(height: 12),
          Wrap(
            spacing: 8,
            runSpacing: 6,
            children: <Widget>[
              if (_shortDate(overview.subscription?.currentPeriodEnd) != null)
                _heroChip(
                  'Renews ${_shortDate(overview.subscription!.currentPeriodEnd)}',
                ),
              if (_shortDate(wallet.nextExpiration) != null)
                _heroChip('Expires ${_shortDate(wallet.nextExpiration)}'),
              if (overview.consumedSeconds > 0)
                _heroChip('Used ${formatTime(overview.consumedSeconds)}'),
            ],
          ),
        ],
      ),
    );
  }

  Widget _heroChip(String label) => Container(
        padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 5),
        decoration: BoxDecoration(
          color: Colors.white.withValues(alpha: 0.16),
          borderRadius: BorderRadius.circular(999),
        ),
        child: Text(
          label,
          style: const TextStyle(color: Colors.white, fontSize: 10.5, fontWeight: FontWeight.w500),
        ),
      );

  Widget _lowTimeBanner(BillingOverview overview) {
    return _banner(
      overview.wallet.totalSeconds <= 0
          ? 'No tutoring time left. Buy time to continue your lesson.'
          : 'Low tutoring time: ${formatTime(overview.wallet.totalSeconds)} left.',
      tone: _BannerTone.warning,
    );
  }

  Widget _membershipStatus(MembershipSnapshot membership) {
    final ends = _shortDate(membership.currentPeriodEnd);
    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: AppColors.iceWhite,
        borderRadius: BorderRadius.circular(AppRadius.lg),
        border: Border.all(color: AppColors.border.withValues(alpha: 0.6)),
      ),
      child: Row(
        children: <Widget>[
          const PwonyIcon(PwonyIconKind.upgradePro, size: 18, color: AppColors.primary),
          const SizedBox(width: 10),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Text(
                  '${membership.planCode} membership • ${membership.status}',
                  style: const TextStyle(
                    color: AppColors.pureBlack,
                    fontSize: 13,
                    fontWeight: FontWeight.w600,
                  ),
                ),
                if (ends != null)
                  Text(
                    membership.cancelAtPeriodEnd
                        ? 'Ends $ends (cancelled)'
                        : 'Renews $ends',
                    style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 11.5),
                  ),
              ],
            ),
          ),
          TextButton(
            onPressed: _busy ? null : _cancelMembership,
            child: Text(
              membership.provider == 'bachs' ? 'Cancel' : 'Manage',
              style: const TextStyle(fontSize: 12),
            ),
          ),
        ],
      ),
    );
  }

  Widget _sectionTitle(String title, String? subtitle) => Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Text(
            title,
            style: const TextStyle(
              color: AppColors.pureBlack,
              fontSize: 16,
              fontWeight: FontWeight.w700,
              letterSpacing: -0.2,
            ),
          ),
          if (subtitle != null)
            Padding(
              padding: const EdgeInsets.only(top: 2),
              child: Text(
                subtitle,
                style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 11.5),
              ),
            ),
        ],
      );

  Widget _planCard(TutoringProduct plan, BillingOverview overview) {
    final current = overview.subscription?.planCode == plan.code;
    return Container(
      padding: const EdgeInsets.fromLTRB(16, 14, 14, 14),
      decoration: BoxDecoration(
        color: current ? AppColors.iceWhite : AppColors.pureWhite,
        borderRadius: BorderRadius.circular(AppRadius.lg),
        border: Border.all(
          color: current ? AppColors.primary : AppColors.border.withValues(alpha: 0.7),
          width: current ? 1.4 : 1,
        ),
      ),
      child: Row(
        children: <Widget>[
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Row(
                  children: <Widget>[
                    Text(
                      plan.name,
                      style: const TextStyle(
                        color: AppColors.pureBlack,
                        fontSize: 15,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                    if (current) ...<Widget>[
                      const SizedBox(width: 6),
                      Container(
                        padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
                        decoration: BoxDecoration(
                          color: AppColors.primary,
                          borderRadius: BorderRadius.circular(999),
                        ),
                        child: const Text(
                          'Current',
                          style: TextStyle(color: Colors.white, fontSize: 9.5, fontWeight: FontWeight.w700),
                        ),
                      ),
                    ],
                  ],
                ),
                const SizedBox(height: 2),
                Text(
                  '${plan.minutes} tutoring minutes / month',
                  style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 12),
                ),
              ],
            ),
          ),
          Column(
            crossAxisAlignment: CrossAxisAlignment.end,
            children: <Widget>[
              Text(
                formatMoney(plan.priceMinor, plan.currency),
                style: const TextStyle(
                  color: AppColors.pureBlack,
                  fontSize: 15,
                  fontWeight: FontWeight.w700,
                ),
              ),
              const Text(
                'per month',
                style: TextStyle(color: AppColors.mediumGraphite, fontSize: 10),
              ),
              const SizedBox(height: 6),
              SizedBox(
                height: 30,
                child: FilledButton(
                  onPressed: _busy || current ? null : () => _purchase(plan),
                  style: FilledButton.styleFrom(
                    padding: const EdgeInsets.symmetric(horizontal: 12),
                    textStyle: const TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600),
                  ),
                  child: Text(current ? 'Active' : 'Choose'),
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _packCard(TutoringProduct pack, BillingOverview overview) {
    return SizedBox(
      width: 156,
      child: Container(
        padding: const EdgeInsets.all(13),
        decoration: BoxDecoration(
          color: AppColors.pureWhite,
          borderRadius: BorderRadius.circular(AppRadius.lg),
          border: Border.all(color: AppColors.border.withValues(alpha: 0.7)),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Text(
              formatTime(pack.minutes * 60),
              style: const TextStyle(
                color: AppColors.pureBlack,
                fontSize: 18,
                fontWeight: FontWeight.w700,
              ),
            ),
            const SizedBox(height: 2),
            Text(
              pack.name,
              maxLines: 2,
              overflow: TextOverflow.ellipsis,
              style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 11),
            ),
            const SizedBox(height: 8),
            Text(
              formatMoney(pack.priceMinor, pack.currency),
              style: const TextStyle(
                color: AppColors.primary,
                fontSize: 14,
                fontWeight: FontWeight.w700,
              ),
            ),
            const SizedBox(height: 8),
            SizedBox(
              width: double.infinity,
              height: 30,
              child: OutlinedButton(
                onPressed: _busy ? null : () => _purchase(pack),
                style: OutlinedButton.styleFrom(
                  padding: EdgeInsets.zero,
                  textStyle: const TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600),
                ),
                child: const Text('Buy'),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _topupRow(TutoringProduct topup, BillingOverview overview) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 8),
      child: Container(
        padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
        decoration: BoxDecoration(
          color: AppColors.iceWhite,
          borderRadius: BorderRadius.circular(AppRadius.lg),
        ),
        child: Row(
          children: <Widget>[
            Expanded(
              child: Text(
                '${formatTime(topup.minutes * 60)} extra',
                style: const TextStyle(
                  color: AppColors.pureBlack,
                  fontSize: 13.5,
                  fontWeight: FontWeight.w600,
                ),
              ),
            ),
            Text(
              formatMoney(topup.priceMinor, topup.currency),
              style: const TextStyle(
                color: AppColors.pureBlack,
                fontSize: 13.5,
                fontWeight: FontWeight.w700,
              ),
            ),
            const SizedBox(width: 10),
            SizedBox(
              height: 30,
              child: FilledButton(
                onPressed: _busy ? null : () => _purchase(topup),
                style: FilledButton.styleFrom(
                  padding: const EdgeInsets.symmetric(horizontal: 14),
                  textStyle: const TextStyle(fontSize: 11.5, fontWeight: FontWeight.w600),
                ),
                child: const Text('Add'),
              ),
            ),
          ],
        ),
      ),
    );
  }

  Widget _historyRow(PaymentRecord item) {
    final date = _shortDate(item.paidAt ?? item.createdAt);
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 7),
      child: Row(
        children: <Widget>[
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Text(
                  '${item.kind.replaceAll('_', ' ')}${item.planCode != null ? ' • ${item.planCode}' : ''}',
                  style: const TextStyle(
                    color: AppColors.pureBlack,
                    fontSize: 12.5,
                    fontWeight: FontWeight.w600,
                  ),
                ),
                if (date != null)
                  Text(
                    '$date • ${item.provider} • ${item.status}',
                    style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 10.5),
                  ),
              ],
            ),
          ),
          Text(
            formatMoney(item.amountMinor, item.currency),
            style: const TextStyle(
              color: AppColors.pureBlack,
              fontSize: 12.5,
              fontWeight: FontWeight.w600,
            ),
          ),
        ],
      ),
    );
  }

  Widget _banner(String message, {required _BannerTone tone}) {
    final background = tone == _BannerTone.error
        ? const Color(0xFFFFF1F1)
        : tone == _BannerTone.warning
            ? const Color(0xFFFFF8E6)
            : AppColors.iceWhite;
    final border = tone == _BannerTone.error
        ? const Color(0xFFFFC9C9)
        : tone == _BannerTone.warning
            ? const Color(0xFFFFE2A8)
            : AppColors.border;
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 9),
      decoration: BoxDecoration(
        color: background,
        borderRadius: BorderRadius.circular(AppRadius.md),
        border: Border.all(color: border.withValues(alpha: 0.8)),
      ),
      child: Text(
        message,
        style: const TextStyle(color: AppColors.pureBlack, fontSize: 12, height: 1.4),
      ),
    );
  }
}

enum _BannerTone { info, warning, error }

/// Shown when a live session ends because tutoring time ran out.
/// Returns `true` when the student chose to buy more time.
Future<bool> showSubscriptionRequiredDialog(
  BuildContext context, {
  String reason = '',
  String? periodEnd,
}) async {
  final result = await showDialog<bool>(
    context: context,
    barrierDismissible: false,
    barrierColor: Colors.black.withValues(alpha: 0.45),
    builder: (dialogContext) => SubscriptionRequiredDialog(
      reason: reason,
      periodEnd: periodEnd,
      onSubscribe: () => Navigator.of(dialogContext).pop(true),
      onDone: () => Navigator.of(dialogContext).pop(false),
    ),
  );
  return result ?? false;
}

class SubscriptionRequiredDialog extends StatelessWidget {
  const SubscriptionRequiredDialog({
    super.key,
    this.reason = '',
    this.periodEnd,
    required this.onSubscribe,
    required this.onDone,
  });

  final String reason;
  final String? periodEnd;
  final VoidCallback onSubscribe;
  final VoidCallback onDone;

  String? get _resetLabel {
    final parsed = periodEnd == null ? null : DateTime.tryParse(periodEnd!);
    if (parsed == null) return null;
    const months = <String>['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
    return '${months[parsed.month - 1]} ${parsed.day}, ${parsed.year}';
  }

  @override
  Widget build(BuildContext context) {
    final reset = _resetLabel;
    return Dialog(
      backgroundColor: AppColors.pureWhite,
      elevation: 0,
      insetPadding: const EdgeInsets.symmetric(horizontal: 28),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(AppRadius.xl),
      ),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(24, 26, 24, 20),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: <Widget>[
            Center(
              child: Container(
                width: 56,
                height: 56,
                decoration: BoxDecoration(
                  gradient: const LinearGradient(
                    begin: Alignment.topLeft,
                    end: Alignment.bottomRight,
                    colors: <Color>[AppColors.primary, AppColors.primaryMid],
                  ),
                  borderRadius: BorderRadius.circular(18),
                ),
                child: const PwonyIcon(PwonyIconKind.resume, size: 24, color: Colors.white),
              ),
            ),
            const SizedBox(height: 16),
            const Text(
              'Tutoring time ended',
              textAlign: TextAlign.center,
              style: TextStyle(
                color: AppColors.pureBlack,
                fontSize: 18,
                fontWeight: FontWeight.w700,
              ),
            ),
            const SizedBox(height: 6),
            Text(
              reset != null
                  ? 'Your membership allowance resets on $reset. Buy more time to continue now.'
                  : 'Buy more tutoring time to continue. Your board and lesson history are saved.',
              textAlign: TextAlign.center,
              style: const TextStyle(
                color: AppColors.mediumGraphite,
                fontSize: 13,
                height: 1.45,
              ),
            ),
            const SizedBox(height: 20),
            SizedBox(
              height: 44,
              child: FilledButton(
                onPressed: onSubscribe,
                child: const Text('Get more time'),
              ),
            ),
            const SizedBox(height: 8),
            TextButton(
              onPressed: onDone,
              child: const Text('End session'),
            ),
          ],
        ),
      ),
    );
  }
}
