import 'dart:convert';

import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pwony/core/config.dart';
import 'package:pwony/core/errors.dart';
import 'package:pwony/core/storage.dart';
import 'package:pwony/services/learning_context_service.dart';
import 'package:shared_preferences/shared_preferences.dart';

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  final config = AppConfig(
    apiBaseUrl: 'http://localhost',
    supabaseUrl: '',
    supabaseAnonKey: '',
  );

  test('learning context service calls the existing AI helper endpoint',
      () async {
    SharedPreferences.setMockInitialValues(<String, Object>{
      'auth.token': 'test-token',
    });
    final storage = AppStorage(await SharedPreferences.getInstance());

    final client = MockClient((request) async {
      expect(request.method, 'POST');
      expect(request.url.path, '/api/v1/ai/learning-context');
      expect(request.headers['Authorization'], 'Bearer test-token');
      final body = jsonDecode(request.body) as Map<String, dynamic>;
      expect(body['topic'], 'Photosynthesis');
      expect(body['learning_level'], 'beginner');
      return http.Response(
        jsonEncode(<String, dynamic>{
          'description': ' Start with the light reactions, then the Calvin cycle.',
        }),
        200,
        headers: <String, String>{'content-type': 'application/json'},
      );
    });

    final service = LearningContextService(
      config: config,
      storage: storage,
      httpClient: client,
    );
    final description = await service.generate(
      topic: '  Photosynthesis  ',
      learningLevel: 'beginner',
    );
    expect(description, 'Start with the light reactions, then the Calvin cycle.');
    service.close();
  });

  test('learning context service surfaces API failures as friendly errors',
      () async {
    SharedPreferences.setMockInitialValues(<String, Object>{
      'auth.token': 'test-token',
    });
    final storage = AppStorage(await SharedPreferences.getInstance());
    final client = MockClient((_) async {
      return http.Response(
        jsonEncode(<String, dynamic>{
          'error': <String, dynamic>{
            'code': 'invalid_arguments',
            'message': 'topic must be at least 2 characters',
          },
        }),
        422,
        headers: <String, String>{'content-type': 'application/json'},
      );
    });
    final service = LearningContextService(
      config: config,
      storage: storage,
      httpClient: client,
    );
    expect(
      () => service.generate(topic: 'X'),
      throwsA(isA<ApiException>().having(
        (error) => error.statusCode,
        'statusCode',
        422,
      )),
    );
    service.close();
  });
}
