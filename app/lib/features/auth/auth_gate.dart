import 'package:flutter/material.dart';

import '../../app_shell.dart';
import '../../core/config.dart';
import '../../core/storage.dart';
import '../../main.dart';
import 'login_screen.dart';

/// Routes between authentication flow and the main app based on backend auth state.
class AuthGate extends StatefulWidget {
  const AuthGate({
    super.key,
    required this.config,
    required this.storage,
  });

  final AppConfig config;
  final AppStorage storage;

  @override
  State<AuthGate> createState() => _AuthGateState();
}

class _AuthGateState extends State<AuthGate> {
  bool _hasAuthenticatedShell = false;

  @override
  Widget build(BuildContext context) {
    final auth = AuthScope.of(context).authService;
    return AnimatedBuilder(
      animation: auth,
      builder: (context, _) {
        final signedIn = auth.isSignedIn;

        if (signedIn) {
          _hasAuthenticatedShell = true;
          final userId = auth.currentUser?.id ?? 'session';
          return AppShell(
            key: ValueKey<String>('app-shell-$userId'),
            config: widget.config,
            storage: widget.storage,
          );
        }

        // Leaving authenticated state: ensure no protected pushed routes remain.
        if (_hasAuthenticatedShell) {
          _hasAuthenticatedShell = false;
          WidgetsBinding.instance.addPostFrameCallback((_) {
            final nav = Navigator.maybeOf(context, rootNavigator: true);
            nav?.popUntil((route) => route.isFirst);
          });
        }

        return const LoginScreen();
      },
    );
  }
}
