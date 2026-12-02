import 'dart:convert';

import 'package:http/http.dart' as http;

import '../core/config.dart';
import '../core/errors.dart';
import '../core/storage.dart';
import '../features/mingpt/mini_gpt_input_bar.dart';

/// Uploads files to the backend (`POST /uploads`), reporting progress.
class UploadService {
  UploadService({required this.config, required this.storage, http.Client? httpClient})
      : _http = httpClient ?? http.Client();

  final AppConfig config;
  final AppStorage storage;
  final http.Client _http;

  /// Upload [attachment], mutating it with progress + result. Throws on error.
  Future<void> upload(PendingAttachment attachment) async {
    final token = storage.token;
    final uri = config.apiUri('/uploads');
    final request = http.MultipartRequest('POST', uri);
    if (token != null && token.isNotEmpty) {
      request.headers['Authorization'] = 'Bearer $token';
    }
    http.MultipartFile file;
    if (attachment.bytes != null) {
      file = http.MultipartFile.fromBytes('file', attachment.bytes!, filename: attachment.name);
    } else {
      file = await http.MultipartFile.fromPath('file', attachment.localPath, filename: attachment.name);
    }
    request.files.add(file);

    attachment.uploadProgress = 0.1;
    final streamed = await _http.send(request);
    attachment.uploadProgress = 0.7;
    final bodyText = await streamed.stream.bytesToString();
    if (streamed.statusCode < 200 || streamed.statusCode >= 300) {
      Map<String, dynamic> body = const <String, dynamic>{};
      try { final d = jsonDecode(bodyText); if (d is Map) body = Map<String, dynamic>.from(d); } catch (_) {}
      throw ApiException.fromEnvelope(statusCode: streamed.statusCode, body: body);
    }
    Map<String, dynamic> body;
    try { body = Map<String, dynamic>.from(jsonDecode(bodyText) as Map); } catch (_) { body = const <String, dynamic>{}; }
    attachment.uploadedUrl = body['url'] as String?;
    attachment.uploadId = body['id'] as String?;
    // resolve relative URL against API base
    if (attachment.uploadedUrl != null && attachment.uploadedUrl!.startsWith('/')) {
      attachment.uploadedUrl = config.baseUri.resolve(attachment.uploadedUrl!).toString();
    }
    attachment.uploadProgress = 1.0;
    // note: auth required to download; backend enforces ownership
  }

  void dispose() => _http.close();
}
