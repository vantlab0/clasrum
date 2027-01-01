// ignore_for_file: avoid_web_libraries_in_flutter, deprecated_member_use
import 'dart:async';
import 'dart:html' as html;
import 'dart:ui_web' as ui_web;

import 'package:flutter/widgets.dart';

import 'tutor_avatar_bridge.dart';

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
  StreamSubscription<Map<String, dynamic>>? _sub;
  bool _ready = false;
  final List<Map<String, dynamic>> _pending = <Map<String, dynamic>>[];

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
        ..allow = 'autoplay';
      iframe.onLoad.listen((_) {
        _ready = true;
        _flush();
        _pushState();
      });
      _iframe = iframe;
      return iframe;
    });
    _sub = TutorAvatarBridge.instance.stream.listen(_post);
  }

  @override
  void didUpdateWidget(covariant TutorAvatarPlatformView oldWidget) {
    super.didUpdateWidget(oldWidget);
    if (oldWidget.level != widget.level || oldWidget.speaking != widget.speaking) {
      _pushState();
    }
  }

  void _pushState() {
    _post({
      'type': 'avatar_status',
      'status': widget.speaking ? 'speaking' : 'listening',
      'level': widget.level,
      'speaking': widget.speaking,
    });
  }

  void _post(Map<String, dynamic> message) {
    if (!_ready) {
      _pending.add(message);
      if (_pending.length > 200) _pending.removeRange(0, _pending.length - 200);
      return;
    }
    final cw = _iframe?.contentWindow;
    if (cw == null) return;
    try {
      cw.postMessage(message, '*');
    } catch (_) {}
  }

  void _flush() {
    if (!_ready) return;
    final items = List<Map<String, dynamic>>.from(_pending);
    _pending.clear();
    for (final m in items) {
      _post(m);
    }
  }

  @override
  void dispose() {
    _sub?.cancel();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return HtmlElementView(viewType: _viewType);
  }
}
