import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/core/config.dart';

void main() {
  group('AppConfig', () {
    test('normalizes API base URL', () {
      final config = AppConfig(apiBaseUrl: 'http://localhost:8000/');
      expect(config.apiBaseUrl, 'http://localhost:8000');
      expect(config.apiUri('/me').toString(),
          'http://localhost:8000/api/v1/me');
    });

    test('fromEnvironment uses default when no API_BASE_URL is provided', () {
      final config = AppConfig.fromEnvironment();
      expect(config.apiBaseUrl, AppConfig.defaultApiBaseUrl);
    });
  });
}
