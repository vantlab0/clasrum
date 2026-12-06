import 'package:flutter/widgets.dart';

import 'tutor_avatar_overlay_stub.dart'
    if (dart.library.html) 'tutor_avatar_overlay_web.dart' as impl;

class TutorAvatarOverlay extends StatelessWidget {
  const TutorAvatarOverlay({
    super.key,
    required this.level,
    required this.speaking,
    this.size = 180,
  });

  /// Tutor audio level (0..1).
  final double level;
  final bool speaking;
  final double size;

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      width: size,
      height: size,
      child: impl.TutorAvatarPlatformView(
        level: level,
        speaking: speaking,
      ),
    );
  }
}
