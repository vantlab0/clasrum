import 'package:flutter/material.dart';

import 'core/config.dart';
import 'core/storage.dart';
import 'core/theme.dart';
import 'core/widgets/clasrum_icons.dart';
import 'features/auth/auth_gate.dart';
import 'services/auth_service.dart';

void main() async {
  WidgetsFlutterBinding.ensureInitialized();
  final config = AppConfig.fromEnvironment();
  final storage = await AppStorage.open();

  // Capture invite link (?join=CODE / ?invite=CODE / ?room=CODE) so we can
  // auto-join after auth (including new-account signup).
  final qp = Uri.base.queryParameters;
  final inviteCode = (qp['join'] ?? qp['invite'] ?? qp['room'] ?? '').trim();
  if (inviteCode.isNotEmpty) {
    await storage.setPendingInviteCode(inviteCode);
  }

  final authService = AuthService(storage: storage, config: config);
  // Ensure mirrored token/session state is settled before first frame so
  // AuthGate can route without flashing an incorrect screen.
  await authService.restoreSession();

  runApp(ClasrumApp(
    config: config,
    storage: storage,
    authService: authService,
  ));
}

class ClasrumApp extends StatelessWidget {
  const ClasrumApp({
    super.key,
    required this.config,
    required this.storage,
    required this.authService,
  });

  final AppConfig config;
  final AppStorage storage;
  final AuthService authService;

  @override
  Widget build(BuildContext context) {
    // Provide AuthScope above the Navigator so all routes (including pushed
    // auth routes) can access auth services.
    return AuthScope(
      authService: authService,
      child: MaterialApp(
        title: 'MingBai',
        debugShowCheckedModeBanner: false,
        theme: AppTheme.dark(),
        home: AuthGate(config: config, storage: storage),
      ),
    );
  }
}

/// Provides auth services to the widget tree.
class AuthScope extends InheritedWidget {
  const AuthScope({
    super.key,
    required this.authService,
    required super.child,
  });

  final AuthService authService;

  static AuthScope of(BuildContext context) {
    final scope = context.dependOnInheritedWidgetOfExactType<AuthScope>();
    if (scope == null) {
      throw StateError('AuthScope not found in widget tree');
    }
    return scope;
  }

  static AuthScope? maybeOf(BuildContext context) {
    return context.dependOnInheritedWidgetOfExactType<AuthScope>();
  }

  @override
  bool updateShouldNotify(AuthScope oldWidget) =>
      authService != oldWidget.authService;
}
