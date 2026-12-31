import 'dart:convert' as convert;
import 'dart:ui';

import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;
import 'package:url_launcher/url_launcher.dart';

import '../../core/config.dart';
import '../../core/errors.dart';
import '../../core/formatters.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';
import '../../core/widgets/glass_widgets.dart';
import '../../core/widgets/clasrum_icons.dart';
import '../../main.dart';
import '../../services/auth_service.dart';
import '../../services/realtime_client.dart';
import '../subscription/subscription_screen.dart';
import '../subscription/subscription_service.dart';

/// Profile bottom drawer: account dashboard with wallet, billing, and settings.
class ProfileScreen extends StatefulWidget {
  const ProfileScreen({
    super.key,
    required this.config,
    required this.storage,
  });

  final AppConfig config;
  final AppStorage storage;

  @override
  State<ProfileScreen> createState() => _ProfileScreenState();
}

class _ProfileScreenState extends State<ProfileScreen> {
  static const Color _accent = Color(0xFFFF2D2D);

  Map<String, dynamic>? _student;
  BillingOverview? _billing;
  bool _loading = true;
  bool _billingLoading = true;
  String? _error;
  String? _billingError;
  bool _deleting = false;

  late final SubscriptionService _billingService;
  AuthService? _attachedAuth;
  bool _authListenerAttached = false;
  bool _loadRequested = false;

  @override
  void initState() {
    super.initState();
    _billingService = SubscriptionService(config: widget.config, storage: widget.storage);
  }

  @override
  void didChangeDependencies() {
    super.didChangeDependencies();
    if (!_authListenerAttached) {
      _attachedAuth = _auth;
      _attachedAuth?.addListener(_onAuthChanged);
      _authListenerAttached = true;
    }
    if (!_loadRequested) {
      _loadRequested = true;
      _loadAll();
    }
  }

  @override
  void dispose() {
    if (_authListenerAttached) {
      _attachedAuth?.removeListener(_onAuthChanged);
    }
    _billingService.close();
    super.dispose();
  }

  AuthService? get _auth => AuthScope.maybeOf(context)?.authService;
  String? get _token => _auth?.accessToken ?? widget.storage.token;

  Map<String, String> get _authHeaders {
    final token = _token;
    return <String, String>{
      if (token != null) 'Authorization': 'Bearer $token',
      'Content-Type': 'application/json',
    };
  }

  void _onAuthChanged() {
    if (_token != null && _student == null && !_loading) {
      _loadAll();
    }
  }

  Future<void> _handleAuthFailure() async {
    try {
      final realtime = RealtimeClientScope.maybeOf(context);
      if (realtime != null) await realtime.disconnect();
    } catch (_) {}
    if (!mounted) return;
    final auth = AuthScope.maybeOf(context)?.authService;
    if (auth != null) await auth.signOutExpiredSession();
  }

  Future<void> _loadAll() async {
    await Future.wait<void>([_loadMe(), _loadBilling()]);
  }

  Future<void> _loadMe() async {
    try {
      final token = _token;
      if (token == null) {
        if (mounted) setState(() => _loading = false);
        return;
      }
      final response = await http.get(widget.config.apiUri('/me'), headers: _authHeaders);
      if (!mounted) return;
      if (response.statusCode == 200) {
        final decoded = convert.jsonDecode(response.body);
        if (decoded is Map<String, dynamic>) {
          setState(() {
            _student = decoded;
            _error = null;
            _loading = false;
          });
        } else {
          setState(() {
            _loading = false;
            _error = 'Unable to load profile.';
          });
        }
      } else if (response.statusCode == 401 || response.statusCode == 403) {
        await _handleAuthFailure();
        if (mounted) {
          setState(() {
            _student = null;
            _loading = false;
            _error = 'Unable to load profile from the server. Please try again later.';
          });
        }
      } else {
        setState(() {
          _loading = false;
          _error = 'Unable to load profile.';
        });
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _loading = false;
          _error = friendlyErrorMessage(e);
        });
      }
    }
  }

  Future<void> _loadBilling() async {
    if (mounted) setState(() => _billingLoading = true);
    try {
      final overview = await _billingService.fetchOverview();
      if (!mounted) return;
      setState(() {
        _billing = overview;
        _billingError = null;
        _billingLoading = false;
      });
    } on SubscriptionServiceException catch (e) {
      if (!mounted) return;
      setState(() {
        _billingError = e.message;
        _billingLoading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _billingError = friendlyErrorMessage(e);
        _billingLoading = false;
      });
    }
  }

  Future<void> _signOut() async {
    try {
      final realtime = RealtimeClientScope.maybeOf(context);
      if (realtime != null) await realtime.disconnect();
    } catch (_) {}
    if (!mounted) return;
    final auth = AuthScope.maybeOf(context)?.authService;
    if (auth != null) {
      await auth.signOut();
    } else {
      await widget.storage.clearUserScopedData();
    }
  }

  Future<void> _deleteMyData() async {
    final confirmed = await showDialog<bool>(
          context: context,
          barrierColor: Colors.black.withValues(alpha: 0.55),
          builder: (context) => AlertDialog(
            backgroundColor: AppColors.pureWhite,
            surfaceTintColor: Colors.transparent,
            title: const Text('Delete all your data?', style: TextStyle(color: AppColors.primary)),
            content: const Text(
              'This permanently removes your lessons, transcripts, board history, notes and learning memory. It cannot be undone.',
              style: TextStyle(color: AppColors.darkGraphite),
            ),
            actions: <Widget>[
              TextButton(
                onPressed: () => Navigator.pop(context, false),
                style: TextButton.styleFrom(foregroundColor: AppColors.primary),
                child: const Text('Cancel'),
              ),
              FilledButton(
                onPressed: () => Navigator.pop(context, true),
                style: FilledButton.styleFrom(
                  backgroundColor: _accent,
                  foregroundColor: AppColors.white,
                ),
                child: const Text('Delete'),
              ),
            ],
          ),
        ) ??
        false;
    if (!confirmed) return;
    setState(() {
      _deleting = true;
      _error = null;
    });
    try {
      final token = _token;
      if (token == null) throw ApiException.unauthorized();
      final response = await http.delete(
        widget.config.apiUri('/me/data'),
        headers: _authHeaders,
        body: convert.jsonEncode(<String, dynamic>{'confirm': true}),
      );
      if (!mounted) return;
      if (response.statusCode == 200) {
        final messenger = ScaffoldMessenger.maybeOf(context);
        final realtime = RealtimeClientScope.maybeOf(context);
        final auth = AuthScope.maybeOf(context)?.authService;
        messenger?.showSnackBar(const SnackBar(content: Text('All data deleted.')));
        try {
          if (realtime != null) await realtime.disconnect();
        } catch (_) {}
        if (auth != null) {
          await auth.signOut();
        } else {
          await widget.storage.clearUserScopedData();
        }
        if (mounted) setState(() => _deleting = false);
      } else {
        Map<String, dynamic> body = const <String, dynamic>{};
        try {
          final decoded = convert.jsonDecode(response.body);
          if (decoded is Map<String, dynamic>) body = decoded;
        } catch (_) {}
        final exc = ApiException.fromEnvelope(statusCode: response.statusCode, body: body);
        if (exc.isAuthFailure) {
          await _handleAuthFailure();
          return;
        }
        setState(() {
          _error = exc.friendlyMessage;
          _deleting = false;
        });
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _error = friendlyErrorMessage(e);
          _deleting = false;
        });
      }
    }
  }

  Future<void> _openPlans() async {
    await showSubscriptionBottomSheet(context, config: widget.config, storage: widget.storage);
    if (mounted) await _loadBilling();
  }

  Future<void> _showTopup() async {
    final result = await showModalBottomSheet<bool>(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (ctx) => _TopupSheet(
        billingService: _billingService,
        onOpenCheckout: _launchCheckout,
        currency: _billing?.currency ?? 'USD',
      ),
    );
    if (result == true && mounted) {
      await _loadBilling();
    }
  }

  Future<bool> _launchCheckout(Uri uri) async {
    try {
      return await launchUrl(uri, mode: LaunchMode.externalApplication);
    } catch (_) {
      return false;
    }
  }

  @override
  Widget build(BuildContext context) {
    if (_loading) {
      return ConstrainedBox(
        constraints: const BoxConstraints(maxHeight: 320),
        child: const Center(child: CircularProgressIndicator(strokeWidth: 2, color: AppColors.primary)),
      );
    }
    return RefreshIndicator(
      color: _accent,
      onRefresh: _loadAll,
      child: ListView(
        padding: const EdgeInsets.fromLTRB(20, 6, 20, 28),
        children: <Widget>[
          _buildHeader(),
          const SizedBox(height: 18),
          _walletCard(),
          const SizedBox(height: 14),
          _subscriptionCard(),
          const SizedBox(height: 14),
          _paymentHistoryCard(),
          const SizedBox(height: 14),
          _accountCard(),
          const SizedBox(height: 14),
          _settingsCard(),
          if (_error != null) ...[
            const SizedBox(height: 12),
            Text(_error!, style: const TextStyle(color: _accent, fontSize: 12.5)),
          ],
        ],
      ),
    );
  }

  Widget _buildHeader() {
    final name = _student?['display_name'] as String? ?? 'Profile';
    final email = _student?['email'] as String?;
    return Row(
      children: <Widget>[
        Container(
          width: 52,
          height: 52,
          decoration: BoxDecoration(
            shape: BoxShape.circle,
            color: AppColors.softWhite,
            border: Border.all(color: AppColors.silver),
          ),
          child: const ClasrumIcon(ClasrumIconKind.profile, color: AppColors.primary, size: 24),
        ),
        const SizedBox(width: 14),
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: <Widget>[
              Text(name, style: const TextStyle(color: AppColors.primary, fontSize: 20, fontWeight: FontWeight.w700, letterSpacing: -0.2)),
              if (email != null && email.isNotEmpty) ...[
                const SizedBox(height: 2),
                Text(email, style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 13)),
              ],
            ],
          ),
        ),
      ],
    );
  }

  Widget _walletCard() {
    final wallet = _billing?.wallet;
    final totalSeconds = wallet?.totalSeconds ?? 0;
    final hours = totalSeconds / 3600.0;
    final money = hours * 13.0; // display equivalent based on $13/hour tutoring rate
    final moneyLabel = '\$${money.toStringAsFixed(2)}';
    final timeLabel = _formatHoursAvailable(totalSeconds);

    return GlassContainer(
      light: true,
      radius: 22,
      padding: const EdgeInsets.all(18),
      blurSigma: 14,
      backgroundOpacity: 0.78,
      borderOpacity: 0.85,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Row(
            children: <Widget>[
              Container(
                width: 28,
                height: 28,
                decoration: BoxDecoration(
                  color: _accent.withValues(alpha: 0.10),
                  borderRadius: BorderRadius.circular(8),
                ),
                child: const Icon(Icons.account_balance_wallet_outlined, size: 15, color: _accent),
              ),
              const SizedBox(width: 10),
              const Text('WALLET BALANCE', style: TextStyle(color: AppColors.mediumGraphite, fontSize: 11, fontWeight: FontWeight.w700, letterSpacing: 0.8)),
              const Spacer(),
              if (_billingLoading)
                const SizedBox(width: 14, height: 14, child: CircularProgressIndicator(strokeWidth: 1.8, color: AppColors.primary)),
            ],
          ),
          const SizedBox(height: 16),
          Text(moneyLabel, style: const TextStyle(color: AppColors.primary, fontSize: 34, fontWeight: FontWeight.w800, letterSpacing: -1.0, height: 1.0)),
          const SizedBox(height: 6),
          Text(timeLabel, style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 13, fontWeight: FontWeight.w500)),
          if (_billingError != null) ...[
            const SizedBox(height: 8),
            Text(_billingError!, style: const TextStyle(color: _accent, fontSize: 11.5)),
          ],
          const SizedBox(height: 18),
          Row(
            children: <Widget>[
              Expanded(
                child: Text(
                  'Tutoring credit for live lessons',
                  style: TextStyle(color: AppColors.mediumGraphite.withValues(alpha: 0.9), fontSize: 11.5),
                ),
              ),
              SizedBox(
                height: 40,
                child: FilledButton(
                  onPressed: _showTopup,
                  style: FilledButton.styleFrom(
                    backgroundColor: const Color(0xFF111111),
                    foregroundColor: Colors.white,
                    padding: const EdgeInsets.symmetric(horizontal: 20),
                    shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(999)),
                    elevation: 0,
                  ),
                  child: const Text('Top Up', style: TextStyle(fontSize: 13, fontWeight: FontWeight.w700)),
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  String _formatHoursAvailable(int totalSeconds) {
    if (totalSeconds <= 0) return 'No tutoring time available';
    final hours = totalSeconds ~/ 3600;
    final minutes = (totalSeconds % 3600) ~/ 60;
    if (hours > 0 && minutes > 0) return '$hours h $minutes min available';
    if (hours > 0) return hours == 1 ? '1 hour available' : '$hours hours available';
    return minutes == 1 ? '1 minute available' : '$minutes minutes available';
  }

  Widget _subscriptionCard() {
    final sub = _billing?.subscription;
    final planName = _planDisplayName(sub?.planCode);
    final status = sub?.status ?? 'none';
    final isActive = sub?.entitled == true;
    final interval = _intervalForPlan(sub?.planCode);
    final renews = sub?.currentPeriodEnd;

    return _group(
      title: 'Subscription',
      child: Column(
        children: <Widget>[
          _infoRow('Plan', isActive ? planName : 'No active plan'),
          _divider(),
          _infoRow('Status', _statusLabel(status)),
          _divider(),
          _infoRow('Billing', isActive ? interval : '—'),
          _divider(),
          _infoRow(
            isActive ? 'Renews / expires' : 'Next renewal',
            renews != null ? _formatDate(renews) : '—',
          ),
          _divider(),
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 10, 16, 14),
            child: Row(
              children: <Widget>[
                Expanded(
                  child: Text(
                    isActive ? 'Manage your plan and billing cycle.' : 'Get a plan to start live tutoring.',
                    style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 12.5, height: 1.4),
                  ),
                ),
                const SizedBox(width: 12),
                TextButton(
                  onPressed: _openPlans,
                  style: TextButton.styleFrom(
                    foregroundColor: _accent,
                    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
                  ),
                  child: Text(isActive ? 'Manage plan' : 'Explore plans', style: const TextStyle(fontWeight: FontWeight.w700)),
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  String _planDisplayName(String? code) {
    if (code == null || code.isEmpty) return 'No plan';
    final base = code.endsWith('_yearly') ? code.substring(0, code.length - 7) : code;
    if (base.isEmpty) return code;
    return base[0].toUpperCase() + base.substring(1);
  }

  String _intervalForPlan(String? code) {
    if (code == null) return '—';
    if (code.endsWith('_yearly')) return 'Yearly';
    return 'Monthly';
  }

  String _statusLabel(String status) {
    switch (status.toLowerCase()) {
      case 'active':
        return 'Active';
      case 'trialing':
        return 'Trialing';
      case 'past_due':
        return 'Past due';
      case 'canceled':
        return 'Canceled';
      case 'paused':
        return 'Paused';
      case 'expired':
        return 'Expired';
      case 'incomplete':
        return 'Incomplete';
      case 'none':
        return 'No subscription';
      default:
        return status;
    }
  }

  Widget _paymentHistoryCard() {
    final history = _billing?.history ?? const <PaymentRecord>[];
    return _group(
      title: 'Payment history',
      child: Column(
        children: <Widget>[
          if (_billingLoading && history.isEmpty)
            const Padding(
              padding: EdgeInsets.all(20),
              child: Center(child: CircularProgressIndicator(strokeWidth: 2, color: AppColors.primary)),
            )
          else if (history.isEmpty)
            const Padding(
              padding: EdgeInsets.fromLTRB(16, 18, 16, 18),
              child: Align(
                alignment: Alignment.centerLeft,
                child: Text(
                  'No payments yet. Subscription and wallet top-up payments will appear here.',
                  style: TextStyle(color: AppColors.mediumGraphite, fontSize: 13, height: 1.45),
                ),
              ),
            )
          else
            for (var i = 0; i < history.length; i++) ...<Widget>[
              _paymentRow(history[i]),
              if (i != history.length - 1) _divider(),
            ],
        ],
      ),
    );
  }

  Widget _paymentRow(PaymentRecord p) {
    final isTopup = p.kind == 'topup';
    final title = isTopup ? 'Wallet top-up' : _planDisplayName(p.planCode) == 'No plan' ? 'Subscription' : '${_planDisplayName(p.planCode)} subscription';
    final date = _formatDate(p.paidAt ?? p.createdAt);
    final amount = _formatMoney(p.amountMinor, p.currency);
    final status = p.status.toLowerCase();
    final statusColor = _statusColor(status);
    final typeLabel = isTopup ? 'Top-up' : 'Subscription';

    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 13),
      child: Row(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Container(
            width: 34,
            height: 34,
            decoration: BoxDecoration(
              color: AppColors.softWhite,
              borderRadius: BorderRadius.circular(10),
              border: Border.all(color: AppColors.silver),
            ),
            child: Icon(
              isTopup ? Icons.account_balance_wallet_outlined : Icons.workspace_premium_outlined,
              size: 16,
              color: AppColors.primary,
            ),
          ),
          const SizedBox(width: 12),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Text(title, style: const TextStyle(color: AppColors.primary, fontSize: 13.5, fontWeight: FontWeight.w600)),
                const SizedBox(height: 3),
                Text('$date · $typeLabel', style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 11.5)),
              ],
            ),
          ),
          const SizedBox(width: 10),
          Column(
            crossAxisAlignment: CrossAxisAlignment.end,
            children: <Widget>[
              Text(amount, style: const TextStyle(color: AppColors.primary, fontSize: 13.5, fontWeight: FontWeight.w700)),
              const SizedBox(height: 4),
              Container(
                padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 3),
                decoration: BoxDecoration(
                  color: statusColor.withValues(alpha: 0.10),
                  borderRadius: BorderRadius.circular(999),
                ),
                child: Text(
                  _paymentStatusLabel(status),
                  style: TextStyle(color: statusColor, fontSize: 10, fontWeight: FontWeight.w700),
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Color _statusColor(String status) {
    switch (status) {
      case 'paid':
      case 'successful':
      case 'succeeded':
        return const Color(0xFF1F9D55);
      case 'failed':
        return const Color(0xFFE53935);
      case 'pending':
      case 'initiated':
        return const Color(0xFFF59E0B);
      case 'refunded':
      case 'disputed':
      case 'abandoned':
      case 'canceled':
        return const Color(0xFF6B7280);
      default:
        return const Color(0xFF6B7280);
    }
  }

  String _paymentStatusLabel(String status) {
    switch (status) {
      case 'paid':
      case 'successful':
      case 'succeeded':
        return 'Successful';
      case 'initiated':
        return 'Initiated';
      case 'pending':
        return 'Pending';
      case 'failed':
        return 'Failed';
      case 'abandoned':
        return 'Abandoned';
      case 'refunded':
        return 'Refunded';
      case 'disputed':
        return 'Disputed';
      case 'canceled':
        return 'Canceled';
      default:
        if (status.isEmpty) return 'Unknown';
        return status[0].toUpperCase() + status.substring(1);
    }
  }

  Widget _accountCard() {
    final name = _student?['display_name'] as String? ?? '—';
    final email = _student?['email'] as String? ?? '—';
    return _group(
      title: 'Account information',
      child: Column(
        children: <Widget>[
          _infoRow('Name', name),
          _divider(),
          _infoRow('Email', email),
        ],
      ),
    );
  }

  Widget _settingsCard() {
    final level = levelLabel(_student?['default_level'] as String? ?? widget.storage.defaultLearningLevel ?? 'beginner');
    final duration = durationLabel((_student?['default_duration_minutes'] as int?) ?? widget.storage.defaultDurationMinutes ?? 30);
    return _group(
      title: 'Settings & preferences',
      child: Column(
        children: <Widget>[
          _infoRow('Learning level', level),
          _divider(),
          _infoRow('Session duration', duration),
          _divider(),
          _actionRow(
            icon: ClasrumIconKind.logout,
            label: 'Sign out',
            onTap: _signOut,
          ),
          _divider(),
          _actionRow(
            icon: ClasrumIconKind.delete,
            label: _deleting ? 'Deleting data…' : 'Delete all my data',
            subtitle: 'Removes lessons, transcripts, board history, notes and memory.',
            onTap: _deleting ? null : _deleteMyData,
            showChevron: !_deleting,
            labelColor: _accent,
            iconColor: _accent,
            trailing: _deleting
                ? const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2, color: _accent))
                : null,
          ),
        ],
      ),
    );
  }

  Widget _group({required String title, required Widget child}) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: <Widget>[
        Padding(
          padding: const EdgeInsets.only(left: 4, bottom: 8),
          child: Text(title, style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 13, fontWeight: FontWeight.w600)),
        ),
        GlassContainer(
          light: true,
          radius: 20,
          padding: EdgeInsets.zero,
          blurSigma: 12,
          backgroundOpacity: 0.84,
          borderOpacity: 0.9,
          child: child,
        ),
      ],
    );
  }

  Widget _infoRow(String label, String value) {
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
      child: Row(
        children: <Widget>[
          Expanded(child: Text(label, style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 14))),
          const SizedBox(width: 12),
          Flexible(
            child: Text(value, textAlign: TextAlign.right, style: const TextStyle(color: AppColors.primary, fontSize: 14, fontWeight: FontWeight.w500)),
          ),
        ],
      ),
    );
  }

  Widget _actionRow({
    required ClasrumIconKind icon,
    required String label,
    String? subtitle,
    VoidCallback? onTap,
    bool showChevron = true,
    Widget? trailing,
    Color? labelColor,
    Color? iconColor,
  }) {
    final enabled = onTap != null;
    final color = labelColor ?? (enabled ? AppColors.darkGraphite : AppColors.lightGraphite);
    return Material(
      type: MaterialType.transparency,
      child: InkWell(
        onTap: onTap,
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
          child: Row(
            children: <Widget>[
              ClasrumIcon(icon, size: 20, color: iconColor ?? (enabled ? AppColors.primary : AppColors.lightGraphite)),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: <Widget>[
                    Text(label, style: TextStyle(color: color, fontSize: 14, fontWeight: FontWeight.w500)),
                    if (subtitle != null) ...[
                      const SizedBox(height: 2),
                      Text(subtitle, style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 12, height: 1.4)),
                    ],
                  ],
                ),
              ),
              if (trailing != null)
                trailing
              else if (showChevron)
                ClasrumIcon(ClasrumIconKind.chevronRight, size: 18, color: enabled ? AppColors.primary : AppColors.lightGraphite),
            ],
          ),
        ),
      ),
    );
  }

  Widget _divider() => Divider(height: 1, thickness: 1, indent: 16, endIndent: 16, color: AppColors.silver);

  String _formatDate(String? iso) {
    if (iso == null || iso.isEmpty) return '—';
    try {
      final dt = DateTime.parse(iso).toLocal();
      const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
      return '${months[dt.month - 1]} ${dt.day}, ${dt.year}';
    } catch (_) {
      return iso.length >= 10 ? iso.substring(0, 10) : iso;
    }
  }

  String _formatMoney(int minor, String currency) {
    const symbols = <String, String>{'USD': r'$', 'GBP': '£', 'EUR': '€', 'NGN': '₦'};
    final symbol = symbols[currency.toUpperCase()] ?? '${currency.toUpperCase()} ';
    final whole = minor.abs() ~/ 100;
    final cents = (minor.abs() % 100).toString().padLeft(2, '0');
    return '$symbol$whole.$cents';
  }
}

class _TopupSheet extends StatefulWidget {
  const _TopupSheet({required this.billingService, required this.onOpenCheckout, this.currency = 'USD'});

  final SubscriptionService billingService;
  final Future<bool> Function(Uri uri) onOpenCheckout;
  final String currency;

  @override
  State<_TopupSheet> createState() => _TopupSheetState();
}

class _TopupSheetState extends State<_TopupSheet> {
  static const Color _accent = Color(0xFFFF2D2D);

  late final bool _isNgn = widget.currency.toUpperCase() == 'NGN';
  late final List<int> _quickAmounts = _isNgn ? <int>[2000, 5000, 10000, 20000, 50000] : <int>[13, 26, 39, 65, 100];
  late final int _minAmount = _isNgn ? 2000 : 13;
  late final String _symbol = _isNgn ? '₦' : r'$';
  late final String _currencyLabel = _isNgn ? 'NGN' : 'USD';

  late final TextEditingController _amountController = TextEditingController(text: _minAmount.toString());
  bool _busy = false;
  String? _error;

  @override
  void dispose() {
    _amountController.dispose();
    super.dispose();
  }

  double? get _amount {
    final raw = _amountController.text.trim().replaceAll(',', '');
    if (raw.isEmpty) return null;
    return double.tryParse(raw);
  }

  void _selectAmount(int usd) {
    setState(() {
      _amountController.text = usd.toString();
      _error = null;
    });
  }

  Future<void> _continue() async {
    final amount = _amount;
    if (amount == null || amount.isNaN || amount.isInfinite) {
      setState(() => _error = 'Enter a valid amount.');
      return;
    }
    if (amount < _minAmount) {
      setState(() => _error = 'Minimum top-up is $_symbol$_minAmount $_currencyLabel.');
      return;
    }
    final max = _isNgn ? 500000 : 500;
    if (amount > max) {
      setState(() => _error = 'For amounts over $_symbol$max, please contact support.');
      return;
    }
    // Validate at most 2 decimal places.
    final cents = (amount * 100).round();
    if ((cents / 100.0 - amount).abs() > 0.001) {
      setState(() => _error = 'Enter a valid USD amount.');
      return;
    }

    setState(() {
      _busy = true;
      _error = null;
    });
    try {
      final intent = await widget.billingService.createWalletTopup(cents / 100.0, currency: _currencyLabel);
      final url = intent.checkoutUrl;
      if (url == null || url.isEmpty) {
        throw const SubscriptionServiceException('Payment page was not available. Please try again.');
      }
      final opened = await widget.onOpenCheckout(Uri.parse(url));
      if (!opened) {
        throw const SubscriptionServiceException('Could not open the payment page. Please try again.');
      }
      if (!mounted) return;
      final messenger = ScaffoldMessenger.of(context);
      Navigator.of(context).pop(true);
      messenger.showSnackBar(
        const SnackBar(content: Text('Complete payment in your browser. Your wallet updates after confirmation.')),
      );
    } on SubscriptionServiceException catch (e) {
      if (mounted) setState(() => _error = e.message);
    } catch (e) {
      if (mounted) setState(() => _error = 'Could not start checkout. Please try again.');
    } finally {
      if (mounted) setState(() => _busy = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    final bottomInset = MediaQuery.of(context).viewInsets.bottom;
    final selected = _amount;
    return Padding(
      padding: EdgeInsets.only(bottom: bottomInset),
      child: ClipRRect(
        borderRadius: const BorderRadius.vertical(top: Radius.circular(28)),
        child: BackdropFilter(
          filter: ImageFilter.blur(sigmaX: 20, sigmaY: 20),
          child: Container(
            padding: const EdgeInsets.fromLTRB(20, 14, 20, 24),
            decoration: BoxDecoration(
              color: Colors.white.withValues(alpha: 0.88),
              borderRadius: const BorderRadius.vertical(top: Radius.circular(28)),
              border: Border.all(color: Colors.white.withValues(alpha: 0.7)),
            ),
            child: SafeArea(
              top: false,
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: <Widget>[
                  Center(
                    child: Container(
                      width: 42,
                      height: 4,
                      decoration: BoxDecoration(
                        color: Colors.black.withValues(alpha: 0.12),
                        borderRadius: BorderRadius.circular(999),
                      ),
                    ),
                  ),
                  const SizedBox(height: 18),
                  const Text('Top up wallet', style: TextStyle(color: Color(0xFF111111), fontSize: 20, fontWeight: FontWeight.w800, letterSpacing: -0.3)),
                  const SizedBox(height: 6),
                  const Text('Add tutoring credit to your wallet. Funds are used for live lessons.', style: TextStyle(color: Color(0xFF636366), fontSize: 13, height: 1.45)),
                  const SizedBox(height: 18),
                  const Text('Amount', style: TextStyle(color: Color(0xFF111111), fontSize: 12.5, fontWeight: FontWeight.w600)),
                  const SizedBox(height: 8),
                  Container(
                    decoration: BoxDecoration(
                      color: Colors.white.withValues(alpha: 0.75),
                      borderRadius: BorderRadius.circular(16),
                      border: Border.all(color: Colors.black.withValues(alpha: 0.08)),
                    ),
                    padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 4),
                    child: Row(
                      children: <Widget>[
                        Text(_currencyLabel, style: const TextStyle(color: Color(0xFF111111), fontSize: 14, fontWeight: FontWeight.w700)),
                        const SizedBox(width: 10),
                        Container(width: 1, height: 24, color: Colors.black.withValues(alpha: 0.08)),
                        const SizedBox(width: 10),
                        Text(_symbol, style: const TextStyle(color: Color(0xFF636366), fontSize: 18, fontWeight: FontWeight.w600)),
                        const SizedBox(width: 6),
                        Expanded(
                          child: TextField(
                            controller: _amountController,
                            keyboardType: const TextInputType.numberWithOptions(decimal: true),
                            onChanged: (_) => setState(() => _error = null),
                            style: const TextStyle(color: Color(0xFF111111), fontSize: 20, fontWeight: FontWeight.w700),
                            decoration: const InputDecoration(
                              border: InputBorder.none,
                              hintText: '13.00',
                              hintStyle: TextStyle(color: Color(0xFFB0B0B5)),
                              isDense: true,
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
                  const SizedBox(height: 14),
                  Wrap(
                    spacing: 8,
                    runSpacing: 8,
                    children: _quickAmounts.map((amount) {
                      final isSelected = selected != null && selected.round() == amount && (selected - amount).abs() < 0.01;
                      return GestureDetector(
                        onTap: () => _selectAmount(amount),
                        child: AnimatedContainer(
                          duration: const Duration(milliseconds: 160),
                          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 10),
                          decoration: BoxDecoration(
                            color: isSelected ? _accent.withValues(alpha: 0.08) : Colors.white.withValues(alpha: 0.7),
                            borderRadius: BorderRadius.circular(999),
                            border: Border.all(color: isSelected ? _accent : Colors.black.withValues(alpha: 0.10), width: isSelected ? 1.5 : 1),
                          ),
                          child: Text(
                            '$_symbol$amount',
                            style: TextStyle(
                              color: isSelected ? _accent : const Color(0xFF111111),
                              fontSize: 13,
                              fontWeight: FontWeight.w700,
                            ),
                          ),
                        ),
                      );
                    }).toList(growable: false),
                  ),
                  const SizedBox(height: 16),
                  Container(
                    width: double.infinity,
                    padding: const EdgeInsets.all(12),
                    decoration: BoxDecoration(
                      color: const Color(0xFFF7F7F8),
                      borderRadius: BorderRadius.circular(14),
                    ),
                    child: Text(
                      _isNgn
                          ? 'NGN $_minAmount gives you approximately one hour of live tutoring.'
                          : '\$13 gives you approximately one hour of live tutoring.',
                      style: const TextStyle(color: Color(0xFF636366), fontSize: 12.5, height: 1.4),
                    ),
                  ),
                  if (_error != null) ...[
                    const SizedBox(height: 10),
                    Text(_error!, style: const TextStyle(color: _accent, fontSize: 12.5)),
                  ],
                  const SizedBox(height: 18),
                  SizedBox(
                    width: double.infinity,
                    height: 52,
                    child: FilledButton(
                      onPressed: _busy ? null : _continue,
                      style: FilledButton.styleFrom(
                        backgroundColor: const Color(0xFF111111),
                        foregroundColor: Colors.white,
                        disabledBackgroundColor: const Color(0xFF111111).withValues(alpha: 0.45),
                        shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(16)),
                        elevation: 0,
                      ),
                      child: _busy
                          ? const SizedBox(width: 18, height: 18, child: CircularProgressIndicator(strokeWidth: 2.2, color: Colors.white))
                          : const Text('Continue to Payment', style: TextStyle(fontSize: 14.5, fontWeight: FontWeight.w700)),
                    ),
                  ),
                  const SizedBox(height: 8),
                  const Center(
                    child: Text('Secure hosted checkout by Paystack', style: TextStyle(color: Color(0xFF8E8E93), fontSize: 11)),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}
