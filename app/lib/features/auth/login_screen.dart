import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:flutter_svg/flutter_svg.dart';

import '../../core/theme.dart';
import '../../core/widgets/pwony_icons.dart';
import '../../main.dart';
import '../../services/auth_service.dart';
import 'auth_widgets.dart';
import 'forgot_password_screen.dart';
import 'register_screen.dart';

/// Minimum touch target height required by the reference form.
const double _fieldHeight = 52;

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
      await auth.signInWithPassword(
        email: _emailController.text,
        password: _passwordController.text,
      );
      // AuthGate reacts to auth state change.
    } on AuthServiceException catch (e) {
      if (!mounted) return;
      setState(() => _error = friendlyAuthError(e));
    } catch (e) {
      if (!mounted) return;
      setState(() => _error = friendlyAuthError(e));
    } finally {
      if (mounted) setState(() => _loading = false);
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
                                    enabled: !_loading,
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
                                    enabled: !_loading,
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
                                      onPressed: _loading
                                          ? null
                                          : _openForgotPassword,
                                    ),
                                  ),
                                  const SizedBox(height: 8),
                                  _RedButton(
                                    label: 'Continue',
                                    loading: _loading,
                                    onPressed: _loading ? null : _submit,
                                  ),
                                  const SizedBox(height: 16),
                                  Row(
                                    mainAxisAlignment: MainAxisAlignment.center,
                                    children: [
                                      const Text(
                                        "Don't have an account? ",
                                        style: TextStyle(
                                          color: Colors.white70,
                                          fontSize: 13,
                                        ),
                                      ),
                                      AuthTextLink(
                                        label: 'Sign up',
                                        onPressed: _loading ? null : _openRegister,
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

class _BrandLockup extends StatelessWidget {
  const _BrandLockup();

  @override
  Widget build(BuildContext context) {
    return const Text(
      'MingBai',
      textAlign: TextAlign.center,
      style: TextStyle(
        color: Colors.white,
        fontSize: 22,
        fontWeight: FontWeight.w700,
        letterSpacing: -0.4,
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
          hintStyle: const TextStyle(color: Colors.white38),
          filled: true,
          fillColor: Colors.black,
          contentPadding:
              const EdgeInsets.symmetric(horizontal: 18, vertical: 16),
          suffixIcon: suffix,
          border: OutlineInputBorder(
            borderRadius: BorderRadius.circular(14),
            borderSide: const BorderSide(color: Colors.white24),
          ),
          enabledBorder: OutlineInputBorder(
            borderRadius: BorderRadius.circular(14),
            borderSide: const BorderSide(color: Colors.white24),
          ),
          focusedBorder: OutlineInputBorder(
            borderRadius: BorderRadius.circular(14),
            borderSide: const BorderSide(color: Colors.white54),
          ),
          errorBorder: OutlineInputBorder(
            borderRadius: BorderRadius.circular(14),
            borderSide: const BorderSide(color: Colors.white38),
          ),
          focusedErrorBorder: OutlineInputBorder(
            borderRadius: BorderRadius.circular(14),
            borderSide: const BorderSide(color: Colors.white54),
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
      height: _fieldHeight,
      child: FilledButton(
        onPressed: loading ? null : onPressed,
        style: FilledButton.styleFrom(
          backgroundColor: AppColors.accent,
          foregroundColor: Colors.white,
          disabledBackgroundColor: AppColors.accent.withValues(alpha: 0.75),
          disabledForegroundColor: Colors.white,
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(14),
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
                style: const TextStyle(fontSize: 15, fontWeight: FontWeight.w600),
              ),
      ),
    );
  }
}

class _AuthCollage extends StatelessWidget {
  const _AuthCollage({required this.height, required this.entrance});

  final double height;
  final Animation<double> entrance;

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      height: height,
      width: double.infinity,
      child: ClipRect(
        child: Stack(
          fit: StackFit.expand,
          children: [
            DecoratedBox(
              decoration: BoxDecoration(
                color: Colors.black,
                border: Border.all(color: Colors.white12),
              ),
            ),
            Center(
              child: Opacity(
                opacity: 0.12,
                child: SvgPicture.asset(
                  'assets/auth/mingbai_auth_lineart.svg',
                  fit: BoxFit.cover,
                ),
              ),
            ),
            // Keep a subtle animated accent without Supabase/remote assets.
            Align(
              alignment: Alignment.bottomCenter,
              child: FadeTransition(
                opacity: entrance,
                child: Container(
                  height: 1,
                  margin: const EdgeInsets.symmetric(horizontal: 24),
                  color: Colors.white24,
                ),
              ),
            ),
          ],
        ),
      ),
    );
  }
}
