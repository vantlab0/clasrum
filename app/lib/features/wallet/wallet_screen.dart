import 'dart:async';
import 'dart:ui';

import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import 'package:url_launcher/url_launcher.dart';

import '../../core/config.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';
import '../../core/widgets/pwony_icons.dart';
import 'wallet_service.dart';

/// Wallet bottom sheet: balance, Bachs bank-transfer top-up, ledger history.
///
/// Top-up flow (Option C): pick an amount → backend creates a Bachs checkout
/// → this sheet opens the hosted checkout (one-time bank-transfer account
/// number, exact amount) → the backend credits the wallet only when Bachs'
/// webhook confirms settlement → the sheet polls the top-up status and
/// refreshes the balance. A live tutorial is billed per minute
/// server-side while the session runs; when the balance cannot cover the
/// next minute the session ends and [showInsufficientBalanceDialog]
/// offers this sheet as the top-up path.
///
/// Presentation is a dedicated translucent drawer (frosted glass over the
/// app canvas) via [showWalletBottomSheet]; [WalletScreen] remains as a
/// full-screen wrapper around the same sheet content for any route that
/// still pushes a page.
Future<void> showWalletBottomSheet(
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
    // Custom pill handle rendered inside the sheet (see _dragHandle) so its
    // contrast is tuned for the translucent surface in every theme.
    showDragHandle: false,
    barrierColor: Colors.black.withValues(alpha: 0.45),
    shape: const RoundedRectangleBorder(
      borderRadius:
          BorderRadius.vertical(top: Radius.circular(AppRadius.sheet)),
    ),
    constraints: const BoxConstraints(maxWidth: 720),
    builder: (_) => WalletSheet(config: config, storage: storage),
  );
}

/// Full-screen wrapper kept for compatibility with page-route callers.
class WalletScreen extends StatelessWidget {
  const WalletScreen({super.key, required this.config, required this.storage});

  final AppConfig config;
  final AppStorage storage;

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: AppColors.softWhite,
      body: SafeArea(
        child: WalletSheet(
            config: config, storage: storage, showCloseButton: false),
      ),
    );
  }
}

/// The wallet content, designed to live inside a translucent bottom sheet.
///
/// The sheet surface itself carries the single [BackdropFilter] blur; inner
/// cards are plain translucent fills so the frost stays crisp and cheap.
class WalletSheet extends StatefulWidget {
  const WalletSheet({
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
  State<WalletSheet> createState() => _WalletSheetState();
}

class _WalletSheetState extends State<WalletSheet> {
  late final WalletService _service;
  final TextEditingController _customAmountController = TextEditingController();

  WalletOverview? _overview;
  List<WalletTransactionEntry> _transactions = const <WalletTransactionEntry>[];
  bool _loading = true;
  bool _busy = false;
  String? _error;
  String? _notice;
  String _selectedAmount = '500';
  String _topupCurrency = 'NGN';

  static const List<String> _amountPresetsNgn = <String>[
    '200',
    '500',
    '1000',
    '2000'
  ];
  static const List<String> _amountPresetsUsd = <String>['5', '10', '25', '50'];

  List<String> get _amountPresets =>
      _topupCurrency == 'USD' ? _amountPresetsUsd : _amountPresetsNgn;
  bool get _isUsd => _topupCurrency == 'USD';
  String get _currencySymbol => _isUsd ? r'$' : '₦';
  static const Duration _pollInterval = Duration(seconds: 2);
  static const int _pollAttempts = 20;

  @override
  void initState() {
    super.initState();
    _service = WalletService(
      config: widget.config,
      storage: widget.storage,
      httpClient: widget.httpClient,
    );
    unawaited(_load());
  }

  @override
  void dispose() {
    _customAmountController.dispose();
    _service.close();
    super.dispose();
  }

  Future<void> _load() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final overview = await _service.fetchOverview();
      final transactions = await _service.fetchTransactions();
      if (!mounted) return;
      setState(() {
        _overview = overview;
        _transactions = transactions;
        _loading = false;
      });
    } on WalletServiceException catch (error) {
      if (!mounted) return;
      setState(() {
        _error = error.message;
        _loading = false;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _error = 'Could not load your wallet. Please try again.';
        _loading = false;
      });
    }
  }

  String _canonicalAmount(String raw) {
    final parsed = double.tryParse(raw.trim());
    if (parsed == null || parsed <= 0) return '';
    return parsed.toStringAsFixed(2);
  }

  Future<void> _topUp() async {
    final amount = _canonicalAmount(_selectedAmount);
    final minAmount = _isUsd ? 5.0 : 100.0;
    if (amount.isEmpty) {
      setState(() => _error =
          'Enter a top-up amount of at least $_currencySymbol${minAmount.toStringAsFixed(0)}.');
      return;
    }
    if (double.tryParse(amount)! < minAmount) {
      setState(() => _error =
          'Minimum top-up is $_currencySymbol${minAmount.toStringAsFixed(0)}.');
      return;
    }
    setState(() {
      _busy = true;
      _error = null;
      _notice = null;
    });
    try {
      final topup = await _service.createTopup(amount, currency: _topupCurrency);
      final checkoutUrl = topup.checkoutUrl;
      if (checkoutUrl == null || checkoutUrl.isEmpty) {
        throw const WalletServiceException(
          'The payment checkout did not return a payment link. Please try again.',
        );
      }
      final opened = await launchUrl(
        Uri.parse(checkoutUrl),
        mode: LaunchMode.externalApplication,
      );
      if (!opened) {
        throw const WalletServiceException(
          'Could not open the payment checkout. Please try again.',
        );
      }
      if (!mounted) return;
      setState(
          () => _notice = _isUsd
              ? 'Complete the card payment in the payment page, '
                  'then come back — your balance updates automatically.'
              : 'Complete the bank transfer in the payment page, '
                  'then come back — your balance updates automatically.');
      await _pollTopup(topup.id);
    } on WalletServiceException catch (error) {
      if (!mounted) return;
      setState(() => _error = error.message);
    } catch (_) {
      if (!mounted) return;
      setState(() => _error = 'Could not start the checkout. Please try again.');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  Future<void> _pollTopup(String topupId) async {
    for (var attempt = 0; attempt < _pollAttempts; attempt++) {
      await Future<void>.delayed(_pollInterval);
      if (!mounted) return;
      try {
        final topup = await _service.fetchTopup(topupId);
        if (topup.isCredited) {
          if (!mounted) return;
          setState(() =>
              _notice = 'Top-up received — your wallet has been credited.');
          await _load();
          return;
        }
        if (topup.status == 'failed' || topup.status == 'expired') {
          if (!mounted) return;
          setState(() => _notice = 'That transfer did not complete. '
              'You can start a new top-up whenever you are ready.');
          await _load();
          return;
        }
      } catch (_) {
        // Keep polling: the webhook may lag behind the hosted page.
      }
    }
    if (!mounted) return;
    setState(() => _notice = 'Still waiting for the transfer to settle. '
        'Your balance will update once Bachs confirms it — pull to refresh.');
    await _load();
  }

  String _naira(String amount) => '₦$amount';

  int _minutesAffordable(WalletOverview overview) {
    var minutes = 0;
    final balance = double.tryParse(overview.balanceNgn) ?? 0;
    final price = double.tryParse(overview.pricePerMinuteNgn) ?? 0;
    if (price > 0 && balance >= price) {
      minutes = (balance / price).floor();
    }
    final usdBalance = double.tryParse(overview.balanceUsd) ?? 0;
    final usdPrice = double.tryParse(overview.pricePerMinuteUsd) ?? 0;
    if (usdPrice > 0 && usdBalance >= usdPrice) {
      final usdMinutes = (usdBalance / usdPrice).floor();
      if (usdMinutes > minutes) minutes = usdMinutes;
    }
    return minutes;
  }

  String _transactionLabel(String type) {
    switch (type) {
      case 'topup_credit':
        return 'Top-up received';
      case 'lesson_debit':
        return 'Live tutorial';
      case 'lesson_refund':
        return 'Lesson refund';
      case 'adjustment':
        return 'Adjustment';
      default:
        return 'Wallet';
    }
  }

  String _formatDate(String raw) {
    final parsed = DateTime.tryParse(raw);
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
    final local = parsed.toLocal();
    final hour = local.hour.toString().padLeft(2, '0');
    final minute = local.minute.toString().padLeft(2, '0');
    return '${local.day} ${months[local.month - 1]} · $hour:$minute';
  }

  @override
  Widget build(BuildContext context) {
    final keyboardInset = MediaQuery.viewInsetsOf(context).bottom;
    final maxHeight = MediaQuery.sizeOf(context).height * 0.92;
    return ClipRRect(
      borderRadius: const BorderRadius.vertical(
        top: Radius.circular(AppRadius.sheet),
      ),
      child: BackdropFilter(
        filter: ImageFilter.blur(sigmaX: 28, sigmaY: 28),
        child: Container(
          decoration: BoxDecoration(
            gradient: LinearGradient(
              begin: Alignment.topCenter,
              end: Alignment.bottomCenter,
              colors: <Color>[
                AppColors.pureWhite.withValues(alpha: 0.88),
                AppColors.iceWhite.withValues(alpha: 0.92),
              ],
            ),
            borderRadius: const BorderRadius.vertical(
              top: Radius.circular(AppRadius.sheet),
            ),
            // Uniform color: a radius cannot be combined with per-side
            // border colors in a BoxDecoration.
            border: Border.all(
              color: AppColors.primary.withValues(alpha: 0.12),
            ),
          ),
          child: ConstrainedBox(
            constraints: BoxConstraints(maxHeight: maxHeight),
            child: Padding(
              padding: EdgeInsets.only(bottom: keyboardInset),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: <Widget>[
                  _dragHandle(),
                  _header(context),
                  Flexible(fit: FlexFit.loose, child: _body()),
                ],
              ),
            ),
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
            color: AppColors.primary.withValues(alpha: 0.28),
            borderRadius: BorderRadius.circular(AppRadius.capsule),
          ),
        ),
      ),
    );
  }

  Widget _header(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.fromLTRB(22, 6, 16, 4),
      child: Row(
        children: <Widget>[
          Container(
            width: 44,
            height: 44,
            decoration: BoxDecoration(
              gradient: const LinearGradient(
                begin: Alignment.topLeft,
                end: Alignment.bottomRight,
                colors: <Color>[AppColors.primary, AppColors.primaryMid],
              ),
              borderRadius: BorderRadius.circular(14),
              border: Border.all(
                color: AppColors.glassTint.withValues(alpha: 0.25),
              ),
              boxShadow: AppShadows.primaryAction,
            ),
            child: const Center(
              child: PwonyIcon(PwonyIconKind.upgradePro,
                  size: 22, color: AppColors.white),
            ),
          ),
          const SizedBox(width: AppSpacing.md),
          const Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              mainAxisSize: MainAxisSize.min,
              children: <Widget>[
                Text(
                  'Wallet',
                  style: TextStyle(
                    color: AppColors.primary,
                    fontSize: 20,
                    fontWeight: FontWeight.w600,
                    letterSpacing: -0.3,
                  ),
                ),
                SizedBox(height: 2),
                Text(
                  'Top up your wallet',
                  style:
                      TextStyle(color: AppColors.primaryMid, fontSize: 12.5),
                ),
              ],
            ),
          ),
          if (widget.showCloseButton)
            Container(
              width: 36,
              height: 36,
              decoration: BoxDecoration(
                shape: BoxShape.circle,
                color: AppColors.pureWhite.withValues(alpha: 0.6),
                border: Border.all(
                  color: AppColors.primary.withValues(alpha: 0.12),
                ),
              ),
              child: IconButton(
                tooltip: 'Close wallet',
                padding: EdgeInsets.zero,
                splashRadius: 18,
                onPressed: () => Navigator.of(context).pop(),
                icon: const PwonyIcon(PwonyIconKind.close,
                    size: 15, color: AppColors.primary),
              ),
            ),
        ],
      ),
    );
  }

  Widget _body() {
    if (_loading) {
      return const Padding(
        padding: EdgeInsets.symmetric(vertical: 48),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          children: <Widget>[
            CircularProgressIndicator(
              valueColor: AlwaysStoppedAnimation<Color>(AppColors.primary),
            ),
            SizedBox(height: 14),
            Text(
              'Loading wallet…',
              style: TextStyle(color: AppColors.mediumGraphite, fontSize: 13),
            ),
          ],
        ),
      );
    }
    final overview = _overview;
    final paymentsEnabled = overview?.paymentsEnabled ?? false;
    return RefreshIndicator(
      color: AppColors.primary,
      backgroundColor: AppColors.pureWhite,
      onRefresh: _load,
      child: ListView(
        padding: const EdgeInsets.fromLTRB(22, 12, 22, 28),
        children: <Widget>[
          _balanceCard(overview),
          if (_error != null) ...<Widget>[
            const SizedBox(height: AppSpacing.lg),
            _messageCard(_error!, isError: true),
          ],
          if (_notice != null) ...<Widget>[
            const SizedBox(height: AppSpacing.lg),
            _messageCard(_notice!, isError: false),
          ],
          const SizedBox(height: AppSpacing.xl),
          if (paymentsEnabled)
            _topUpSection()
          else
            _messageCard(
              'Wallet top-ups are not available yet. Live tutorials '
              'are free in this build.',
              isError: false,
            ),
          const SizedBox(height: AppSpacing.xl),
          _historySection(),
        ],
      ),
    );
  }

  Widget _balanceCard(WalletOverview? overview) {
    final minutes = overview == null ? 0 : _minutesAffordable(overview);
    return Container(
      decoration: BoxDecoration(
        gradient: LinearGradient(
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
          colors: <Color>[
            AppColors.primary.withValues(alpha: 0.95),
            AppColors.primaryMid.withValues(alpha: 0.95),
          ],
        ),
        borderRadius: BorderRadius.circular(AppRadius.card),
        border:
            Border.all(color: AppColors.primary.withValues(alpha: 0.18)),
        boxShadow: AppShadows.primaryAction,
      ),
      padding: const EdgeInsets.all(20),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Text(
            'AVAILABLE BALANCE',
            style: TextStyle(
              color: AppColors.glassTint.withValues(alpha: 0.65),
              fontSize: 11,
              fontWeight: FontWeight.w600,
              letterSpacing: 1.4,
            ),
          ),
          const SizedBox(height: 8),
          Text(
            overview == null ? '—' : _naira(overview.balanceNgn),
            style: const TextStyle(
              color: AppColors.white,
              fontSize: 34,
              fontWeight: FontWeight.w700,
              letterSpacing: -0.5,
              height: 1.1,
            ),
          ),
          const SizedBox(height: 16),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: <Widget>[
              _infoPill(
                overview == null || overview.pricePerMinuteNgn == '0.00'
                    ? 'Live tutorials are billed per minute'
                    : '${_naira(overview.pricePerMinuteNgn)} per minute',
              ),
              if (overview != null && minutes > 0)
                _infoPill(
                  minutes == 1 ? 'Covers 1 minute' : 'Covers $minutes minutes',
                ),
              if (overview != null && overview.balanceUsd != '0.00') ...[
                _infoPill(r'$${overview.balanceUsd} USD balance'),
                if (overview.pricePerMinuteUsd != '0.00')
                  _infoPill(r'$${overview.pricePerMinuteUsd}/min (USD)'),
              ],
              if (overview != null &&
                  minutes <= 0 &&
                  overview.balanceUsd == '0.00' &&
                  overview.paymentsEnabled)
                _infoPill('Top up to start a live tutorial'),
            ],
          ),
        ],
      ),
    );
  }

  Widget _infoPill(String label) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 7),
      decoration: BoxDecoration(
        color: AppColors.glassTint.withValues(alpha: 0.09),
        borderRadius: BorderRadius.circular(AppRadius.capsule),
        border: Border.all(color: AppColors.glassTint.withValues(alpha: 0.14)),
      ),
      child: Text(
        label,
        style: const TextStyle(color: AppColors.white, fontSize: 12.5),
      ),
    );
  }

  Widget _sectionLabel(String label) {
    return Text(
      label.toUpperCase(),
      style: TextStyle(
        color: AppColors.primary.withValues(alpha: 0.6),
        fontSize: 11,
        fontWeight: FontWeight.w600,
        letterSpacing: 1.4,
      ),
    );
  }

  Widget _currencyTogglePill(String label, String currency) {
    final selected = _topupCurrency == currency;
    return Expanded(
      child: Semantics(
        button: true,
        selected: selected,
        label: label,
        child: GestureDetector(
          key: ValueKey<String>('wallet-currency-$currency'),
          onTap: () => setState(() {
            _topupCurrency = currency;
            _selectedAmount = _isUsd ? '10' : '500';
            _customAmountController.clear();
          }),
          child: Container(
            padding: const EdgeInsets.symmetric(vertical: 11),
            decoration: BoxDecoration(
              color: selected ? AppColors.primary : AppColors.softWhite,
              borderRadius: BorderRadius.circular(AppRadius.capsule),
              border: Border.all(
                color: selected ? AppColors.primary : AppColors.silver,
              ),
            ),
            child: Text(
              label,
              textAlign: TextAlign.center,
              style: TextStyle(
                color: selected ? AppColors.pureWhite : AppColors.primary,
                fontSize: 13,
                fontWeight: FontWeight.w600,
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _topUpSection() {
    final selectedIsPreset = _amountPresets.contains(_selectedAmount);
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        _sectionLabel('Top-up currency'),
        const SizedBox(height: AppSpacing.md),
        Row(
          children: <Widget>[
            _currencyTogglePill('NGN · Bank transfer', 'NGN'),
            const SizedBox(width: 10),
            _currencyTogglePill(r'USD · Card', 'USD'),
          ],
        ),
        const SizedBox(height: AppSpacing.lg),
        _sectionLabel('Top-up amount'),
        const SizedBox(height: AppSpacing.md),
        Row(
          children: _amountPresets
              .map((amount) => Expanded(child: _amountPill(amount)))
              .expand((widget) => <Widget>[widget, const SizedBox(width: 8)])
              .take(_amountPresets.length * 2 - 1)
              .toList(),
        ),
        const SizedBox(height: AppSpacing.md),
        TextField(
          controller: _customAmountController,
          keyboardType: const TextInputType.numberWithOptions(decimal: true),
          style: const TextStyle(color: AppColors.darkGraphite, fontSize: 15),
          decoration: InputDecoration(
            prefixText: '$_currencySymbol ',
            prefixStyle:
                const TextStyle(color: AppColors.primaryMid, fontSize: 15),
            hintText: selectedIsPreset ? 'Other amount' : _selectedAmount,
            hintStyle: const TextStyle(color: AppColors.primaryMid),
            filled: true,
            fillColor: AppColors.pureWhite.withValues(alpha: 0.65),
            contentPadding:
                const EdgeInsets.symmetric(horizontal: 16, vertical: 15),
            enabledBorder: OutlineInputBorder(
              borderRadius: BorderRadius.circular(16),
              borderSide: BorderSide(
                color: AppColors.primary.withValues(alpha: 0.15),
              ),
            ),
            focusedBorder: OutlineInputBorder(
              borderRadius: BorderRadius.circular(16),
              borderSide: BorderSide(
                color: AppColors.primary.withValues(alpha: 0.55),
                width: 1.4,
              ),
            ),
          ),
          onChanged: (value) => setState(() => _selectedAmount = value.trim()),
        ),
        const SizedBox(height: 6),
        Text(
          _isUsd
              ? 'You will pay by card in USD on the secure Bachs checkout.'
              : 'You will receive a one-time account number for the exact amount. '
                  'Send the transfer from any Nigerian bank app.',
          style: const TextStyle(
              color: AppColors.mediumGraphite, fontSize: 12.5, height: 1.5),
        ),
        const SizedBox(height: AppSpacing.lg),
        Container(
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(16),
            boxShadow: AppShadows.primaryAction,
          ),
          child: FilledButton(
            onPressed: _busy ? null : _topUp,
            style: FilledButton.styleFrom(
              minimumSize: const Size.fromHeight(52),
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(16),
              ),
            ),
            child: _busy
                ? const SizedBox(
                    width: 18,
                    height: 18,
                    child: CircularProgressIndicator(strokeWidth: 2),
                  )
                : Text(
                    _selectedAmount.isEmpty
                        ? (_isUsd ? 'Top up by card' : 'Top up by bank transfer')
                        : (_isUsd
                            ? 'Top up \$$_selectedAmount by card'
                            : 'Top up ${_naira(_selectedAmount)} by bank transfer'),
                    style: const TextStyle(
                        fontSize: 15, fontWeight: FontWeight.w600),
                  ),
          ),
        ),
        const SizedBox(height: 10),
        const Row(
          mainAxisAlignment: MainAxisAlignment.center,
          children: <Widget>[
            PwonyIcon(PwonyIconKind.passwordSecurity,
                size: 14, color: AppColors.mediumGraphite),
            SizedBox(width: 6),
            Flexible(
              child: Text(
                'Secured by Bachs · credited after settlement',
                style:
                    TextStyle(color: AppColors.mediumGraphite, fontSize: 11.5),
              ),
            ),
          ],
        ),
      ],
    );
  }

  Widget _amountPill(String amount) {
    final selected =
        _selectedAmount == amount && _customAmountController.text.isEmpty;
    return Semantics(
      button: true,
      selected: selected,
      label: _isUsd ? 'Top up $amount dollars' : 'Top up $amount naira',
      child: GestureDetector(
        onTap: () {
          setState(() {
            _selectedAmount = amount;
            _customAmountController.clear();
          });
        },
        child: AnimatedContainer(
          duration: const Duration(milliseconds: 180),
          curve: Curves.easeOut,
          height: 44,
          alignment: Alignment.center,
          decoration: BoxDecoration(
            gradient: selected
                ? const LinearGradient(
                    begin: Alignment.topLeft,
                    end: Alignment.bottomRight,
                    colors: <Color>[AppColors.primary, AppColors.primaryMid],
                  )
                : null,
            color:
                selected ? null : AppColors.pureWhite.withValues(alpha: 0.55),
            borderRadius: BorderRadius.circular(14),
            border: Border.all(
              color: selected
                  ? AppColors.white.withValues(alpha: 0.35)
                  : AppColors.primary.withValues(alpha: 0.14),
            ),
          ),
          child: Text(
            '$_currencySymbol$amount',
            style: TextStyle(
              color: selected ? AppColors.white : AppColors.primary,
              fontSize: 14.5,
              fontWeight: selected ? FontWeight.w600 : FontWeight.w500,
            ),
          ),
        ),
      ),
    );
  }

  Widget _historySection() {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        _sectionLabel('Recent activity'),
        const SizedBox(height: AppSpacing.md),
        if (_transactions.isEmpty)
          Container(
            padding: const EdgeInsets.all(16),
            decoration: BoxDecoration(
              color: AppColors.pureWhite.withValues(alpha: 0.55),
              borderRadius: BorderRadius.circular(16),
              border: Border.all(
                color: AppColors.primary.withValues(alpha: 0.10),
              ),
            ),
            child: const Text(
              'No wallet activity yet. Top-ups and live tutorials will appear here.',
              style: TextStyle(
                  color: AppColors.mediumGraphite, fontSize: 13, height: 1.5),
            ),
          )
        else
          ..._transactions.asMap().entries.map((entry) {
            final txn = entry.value;
            final isLast = entry.key == _transactions.length - 1;
            final isCredit = !txn.amountNgn.startsWith('-');
            return Column(
              children: <Widget>[
                Padding(
                  padding: const EdgeInsets.symmetric(vertical: 9),
                  child: Row(
                    children: <Widget>[
                      Container(
                        width: 34,
                        height: 34,
                        decoration: BoxDecoration(
                          shape: BoxShape.circle,
                          color: AppColors.pureWhite.withValues(alpha: 0.65),
                          border: Border.all(
                            color: AppColors.primary.withValues(alpha: 0.10),
                          ),
                        ),
                        alignment: Alignment.center,
                        child: Text(
                          isCredit ? '+' : '−',
                          style: TextStyle(
                            color: isCredit
                                ? AppColors.primary
                                : AppColors.mediumGraphite,
                            fontSize: 16,
                            fontWeight: FontWeight.w600,
                          ),
                        ),
                      ),
                      const SizedBox(width: 12),
                      Expanded(
                        child: Column(
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: <Widget>[
                            Text(
                              _transactionLabel(txn.type),
                              style: const TextStyle(
                                color: AppColors.darkGraphite,
                                fontSize: 14,
                                fontWeight: FontWeight.w500,
                              ),
                            ),
                            if (_formatDate(txn.createdAt)
                                .isNotEmpty) ...<Widget>[
                              const SizedBox(height: 2),
                              Text(
                                _formatDate(txn.createdAt),
                                style: const TextStyle(
                                  color: AppColors.mediumGraphite,
                                  fontSize: 12,
                                ),
                              ),
                            ],
                          ],
                        ),
                      ),
                      Text(
                        '${isCredit ? '+' : '-'}${txn.currencySymbol}${txn.displayAmount.replaceFirst('-', '')}',
                        style: TextStyle(
                          color: isCredit
                              ? AppColors.primary
                              : AppColors.mediumGraphite,
                          fontSize: 14.5,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                    ],
                  ),
                ),
                if (!isLast)
                  Divider(
                    height: 1,
                    color: AppColors.primary.withValues(alpha: 0.08),
                  ),
              ],
            );
          }),
      ],
    );
  }

  Widget _messageCard(String message, {required bool isError}) {
    return Container(
      padding: const EdgeInsets.all(14),
      decoration: BoxDecoration(
        color: AppColors.pureWhite.withValues(alpha: 0.55),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(
          color: AppColors.primary.withValues(alpha: isError ? 0.22 : 0.10),
        ),
      ),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          PwonyIcon(
            PwonyIconKind.info,
            size: 17,
            color: isError ? AppColors.primary : AppColors.primaryMid,
          ),
          const SizedBox(width: 10),
          Expanded(
            child: Text(
              message,
              style: TextStyle(
                color: isError
                    ? AppColors.darkGraphite
                    : AppColors.mediumGraphite,
                fontSize: 13,
                height: 1.5,
              ),
            ),
          ),
        ],
      ),
    );
  }
}

/// Shows the out-of-minutes alert. Returns `true` when the student tapped
/// **Top up wallet** (the caller then opens the wallet bottom sheet).
Future<bool> showInsufficientBalanceDialog(
  BuildContext context, {
  String? balanceNgn,
  String? pricePerMinuteNgn,
  String? balanceUsd,
  String? pricePerMinuteUsd,
}) async {
  final result = await showDialog<bool>(
    context: context,
    barrierDismissible: false,
    barrierColor: Colors.black.withValues(alpha: 0.55),
    builder: (dialogContext) => InsufficientBalanceDialog(
      balanceNgn: balanceNgn,
      pricePerMinuteNgn: pricePerMinuteNgn,
      balanceUsd: balanceUsd,
      pricePerMinuteUsd: pricePerMinuteUsd,
      onTopUp: () => Navigator.of(dialogContext).pop(true),
      onEndSession: () => Navigator.of(dialogContext).pop(false),
    ),
  );
  return result ?? false;
}

/// Translucent alert shown when the wallet cannot cover the next live
/// minute. The lesson has already been ended server-side and everything
/// taught so far is saved on the board/transcript.
class InsufficientBalanceDialog extends StatelessWidget {
  const InsufficientBalanceDialog({
    super.key,
    this.balanceNgn,
    this.pricePerMinuteNgn,
    this.balanceUsd,
    this.pricePerMinuteUsd,
    required this.onTopUp,
    required this.onEndSession,
  });

  final String? balanceNgn;
  final String? pricePerMinuteNgn;
  final String? balanceUsd;
  final String? pricePerMinuteUsd;
  final VoidCallback onTopUp;
  final VoidCallback onEndSession;

  @override
  Widget build(BuildContext context) {
    return Dialog(
      backgroundColor: Colors.transparent,
      elevation: 0,
      insetPadding: const EdgeInsets.symmetric(horizontal: 28),
      child: ClipRRect(
        borderRadius: BorderRadius.circular(AppRadius.xl),
        child: BackdropFilter(
          filter: ImageFilter.blur(sigmaX: 24, sigmaY: 24),
          child: Container(
            decoration: BoxDecoration(
              gradient: LinearGradient(
                begin: Alignment.topCenter,
                end: Alignment.bottomCenter,
                colors: <Color>[
                  AppColors.surfaceHigh.withValues(alpha: 0.88),
                  AppColors.background.withValues(alpha: 0.94),
                ],
              ),
              borderRadius: BorderRadius.circular(AppRadius.xl),
              border: Border.all(
                color: AppColors.glassTint.withValues(alpha: 0.16),
              ),
            ),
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
                        colors: <Color>[
                          AppColors.primary,
                          AppColors.primaryMid
                        ],
                      ),
                      borderRadius: BorderRadius.circular(18),
                      border: Border.all(
                        color: AppColors.glassTint.withValues(alpha: 0.25),
                      ),
                      boxShadow: AppShadows.primaryAction,
                    ),
                    child: const Center(
                      child: PwonyIcon(
                        PwonyIconKind.upgradePro,
                        size: 27,
                        color: AppColors.white,
                      ),
                    ),
                  ),
                ),
                const SizedBox(height: 18),
                const Text(
                  'Out of minutes',
                  textAlign: TextAlign.center,
                  style: TextStyle(
                    color: AppColors.white,
                    fontSize: 21,
                    fontWeight: FontWeight.w600,
                    letterSpacing: -0.3,
                  ),
                ),
                const SizedBox(height: 10),
                const Text(
                  'Your wallet balance cannot cover the next minute of this '
                  'live tutorial, so the session has ended. Everything you '
                  'learned is saved — top up to keep going.',
                  textAlign: TextAlign.center,
                  style: TextStyle(
                    color: AppColors.muted,
                    fontSize: 14,
                    height: 1.55,
                  ),
                ),
                if (balanceNgn != null ||
                    pricePerMinuteNgn != null ||
                    balanceUsd != null ||
                    pricePerMinuteUsd != null) ...<Widget>[
                  const SizedBox(height: 16),
                  Wrap(
                    alignment: WrapAlignment.center,
                    spacing: 8,
                    runSpacing: 8,
                    children: <Widget>[
                      if (balanceUsd != null) _pill('Balance \$$balanceUsd USD'),
                      if (pricePerMinuteUsd != null)
                        _pill('\$$pricePerMinuteUsd / minute'),
                      if (balanceUsd == null && balanceNgn != null)
                        _pill('Balance ₦$balanceNgn'),
                      if (balanceUsd == null && pricePerMinuteNgn != null)
                        _pill('₦$pricePerMinuteNgn / minute'),
                    ],
                  ),
                ],
                const SizedBox(height: 22),
                Container(
                  decoration: BoxDecoration(
                    borderRadius: BorderRadius.circular(16),
                    boxShadow: AppShadows.primaryAction,
                  ),
                  child: FilledButton(
                    onPressed: onTopUp,
                    style: FilledButton.styleFrom(
                      minimumSize: const Size.fromHeight(52),
                      shape: RoundedRectangleBorder(
                        borderRadius: BorderRadius.circular(16),
                      ),
                    ),
                    child: const Text(
                      'Top up wallet',
                      style:
                          TextStyle(fontSize: 15, fontWeight: FontWeight.w600),
                    ),
                  ),
                ),
                const SizedBox(height: 6),
                TextButton(
                  onPressed: onEndSession,
                  child: const Text('End session'),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }

  Widget _pill(String label) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 7),
      decoration: BoxDecoration(
        color: AppColors.glassTint.withValues(alpha: 0.09),
        borderRadius: BorderRadius.circular(AppRadius.capsule),
        border: Border.all(color: AppColors.glassTint.withValues(alpha: 0.14)),
      ),
      child: Text(
        label,
        style: const TextStyle(color: AppColors.white, fontSize: 12.5),
      ),
    );
  }
}
