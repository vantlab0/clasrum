import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/foundation.dart';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'orientation_lock_stub.dart'
    if (dart.library.js_interop) 'orientation_lock_web.dart' as web_lock;

/// Landscape-first orientation policy for the live classroom.
///
/// A teaching blackboard is a horizontal surface: on phones the live board is
/// only ever shown in landscape. Native mobile uses the platform orientation
/// lock (Android `requestedOrientation` through Flutter's SystemChrome); web
/// browsers additionally attempt the Screen Orientation API, which can only
/// succeed in fullscreen and never universally. When the lock is not
/// effective the UI shows [RotateDeviceScreen] instead of squeezing the board
/// into a portrait column. Tablets and desktop keep their normal behaviour.
class DeviceOrientationPolicy {
  const DeviceOrientationPolicy._();

  /// Shortest viewport side below which the device is treated as a phone.
  static const double phoneMaxShortestSide = 600.0;

  static bool isPhone(Size size) =>
      math.min(size.width, size.height) < phoneMaxShortestSide;

  static bool isPortrait(Size size) => size.height > size.width;

  /// True when the current phone viewport is portrait and the board must not
  /// be laid out vertically.
  static bool requiresLandscape(Size size) => isPhone(size) && isPortrait(size);

  static bool get _nativeMobile =>
      !kIsWeb &&
      (defaultTargetPlatform == TargetPlatform.android ||
          defaultTargetPlatform == TargetPlatform.iOS);

  /// Requests landscape while the classroom is open.
  ///
  /// [viewport] lets web only attempt the lock on phone-sized screens.
  /// Returns true when the platform accepted the request synchronously.
  static Future<bool> enterLandscape({Size? viewport}) async {
    if (kIsWeb) {
      if (viewport != null && !isPhone(viewport)) return false;
      return web_lock.lockLandscape();
    }
    if (!_nativeMobile) return false;
    try {
      await SystemChrome.setPreferredOrientations(const <DeviceOrientation>[
        DeviceOrientation.landscapeLeft,
        DeviceOrientation.landscapeRight,
      ]);
      // Give the board the whole landscape viewport: browser/Android
      // navigation bars are transient while teaching.
      await SystemChrome.setEnabledSystemUIMode(SystemUiMode.immersiveSticky);
      return true;
    } catch (_) {
      return false;
    }
  }

  /// Restores every orientation when leaving the classroom.
  static Future<void> restore() async {
    if (kIsWeb) {
      await web_lock.unlockOrientation();
      return;
    }
    if (!_nativeMobile) return;
    try {
      await SystemChrome.setEnabledSystemUIMode(SystemUiMode.edgeToEdge);
      await SystemChrome.setPreferredOrientations(DeviceOrientation.values);
    } catch (_) {
      // Orientation is best-effort; never fail navigation because of it.
    }
  }
}

/// Clean rotate-device screen shown on phones when landscape cannot be
/// forced (browser without the Screen Orientation API, user gesture missing,
/// or a device that ignores the requested orientation).
class RotateDeviceScreen extends StatelessWidget {
  const RotateDeviceScreen({super.key, this.onRequestLandscape});

  /// Re-attempts the orientation lock from a user gesture (web fullscreen +
  /// Screen Orientation API need one).
  final VoidCallback? onRequestLandscape;

  @override
  Widget build(BuildContext context) {
    return ColoredBox(
      color: const Color(0xFF000000),
      child: Center(
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 32),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: <Widget>[
              const Icon(
                Icons.screen_rotation_alt,
                size: 64,
                color: Color(0xFF5B8DEF),
              ),
              const SizedBox(height: 20),
              const Text(
                'Rotate your device',
                textAlign: TextAlign.center,
                style: TextStyle(
                  color: Colors.white,
                  fontSize: 20,
                  fontWeight: FontWeight.w700,
                ),
              ),
              const SizedBox(height: 8),
              const Text(
                'The classroom is an endless horizontal blackboard. '
                'Turn your phone sideways to continue the lesson.',
                textAlign: TextAlign.center,
                style: TextStyle(
                  color: Color(0xB3FFFFFF),
                  fontSize: 14,
                  height: 1.45,
                ),
              ),
              if (onRequestLandscape != null) ...<Widget>[
                const SizedBox(height: 22),
                OutlinedButton(
                  onPressed: onRequestLandscape,
                  style: OutlinedButton.styleFrom(
                    foregroundColor: Colors.white,
                    side: const BorderSide(color: Color(0xFF5B8DEF)),
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(999),
                    ),
                    padding: const EdgeInsets.symmetric(
                        horizontal: 20, vertical: 10),
                  ),
                  child: const Text('Go landscape'),
                ),
              ],
            ],
          ),
        ),
      ),
    );
  }
}
