import 'dart:async';
import 'dart:ui';

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import 'package:in_app_purchase/in_app_purchase.dart';
import 'package:url_launcher/url_launcher.dart';

import '../../core/config.dart';
import '../../core/theme.dart';
import '../../core/storage.dart';
import '../../core/widgets/clasrum_icons.dart';
import 'store_billing.dart';
import 'subscription_service.dart';

const Color _kPricingAccent = Color(0xFFFF2D2D);

/// Frosted-glass tutoring billing drawer.
///
/// Layout follows the reference paywall: centered title, one frosted plan card
/// with an animated segmented control, a hero multiplier, a benefits list, and
/// a pinned frosted footer with two billing-cycle cards, renewal notice, pill
/// CTA and legal links.
///
/// Every number and tab comes from the backend catalog/wallet; nothing is
/// hardcoded and a purchase is only considered complete after the provider
/// webhook credits the wallet.
Future<void> showSubscriptionBottomSheet(
  BuildContext context, {
  required AppConfig config,
  required AppStorage storage,
}) {
  return showGeneralDialog<void>(
    context: context,
    barrierDismissible: true,
    barrierLabel: 'Tutoring billing',
    barrierColor: Colors.black.withValues(alpha: 0.25),
    transitionDuration: const Duration(milliseconds: 320),
    pageBuilder: (dialogContext, _, __) => Stack(
      children: <Widget>[
        Positioned.fill(
          child: BackdropFilter(
            filter: ImageFilter.blur(sigmaX: 6, sigmaY: 6),
            child: GestureDetector(
              behavior: HitTestBehavior.opaque,
              onTap: () => Navigator.of(dialogContext).maybePop(),
              child: const ColoredBox(color: Colors.transparent),
            ),
          ),
        ),
        Align(
          alignment: Alignment.bottomCenter,
          child: SubscriptionSheet(config: config, storage: storage),
        ),
      ],
    ),
    transitionBuilder: (context, animation, _, child) {
      final curved = CurvedAnimation(
        parent: animation,
        curve: Curves.easeOutCubic,
        reverseCurve: Curves.easeInCubic,
      );
      return FadeTransition(
        opacity: curved,
        child: SlideTransition(
          position: Tween<Offset>(
            begin: const Offset(0, 0.12),
            end: Offset.zero,
          ).animate(curved),
          child: child,
        ),
      );
    },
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
      backgroundColor: const Color(0xFF1B1D22),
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
    this.checkoutLauncher,
  });

  final AppConfig config;
  final AppStorage storage;
  final http.Client? httpClient;
  final bool showCloseButton;
  final StoreBilling? storeBilling;
  final Future<bool> Function(Uri uri)? checkoutLauncher;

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

  int _tab = 1;
  int _cycle = 0;
  bool _tabInitialised = false;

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
    _store = widget.storeBilling ??
        (kGooglePlayBillingEnabled
            ? GooglePlayBilling()
            : DisabledStoreBilling());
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
        if (!_tabInitialised) {
          _tabInitialised = true;
          final current = overview.subscription?.planCode;
          final index = _tabs(overview)
              .indexWhere((product) => product.code == current);
          if (index >= 0) {
            _tab = index;
          } else {
            final popular = _tabs(overview)
                .indexWhere((product) => product.code == 'pro');
            _tab = popular >= 0 ? popular : 0;
          }
          _tab = _tab.clamp(0, _tabs(overview).length - 1);
        }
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

  List<TutoringProduct> _tabs(BillingOverview overview) {
    // One tab per subscription tier (prefer monthly), then single-hour pack.
    final byTier = <String, TutoringProduct>{};
    for (final p in overview.memberships) {
      final tier = _subscriptionTier(p.code);
      final existing = byTier[tier];
      if (existing == null || (p.isMonthly && !existing.isMonthly)) {
        byTier[tier] = p;
      }
    }
    // Preserve backend sort order by first appearance.
    final seen = <String>{};
    final tabs = <TutoringProduct>[];
    for (final p in overview.memberships) {
      final tier = _subscriptionTier(p.code);
      if (seen.add(tier)) {
        final chosen = byTier[tier];
        if (chosen != null) tabs.add(chosen);
      }
    }
    final hourly = overview.creditPacks
        .where((product) => product.code == 'hour_single')
        .toList(growable: false);
    if (hourly.isNotEmpty) tabs.add(hourly.first);
    return tabs;
  }

  List<TutoringProduct> get _tabProducts =>
      _overview == null ? const <TutoringProduct>[] : _tabs(_overview!);

  TutoringProduct? get _selectedTab {
    final tabs = _tabProducts;
    if (tabs.isEmpty) return null;
    return tabs[_tab.clamp(0, tabs.length - 1)];
  }

  String _subscriptionTier(String code) {
    if (code.endsWith('_yearly')) return code.substring(0, code.length - 7);
    if (code.endsWith('_monthly')) return code.substring(0, code.length - 8);
    return code;
  }

  /// The two footer choices.
  ///
  /// For subscriptions: monthly and yearly options for the same tier (from
  /// backend catalog). For credit packs: selected pack + best alternative.
  (TutoringProduct?, TutoringProduct?) get _cycleOptions {
    final overview = _overview;
    final selected = _selectedTab;
    if (overview == null || selected == null) return (null, null);
    if (selected.kind == 'subscription') {
      final tier = _subscriptionTier(selected.code);
      final sameTier = overview.memberships
          .where((p) => _subscriptionTier(p.code) == tier)
          .toList(growable: false);
      TutoringProduct? monthly;
      TutoringProduct? yearly;
      for (final p in sameTier) {
        if (p.isYearly) {
          yearly = p;
        } else if (p.isMonthly || p.billingInterval == null) {
          monthly = p;
        }
      }
      // Fallback: if we couldn't classify, keep selected as monthly.
      monthly ??= selected;
      if (yearly != null) return (monthly, yearly);
      // No yearly option from backend: keep a single monthly choice.
      return (monthly, null);
    }
    final other = overview.creditPacks
        .where((product) => product.code != selected.code)
        .toList(growable: false);
    return (selected, other.isEmpty ? null : other.first);
  }

  TutoringProduct? get _ctaProduct {
    final (first, second) = _cycleOptions;
    return _cycle == 0 ? first : (second ?? first);
  }

  String? _yearlySavingsLabel(TutoringProduct monthly, TutoringProduct yearly) {
    // Only show savings when both prices are real backend catalog prices in
    // the same currency and yearly is cheaper than 12x monthly.
    if (monthly.currency != yearly.currency) return null;
    final yearlyTotal = yearly.priceMinor;
    final monthlyYear = monthly.priceMinor * 12;
    if (yearlyTotal <= 0 || monthlyYear <= 0 || yearlyTotal >= monthlyYear) return null;
    final pct = (((monthlyYear - yearlyTotal) * 100) / monthlyYear).round();
    if (pct <= 0) return null;
    return 'Save $pct%';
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
        final opened = await _storeLaunch(uri);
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

  Future<bool> _storeLaunch(Uri uri) {
    // Injected in tests so the sheet never needs the url_launcher channel.
    final launcher = widget.checkoutLauncher;
    if (launcher != null) return launcher(uri);
    return launchUrl(uri, mode: LaunchMode.externalApplication);
  }

  Future<void> _buyFromStore(CheckoutIntent intent) async {
    if (!_isAndroid) {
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
    await _store.buy(products.first, consumable: _pendingStoreConsumable);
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
        // The webhook may still be in flight; keep polling.
      }
    }
  }

  // ---------------------------------------------------------------- helpers --
  static String _compactNumber(double value) {
    if ((value - value.roundToDouble()).abs() < 0.05) {
      return value.round().toString();
    }
    return value.toStringAsFixed(1);
  }

  // -------------------------------------------------------------- glass look --
  static ImageFilter get _glassFilter {
    const saturation = 1.8;
    const lumR = 0.2126, lumG = 0.7152, lumB = 0.0722;
    const sr = (1 - saturation) * lumR;
    const sg = (1 - saturation) * lumG;
    const sb = (1 - saturation) * lumB;
    final matrix = <double>[
      sr + saturation, sg, sb, 0, 0,
      sr, sg + saturation, sb, 0, 0,
      sr, sg, sb + saturation, 0, 0,
      0, 0, 0, 1, 0,
    ];
    return ImageFilter.compose(
      outer: ColorFilter.matrix(matrix),
      inner: ImageFilter.blur(sigmaX: 28, sigmaY: 28, tileMode: TileMode.decal),
    );
  }

  @override
  Widget build(BuildContext context) {
    final size = MediaQuery.sizeOf(context);
    final bottomInset = MediaQuery.viewInsetsOf(context).bottom;
    final height = (size.height * 0.92).clamp(420.0, size.height);
    return AnimatedPadding(
      duration: const Duration(milliseconds: 220),
      padding: EdgeInsets.only(bottom: bottomInset),
      child: SizedBox(
        height: height,
        width: double.infinity,
        child: ClipRRect(
          borderRadius: const BorderRadius.vertical(top: Radius.circular(24)),
          child: BackdropFilter(
            filter: _glassFilter,
            child: Container(
              decoration: BoxDecoration(
                color: Colors.white.withValues(alpha: 0.82),
                border: Border(
                  top: BorderSide(
                    color: Colors.white.withValues(alpha: 0.9),
                    width: 1,
                  ),
                ),
              ),
              child: SafeArea(
                top: false,
                child: _loading
                    ? const Center(child: CircularProgressIndicator())
                    : _overview == null
                        ? _errorState()
                        : _content(_overview!),
              ),
            ),
          ),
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
                icon: const Icon(Icons.close_rounded, color: Color(0xFF636366)),
              ),
            ),
          const ClasrumIcon(ClasrumIconKind.info, size: 32, color: Color(0xFF111111)),
          const SizedBox(height: 14),
          Text(
            _error ?? 'Could not load billing.',
            textAlign: TextAlign.center,
            style: const TextStyle(color: Color(0xFF636366), fontSize: 14),
          ),
          const SizedBox(height: 18),
          SizedBox(
            width: double.infinity,
            child: _PillButton(
              label: 'Try again',
              onPressed: () {
                setState(() => _loading = true);
                _load();
              },
            ),
          ),
        ],
      ),
    );
  }

  Widget _content(BillingOverview overview) {
    final selected = _selectedTab;
    final (first, second) = _cycleOptions;
    final cta = _ctaProduct;
    return Column(
      children: <Widget>[
        _header(overview),
        if (_notice != null || _error != null)
          Padding(
            padding: const EdgeInsets.fromLTRB(20, 0, 20, 8),
            child: _Banner(
              message: _error ?? _notice!,
              isError: _error != null,
            ),
          ),
        Expanded(
          child: SingleChildScrollView(
            padding: const EdgeInsets.fromLTRB(20, 8, 20, 18),
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: <Widget>[
                _planCard(overview, selected),
                if (overview.subscription != null) ...<Widget>[
                  const SizedBox(height: 10),
                  _membershipRow(overview, overview.subscription!),
                ],
              ],
            ),
          ),
        ),
        _footer(
          overview: overview,
          first: first,
          second: second,
          cta: cta,
        ),
      ],
    );
  }

  // ------------------------------------------------------------------ header --
  Widget _header(BillingOverview overview) {
    final wallet = overview.wallet;
    return Padding(
      padding: const EdgeInsets.fromLTRB(20, 16, 20, 10),
      child: Column(
        children: <Widget>[
          SizedBox(
            height: 30,
            child: Stack(
              alignment: Alignment.center,
              children: <Widget>[
                const Text(
                  'The Ultimate AI Subscription',
                  textAlign: TextAlign.center,
                  style: TextStyle(
                    color: Color(0xFF111111),
                    fontSize: 20,
                    fontWeight: FontWeight.w800,
                    letterSpacing: -0.4,
                  ),
                ),
                if (widget.showCloseButton)
                  Align(
                    alignment: Alignment.centerRight,
                    child: IconButton(
                      tooltip: 'Close',
                      padding: EdgeInsets.zero,
                      constraints: const BoxConstraints(minWidth: 30, minHeight: 30),
                      onPressed: () => Navigator.of(context).maybePop(),
                      icon: const Icon(Icons.close_rounded, size: 19, color: Color(0xFF636366)),
                    ),
                  ),
              ],
            ),
          ),
          const SizedBox(height: 4),
          Text(
            'Available now: ${formatTime(wallet.totalSeconds)}  ·  '
            'plan ${formatTime(wallet.subscriptionSeconds)}  ·  '
            'prepaid ${formatTime(wallet.prepaidSeconds)}',
            textAlign: TextAlign.center,
            style: const TextStyle(color: Color(0xFF8E8E93), fontSize: 11.5),
          ),
          if (wallet.totalSeconds <= 600) ...<Widget>[
            const SizedBox(height: 7),
            Row(
              mainAxisAlignment: MainAxisAlignment.center,
              children: <Widget>[
                Container(
                  padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 2),
                  decoration: BoxDecoration(
                    color: const Color(0xFF111111),
                    borderRadius: BorderRadius.circular(999),
                  ),
                  child: const Text(
                    'LOW TIME',
                    style: TextStyle(
                      color: Colors.white,
                      fontSize: 8.5,
                      fontWeight: FontWeight.w700,
                      letterSpacing: 0.6,
                    ),
                  ),
                ),
                const SizedBox(width: 7),
                const Text(
                  'top up to keep learning',
                  style: TextStyle(color: Color(0xFF636366), fontSize: 11),
                ),
              ],
            ),
          ],
        ],
      ),
    );
  }

  // --------------------------------------------------------------- plan card --
  Widget _planCard(BillingOverview overview, TutoringProduct? selected) {
    final tabs = _tabs(overview);
    if (selected == null || tabs.isEmpty) {
      return const SizedBox.shrink();
    }
    final previous = _tab > 0 ? tabs[_tab - 1] : null;
    final baseMinutes = overview.memberships.isEmpty
        ? selected.minutes
        : overview.memberships.first.minutes;
    final multiplier = baseMinutes <= 0 ? 1.0 : selected.minutes / baseMinutes;
    final isPopular = selected.code == 'pro';
    final benefits = _benefitsFor(selected);

    return Container(
      padding: const EdgeInsets.fromLTRB(16, 14, 16, 18),
      decoration: BoxDecoration(
        color: Colors.white.withValues(alpha: 0.65),
        borderRadius: BorderRadius.circular(24),
        border: Border.all(color: Colors.black.withValues(alpha: 0.06)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          _Segmented(
            labels: tabs.map((product) => product.name).toList(growable: false),
            selectedIndex: _tab,
            onChanged: (index) {
              setState(() {
                _tab = index;
                _cycle = 0;
              });
            },
          ),
          const SizedBox(height: 14),
          Row(
            crossAxisAlignment: CrossAxisAlignment.center,
            children: <Widget>[
              Expanded(
                child: Text(
                  previous == null
                      ? 'Live one-to-one tutoring, and:'
                      : 'Everything in ${previous.name}, and:',
                  style: const TextStyle(color: Color(0xFF636366), fontSize: 12.5),
                ),
              ),
              if (isPopular) const _Badge(label: 'Most popular'),
            ],
          ),
          const SizedBox(height: 12),
          Text(
            selected.kind == 'subscription'
                ? (multiplier <= 1.01 ? '1x' : '${_compactNumber(multiplier)}x')
                : '${selected.minutes} min',
            style: const TextStyle(
              color: Color(0xFF111111),
              fontSize: 30,
              fontWeight: FontWeight.w800,
              letterSpacing: -0.8,
              height: 1.0,
            ),
          ),
          const SizedBox(height: 3),
          Text(
            selected.kind == 'subscription'
                ? (multiplier <= 1.01
                    ? 'the foundation of every MingBai plan'
                    : 'more tutoring time compared to ${overview.memberships.first.name}')
                : 'of live tutoring, ready when you are',
            style: const TextStyle(color: Color(0xFF636366), fontSize: 14),
          ),
          const SizedBox(height: 18),
          const Text(
            'AI Benefits',
            style: TextStyle(color: Color(0xFF8E8E93), fontSize: 11.5, fontWeight: FontWeight.w500),
          ),
          const SizedBox(height: 7),
          Divider(height: 1, thickness: 1, color: Colors.black.withValues(alpha: 0.08)),
          const SizedBox(height: 12),
          for (final benefit in benefits) ...<Widget>[
            _BenefitRow(benefit: benefit),
            const SizedBox(height: 14),
          ],
        ],
      ),
    );
  }

  List<_Benefit> _benefitsFor(TutoringProduct product) {
    final time = product.kind == 'subscription'
        ? (_isUnlimitedPlan(product) ? 'No tutoring time limit (monthly plan)' : '${product.minutes} tutoring minutes every month')
        : '${product.minutes} minutes of live tutoring';
    return <_Benefit>[
      _Benefit(Icons.timer_outlined, time),
      const _Benefit(Icons.smart_toy_outlined, 'Live AI voice tutor (realtime)'),
      const _Benefit(Icons.auto_awesome_outlined, 'Infinite native blackboard'),
      const _Benefit(Icons.bolt_outlined, 'Faster board writing & SVG illustrations'),
      const _Benefit(
        Icons.image_outlined,
        'Stunning AI diagrams & images',
        info: 'DRAW asks Qwen 3.7 Flash for one educational SVG, '
            'validates and sanitizes it, then places it on the board.',
      ),
      const _Benefit(
        Icons.cloud_outlined,
        'Saved notes, flashcards & quizzes',
        info: 'Lessons keep their transcripts, board history and generated '
            'notes so you can revisit or continue later.',
      ),
    ];
  }

  Widget _membershipRow(BillingOverview overview, MembershipSnapshot membership) {
    final renews = membership.currentPeriodEnd;
    final matching = overview.memberships
        .where((product) => product.code == membership.planCode)
        .toList(growable: false);
    final planName = matching.isEmpty ? membership.planCode : matching.first.name;
    return Container(
      padding: const EdgeInsets.fromLTRB(14, 8, 6, 8),
      decoration: BoxDecoration(
        color: Colors.white.withValues(alpha: 0.55),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: Colors.black.withValues(alpha: 0.06)),
      ),
      child: Row(
        children: <Widget>[
          const Icon(Icons.verified_outlined, size: 16, color: Color(0xFF111111)),
          const SizedBox(width: 8),
          Expanded(
            child: Text(
              '$planName membership · ${membership.status}'
              '${renews != null ? ' · renews ${renews.substring(0, 10)}' : ''}',
              maxLines: 2,
              overflow: TextOverflow.ellipsis,
              style: const TextStyle(color: Color(0xFF636366), fontSize: 11),
            ),
          ),
          TextButton(
            onPressed: _busy ? null : _cancelMembership,
            style: TextButton.styleFrom(
              minimumSize: const Size(0, 28),
              padding: const EdgeInsets.symmetric(horizontal: 8),
              tapTargetSize: MaterialTapTargetSize.shrinkWrap,
            ),
            child: Text(
              membership.provider == 'bachs' ? 'Cancel' : 'Manage',
              style: const TextStyle(fontSize: 11, color: AppColors.primary),
            ),
          ),
        ],
      ),
    );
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
      if (mounted) {
        setState(() => _notice = 'Membership cancels at the period end.');
      }
    } on SubscriptionServiceException catch (error) {
      if (mounted) setState(() => _error = error.message);
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  // ------------------------------------------------------------------ footer --
  Widget _footer({
    required BillingOverview overview,
    required TutoringProduct? first,
    required TutoringProduct? second,
    required TutoringProduct? cta,
  }) {
    final options = <TutoringProduct>[if (first != null) first, if (second != null) second];
    final isSubscription = cta?.kind == 'subscription';
    final monthly = (first != null && !first.isYearly) ? first : null;
    final yearly = (second != null && second.isYearly) ? second : null;
    final savings = (monthly != null && yearly != null) ? _yearlySavingsLabel(monthly, yearly) : null;

    String subtitleFor(TutoringProduct product) {
      if (product.kind != 'subscription') return 'one-time';
      return product.isYearly ? 'yearly' : 'monthly';
    }

    String secondaryFor(TutoringProduct product) {
      if (product.kind != 'subscription') {
        return '${formatMoney(_perHour(product), product.currency)}/hour';
      }
      if (product.isYearly) {
        final perMonth = (product.priceMinor / 12).round();
        final label = '${formatMoney(perMonth, product.currency)}/month';
        if (savings != null) return '$label · $savings';
        return '$label · billed yearly';
      }
      return _isUnlimitedPlan(product) ? 'No time limit each month' : '${product.minutes} min each month';
    }

    String renewalLine(TutoringProduct product) {
      if (product.kind != 'subscription') {
        return 'One-time purchase · ${formatTime(product.minutes * 60)} added to your wallet';
      }
      if (product.isYearly) {
        return 'Renews at ${formatMoney(product.priceMinor, product.currency)} a year, cancel anytime';
      }
      return 'Renews at ${formatMoney(product.priceMinor, product.currency)} a month, cancel anytime';
    }

    return ClipRect(
      child: BackdropFilter(
        filter: ImageFilter.blur(sigmaX: 20, sigmaY: 20, tileMode: TileMode.decal),
        child: Container(
          padding: const EdgeInsets.fromLTRB(20, 12, 20, 10),
          decoration: BoxDecoration(
            color: Colors.white.withValues(alpha: 0.75),
            border: Border(
              top: BorderSide(color: Colors.black.withValues(alpha: 0.06)),
            ),
          ),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: <Widget>[
              if (isSubscription)
                Padding(
                  padding: const EdgeInsets.only(bottom: 8),
                  child: Text(
                    'Billing cycle',
                    style: TextStyle(
                      color: const Color(0xFF111111).withValues(alpha: 0.72),
                      fontSize: 11,
                      fontWeight: FontWeight.w600,
                      letterSpacing: 0.2,
                    ),
                  ),
                ),
              if (options.isNotEmpty)
                Row(
                  children: <Widget>[
                    for (var index = 0; index < options.length; index++) ...<Widget>[
                      if (index > 0) const SizedBox(width: 12),
                      Expanded(
                        child: _CycleCard(
                          product: options[index],
                          selected: _cycle == index,
                          subtitle: subtitleFor(options[index]),
                          secondary: secondaryFor(options[index]),
                          badge: (options[index].isYearly && savings != null) ? savings : null,
                          onTap: () => setState(() => _cycle = index),
                        ),
                      ),
                    ],
                  ],
                ),
              const SizedBox(height: 10),
              Text(
                cta == null ? '' : renewalLine(cta),
                textAlign: TextAlign.center,
                style: const TextStyle(color: Color(0xFF636366), fontSize: 11),
              ),
              const SizedBox(height: 10),
              _PillButton(
                label: cta == null
                    ? 'No package available'
                    : cta.kind == 'subscription'
                        ? 'Start ${cta.name} ${cta.isYearly ? 'yearly' : 'monthly'}'
                        : (_isUnlimitedPlan(cta) ? 'Get ${cta.name} plan' : 'Get ${cta.minutes} tutoring minutes'),
                loading: _busy,
                onPressed: cta == null || _busy ? null : () => _purchase(cta),
              ),
              if (_isAndroid && kGooglePlayBillingEnabled)
                TextButton(
                  onPressed: _busy ? null : _restorePurchases,
                  style: TextButton.styleFrom(
                    minimumSize: const Size(0, 28),
                    padding: EdgeInsets.zero,
                    tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                  ),
                  child: const Text(
                    'Restore purchases',
                    style: TextStyle(fontSize: 11, color: Color(0xFF636366)),
                  ),
                ),
              const SizedBox(height: 4),
              _LegalLine(onOpen: _showLegal),
            ],
          ),
        ),
      ),
    );
  }

  
bool _isUnlimitedPlan(TutoringProduct product) =>
    product.kind == 'subscription' && product.minutes >= 600000;

int _perHour(TutoringProduct product) {
    if (product.minutes <= 0) return product.priceMinor;
    return (product.priceMinor * 60) ~/ product.minutes;
  }

  void _showLegal(String title, String body) {
    showDialog<void>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        backgroundColor: Colors.white,
        title: Text(title, style: const TextStyle(fontSize: 16, fontWeight: FontWeight.w700)),
        content: Text(body, style: const TextStyle(fontSize: 13, height: 1.45)),
        actions: <Widget>[
          TextButton(
            onPressed: () => Navigator.of(dialogContext).pop(),
            child: const Text('Close'),
          ),
        ],
      ),
    );
  }
}

// ---------------------------------------------------------------------------
// Formatting helpers (shared by the sheet and its glass pieces)
// ---------------------------------------------------------------------------

String formatMoney(int minor, String currency) {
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

String formatTime(int seconds) {
  final total = seconds < 0 ? 0 : seconds;
  final hours = total ~/ 3600;
  final minutes = (total % 3600) ~/ 60;
  if (hours > 0) return '${hours}h ${minutes}m';
  if (minutes > 0) return '${minutes}m';
  return '${total}s';
}

// ---------------------------------------------------------------------------
// Reusable glass pieces
// ---------------------------------------------------------------------------

class _Segmented extends StatelessWidget {
  const _Segmented({
    required this.labels,
    required this.selectedIndex,
    required this.onChanged,
  });

  final List<String> labels;
  final int selectedIndex;
  final ValueChanged<int> onChanged;

  @override
  Widget build(BuildContext context) {
    if (labels.isEmpty) return const SizedBox.shrink();
    final count = labels.length;
    final index = selectedIndex.clamp(0, count - 1);
    return Container(
      height: 38,
      padding: const EdgeInsets.all(3),
      decoration: BoxDecoration(
        color: const Color(0x1F787880),
        borderRadius: BorderRadius.circular(999),
      ),
      child: Stack(
        children: <Widget>[
          AnimatedAlign(
            duration: const Duration(milliseconds: 260),
            curve: Curves.easeOutCubic,
            alignment: count == 1
                ? Alignment.center
                : Alignment(-1 + (2 * index) / (count - 1), 0),
            child: FractionallySizedBox(
              widthFactor: 1 / count,
              heightFactor: 1,
              child: Container(
                decoration: BoxDecoration(
                  color: Colors.white,
                  borderRadius: BorderRadius.circular(999),
                  boxShadow: const <BoxShadow>[
                    BoxShadow(
                      color: Color(0x14000000),
                      blurRadius: 8,
                      offset: Offset(0, 2),
                    ),
                  ],
                ),
              ),
            ),
          ),
          Row(
            children: <Widget>[
              for (var i = 0; i < count; i++)
                Expanded(
                  child: GestureDetector(
                    behavior: HitTestBehavior.opaque,
                    onTap: () => onChanged(i),
                    child: Center(
                      child: FittedBox(
                        fit: BoxFit.scaleDown,
                        child: AnimatedDefaultTextStyle(
                          duration: const Duration(milliseconds: 200),
                          style: TextStyle(
                            color: i == index
                                ? const Color(0xFF111111)
                                : const Color(0xFF636366),
                            fontSize: 11.5,
                            fontWeight:
                                i == index ? FontWeight.w600 : FontWeight.w500,
                          ),
                          child: Text(labels[i]),
                        ),
                      ),
                    ),
                  ),
                ),
            ],
          ),
        ],
      ),
    );
  }
}

class _Badge extends StatelessWidget {
  const _Badge({required this.label});

  final String label;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 9, vertical: 4),
      decoration: BoxDecoration(
        color: _kPricingAccent.withValues(alpha: 0.10),
        borderRadius: BorderRadius.circular(999),
      ),
      child: Text(
        label,
        style: const TextStyle(
          color: _kPricingAccent,
          fontSize: 10.5,
          fontWeight: FontWeight.w700,
        ),
      ),
    );
  }
}

class _Benefit {
  const _Benefit(this.icon, this.label, {this.info});
  final IconData icon;
  final String label;
  final String? info;
}

class _BenefitRow extends StatelessWidget {
  const _BenefitRow({required this.benefit});

  final _Benefit benefit;

  @override
  Widget build(BuildContext context) {
    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: <Widget>[
        Icon(benefit.icon, size: 18, color: const Color(0xFF111111)),
        const SizedBox(width: 11),
        Expanded(
          child: Text.rich(
            TextSpan(
              children: <InlineSpan>[
                TextSpan(
                  text: benefit.label,
                  style: const TextStyle(
                    color: Color(0xFF111111),
                    fontSize: 13,
                    height: 1.35,
                  ),
                ),
                if (benefit.info != null)
                  WidgetSpan(
                    alignment: PlaceholderAlignment.middle,
                    child: GestureDetector(
                      onTap: () => _showInfo(context),
                      child: const Padding(
                        padding: EdgeInsets.only(left: 4),
                        child: Icon(
                          Icons.info_outline,
                          size: 13,
                          color: Color(0xFF8E8E93),
                        ),
                      ),
                    ),
                  ),
              ],
            ),
          ),
        ),
      ],
    );
  }

  void _showInfo(BuildContext context) {
    showDialog<void>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        backgroundColor: Colors.white,
        content: Text(
          benefit.info!,
          style: const TextStyle(fontSize: 13, height: 1.45),
        ),
        actions: <Widget>[
          TextButton(
            onPressed: () => Navigator.of(dialogContext).pop(),
            child: const Text('Got it'),
          ),
        ],
      ),
    );
  }
}

class _CycleCard extends StatelessWidget {
  const _CycleCard({
    required this.product,
    required this.selected,
    required this.subtitle,
    required this.secondary,
    required this.onTap,
    this.badge,
  });

  final TutoringProduct product;
  final bool selected;
  final String subtitle;
  final String secondary;
  final VoidCallback onTap;
  final String? badge;

  @override
  Widget build(BuildContext context) {
    return GestureDetector(
      onTap: onTap,
      child: AnimatedContainer(
        duration: const Duration(milliseconds: 200),
        curve: Curves.easeOut,
        padding: const EdgeInsets.fromLTRB(12, 10, 12, 10),
        decoration: BoxDecoration(
          color: selected
              ? _kPricingAccent.withValues(alpha: 0.05)
              : Colors.white.withValues(alpha: 0.6),
          borderRadius: BorderRadius.circular(16),
          border: Border.all(
            color: selected
                ? _kPricingAccent
                : Colors.black.withValues(alpha: 0.10),
            width: selected ? 2 : 1,
          ),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            Row(
              children: <Widget>[
                Expanded(
                  child: FittedBox(
                    fit: BoxFit.scaleDown,
                    alignment: Alignment.centerLeft,
                    child: Text(
                      formatMoney(product.priceMinor, product.currency),
                      style: const TextStyle(
                        color: Color(0xFF111111),
                        fontSize: 16,
                        fontWeight: FontWeight.w800,
                        letterSpacing: -0.3,
                      ),
                    ),
                  ),
                ),
                if (badge != null) ...<Widget>[
                  const SizedBox(width: 6),
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 7, vertical: 3),
                    decoration: BoxDecoration(
                      color: _kPricingAccent.withValues(alpha: 0.10),
                      borderRadius: BorderRadius.circular(999),
                    ),
                    child: Text(
                      badge!,
                      style: const TextStyle(
                        color: _kPricingAccent,
                        fontSize: 9,
                        fontWeight: FontWeight.w700,
                      ),
                    ),
                  ),
                ],
              ],
            ),
            const SizedBox(height: 2),
            Text(
              subtitle,
              style: const TextStyle(color: Color(0xFF636366), fontSize: 11),
            ),
            const SizedBox(height: 3),
            Text(
              secondary,
              maxLines: 2,
              overflow: TextOverflow.ellipsis,
              style: TextStyle(
                color: selected ? _kPricingAccent : const Color(0xFF8E8E93),
                fontSize: 10,
                fontWeight: selected ? FontWeight.w600 : FontWeight.w400,
                height: 1.25,
              ),
            ),
          ],
        ),
      ),
    );
  }
}

class _PillButton extends StatelessWidget {
  const _PillButton({
    required this.label,
    required this.onPressed,
    this.loading = false,
  });

  final String label;
  final VoidCallback? onPressed;
  final bool loading;

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      width: double.infinity,
      height: 52,
      child: FilledButton(
        onPressed: loading ? null : onPressed,
        style: FilledButton.styleFrom(
          backgroundColor: const Color(0xFF111111),
          foregroundColor: Colors.white,
          disabledBackgroundColor: const Color(0xFF111111).withValues(alpha: 0.45),
          disabledForegroundColor: Colors.white,
          elevation: 0,
          shape: const StadiumBorder(),
        ),
        child: loading
            ? const SizedBox(
                width: 18,
                height: 18,
                child: CircularProgressIndicator(
                  strokeWidth: 2.2,
                  color: Colors.white,
                ),
              )
            : FittedBox(
                fit: BoxFit.scaleDown,
                child: Text(
                  label,
                  style: const TextStyle(fontSize: 14.5, fontWeight: FontWeight.w700),
                ),
              ),
      ),
    );
  }
}

class _LegalLine extends StatelessWidget {
  const _LegalLine({required this.onOpen});

  final void Function(String title, String body) onOpen;

  static const List<(String, String)> _links = <(String, String)>[
    (
      'Subscription Terms',
      'Memberships renew automatically each billing period until cancelled. '
          'Unused membership allowance does not roll over. Prepaid and top-up '
          'credits stay in your wallet after a membership ends, and top-up '
          'credits expire 90 days after purchase unless a refund or dispute is open.'
    ),
    (
      'Consumer Terms of Service',
      'Tutoring time is consumed in seconds while a live Grok tutoring session is '
          'active. You can pause a session; paused and disconnected time is not billed. '
          'Purchases are final once time is credited, except where required by law.'
    ),
    (
      'Privacy Policy',
      'Payment details are handled by the payment provider. MingBai stores your '
          'tutoring balance, ledger entries, lesson transcripts and provider usage '
          'for billing, support and cost reconciliation.'
    ),
    (
      'Cookie Policy',
      'The app uses local storage for your session token and preferences. The web '
          'build may use a service worker cache; no advertising cookies are set by '
          'the billing screen.'
    ),
    (
      'Cancel anytime',
      'Cancel a membership from the billing sheet or the provider portal. Access '
          'and the current allowance continue until the paid period ends; prepaid '
          'credits are unaffected.'
    ),
  ];

  @override
  Widget build(BuildContext context) {
    return Wrap(
      alignment: WrapAlignment.center,
      crossAxisAlignment: WrapCrossAlignment.center,
      spacing: 2,
      runSpacing: 0,
      children: <Widget>[
        const Text(
          'By continuing you agree to ',
          style: TextStyle(color: Color(0xFF8E8E93), fontSize: 10),
        ),
        for (final link in _links) ...<Widget>[
          GestureDetector(
            onTap: () => onOpen(link.$1, link.$2),
            child: Text(
              link.$1,
              style: const TextStyle(
                color: Color(0xFF636366),
                fontSize: 10,
                decoration: TextDecoration.underline,
              ),
            ),
          ),
          const Text(
            ' · ',
            style: TextStyle(color: Color(0xFF8E8E93), fontSize: 10),
          ),
        ],
      ],
    );
  }
}

class _Banner extends StatelessWidget {
  const _Banner({required this.message, this.isError = false});

  final String message;
  final bool isError;

  @override
  Widget build(BuildContext context) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 9),
      decoration: BoxDecoration(
        color: isError ? const Color(0xFFFFF1F1) : const Color(0xFFF4F6F9),
        borderRadius: BorderRadius.circular(12),
        border: Border.all(
          color: isError ? const Color(0xFFFFC9C9) : Colors.black.withValues(alpha: 0.06),
        ),
      ),
      child: Text(
        message,
        style: const TextStyle(color: Color(0xFF111111), fontSize: 11.5, height: 1.4),
      ),
    );
  }
}

// ---------------------------------------------------------------------------
// Time-ended dialog (public API preserved)
// ---------------------------------------------------------------------------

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
    barrierColor: Colors.black.withValues(alpha: 0.25),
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
    final isConcurrent = reason == 'concurrent_session' || reason == 'active_session_exists';
    final title = isConcurrent ? 'Session already active' : 'Tutoring time ended';
    final body = isConcurrent
        ? 'Your previous lesson session is still closing. Please wait a moment and try again.'
        : (reset != null
            ? 'Your membership allowance resets on $reset. Buy more time to continue now.'
            : 'Buy more tutoring time to continue. Your board and lesson history are saved.');
    final primary = isConcurrent ? 'Try again' : 'Get more time';
    final secondary = isConcurrent ? 'Close' : 'End session';
    final icon = isConcurrent ? Icons.sync_problem_outlined : Icons.timer_outlined;
    return Dialog(
      backgroundColor: Colors.white.withValues(alpha: 0.92),
      elevation: 0,
      insetPadding: const EdgeInsets.symmetric(horizontal: 28),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(24)),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(22, 24, 22, 16),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: <Widget>[
            Center(
              child: Container(
                width: 52,
                height: 52,
                decoration: BoxDecoration(
                  color: const Color(0xFF111111),
                  borderRadius: BorderRadius.circular(16),
                ),
                child: Icon(icon, color: Colors.white, size: 24),
              ),
            ),
            const SizedBox(height: 14),
            Text(
              title,
              textAlign: TextAlign.center,
              style: const TextStyle(
                color: Color(0xFF111111),
                fontSize: 18,
                fontWeight: FontWeight.w800,
              ),
            ),
            const SizedBox(height: 6),
            Text(
              body,
              textAlign: TextAlign.center,
              style: const TextStyle(
                color: Color(0xFF636366),
                fontSize: 13,
                height: 1.45,
              ),
            ),
            const SizedBox(height: 18),
            SizedBox(
              height: 48,
              child: FilledButton(
                onPressed: onSubscribe,
                style: FilledButton.styleFrom(
                  backgroundColor: const Color(0xFF111111),
                  foregroundColor: Colors.white,
                  shape: const StadiumBorder(),
                ),
                child: Text(
                  primary,
                  style: const TextStyle(fontWeight: FontWeight.w700),
                ),
              ),
            ),
            TextButton(
              onPressed: onDone,
              child: Text(
                secondary,
                style: const TextStyle(color: Color(0xFF636366), fontSize: 12.5),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
