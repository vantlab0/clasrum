import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:http/http.dart' as http;

import '../core/config.dart';
import '../core/storage.dart';

/// Minimal authenticated user model (backend-auth).
class AuthUser {
  const AuthUser({
    required this.id,
    required this.email,
    this.displayName,
  });

  final String id;
  final String email;
  final String? displayName;

  factory AuthUser.fromJson(Map<String, dynamic> json) {
    return AuthUser(
      id: (json['id'] ?? '').toString(),
      email: (json['email'] ?? '').toString(),
      displayName: json['display_name'] as String?,
    );
  }
}

/// Minimal session model (backend-auth).
class AuthSession {
  const AuthSession({required this.accessToken, required this.user});

  final String accessToken;
  final AuthUser user;
}

class AuthResult {
  const AuthResult({this.session, this.user});

  final AuthSession? session;
  final AuthUser? user;
}

/// Centralized authentication service backed by the MingBai backend.
///
/// Responsibilities:
/// - sign up / sign in / sign out
/// - expose current user/session
/// - keep bearer token storage in sync
class AuthService extends ChangeNotifier {
  AuthService({required this.storage, required this.config});

  final AppStorage storage;
  final AppConfig config;

  AuthSession? _session;

  AuthUser? get currentUser => _session?.user;
  AuthSession? get currentSession => _session;
  bool get isSignedIn => _session != null && _session!.accessToken.isNotEmpty;
  String? get accessToken => _session?.accessToken ?? storage.token;

  Future<AuthResult> signUpWithPassword({
    required String email,
    required String password,
    String? displayName,
    String? emailRedirectTo, // unused (backend auth)
    DateTime? birthDate,
  }) async {
    final uri = config.apiUri('/auth/register');
    final response = await http.post(
      uri,
      headers: const {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
      },
      body: jsonEncode(<String, dynamic>{
        'email': email.trim(),
        'password': password,
        'display_name': (displayName ?? '').trim().isEmpty
            ? email.trim().split('@').first
            : displayName!.trim(),
        if (birthDate != null)
          'birth_date':
              '${birthDate.year.toString().padLeft(4, '0')}-${birthDate.month.toString().padLeft(2, '0')}-${birthDate.day.toString().padLeft(2, '0')}',
      }),
    );
    final data = _decodeBody(response);
    if (response.statusCode < 200 || response.statusCode >= 300) {
      throw AuthServiceException(_messageFromError(data,
          fallback: 'Could not create account. Please try again.'));
    }
    final session = _sessionFromTokenResponse(data);
    await _setSession(session);
    return AuthResult(session: session, user: session?.user);
  }

  Future<AuthResult> signInWithPassword({
    required String email,
    required String password,
  }) async {
    final uri = config.apiUri('/auth/login');
    final response = await http.post(
      uri,
      headers: const {
        'Content-Type': 'application/json',
        'Accept': 'application/json',
      },
      body: jsonEncode(<String, dynamic>{
        'email': email.trim(),
        'password': password,
      }),
    );
    final data = _decodeBody(response);
    if (response.statusCode < 200 || response.statusCode >= 300) {
      throw AuthServiceException(_messageFromError(data,
          fallback: 'Invalid email or password. Please try again.'));
    }
    final session = _sessionFromTokenResponse(data);
    await _setSession(session);
    return AuthResult(session: session, user: session?.user);
  }

  Future<void> signOut() async {
    await storage.clearUserScopedData();
    _session = null;
    notifyListeners();
  }

  /// Returns a usable access token.
  Future<String?> ensureAccessToken() async {
    return accessToken;
  }

  /// Handles backend auth failures (401/403 from our API).
  Future<void> signOutExpiredSession() async {
    await signOut();
  }

  /// Password reset is not implemented in backend-local auth mode.
  Future<void> resetPassword({
    required String email,
    String? redirectTo,
  }) async {
    throw const AuthServiceException(
      'Password reset is not available. Please contact support or your administrator.',
    );
  }

  /// Restores session awareness on app startup from local token storage.
  Future<void> restoreSession() async {
    final token = storage.token;
    if (token == null || token.isEmpty) {
      _session = null;
      notifyListeners();
      return;
    }

    // Try to resolve the user from backend. If it fails, keep token so the
    // normal 401 handling can clear it; but don't block app startup.
    try {
      final uri = config.apiUri('/me');
      final response = await http.get(uri, headers: {
        'Authorization': 'Bearer $token',
        'Accept': 'application/json',
      });
      if (response.statusCode == 200) {
        final body = _decodeBody(response);
        if (body is Map<String, dynamic>) {
          _session = AuthSession(
            accessToken: token,
            user: AuthUser.fromJson(body),
          );
          notifyListeners();
          return;
        }
      }
      if (response.statusCode == 401 || response.statusCode == 403) {
        await storage.clearAuthToken();
        _session = null;
        notifyListeners();
        return;
      }
    } catch (_) {
      // Offline/unreachable: keep local token and a placeholder session.
    }

    _session = AuthSession(
      accessToken: token,
      user: const AuthUser(id: '', email: ''),
    );
    notifyListeners();
  }

  Future<void> _setSession(AuthSession? session) async {
    _session = session;
    if (session != null && session.accessToken.isNotEmpty) {
      await storage.setToken(session.accessToken);
    } else {
      await storage.clearAuthToken();
    }
    notifyListeners();
  }

  static dynamic _decodeBody(http.Response response) {
    if (response.body.isEmpty) return null;
    try {
      return jsonDecode(response.body);
    } catch (_) {
      return response.body;
    }
  }

  static AuthSession? _sessionFromTokenResponse(dynamic data) {
    if (data is! Map) return null;
    final map = Map<String, dynamic>.from(data);
    final token = map['access_token'] as String?;
    if (token == null || token.isEmpty) return null;
    final student = map['student'];
    final user = student is Map
        ? AuthUser.fromJson(Map<String, dynamic>.from(student))
        : const AuthUser(id: '', email: '');
    return AuthSession(accessToken: token, user: user);
  }

  static String _messageFromError(dynamic data, {required String fallback}) {
    if (data is Map) {
      final error = data['error'];
      if (error is Map) {
        final message = error['message'];
        if (message is String && message.trim().isNotEmpty) {
          return message.trim();
        }
      }
      final detail = data['detail'];
      if (detail is String && detail.trim().isNotEmpty) return detail.trim();
    }
    if (data is String && data.trim().isNotEmpty) return data.trim();
    return fallback;
  }
}

class AuthServiceException implements Exception {
  const AuthServiceException(this.message);
  final String message;

  @override
  String toString() => message;
}
