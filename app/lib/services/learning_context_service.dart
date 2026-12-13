import 'dart:convert';

import 'package:http/http.dart' as http;

import '../core/config.dart';
import '../core/errors.dart';
import '../core/storage.dart';

/// Thin client for the existing backend AI helper that drafts a topic-specific
/// teaching brief. The backend owns the model call and its offline fallback;
/// this service only parses the response and surfaces friendly errors.
class LearningContextService {
  LearningContextService({
    required this.config,
    required this.storage,
    http.Client? httpClient,
  }) : _http = httpClient ?? http.Client();

  final AppConfig config;
  final AppStorage storage;
  final http.Client _http;

  Map<String, String> get _headers {
    final token = storage.token;
    return <String, String>{
      'Content-Type': 'application/json',
      if (token != null && token.isNotEmpty) 'Authorization': 'Bearer $token',
    };
  }

  Future<String> generate({
    required String topic,
    String? learningLevel,
    String feature = 'lesson',
    List<String> images = const <String>[],
  }) async {
    final response = await _http.post(
      config.apiUri('/ai/learning-context'),
      headers: _headers,
      body: jsonEncode(<String, dynamic>{
        'topic': topic.trim(),
        if (learningLevel != null && learningLevel.trim().isNotEmpty)
          'learning_level': learningLevel.trim(),
        'feature': feature,
        if (images.isNotEmpty) 'images': images.take(4).toList(),
      }),
    );

    Map<String, dynamic> body = const <String, dynamic>{};
    try {
      final decoded = jsonDecode(response.body);
      if (decoded is Map<String, dynamic>) body = decoded;
    } catch (_) {}

    if (response.statusCode != 200) {
      throw ApiException.fromEnvelope(statusCode: response.statusCode, body: body);
    }

    final description = body['description'];
    if (description is! String || description.trim().isEmpty) {
      throw const ApiException(
        code: 'internal_error',
        message: 'The classroom did not return a description.',
      );
    }
    return description.trim();
  }

  /// Converts attached image(s) into a faithful TEXT equivalent via the
  /// backend vision model (LaTeX transcription for math/physics problems).
  /// The returned text replaces the lesson description; raw images are then
  /// not sent to the realtime model. Throws ApiException when unavailable
  /// so callers can fall back to raw image attachment.
  Future<String> describeImages(List<String> images) async {
    final result = await describeImagesDetailed(images);
    return result.description;
  }

  /// Like [describeImages] but also returns the short lesson title the
  /// backend generated from the image(s) (null when unavailable).
  Future<({String description, String? title})> describeImagesDetailed(
      List<String> images) async {
    final response = await _http.post(
      config.apiUri('/ai/describe-images'),
      headers: _headers,
      body: jsonEncode(<String, dynamic>{
        'images': images.take(4).toList(),
      }),
    );

    Map<String, dynamic> body = const <String, dynamic>{};
    try {
      final decoded = jsonDecode(response.body);
      if (decoded is Map<String, dynamic>) body = decoded;
    } catch (_) {}

    if (response.statusCode != 200) {
      throw ApiException.fromEnvelope(statusCode: response.statusCode, body: body);
    }

    final description = body['description'];
    if (description is! String || description.trim().isEmpty) {
      throw const ApiException(
        code: 'image_description_unavailable',
        message: 'The classroom did not return an image description.',
      );
    }
    final rawTitle = body['title'];
    final title =
        (rawTitle is String && rawTitle.trim().isNotEmpty) ? rawTitle.trim() : null;
    return (description: description.trim(), title: title);
  }

  void close() => _http.close();
}
