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

  final Map<String, _SvgPictureEntry> _entries = <String, _SvgPictureEntry>{};
  final Set<String> _pending = <String>{};
  final Set<String> _failed = <String>{};

  /// Fired when a picture finishes decoding so the board can repaint.
  VoidCallback? onChanged;

  _SvgPictureEntry? get(String svg) => _entries[svg];
  bool hasFailed(String svg) => _failed.contains(svg);

  /// Schedule decoding of [svg] if it is not cached yet.
  void request(String svg) {
    if (svg.isEmpty ||
        _entries.containsKey(svg) ||
        _pending.contains(svg) ||
        _failed.contains(svg)) {
      return;
    }
    _pending.add(svg);
    unawaited(_decode(svg));
  }

  Future<void> _decode(String svg) async {
    try {
      final loader = SvgStringLoader(svg);
      final ByteData bytes = await loader.loadBytes(null).timeout(
        const Duration(seconds: 5),
        onTimeout: () => throw TimeoutException('SVG loadBytes timeout'),
      );
      final PictureInfo info = await decodeVectorGraphics(
        bytes,
        locale: null,
        textDirection: ui.TextDirection.ltr,
        clipViewbox: true,
        loader: loader,
      ).timeout(
        const Duration(seconds: 5),
        onTimeout: () => throw TimeoutException('SVG decode timeout'),
      );
      _entries[svg] = _SvgPictureEntry(info.picture, info.size);
      if (_entries.length > 32) {
        final oldestKey = _entries.keys.first;
        _entries.remove(oldestKey)?.picture.dispose();
      }
      onChanged?.call();
    } catch (e) {
      debugPrint('[SvgPictureCache] decode failed: $e');
      _failed.add(svg);
      if (_failed.length > 64) {
        _failed.remove(_failed.first);
      }
    } finally {
      _pending.remove(svg);
    }
  }

  void clear() {
    for (final entry in _entries.values) {
      entry.picture.dispose();
    }
    _entries.clear();
  }
}
