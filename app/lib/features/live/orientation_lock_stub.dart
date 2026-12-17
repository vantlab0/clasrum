/// Non-web orientation lock: nothing to do, native platforms use
/// `SystemChrome.setPreferredOrientations` instead.
Future<bool> lockLandscape() async => false;

Future<void> unlockOrientation() async {}

bool get supportsOrientationLock => false;
