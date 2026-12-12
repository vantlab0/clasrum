import 'package:pwony/core/config.dart';
import 'package:flutter_test/flutter_test.dart';

void main() {
  test('production default API base is https://mingbai.vantlabltd.com; no private dev address', () {
    expect(AppConfig.defaultApiBaseUrl, 'https://mingbai.vantlabltd.com');
    expect(AppConfig.defaultApiBaseUrl.contains('192.168'), isFalse);
    // explicit construction still allows local development
    final dev = AppConfig(apiBaseUrl: 'http://localhost:8000', supabaseUrl: '', supabaseAnonKey: '');
    expect(dev.apiBaseUrl, 'http://localhost:8000');
  });

  group('AppConfig Supabase config', () {
    test('reports missing Supabase values clearly', () {
      final config = AppConfig(
        apiBaseUrl: 'http://localhost:8000',
        supabaseUrl: '',
        supabaseAnonKey: '',
      );

      expect(config.hasSupabaseConfig, isFalse);
      expect(config.supabaseConfigError, contains('SUPABASE_URL'));
      expect(
        config.supabaseConfigError,
        contains('SUPABASE_ANON_KEY or SUPABASE_PUBLISHABLE_KEY'),
      );
    });

    test('accepts configured Supabase URL and anon key', () {
      final config = AppConfig(
        apiBaseUrl: 'http://localhost:8000',
        supabaseUrl: 'https://example.supabase.co',
        supabaseAnonKey: 'anon-key',
      );

      expect(config.hasSupabaseConfig, isTrue);
      expect(config.supabaseConfigError, isNull);
    });
  });
}
