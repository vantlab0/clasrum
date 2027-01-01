import 'dart:async';
import 'dart:convert';

import 'package:flutter/foundation.dart';
import 'package:flutter/widgets.dart';
import 'package:webview_flutter/webview_flutter.dart';
import 'package:webview_flutter_android/webview_flutter_android.dart';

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
  WebViewController? _controller;
  StreamSubscription<Map<String, dynamic>>? _sub;
  bool _ready = false;
  final List<Map<String, dynamic>> _pending = <Map<String, dynamic>>[];

  @override
  void initState() {
    super.initState();
    if (kIsWeb) return;
    final c = WebViewController();
    c.setJavaScriptMode(JavaScriptMode.unrestricted);
    c.setBackgroundColor(const Color(0x00000000));
    if (c.platform is AndroidWebViewController) {
      final android = c.platform as AndroidWebViewController;
      android.setMediaPlaybackRequiresUserGesture(false);
    }
    c.setNavigationDelegate(NavigationDelegate(
      onPageFinished: (_) async {
        _ready = true;
        _flush();
        _pushState();
      },
    ));
    c.loadFlutterAsset('assets/avatar/avatar.html');
    _controller = c;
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
    if (!_ready || _controller == null) {
      _pending.add(message);
      if (_pending.length > 200) _pending.removeRange(0, _pending.length - 200);
      return;
    }
    final json = jsonEncode(message);
    _controller!.runJavaScript('window.ClasrumAvatarBridge && window.ClasrumAvatarBridge.receive($json);');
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
    final c = _controller;
    if (c == null) return const SizedBox.shrink();
    return WebViewWidget(controller: c);
  }
}
