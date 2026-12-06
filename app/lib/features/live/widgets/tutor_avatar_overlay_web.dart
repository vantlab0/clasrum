// ignore_for_file: avoid_web_libraries_in_flutter, deprecated_member_use
import 'dart:html' as html;
import 'dart:ui_web' as ui_web;

import 'package:flutter/widgets.dart';

class TutorAvatarPlatformView extends StatefulWidget {
  const TutorAvatarPlatformView({
    super.key,
    required this.level,
    required this.speaking,
  });

  final double level;
  final bool speaking;

  @override
  State<TutorAvatarPlatformView> createState() => _TutorAvatarPlatformViewState();
}

class _TutorAvatarPlatformViewState extends State<TutorAvatarPlatformView> {
  static int _nextId = 0;
  late final String _viewType;
  html.IFrameElement? _iframe;

  @override
  void initState() {
    super.initState();
    _viewType = 'tutor-avatar-${_nextId++}';
    ui_web.platformViewRegistry.registerViewFactory(_viewType, (int viewId) {
      final iframe = html.IFrameElement()
        ..src = 'assets/assets/avatar/avatar.html'
        ..style.border = '0'
        ..style.width = '100%'
        ..style.height = '100%'
        ..style.background = 'transparent'
        ..style.pointerEvents = 'none'
        ..allow = '';
      iframe.onLoad.listen((_) {
        _push();
      });
      _iframe = iframe;
      return iframe;
    });
  }

  @override
  void didUpdateWidget(covariant TutorAvatarPlatformView oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.level != widget.level || oldWidget.speaking != widget.speaking) {
      _push();
    }
  }

  void _push() {
    final cw = _iframe?.contentWindow;
    if (cw == null) return;
    try {
      cw.postMessage({
        'type': 'tutor_audio',
        'level': widget.level,
        'speaking': widget.speaking,
      }, '*');
    } catch (_) {
      // best-effort
    }
  }

  @override
  Widget build(BuildContext context) {
    return HtmlElementView(viewType: _viewType);
  }
}
