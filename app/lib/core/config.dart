import 'dart:core';

/// Runtime configuration for the MingBai app.
///
/// The API origin is injected at build time:
///
/// ```sh
/// flutter run \
///   --dart-define=API_BASE_URL=http://192.168.1.20:8000
/// ```
///
/// Without `API_BASE_URL`, builds target [defaultApiBaseUrl].
///
/// Production default is `https://mingbai.vantlabltd.com`. Local development is
/// NOT broken by this default: pass `--dart-define=API_BASE_URL=...` (e.g.
/// `http://10.0.2.2:8000` for the Android emulator, `http://localhost:8000`
/// for the iOS simulator, or a LAN address for a physical device) at
/// build/run time.
class AppConfig {
  AppConfig({
    required String apiBaseUrl,
  })  : apiBaseUrl = _normalize(apiBaseUrl),
        _baseUri = Uri.parse(_normalize(apiBaseUrl));

  /// Production backend origin. Can be overridden at build/run time with:
  /// `--dart-define=API_BASE_URL=http://localhost:8000`
  static const String defaultApiBaseUrl = 'https://mingbai.vantlabltd.com';

  /// Constructs the configuration from build-time environment values.
  factory AppConfig.fromEnvironment() {
    const raw = String.fromEnvironment(
      'API_BASE_URL',
      defaultValue: defaultApiBaseUrl,
    );
    return AppConfig(apiBaseUrl: raw);
  }

  /// Normalized REST origin, e.g. `http://10.0.2.2:8000`.
  final String apiBaseUrl;
  final Uri _baseUri;

  Uri get baseUri => _baseUri;

  /// WebSocket origin derived from [apiBaseUrl]: `http` → `ws`, `https` → `wss`.
  String get wsBaseUrl {
    switch (_baseUri.scheme) {
      case 'https':
      case 'wss':
        return _baseUri.replace(scheme: 'wss').toString();
      default:
        return _baseUri.replace(scheme: 'ws').toString();
    }
  }

  String get _apiRoot {
    final path = _baseUri.path.replaceAll(RegExp(r'/+$'), '');
    if (path.endsWith('/api/v1')) {
      return path;
    }
    return '$path/api/v1';
  }

  /// Builds a REST URL below `/api/v1`, e.g. `apiUri('/lessons')` →
  /// `http://10.0.2.2:8000/api/v1/lessons`.
  Uri apiUri(String path, {Map<String, String>? query}) {
    final normalized = path.startsWith('/') ? path : '/$path';
    return _baseUri.replace(
      path: '$_apiRoot$normalized',
      queryParameters: (query == null || query.isEmpty) ? null : query,
    );
  }

  /// Builds the lesson WebSocket URL per CONTRACTS §6 (`?token=<jwt>`).
  Uri lessonSocketUri(String lessonId, {required String token}) {
    return apiUri(
      '/ws/lessons/$lessonId',
      query: <String, String>{'token': token},
    ).replace(scheme: _baseUri.scheme == 'https' ? 'wss' : 'ws');
  }

  /// Builds the room participant WebSocket URL.
  Uri roomSocketUri(String roomId, {required String token}) {
    return apiUri(
      '/ws/rooms/$roomId',
      query: <String, String>{'token': token},
    ).replace(scheme: _baseUri.scheme == 'https' ? 'wss' : 'ws');
  }

  /// Builds the MinGPT conversation voice WebSocket URL (`?token=<jwt>`).
  ///
  /// Conversation voice is conversation-scoped, NOT lesson-scoped: it must
  /// never reuse the classroom `/ws/lessons/{id}` path with a conversation id.
  Uri conversationVoiceSocketUri(String conversationId,
      {required String token}) {
    return apiUri(
      '/ws/conversations/$conversationId/voice',
      query: <String, String>{'token': token},
    ).replace(scheme: _baseUri.scheme == 'https' ? 'wss' : 'ws');
  }

  static String _normalize(String raw) {
    var value = raw.trim();
    if (value.isEmpty) {
      value = defaultApiBaseUrl;
    }
    if (!value.contains('://')) {
      value = 'http://$value';
    }
    final parsed = Uri.tryParse(value);
    if (parsed == null || parsed.host.isEmpty) {
      throw ArgumentError.value(raw, 'apiBaseUrl', 'Not a valid server URL');
    }
    var result = parsed
        .replace(
          path: parsed.path.replaceAll(RegExp(r'/+$'), ''),
        )
        .toString();
    while (result.endsWith('/')) {
      result = result.substring(0, result.length - 1);
    }
    return result;
  }
}
