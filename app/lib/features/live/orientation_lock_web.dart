import 'dart:js_interop';

/// Browser implementation of the orientation lock.
///
/// The Screen Orientation API only accepts a lock while the document is
/// fullscreen and only on browsers that support it (Chrome/Android does,
/// iOS Safari does not). Every call is best-effort: a rejection is reported
/// as `false` and the UI falls back to the rotate-device screen.

@JS('screen')
external _Screen get _screen;

@JS('document')
external _Document get _document;

extension type _Screen._(JSObject _) implements JSObject {
  external _ScreenOrientation? get orientation;
}

extension type _ScreenOrientation._(JSObject _) implements JSObject {
  external JSPromise<JSAny?> lock(String orientation);
  external void unlock();
}

extension type _Document._(JSObject _) implements JSObject {
  external _Element? get fullscreenElement;
  external _Element get documentElement;
}

extension type _Element._(JSObject _) implements JSObject {
  external JSPromise<JSAny?> requestFullscreen();
}

bool get supportsOrientationLock {
  try {
    return _screen.orientation != null;
  } catch (_) {
    return false;
  }
}

Future<bool> lockLandscape() async {
  try {
    if (_document.fullscreenElement == null) {
      await _document.documentElement.requestFullscreen().toDart;
    }
  } catch (_) {
    // Fullscreen requires a user gesture; the lock below may still work.
  }
  try {
    final orientation = _screen.orientation;
    if (orientation == null) return false;
    await orientation.lock('landscape').toDart;
    return true;
  } catch (_) {
    return false;
  }
}

Future<void> unlockOrientation() async {
  try {
    _screen.orientation?.unlock();
  } catch (_) {
    // Browser without the Screen Orientation API: nothing to release.
  }
}
