import 'package:flutter/widgets.dart';

class TutorAvatarPlatformView extends StatelessWidget {
  const TutorAvatarPlatformView({
    super.key,
    required this.level,
    required this.speaking,
  });

  final double level;
  final bool speaking;

  @override
  Widget build(BuildContext context) {
    return const SizedBox.shrink();
  }
}
