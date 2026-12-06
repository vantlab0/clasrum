import 'dart:async';
import 'dart:ui' as ui;

import 'package:flutter/foundation.dart';
import 'package:flutter_svg/flutter_svg.dart';
// decodeVectorGraphics is not re-exported by vector_graphics' public barrel.
import 'package:vector_graphics/src/listener.dart' show decodeVectorGraphics;

class _SvgPictureEntry {
  const _SvgPictureEntry(this.picture, this.size);

  final ui.Picture picture;
  final ui.Size size;
}

/// Async decoder + small LRU cache for sanitized text-model SVG illustrations.
///
/// The board painter is synchronous, so SVG is decoded in the background and
/// cached as a native `ui.Picture`; once ready the painter draws it directly
/// onto the board canvas with the normal pan/zoom transform.
class SvgPictureCache {
  SvgPictureCache._();

  static final SvgPictureCache instance = SvgPictureCache._();

  static const int _maxRetries = 2;
  static const Duration _decodeTimeout = Duration(seconds: 8);

  final Map<String, _SvgPictureEntry> _entries = <String, _SvgPictureEntry>{};
  final Set<String> _pending = <String>{};
  final Set<String> _failed = <String>{};
  final Map<String, int> _attempts = <String, int>{};

  /// Fired when a picture finishes decoding (or fails terminally) so the board can repaint.
  VoidCallback? onChanged;

  _SvgPictureEntry? get(String svg) => _entries[svg];
  bool hasFailed(String svg) => _failed.contains(svg);

  /// Schedule decoding of [svg] if it is not cached yet.
  void request(String svg) {
    if (svg.isEmpty || _entries.containsKey(svg) || _pending.contains(svg)) {
      return;
    }
    final attempts = _attempts[svg] ?? 0;
    if (_failed.contains(svg) && attempts >= _maxRetries) {
      return;
    }
    _failed.remove(svg);
    _pending.add(svg);
    final nextAttempt = attempts + 1;
    _attempts[svg] = nextAttempt;
    unawaited(_decode(svg, nextAttempt));
  }

  Future<void> _decode(String svg, int attempt) async {
    final sw = Stopwatch()..start();
    try {
      final loader = SvgStringLoader(svg);
      final ByteData bytes = await loader.loadBytes(null).timeout(
        _decodeTimeout,
        onTimeout: () => throw TimeoutException('SVG loadBytes timeout'),
      );
      final PictureInfo info = await decodeVectorGraphics(
        bytes,
        locale: null,
        textDirection: ui.TextDirection.ltr,
        clipViewbox: true,
        loader: loader,
      ).timeout(
        _decodeTimeout,
        onTimeout: () => throw TimeoutException('SVG decode timeout'),
      );
      _entries[svg] = _SvgPictureEntry(info.picture, info.size);
      _failed.remove(svg);
      if (_entries.length > 32) {
        final oldestKey = _entries.keys.first;
        _entries.remove(oldestKey)?.picture.dispose();
      }
      debugPrint('[SvgPictureCache] decode ok attempt=$attempt ms=${sw.elapsedMilliseconds} bytes=${svg.length}');
      onChanged?.call();
    } catch (e) {
      final canRetry = attempt < _maxRetries;
      debugPrint('[SvgPictureCache] decode failed attempt=$attempt/$_maxRetries ms=${sw.elapsedMilliseconds} retry=$canRetry error=$e');
      if (canRetry) {
        // Allow next paint/request to retry.
        _pending.remove(svg);
        Future<void>.delayed(const Duration(milliseconds: 150), () {
          request(svg);
        });
        return;
      }
      _failed.add(svg);
      if (_failed.length > 64) {
        _failed.remove(_failed.first);
      }
      onChanged?.call();
    } finally {
      _pending.remove(svg);
    }
  }

  void clear() {
    for (final entry in _entries.values) {
      entry.picture.dispose();
    }
    _entries.clear();
    _failed.clear();
    _attempts.clear();
    _pending.clear();
  }
}
