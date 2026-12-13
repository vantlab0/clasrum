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

  test('describeImages posts image data URLs to the describe endpoint',
      () async {
    SharedPreferences.setMockInitialValues(<String, Object>{
      'auth.token': 'test-token',
    });
    final storage = AppStorage(await SharedPreferences.getInstance());

    final client = MockClient((request) async {
      expect(request.method, 'POST');
      expect(request.url.path, '/api/v1/ai/describe-images');
      expect(request.headers['Authorization'], 'Bearer test-token');
      final body = jsonDecode(request.body) as Map<String, dynamic>;
      expect(body['images'], <String>['data:image/jpeg;base64,/9j/4AAQ']);
      return http.Response(
        jsonEncode(<String, dynamic>{
          'description': r'Problem: solve $x^2 = 4$',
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
    final description = await service.describeImages(
      <String>['data:image/jpeg;base64,/9j/4AAQ'],
    );
    expect(description, r'Problem: solve $x^2 = 4$');
    service.close();
  });

  test('describeImages surfaces 503 as ApiException for fallback', () async {
    SharedPreferences.setMockInitialValues(<String, Object>{
      'auth.token': 'test-token',
    });
    final storage = AppStorage(await SharedPreferences.getInstance());
    final client = MockClient((_) async {
      return http.Response(
        jsonEncode(<String, dynamic>{
          'error': <String, dynamic>{
            'code': 'image_description_unavailable',
            'message': 'Could not describe the image(s) right now.',
          },
        }),
        503,
        headers: <String, String>{'content-type': 'application/json'},
      );
    });
    final service = LearningContextService(
      config: config,
      storage: storage,
      httpClient: client,
    );
    expect(
      () => service.describeImages(<String>['data:image/jpeg;base64,/9j/4AAQ']),
      throwsA(isA<ApiException>().having(
        (error) => error.statusCode,
        'statusCode',
        503,
      )),
    );
    service.close();
  });

  test('describeImagesDetailed returns the generated title alongside text',
      () async {
    SharedPreferences.setMockInitialValues(<String, Object>{
      'auth.token': 'test-token',
    });
    final storage = AppStorage(await SharedPreferences.getInstance());
    final client = MockClient((_) async {
      return http.Response(
        jsonEncode(<String, dynamic>{
          'description': r'Problem: solve $x^2 = 4$',
          'title': 'Solving quadratics',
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
    final result = await service.describeImagesDetailed(
      <String>['data:image/png;base64,iVBORw0KGgo='],
    );
    expect(result.title, 'Solving quadratics');
    expect(result.description, r'Problem: solve $x^2 = 4$');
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
