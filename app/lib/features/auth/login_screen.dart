import 'dart:math' as math;

import 'package:flutter/foundation.dart' show kIsWeb;
import 'package:flutter/material.dart';
import 'package:flutter_svg/flutter_svg.dart';
import 'package:supabase_flutter/supabase_flutter.dart';

import '../../core/theme.dart';
import '../../core/widgets/pwony_icons.dart';
import '../../main.dart';
import '../../services/auth_service.dart';
import 'auth_widgets.dart';
import 'forgot_password_screen.dart';
import 'register_screen.dart';
import 'verify_email_screen.dart';

/// Minimum touch target height required by the reference form.
const double _fieldHeight = 52;

/// Google sign-in is disabled until a Google Play/Cloud project exists.
/// Flip to true to restore the "Continue with Google" button.
const bool _googleSignInEnabled = false;

/// Deep-link target used by the Supabase OAuth browser round-trip on mobile.
const String _oauthRedirect = 'com.pwony.app://login-callback';

class LoginScreen extends StatefulWidget {
  const LoginScreen({
    super.key,
    this.initialEmail,
    this.infoMessage,
  });

  final String? initialEmail;
  final String? infoMessage;

  @override
  State<LoginScreen> createState() => _LoginScreenState();
}

class _LoginScreenState extends State<LoginScreen>
    with SingleTickerProviderStateMixin {
  final _formKey = GlobalKey<FormState>();
  final _emailController = TextEditingController();
  final _passwordController = TextEditingController();
  bool _obscure = true;
  bool _loading = false;
  bool _googleLoading = false;
  String? _error;
  String? _info;

  late final AnimationController _entrance;
  late final Animation<double> _fade;
  late final Animation<double> _rise;

  AuthService? get _auth => AuthScope.maybeOf(context)?.authService;

  @override
  void initState() {
    super.initState();
    _emailController.text = widget.initialEmail ?? '';
    _info = widget.infoMessage;
    _entrance = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 900),
    )..forward();
    _fade = CurvedAnimation(
      parent: _entrance,
      curve: const Interval(0.0, 0.65, curve: Curves.easeOut),
    );
    _rise = CurvedAnimation(
      parent: _entrance,
      curve: const Interval(0.1, 1.0, curve: Curves.easeOutCubic),
    );
  }

  @override
  void dispose() {
    _entrance.dispose();
    _emailController.dispose();
    _passwordController.dispose();
    super.dispose();
  }

  Future<void> _submit() async {
    if (_loading) return;
    FocusScope.of(context).unfocus();
    setState(() {
      _error = null;
      _info = null;
    });
    if (!_formKey.currentState!.validate()) return;
    setState(() => _loading = true);
    try {
      final auth = _auth;
      if (auth == null) {
        if (!mounted) return;
        setState(
            () => _error = 'Authentication is unavailable. Please try again.');
        return;
      }
      final response = await auth.signInWithPassword(
        email: _emailController.text,
        password: _passwordController.text,
      );
      final user = response.user;
      if (user != null && user.emailConfirmedAt == null) {
        if (!mounted) return;
        await Navigator.of(context).pushReplacement(
          authRoute<void>(
            VerifyEmailScreen(email: _emailController.text.trim()),
          ),
        );
        return;
      }
      // AuthGate reacts to the auth state/session change.
    } on AuthException catch (e) {
      if (!mounted) return;
      setState(() => _error = friendlyAuthError(e));
    } catch (e) {
      if (!mounted) return;
      setState(() => _error = friendlyAuthError(e));
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  Future<void> _continueWithGoogle() async {
    if (_googleLoading || _loading) return;
    FocusScope.of(context).unfocus();
    setState(() {
      _error = null;
      _info = null;
      _googleLoading = true;
    });
    try {
      final auth = _auth;
      if (auth == null) {
        if (!mounted) return;
        setState(
            () => _error = 'Authentication is unavailable. Please try again.');
        return;
      }
      final launched = await auth.signInWithOAuth(
        redirectTo: kIsWeb ? null : _oauthRedirect,
      );
      if (!launched && mounted) {
        setState(() => _error = 'Could not open Google sign-in. Please try again.');
      }
      // On success Supabase completes the session after the redirect.
    } on AuthException catch (e) {
      if (!mounted) return;
      setState(() => _error = friendlyAuthError(e));
    } catch (e) {
      if (!mounted) return;
      setState(() => _error = friendlyAuthError(e));
    } finally {
      if (mounted) setState(() => _googleLoading = false);
    }
  }

  String? _validateEmail(String? value) {
    final v = (value ?? '').trim();
    if (v.isEmpty) return 'Enter your email address.';
    if (!v.contains('@') || !v.contains('.')) {
      return 'Enter a valid email address.';
    }
    return null;
  }

  String? _validatePassword(String? value) {
    if ((value ?? '').isEmpty) return 'Enter your password.';
    return null;
  }

  void _openRegister() {
    Navigator.of(context).push(
      authRoute<void>(
        RegisterScreen(initialEmail: _emailController.text.trim()),
      ),
    );
  }

  void _openForgotPassword() {
    Navigator.of(context).push(
      authRoute<void>(
        ForgotPasswordScreen(initialEmail: _emailController.text.trim()),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: Colors.black,
      resizeToAvoidBottomInset: true,
      body: SafeArea(
        child: LayoutBuilder(
          builder: (context, constraints) {
            final width = constraints.maxWidth;
            final height = constraints.maxHeight;
            final compact = height < 720;
            final collageHeight =
                (height * (compact ? 0.33 : 0.37)).clamp(190.0, 350.0);
            final headingSize = width < 360
                ? 25.0
                : width < 430
                    ? 28.0
                    : 31.0;
            final horizontal = width < 380 ? 18.0 : 24.0;

            return SingleChildScrollView(
                keyboardDismissBehavior:
                    ScrollViewKeyboardDismissBehavior.onDrag,
                child: ConstrainedBox(
                  constraints: BoxConstraints(minHeight: height),
                  child: Center(
                    child: ConstrainedBox(
                      constraints: const BoxConstraints(maxWidth: 480),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: <Widget>[
                          FadeTransition(
                            opacity: _fade,
                            child: _AuthCollage(
                              height: collageHeight,
                              entrance: _entrance,
                            ),
                          ),
                          Padding(
                            padding: EdgeInsets.fromLTRB(
                              horizontal,
                              compact ? 14 : 20,
                              horizontal,
                              24,
                            ),
                            child: Form(
                              key: _formKey,
                              child: Column(
                                crossAxisAlignment: CrossAxisAlignment.stretch,
                                children: <Widget>[
                                  FadeTransition(
                                    opacity: _fade,
                                    child: SlideTransition(
                                      position: Tween<Offset>(
                                        begin: const Offset(0, 0.10),
                                        end: Offset.zero,
                                      ).animate(_rise),
                                      child: Column(
                                        children: <Widget>[
                                          const _BrandLockup(),
                                          const SizedBox(height: 18),
                                          Text(
                                            'Learn smarter.\nUnderstand everything.',
                                            textAlign: TextAlign.center,
                                            style: TextStyle(
                                              color: Colors.white,
                                              fontSize: headingSize,
                                              fontWeight: FontWeight.w700,
                                              height: 1.14,
                                              letterSpacing: -0.7,
                                            ),
                                          ),
                                        ],
                                      ),
                                    ),
                                  ),
                                  SizedBox(height: compact ? 18 : 24),
                                  if (_info != null) ...[
                                    AuthMessage(message: _info!),
                                    const SizedBox(height: 12),
                                  ],
                                  if (_error != null) ...[
                                    AuthMessage(message: _error!, isError: true),
                                    const SizedBox(height: 12),
                                  ],
                                  _LoginField(
                                    controller: _emailController,
                                    hint: 'Email address',
                                    keyboardType: TextInputType.emailAddress,
                                    textInputAction: TextInputAction.next,
                                    autofillHints: const [AutofillHints.email],
                                    validator: _validateEmail,
                                    enabled: !_loading && !_googleLoading,
                                  ),
                                  const SizedBox(height: 12),
                                  _LoginField(
                                    controller: _passwordController,
                                    hint: 'Password',
                                    obscureText: _obscure,
                                    textInputAction: TextInputAction.done,
                                    autofillHints: const [AutofillHints.password],
                                    validator: _validatePassword,
                                    onSubmitted: (_) => _submit(),
                                    enabled: !_loading && !_googleLoading,
                                    suffix: IconButton(
                                      onPressed: _loading
                                          ? null
                                          : () => setState(
                                              () => _obscure = !_obscure),
                                      icon: PwonyIcon(
                                        _obscure
                                            ? PwonyIconKind.visibility
                                            : PwonyIconKind.visibilityOff,
                                        size: 18,
                                        color: Colors.white54,
                                      ),
                                      tooltip: _obscure
                                          ? 'Show password'
                                          : 'Hide password',
                                    ),
                                  ),
                                  Align(
                                    alignment: Alignment.centerRight,
                                    child: AuthTextLink(
                                      label: 'Forgot password?',
                                      subtle: true,
                                      onPressed: (_loading || _googleLoading)
                                          ? null
                                          : _openForgotPassword,
                                    ),
                                  ),
                                  const SizedBox(height: 8),
                                  _RedButton(
                                    label: 'Continue',
                                    loading: _loading,
                                    onPressed: _loading || _googleLoading
                                        ? null
                                        : _submit,
                                  ),
                                  if (_googleSignInEnabled) ...<Widget>[
                                    const SizedBox(height: 12),
                                    _GoogleButton(
                                      loading: _googleLoading,
                                      onPressed: _loading || _googleLoading
                                          ? null
                                          : _continueWithGoogle,
                                    ),
                                  ],
                                  const SizedBox(height: 16),
                                  const Text(
                                    "By continuing, you agree to MingBai's Terms of "
                                    'Service and acknowledge that you have read our '
                                    'Privacy Policy.',
                                    textAlign: TextAlign.center,
                                    style: TextStyle(
                                      color: Colors.white38,
                                      fontSize: 11,
                                      height: 1.45,
                                    ),
                                  ),
                                  const SizedBox(height: 10),
                                  Wrap(
                                    alignment: WrapAlignment.center,
                                    crossAxisAlignment:
                                        WrapCrossAlignment.center,
                                    children: <Widget>[
                                      const Text(
                                        'New to MingBai? ',
                                        style: TextStyle(
                                          color: Colors.white70,
                                          fontSize: 13,
                                        ),
                                      ),
                                      AuthTextLink(
                                        label: 'Create account',
                                        onPressed: (_loading || _googleLoading)
                                            ? null
                                            : _openRegister,
                                      ),
                                    ],
                                  ),
                                ],
                              ),
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                ),
              );

          },
        ),
      ),
    );
  }
}

// ---------------------------------------------------------------------------
// Collage
// ---------------------------------------------------------------------------

/// Overlapping rounded image cards at the top of the login screen.
///
/// Cards bleed past the left and right screen edges and are clipped by the
/// viewport, exactly like the reference collage. Each card enters with a
/// staggered fade/rise/scale.
class _AuthCollage extends StatelessWidget {
  const _AuthCollage({required this.height, required this.entrance});

  final double height;
  final Animation<double> entrance;

  static const List<String> _assets = <String>[
    'assets/auth/card_far_left.svg',
    'assets/auth/card_left.svg',
    'assets/auth/card_center.svg',
    'assets/auth/card_right.svg',
    'assets/auth/card_far_right.svg',
  ];

  Animation<double> _interval(int index) {
    const stagger = 0.10;
    final start = 0.05 + index * stagger;
    return CurvedAnimation(
      parent: entrance,
      curve: Interval(start, math.min(1.0, start + 0.55),
          curve: Curves.easeOutCubic),
    );
  }

  @override
  Widget build(BuildContext context) {
    return LayoutBuilder(
      builder: (context, constraints) {
        final w = constraints.maxWidth;
        final h = height;
        final radius = math.min(26.0, w * 0.06);
        return SizedBox(
          height: h,
          child: ClipRect(
            child: Stack(
              clipBehavior: Clip.none,
              children: <Widget>[
                _card(
                  index: 0,
                  asset: _assets[0],
                  left: -w * 0.12,
                  top: h * 0.20,
                  width: w * 0.32,
                  height: h * 0.64,
                  rotation: -0.11,
                  radius: radius,
                ),
                _card(
                  index: 1,
                  asset: _assets[1],
                  left: w * 0.03,
                  top: h * 0.10,
                  width: w * 0.37,
                  height: h * 0.78,
                  rotation: -0.05,
                  radius: radius,
                ),
                _card(
                  index: 3,
                  asset: _assets[3],
                  right: w * 0.03,
                  top: h * 0.12,
                  width: w * 0.37,
                  height: h * 0.76,
                  rotation: 0.05,
                  radius: radius,
                ),
                _card(
                  index: 4,
                  asset: _assets[4],
                  right: -w * 0.12,
                  top: h * 0.22,
                  width: w * 0.32,
                  height: h * 0.62,
                  rotation: 0.11,
                  radius: radius,
                ),
                _card(
                  index: 2,
                  asset: _assets[2],
                  left: (w - w * 0.50) / 2,
                  top: 0,
                  width: w * 0.50,
                  height: h * 0.96,
                  rotation: 0,
                  radius: radius + 4,
                  emphasized: true,
                ),
              ],
            ),
          ),
        );
      },
    );
  }

  Widget _card({
    required int index,
    required String asset,
    double? left,
    double? right,
    required double top,
    required double width,
    required double height,
    required double rotation,
    required double radius,
    bool emphasized = false,
  }) {
    final animation = _interval(index);
    return Positioned(
      left: left,
      right: right,
      top: top,
      width: width,
      height: height,
      child: FadeTransition(
        opacity: animation,
        child: SlideTransition(
          position: Tween<Offset>(
            begin: Offset(0, 0.14 + index * 0.01),
            end: Offset.zero,
          ).animate(animation),
          child: ScaleTransition(
            scale: Tween<double>(begin: 0.94, end: 1.0).animate(animation),
            child: Transform.rotate(
              angle: rotation,
              child: _ImageCard(
                asset: asset,
                radius: radius,
                emphasized: emphasized,
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// One rounded image card used by the collage. Reusable and asset-only (no
/// network dependency).
class _ImageCard extends StatelessWidget {
  const _ImageCard({
    required this.asset,
    required this.radius,
    this.emphasized = false,
  });

  final String asset;
  final double radius;
  final bool emphasized;

  @override
  Widget build(BuildContext context) {
    final borderRadius = BorderRadius.circular(radius);
    return DecoratedBox(
      decoration: BoxDecoration(
        borderRadius: borderRadius,
        border: Border.all(
          color: Colors.white.withValues(alpha: emphasized ? 0.22 : 0.12),
          width: 1,
        ),
        boxShadow: <BoxShadow>[
          BoxShadow(
            color: Colors.black.withValues(alpha: emphasized ? 0.65 : 0.45),
            blurRadius: emphasized ? 30 : 18,
            offset: Offset(0, emphasized ? 14 : 8),
          ),
        ],
      ),
      child: ClipRRect(
        borderRadius: borderRadius,
        child: Stack(
          fit: StackFit.expand,
          children: <Widget>[
            SvgPicture.asset(asset, fit: BoxFit.cover),
            // Editorial depth: a soft dark vignette toward the bottom.
            const DecoratedBox(
              decoration: BoxDecoration(
                gradient: LinearGradient(
                  begin: Alignment.topCenter,
                  end: Alignment.bottomCenter,
                  colors: <Color>[Colors.transparent, Color(0x88000000)],
                  stops: <double>[0.55, 1.0],
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}

// ---------------------------------------------------------------------------
// Branding and controls
// ---------------------------------------------------------------------------

class _BrandLockup extends StatelessWidget {
  const _BrandLockup();

  @override
  Widget build(BuildContext context) {
    return FittedBox(
      fit: BoxFit.scaleDown,
      child: Row(
        mainAxisAlignment: MainAxisAlignment.center,
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          Image.asset(
            'assets/brand/clasrum_owl_white.png',
            height: 34,
            fit: BoxFit.contain,
            filterQuality: FilterQuality.high,
          ),
          const SizedBox(width: 10),
          const Text(
            'MingBai',
            style: TextStyle(
              color: Colors.white,
              fontSize: 22,
              fontWeight: FontWeight.w700,
              letterSpacing: -0.4,
            ),
          ),
        ],
      ),
    );
  }
}

class _LoginField extends StatelessWidget {
  const _LoginField({
    required this.controller,
    required this.hint,
    this.keyboardType,
    this.textInputAction,
    this.obscureText = false,
    this.onSubmitted,
    this.validator,
    this.autofillHints,
    this.suffix,
    this.enabled = true,
  });

  final TextEditingController controller;
  final String hint;
  final TextInputType? keyboardType;
  final TextInputAction? textInputAction;
  final bool obscureText;
  final ValueChanged<String>? onSubmitted;
  final String? Function(String?)? validator;
  final Iterable<String>? autofillHints;
  final Widget? suffix;
  final bool enabled;

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      height: _fieldHeight,
      child: TextFormField(
        controller: controller,
        keyboardType: keyboardType,
        textInputAction: textInputAction,
        obscureText: obscureText,
        onFieldSubmitted: onSubmitted,
        validator: validator,
        autofillHints: autofillHints,
        enabled: enabled,
        style: const TextStyle(color: Colors.white, fontSize: 15),
        cursorColor: Colors.white,
        decoration: InputDecoration(
          hintText: hint,
          filled: true,
          fillColor: Colors.black,
          hintStyle: const TextStyle(color: Colors.white54, fontSize: 15),
          contentPadding:
              const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
          suffixIcon: suffix,
          enabledBorder: OutlineInputBorder(
            borderRadius: BorderRadius.circular(12),
            borderSide: BorderSide(color: Colors.white.withValues(alpha: 0.28)),
          ),
          focusedBorder: OutlineInputBorder(
            borderRadius: BorderRadius.circular(12),
            borderSide: BorderSide(color: Colors.white.withValues(alpha: 0.70)),
          ),
          errorBorder: OutlineInputBorder(
            borderRadius: BorderRadius.circular(12),
            borderSide: const BorderSide(color: AppColors.primary),
          ),
          focusedErrorBorder: OutlineInputBorder(
            borderRadius: BorderRadius.circular(12),
            borderSide: const BorderSide(color: AppColors.primary),
          ),
          disabledBorder: OutlineInputBorder(
            borderRadius: BorderRadius.circular(12),
            borderSide: BorderSide(color: Colors.white.withValues(alpha: 0.12)),
          ),
        ),
      ),
    );
  }
}

class _RedButton extends StatelessWidget {
  const _RedButton({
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
      height: 48,
      child: FilledButton(
        onPressed: loading ? null : onPressed,
        style: FilledButton.styleFrom(
          backgroundColor: AppColors.primary,
          foregroundColor: Colors.white,
          disabledBackgroundColor: AppColors.primary.withValues(alpha: 0.6),
          disabledForegroundColor: Colors.white,
          elevation: 0,
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(12),
          ),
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
            : Text(
                label,
                key: ValueKey<String>('label-$label'),
                style: const TextStyle(
                  fontSize: 15,
                  fontWeight: FontWeight.w700,
                ),
              ),
      ),
    );
  }
}

class _GoogleButton extends StatelessWidget {
  const _GoogleButton({required this.onPressed, this.loading = false});

  final VoidCallback? onPressed;
  final bool loading;

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      height: 48,
      child: OutlinedButton(
        onPressed: loading ? null : onPressed,
        style: OutlinedButton.styleFrom(
          foregroundColor: Colors.white,
          backgroundColor: Colors.black,
          side: BorderSide(color: Colors.white.withValues(alpha: 0.28)),
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(12),
          ),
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
                child: Row(
                  mainAxisAlignment: MainAxisAlignment.center,
                  mainAxisSize: MainAxisSize.min,
                  children: <Widget>[
                    Image.asset(
                      'assets/auth/google_g.png',
                      width: 18,
                      height: 18,
                      filterQuality: FilterQuality.high,
                    ),
                    const SizedBox(width: 10),
                    const Text(
                      'Continue with Google',
                      style: TextStyle(
                        fontSize: 14,
                        fontWeight: FontWeight.w600,
                      ),
                    ),
                  ],
                ),
              ),
      ),
    );
  }
}
