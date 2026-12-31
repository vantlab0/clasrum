import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/core/config.dart';
import 'package:clasrum/core/storage.dart';
import 'package:clasrum/services/auth_service.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  AppConfig testConfig() => AppConfig(apiBaseUrl: 'http://localhost:8000');

  test('ensureAccessToken returns the stored backend token', () async {
    SharedPreferences.setMockInitialValues(
        <String, Object>{'auth.token': 'stored-token'});
    final storage = AppStorage(await SharedPreferences.getInstance());
    final auth = AuthService(storage: storage, config: testConfig());
    addTearDown(auth.dispose);
    expect(await auth.ensureAccessToken(), 'stored-token');
  });

  test('signOutExpiredSession clears the token and session', () async {
    SharedPreferences.setMockInitialValues(
        <String, Object>{'auth.token': 'stored-token'});
    final storage = AppStorage(await SharedPreferences.getInstance());
    final auth = AuthService(storage: storage, config: testConfig());
    addTearDown(auth.dispose);
    await auth.signOutExpiredSession();
    expect(storage.token, isNull);
    expect(auth.isSignedIn, isFalse);
  });

  test(
      'home sends attached images with lesson creation and shows them in the drawer',
      () {
    final home = File('lib/features/home/home_screen.dart').readAsStringSync();
    final sheet = File('lib/features/home/lesson_config_sheet.dart').readAsStringSync();
    expect(home, contains("'images': attachedImages"));
    expect(sheet, contains('ATTACHED IMAGES'));
    expect(home, contains('onRemoveAttachedImage'));
    expect(home, contains('_freshAuthHeaders'));
    // Picker bounds keep realtime image payloads near provider limits.
    expect(home, contains('maxWidth: 1280'));
  });

  test('auth service uses backend auth endpoints and local token storage', () {
    final auth = File('lib/services/auth_service.dart').readAsStringSync();
    expect(auth, contains("apiUri('/auth/login')"));
    expect(auth, contains("apiUri('/auth/register')"));
    expect(auth, contains('storage.setToken'));
    expect(auth, contains('clearUserScopedData'));
  });
}
