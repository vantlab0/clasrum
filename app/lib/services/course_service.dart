import 'dart:convert';

import 'package:http/http.dart' as http;

import '../core/config.dart';
import '../core/errors.dart';
import '../core/storage.dart';

/// One student's course in the topic library.
class Course {
  const Course({
    required this.id,
    required this.title,
    this.subject,
    this.description,
    this.artworkUrl,
    this.orderIndex = 0,
    this.topicCount = 0,
  });

  final String id;
  final String title;
  final String? subject;
  final String? description;
  final String? artworkUrl;
  final int orderIndex;
  final int topicCount;

  factory Course.fromJson(Map<String, dynamic> json) => Course(
        id: (json['id'] ?? '').toString(),
        title: (json['title'] ?? '').toString(),
        subject: json['subject'] as String?,
        description: json['description'] as String?,
        artworkUrl: json['artwork_url'] as String?,
        orderIndex: (json['order_index'] as num?)?.toInt() ?? 0,
        topicCount: (json['topic_count'] as num?)?.toInt() ?? 0,
      );
}

/// One topic inside a course. Ordering preserved.
class CourseTopic {
  const CourseTopic({
    required this.id,
    required this.courseId,
    required this.title,
    this.description,
    this.orderIndex = 0,
  });

  final String id;
  final String courseId;
  final String title;
  final String? description;
  final int orderIndex;

  factory CourseTopic.fromJson(Map<String, dynamic> json) => CourseTopic(
        id: (json['id'] ?? '').toString(),
        courseId: (json['course_id'] ?? '').toString(),
        title: (json['title'] ?? '').toString(),
        description: json['description'] as String?,
        orderIndex: (json['order_index'] as num?)?.toInt() ?? 0,
      );
}

/// Paged list result (course or topic).
class PagedResult<T> {
  const PagedResult({
    required this.items,
    required this.total,
    required this.limit,
    required this.offset,
  });

  final List<T> items;
  final int total;
  final int limit;
  final int offset;

  bool get hasMore => offset + items.length < total;
}

/// Backend client for the authenticated student's topic library.
class CourseService {
  CourseService({
    required this.config,
    required this.storage,
    http.Client? httpClient,
  }) : _http = httpClient ?? http.Client();

  final AppConfig config;
  final AppStorage storage;
  final http.Client _http;

  /// Simple in-memory cache (short TTL) to avoid refetch storms.
  final Map<String, _CacheEntry> _cache = <String, _CacheEntry>{};
  static const Duration _cacheTtl = Duration(seconds: 30);

  Map<String, String> get _headers {
    final token = storage.token;
    return <String, String>{
      'Content-Type': 'application/json',
      if (token != null && token.isNotEmpty) 'Authorization': 'Bearer $token',
    };
  }

  void invalidateCache() => _cache.clear();

  Future<Course> createCourse(String title, {String? subject}) async {
    final response = await _post(
      config.apiUri('/courses'),
      <String, dynamic>{'title': title.trim(), if (subject != null && subject.trim().isNotEmpty) 'subject': subject.trim()},
    );
    invalidateCache();
    return Course.fromJson(_decode(response));
  }

  Future<CourseTopic> createTopic(String courseId, String title) async {
    final response = await _post(config.apiUri('/courses/$courseId/topics'), <String, dynamic>{'title': title.trim()});
    return CourseTopic.fromJson(_decode(response));
  }

  Future<http.Response> _post(Uri uri, Map<String, dynamic> body) async {
    try { return await _http.post(uri, headers: _headers, body: jsonEncode(body)); }
    catch (e) { throw ApiException.network(e); }
  }

  Future<PagedResult<Course>> listCourses({
    String? query,
    int limit = 50,
    int offset = 0,
    bool forceRefresh = false,
  }) async {
    final cacheKey = 'courses:${query ?? ''}:$limit:$offset';
    if (!forceRefresh) {
      final hit = _cache[cacheKey];
      if (hit != null && hit.isFresh) return hit.value as PagedResult<Course>;
    }
    final queryParams = <String, String>{
      'limit': '$limit',
      'offset': '$offset',
      if (query != null && query.trim().isNotEmpty) 'q': query.trim(),
    };
    final response = await _safeGet(config.apiUri('/courses', query: queryParams));
    final body = _decode(response);
    final rawItems = (body['items'] as List?) ?? const [];
    final result = PagedResult<Course>(
      items: rawItems
          .whereType<Map>()
          .map((m) => Course.fromJson(Map<String, dynamic>.from(m)))
          .toList(),
      total: (body['total'] as num?)?.toInt() ?? rawItems.length,
      limit: (body['limit'] as num?)?.toInt() ?? limit,
      offset: (body['offset'] as num?)?.toInt() ?? offset,
    );
    _cache[cacheKey] = _CacheEntry(result);
    return result;
  }

  Future<PagedResult<CourseTopic>> listTopics(
    String courseId, {
    String? query,
    int limit = 200,
    int offset = 0,
  }) async {
    final queryParams = <String, String>{
      'limit': '$limit',
      'offset': '$offset',
      if (query != null && query.trim().isNotEmpty) 'q': query.trim(),
    };
    final response = await _safeGet(config.apiUri('/courses/$courseId/topics', query: queryParams));
    final body = _decode(response);
    final rawItems = (body['items'] as List?) ?? const [];
    return PagedResult<CourseTopic>(
      items: rawItems
          .whereType<Map>()
          .map((m) => CourseTopic.fromJson(Map<String, dynamic>.from(m)))
          .toList(),
      total: (body['total'] as num?)?.toInt() ?? rawItems.length,
      limit: (body['limit'] as num?)?.toInt() ?? limit,
      offset: (body['offset'] as num?)?.toInt() ?? offset,
    );
  }

  Future<http.Response> _safeGet(Uri uri) async {
    try {
      return await _http.get(uri, headers: _headers);
    } catch (e) {
      throw ApiException.network(e);
    }
  }

  Map<String, dynamic> _decode(http.Response response) {
    if (response.statusCode >= 200 && response.statusCode < 300) {
      try {
        final decoded = jsonDecode(response.body);
        return decoded is Map ? Map<String, dynamic>.from(decoded) : <String, dynamic>{};
      } catch (_) {
        return <String, dynamic>{};
      }
    }
    Map<String, dynamic> body = const <String, dynamic>{};
    try {
      final decoded = jsonDecode(response.body);
      if (decoded is Map) body = Map<String, dynamic>.from(decoded);
    } catch (_) {}
    throw ApiException.fromEnvelope(statusCode: response.statusCode, body: body);
  }

  void dispose() => _http.close();
}

class _CacheEntry {
  _CacheEntry(this.value) : at = DateTime.now();
  final Object value;
  final DateTime at;
  bool get isFresh => DateTime.now().difference(at) < CourseService._cacheTtl;
}
