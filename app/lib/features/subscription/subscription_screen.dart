import 'dart:async';

import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import 'package:url_launcher/url_launcher.dart';

import '../../core/config.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';
import '../../core/widgets/pwony_icons.dart';
import 'subscription_service.dart';

/// Subscription bottom sheet (white, minimal): one central Subscribe
/// button for Clasrum Unlimited — unlimited, $29/month.
/// Access is granted by the backend only after Bachs'
/// `customer.subscription.created` webhook confirms the subscription;
/// this sheet polls the overview after checkout instead of trusting the
/// redirect.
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
      borderRadius:
          BorderRadius.vertical(top: Radius.circular(AppRadius.sheet)),
    ),
    constraints: const BoxConstraints(maxWidth: 720),
    builder: (_) => SubscriptionSheet(config: config, storage: storage),
  );
}

/// Full-screen wrapper kept for compatibility with page-route callers.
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
            config: config, storage: storage, showCloseButton: false),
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
  });

  final AppConfig config;
  final AppStorage storage;
  final http.Client? httpClient;
  final bool showCloseButton;

  @override
  State<SubscriptionSheet> createState() => _SubscriptionSheetState();
}

class _SubscriptionSheetState extends State<SubscriptionSheet> {
  late final SubscriptionService _service;

  SubscriptionOverview? _overview;
  bool _loading = true;
  bool _busy = false;
  String? _error;
  String? _notice;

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
    _load();
  }

  @override
  void dispose() {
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
        _error = 'Could not load your subscription. Please try again.';
        _loading = false;
      });
    }
  }

  Future<void> _subscribe() async {
    setState(() {
      _busy = true;
      _error = null;
      _notice = null;
    });
    try {
      final checkout = await _service.createCheckout();
      final opened = await launchUrl(
        Uri.parse(checkout.checkoutUrl),
        mode: LaunchMode.externalApplication,
      );
      if (!opened) {
        throw const SubscriptionServiceException(
          'Could not open the payment checkout. Please try again.',
        );
      }
      if (!mounted) return;
      setState(() => _notice = 'Waiting for payment confirmation…');
      await _pollUntilEntitled();
    } on SubscriptionServiceException catch (error) {
      if (!mounted) return;
      setState(() => _error = error.message);
    } catch (_) {
      if (!mounted) return;
      setState(
          () => _error = 'Could not start the checkout. Please try again.');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _pollUntilEntitled() async {
    for (var attempt = 0; attempt < _pollAttempts; attempt++) {
      await Future<void>.delayed(_pollInterval);
      if (!mounted) return;
      try {
        final overview = await _service.fetchOverview();
        if (!mounted) return;
        setState(() => _overview = overview);
        if (overview.entitled) {
          setState(() => _notice = null);
          return;
        }
      } catch (_) {
        // Keep polling: the webhook may lag behind the hosted page.
      }
    }
  }

  Future<void> _cancel() async {
    final overview = _overview;
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        backgroundColor: AppColors.pureWhite,
        title: const Text('Cancel subscription?'),
        content: Text(
          overview?.currentPeriodEnd != null
              ? 'Access ends ${_formatDate(overview!.currentPeriodEnd!)}.'
              : 'Access ends at the end of the paid period.',
        ),
        actions: <Widget>[
          TextButton(
            onPressed: () => Navigator.of(dialogContext).pop(false),
            child: const Text('Keep'),
          ),
          FilledButton(
            onPressed: () => Navigator.of(dialogContext).pop(true),
            child: const Text('Cancel'),
          ),
        ],
      ),
    );
    if (confirmed != true || !mounted) return;
    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final updated = await _service.cancel();
      if (!mounted) return;
      setState(() => _overview = updated);
    } on SubscriptionServiceException catch (error) {
      if (!mounted) return;
      setState(() => _error = error.message);
    } catch (_) {
      if (!mounted) return;
      setState(() =>
          _error = 'Could not cancel the subscription. Please try again.');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  static String _formatDate(String iso) {
    final parsed = DateTime.tryParse(iso);
    if (parsed == null) return '';
    const months = <String>[
      'Jan',
      'Feb',
      'Mar',
      'Apr',
      'May',
      'Jun',
      'Jul',
      'Aug',
      'Sep',
      'Oct',
      'Nov',
      'Dec',
    ];
    return '${months[parsed.month - 1]} ${parsed.day}, ${parsed.year}';
  }

  @override
  Widget build(BuildContext context) {
    final media = MediaQuery.of(context);
    final maxHeight = media.size.height * 0.92;
    return Container(
      decoration: const BoxDecoration(
        color: AppColors.pureWhite,
        borderRadius: BorderRadius.vertical(
          top: Radius.circular(AppRadius.sheet),
        ),
      ),
      child: ConstrainedBox(
        constraints: BoxConstraints(maxHeight: maxHeight),
        child: Padding(
          padding: EdgeInsets.only(bottom: media.viewInsets.bottom),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.stretch,
            children: <Widget>[
              _dragHandle(),
              if (widget.showCloseButton)
                Align(
                  alignment: Alignment.centerRight,
                  child: Padding(
                    padding: const EdgeInsets.fromLTRB(0, 2, 14, 0),
                    child: IconButton(
                      tooltip: 'Close',
                      onPressed: () => Navigator.of(context).pop(),
                      icon: const PwonyIcon(PwonyIconKind.close,
                          size: 16, color: AppColors.mediumGraphite),
                    ),
                  ),
                ),
              Flexible(fit: FlexFit.loose, child: _body()),
            ],
          ),
        ),
      ),
    );
  }

  Widget _dragHandle() {
    return Padding(
      padding: const EdgeInsets.only(top: 10, bottom: 4),
      child: Center(
        child: Container(
          width: 44,
          height: 5,
          decoration: BoxDecoration(
            color: AppColors.silver,
            borderRadius: BorderRadius.circular(AppRadius.capsule),
          ),
        ),
      ),
    );
  }

  Widget _body() {
    if (_loading) {
      return const Padding(
        padding: EdgeInsets.symmetric(vertical: 56),
        child: Center(
          child: CircularProgressIndicator(
            valueColor: AlwaysStoppedAnimation<Color>(AppColors.primary),
          ),
        ),
      );
    }
    final overview = _overview;
    return SingleChildScrollView(
      padding: const EdgeInsets.fromLTRB(28, 8, 28, 36),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          if (overview != null && overview.entitled)
            ..._activeBody(overview)
          else
            ..._subscribeBody(overview),
          if (_notice != null) ...<Widget>[
            const SizedBox(height: 16),
            Text(
              _notice!,
              textAlign: TextAlign.center,
              style: const TextStyle(
                  color: AppColors.mediumGraphite, fontSize: 13),
            ),
          ],
          if (_error != null) ...<Widget>[
            const SizedBox(height: 16),
            Text(
              _error!,
              textAlign: TextAlign.center,
              style: const TextStyle(
                  color: Color(0xFFB3261E), fontSize: 13, height: 1.4),
            ),
          ],
        ],
      ),
    );
  }

  Widget _heroPanel() {
    return Container(
      height: 132,
      decoration: BoxDecoration(
        gradient: LinearGradient(
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
          colors: <Color>[
            AppColors.iceWhite,
            AppColors.primaryMid.withValues(alpha: 0.30),
          ],
        ),
        borderRadius: BorderRadius.circular(24),
        border: Border.all(color: AppColors.primary.withValues(alpha: 0.08)),
      ),
      child: Stack(
        alignment: Alignment.center,
        children: <Widget>[
          Positioned(
            left: 30,
            top: 20,
            child: Container(
              width: 52,
              height: 52,
              decoration: BoxDecoration(
                color: AppColors.pureWhite,
                shape: BoxShape.circle,
                boxShadow: <BoxShadow>[
                  BoxShadow(
                    color: AppColors.primary.withValues(alpha: 0.10),
                    blurRadius: 14,
                    offset: const Offset(0, 6),
                  ),
                ],
              ),
              child: const Center(
                child: PwonyIcon(PwonyIconKind.brainCircuit,
                    size: 25, color: AppColors.primary),
              ),
            ),
          ),
          Positioned(
            right: 30,
            bottom: 20,
            child: Container(
              width: 52,
              height: 52,
              decoration: BoxDecoration(
                color: AppColors.pureWhite,
                shape: BoxShape.circle,
                boxShadow: <BoxShadow>[
                  BoxShadow(
                    color: AppColors.primary.withValues(alpha: 0.10),
                    blurRadius: 14,
                    offset: const Offset(0, 6),
                  ),
                ],
              ),
              child: const Center(
                child: PwonyIcon(PwonyIconKind.microphone,
                    size: 24, color: AppColors.primary),
              ),
            ),
          ),
          Positioned(
            right: 74,
            top: 18,
            child: Container(
              width: 8,
              height: 8,
              decoration: BoxDecoration(
                color: AppColors.primaryMid.withValues(alpha: 0.55),
                shape: BoxShape.circle,
              ),
            ),
          ),
          Positioned(
            left: 82,
            bottom: 16,
            child: Container(
              width: 6,
              height: 6,
              decoration: BoxDecoration(
                color: AppColors.primary.withValues(alpha: 0.35),
                shape: BoxShape.circle,
              ),
            ),
          ),
          Container(
            width: 70,
            height: 70,
            decoration: BoxDecoration(
              gradient: const LinearGradient(
                begin: Alignment.topLeft,
                end: Alignment.bottomRight,
                colors: <Color>[AppColors.primary, AppColors.primaryMid],
              ),
              borderRadius: BorderRadius.circular(21),
              boxShadow: AppShadows.primaryAction,
            ),
            child: const Center(
              child: PwonyIcon(PwonyIconKind.upgradePro,
                  size: 34, color: AppColors.pureWhite),
            ),
          ),
        ],
      ),
    );
  }

  Widget _benefit(String text) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: Row(
        children: <Widget>[
          Container(
            width: 21,
            height: 21,
            decoration: const BoxDecoration(
              color: AppColors.primary,
              shape: BoxShape.circle,
            ),
            child: const Center(
              child: Text(
                '✓',
                style: TextStyle(
                  color: AppColors.pureWhite,
                  fontSize: 11,
                  fontWeight: FontWeight.w700,
                  height: 1,
                ),
              ),
            ),
          ),
          const SizedBox(width: 11),
          Expanded(
            child: Text(
              text,
              style: const TextStyle(
                color: AppColors.darkGraphite,
                fontSize: 14.5,
                fontWeight: FontWeight.w500,
              ),
            ),
          ),
        ],
      ),
    );
  }

  String _priceMain(String priceUsd) {
    return priceUsd.endsWith('.00')
        ? '\$${priceUsd.substring(0, priceUsd.length - 3)}'
        : '\$$priceUsd';
  }

  Widget _planCard(SubscriptionOverview? overview) {
    return Stack(
      clipBehavior: Clip.none,
      children: <Widget>[
        Container(
          margin: const EdgeInsets.only(top: 11),
          padding: const EdgeInsets.fromLTRB(18, 18, 18, 16),
          decoration: BoxDecoration(
            color: AppColors.pureWhite,
            borderRadius: BorderRadius.circular(20),
            border: Border.all(color: AppColors.primary, width: 1.8),
            boxShadow: <BoxShadow>[
              BoxShadow(
                color: AppColors.primary.withValues(alpha: 0.13),
                blurRadius: 20,
                offset: const Offset(0, 9),
              ),
            ],
          ),
          child: Row(
            children: <Widget>[
              Container(
                width: 24,
                height: 24,
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  border: Border.all(color: AppColors.primary, width: 2),
                ),
                child: Center(
                  child: Container(
                    width: 12,
                    height: 12,
                    decoration: const BoxDecoration(
                      color: AppColors.primary,
                      shape: BoxShape.circle,
                    ),
                  ),
                ),
              ),
              const SizedBox(width: 13),
              const Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: <Widget>[
                    Text(
                      'Unlimited',
                      style: TextStyle(
                        color: AppColors.darkGraphite,
                        fontSize: 17,
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                    SizedBox(height: 2),
                    Text(
                      'Monthly plan',
                      style: TextStyle(
                          color: AppColors.mediumGraphite, fontSize: 12.5),
                    ),
                  ],
                ),
              ),
              Row(
                crossAxisAlignment: CrossAxisAlignment.baseline,
                textBaseline: TextBaseline.alphabetic,
                children: <Widget>[
                  Text(
                    _priceMain(overview?.priceUsd ?? '29.00'),
                    style: const TextStyle(
                      color: AppColors.primary,
                      fontSize: 22,
                      fontWeight: FontWeight.w700,
                    ),
                  ),
                  const Text(
                    '/month',
                    style: TextStyle(
                        color: AppColors.mediumGraphite, fontSize: 13),
                  ),
                ],
              ),
            ],
          ),
        ),
        Positioned(
          top: 0,
          left: 18,
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
            decoration: BoxDecoration(
              color: AppColors.primary,
              borderRadius: BorderRadius.circular(AppRadius.capsule),
            ),
            child: const Text(
              'ALL ACCESS',
              style: TextStyle(
                color: AppColors.pureWhite,
                fontSize: 10,
                fontWeight: FontWeight.w700,
                letterSpacing: 1.1,
              ),
            ),
          ),
        ),
      ],
    );
  }

  List<Widget> _subscribeBody(SubscriptionOverview? overview) {
    final paymentsEnabled = overview?.paymentsEnabled ?? false;
    return <Widget>[
      _heroPanel(),
      const SizedBox(height: 22),
      const Text(
        'Learn without limits',
        textAlign: TextAlign.center,
        style: TextStyle(
          color: AppColors.darkGraphite,
          fontSize: 24,
          fontWeight: FontWeight.w700,
          letterSpacing: -0.3,
        ),
      ),
      const SizedBox(height: 8),
      const Text(
        'A live AI tutor on your board, whenever you are ready to learn.',
        textAlign: TextAlign.center,
        style: TextStyle(
          color: AppColors.mediumGraphite,
          fontSize: 14,
          height: 1.45,
        ),
      ),
      const SizedBox(height: 20),
      Align(
        alignment: Alignment.centerLeft,
        child: Column(
          children: <Widget>[
            _benefit('Unlimited live lessons'),
            _benefit('Step-by-step solutions written on the board'),
            _benefit('Every subject — college & test prep'),
          ],
        ),
      ),
      const SizedBox(height: 14),
      _planCard(overview),
      const SizedBox(height: 20),
      FilledButton(
        key: const ValueKey<String>('subscription-subscribe-button'),
        onPressed: _busy || !paymentsEnabled ? null : _subscribe,
        style: FilledButton.styleFrom(
          minimumSize: const Size.fromHeight(56),
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(16),
          ),
        ),
        child: _busy
            ? const SizedBox(
                width: 22,
                height: 22,
                child: CircularProgressIndicator(
                  strokeWidth: 2.5,
                  valueColor:
                      AlwaysStoppedAnimation<Color>(AppColors.pureWhite),
                ),
              )
            : const Text(
                'Subscribe',
                style: TextStyle(fontSize: 16, fontWeight: FontWeight.w600),
              ),
      ),
      const SizedBox(height: 12),
      const Row(
        mainAxisAlignment: MainAxisAlignment.center,
        children: <Widget>[
          PwonyIcon(PwonyIconKind.lock,
              size: 13, color: AppColors.mediumGraphite),
          SizedBox(width: 5),
          Flexible(
            child: Text(
              'Secure checkout · Cancel anytime',
              textAlign: TextAlign.center,
              style: TextStyle(color: AppColors.mediumGraphite, fontSize: 12.5),
            ),
          ),
        ],
      ),
    ];
  }

  List<Widget> _activeBody(SubscriptionOverview overview) {
    final endLabel = overview.currentPeriodEnd != null
        ? _formatDate(overview.currentPeriodEnd!)
        : '';
    final pastDue = overview.status == 'past_due';
    return <Widget>[
      Container(
        padding: const EdgeInsets.fromLTRB(20, 20, 20, 18),
        decoration: BoxDecoration(
          gradient: const LinearGradient(
            begin: Alignment.topLeft,
            end: Alignment.bottomRight,
            colors: <Color>[AppColors.primary, AppColors.primaryMid],
          ),
          borderRadius: BorderRadius.circular(22),
          boxShadow: AppShadows.primaryAction,
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Row(
              children: <Widget>[
                Container(
                  width: 46,
                  height: 46,
                  decoration: BoxDecoration(
                    color: AppColors.pureWhite.withValues(alpha: 0.18),
                    borderRadius: BorderRadius.circular(14),
                  ),
                  child: const Center(
                    child: PwonyIcon(PwonyIconKind.upgradePro,
                        size: 23, color: AppColors.pureWhite),
                  ),
                ),
                const SizedBox(width: 13),
                const Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: <Widget>[
                      Text(
                        'Unlimited',
                        style: TextStyle(
                          color: AppColors.pureWhite,
                          fontSize: 21,
                          fontWeight: FontWeight.w700,
                        ),
                      ),
                      SizedBox(height: 1),
                      Text(
                        'Clasrum Unlimited',
                        style: TextStyle(
                          color: Color(0xCCFFFFFF),
                          fontSize: 12.5,
                        ),
                      ),
                    ],
                  ),
                ),
                Container(
                  padding:
                      const EdgeInsets.symmetric(horizontal: 10, vertical: 5),
                  decoration: BoxDecoration(
                    color: AppColors.pureWhite,
                    borderRadius: BorderRadius.circular(AppRadius.capsule),
                  ),
                  child: Text(
                    pastDue ? 'PENDING' : 'ACTIVE',
                    style: const TextStyle(
                      color: AppColors.primary,
                      fontSize: 10.5,
                      fontWeight: FontWeight.w700,
                      letterSpacing: 0.8,
                    ),
                  ),
                ),
              ],
            ),
            const SizedBox(height: 16),
            Text(
              overview.cancelAtPeriodEnd
                  ? 'Ends $endLabel'
                  : 'Renews $endLabel',
              style: const TextStyle(
                color: Color(0xD9FFFFFF),
                fontSize: 13.5,
              ),
            ),
            if (pastDue) ...<Widget>[
              const SizedBox(height: 6),
              const Text(
                'Payment pending — retrying your card.',
                style: TextStyle(color: Color(0xFFFFE3B3), fontSize: 13),
              ),
            ],
          ],
        ),
      ),
      if (!overview.cancelAtPeriodEnd) ...<Widget>[
        const SizedBox(height: 18),
        Center(
          child: TextButton(
            key: const ValueKey<String>('subscription-cancel-button'),
            onPressed: _busy ? null : _cancel,
            child: const Text(
              'Cancel subscription',
              style: TextStyle(color: AppColors.mediumGraphite, fontSize: 14),
            ),
          ),
        ),
      ],
    ];
  }
}

/// Shows why the live session ended. Returns `true` when the student
/// tapped **Subscribe** (the caller then opens the subscription sheet);
/// `false` for "End session" / "Done".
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

/// Clean white alert shown when billing ends a live session: no
/// subscription (Subscribe CTA) or the monthly usage spent (Done only).
class SubscriptionRequiredDialog extends StatelessWidget {
  const SubscriptionRequiredDialog({
    super.key,
    this.reason = '',
    this.periodEnd,
    required this.onSubscribe,
    required this.onDone,
  });

  final String reason;

  /// ISO period-end (next renewal) used for the reset date when the
  /// monthly usage is spent.
  final String? periodEnd;
  final VoidCallback onSubscribe;
  final VoidCallback onDone;

  bool get _periodLimit => reason == 'period_limit';

  String? get _resetLabel {
    final parsed = periodEnd == null ? null : DateTime.tryParse(periodEnd!);
    if (parsed == null) return null;
    const months = <String>[
      'Jan',
      'Feb',
      'Mar',
      'Apr',
      'May',
      'Jun',
      'Jul',
      'Aug',
      'Sep',
      'Oct',
      'Nov',
      'Dec',
    ];
    return '${months[parsed.month - 1]} ${parsed.day}, ${parsed.year}';
  }

  @override
  Widget build(BuildContext context) {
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
                child: const Center(
                  child: PwonyIcon(PwonyIconKind.upgradePro,
                      size: 27, color: AppColors.pureWhite),
                ),
              ),
            ),
            const SizedBox(height: 18),
            Text(
              _periodLimit ? 'Monthly limit reached' : 'Subscribe to continue',
              textAlign: TextAlign.center,
              style: const TextStyle(
                color: AppColors.darkGraphite,
                fontSize: 21,
                fontWeight: FontWeight.w600,
                letterSpacing: -0.3,
              ),
            ),
            const SizedBox(height: 10),
            Text(
              _periodLimit
                  ? 'Your monthly usage is complete. '
                      'It resets ${_resetLabel ?? 'next month'}.'
                  : 'Live tutorials are part of Clasrum Unlimited — '
                      'unlimited learning for \$29/month.',
              textAlign: TextAlign.center,
              style: const TextStyle(
                color: AppColors.mediumGraphite,
                fontSize: 14,
                height: 1.55,
              ),
            ),
            const SizedBox(height: 22),
            FilledButton(
              onPressed: _periodLimit ? onDone : onSubscribe,
              style: FilledButton.styleFrom(
                minimumSize: const Size.fromHeight(52),
                shape: RoundedRectangleBorder(
                  borderRadius: BorderRadius.circular(16),
                ),
              ),
              child: Text(
                _periodLimit ? 'Done' : 'Subscribe',
                style:
                    const TextStyle(fontSize: 15, fontWeight: FontWeight.w600),
              ),
            ),
            if (!_periodLimit) ...<Widget>[
              const SizedBox(height: 6),
              TextButton(
                onPressed: onDone,
                child: const Text('End session'),
              ),
            ],
          ],
        ),
      ),
    );
  }
}
