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

  static String _priceLabel(String priceUsd) {
    final trimmed = priceUsd.endsWith('.00')
        ? priceUsd.substring(0, priceUsd.length - 3)
        : priceUsd;
    return '\$$trimmed/month';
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
          Center(
            child: Container(
              width: 64,
              height: 64,
              decoration: BoxDecoration(
                gradient: const LinearGradient(
                  begin: Alignment.topLeft,
                  end: Alignment.bottomRight,
                  colors: <Color>[AppColors.primary, AppColors.primaryMid],
                ),
                borderRadius: BorderRadius.circular(20),
              ),
              child: const Center(
                child: PwonyIcon(PwonyIconKind.upgradePro,
                    size: 30, color: AppColors.pureWhite),
              ),
            ),
          ),
          const SizedBox(height: 22),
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

  List<Widget> _subscribeBody(SubscriptionOverview? overview) {
    final paymentsEnabled = overview?.paymentsEnabled ?? false;
    return <Widget>[
      const Text(
        'Clasrum Unlimited',
        textAlign: TextAlign.center,
        style: TextStyle(
          color: AppColors.darkGraphite,
          fontSize: 22,
          fontWeight: FontWeight.w600,
          letterSpacing: -0.3,
        ),
      ),
      const SizedBox(height: 10),
      const Text(
        'Unlimited',
        textAlign: TextAlign.center,
        style: TextStyle(
          color: AppColors.primary,
          fontSize: 34,
          fontWeight: FontWeight.w700,
          letterSpacing: -0.5,
        ),
      ),
      const SizedBox(height: 6),
      Text(
        '${_priceLabel(overview?.priceUsd ?? '29.00')} · Cancel anytime',
        textAlign: TextAlign.center,
        style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 15),
      ),
      const SizedBox(height: 30),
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
    ];
  }

  List<Widget> _activeBody(SubscriptionOverview overview) {
    final endLabel = overview.currentPeriodEnd != null
        ? _formatDate(overview.currentPeriodEnd!)
        : '';
    return <Widget>[
      const Text(
        'Unlimited',
        key: ValueKey<String>('subscription-unlimited'),
        textAlign: TextAlign.center,
        style: const TextStyle(
          color: AppColors.darkGraphite,
          fontSize: 26,
          fontWeight: FontWeight.w600,
          letterSpacing: -0.3,
        ),
      ),
      const SizedBox(height: 8),
      Text(
        overview.cancelAtPeriodEnd ? 'Ends $endLabel' : 'Renews $endLabel',
        textAlign: TextAlign.center,
        style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 13.5),
      ),
      if (overview.status == 'past_due') ...<Widget>[
        const SizedBox(height: 8),
        const Text(
          'Payment pending — retrying your card.',
          textAlign: TextAlign.center,
          style: TextStyle(color: Color(0xFFB3261E), fontSize: 13.5),
        ),
      ],
      if (!overview.cancelAtPeriodEnd) ...<Widget>[
        const SizedBox(height: 24),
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
