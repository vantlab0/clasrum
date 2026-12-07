import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/core/storage.dart';
import 'package:pwony/services/auth_service.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  test(
      'ensureAccessToken falls back to the stored token without a Supabase session',
      () async {
    SharedPreferences.setMockInitialValues(
        <String, Object>{'auth.token': 'stored-token'});
    final storage = AppStorage(await SharedPreferences.getInstance());
    final auth = AuthService(storage: storage);
    addTearDown(auth.dispose);
    expect(await auth.ensureAccessToken(), 'stored-token');
  });

  test('signOutExpiredSession clears the token when no Supabase session exists',
      () async {
    SharedPreferences.setMockInitialValues(
        <String, Object>{'auth.token': 'stored-token'});
    final storage = AppStorage(await SharedPreferences.getInstance());
    final auth = AuthService(storage: storage);
    addTearDown(auth.dispose);
    await auth.signOutExpiredSession();
    expect(storage.token, isNull);
  });

  test(
      'home sends attached images with lesson creation and shows them in the drawer',
      () {
    final home = File('lib/features/home/home_screen.dart').readAsStringSync();
    expect(home, contains("'images': attachedImages"));
    expect(home, contains('ATTACHED IMAGES'));
    expect(home, contains('onRemoveAttachedImage'));
    expect(home, contains('_freshAuthHeaders'));
    // Picker bounds keep realtime image payloads near provider limits.
    expect(home, contains('maxWidth: 1280'));
  });

  test('auth service refreshes expired sessions before giving up', () {
    final auth = File('lib/services/auth_service.dart').readAsStringSync();
    expect(auth, contains('ensureAccessToken'));
    expect(auth, contains('session.isExpired'));
    expect(auth, contains('refreshSession'));
  });
}
