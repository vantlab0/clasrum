// Development-only board harness used for visual regression recordings.
//
// It is NOT part of the shipped application (the production entrypoint is
// lib/main.dart). It drives the real BlackboardController + BlackboardView +
// BoardViewportController with backend-generated world placements (see
// backend/scripts/generate_board_demo_fixture.py), so recordings show real
// region expansion, gaps and SVG paint latency.
//
// Build/serve:
//   flutter build web --release -t lib/dev/board_demo_main.dart --base-href /
//   python3 -m http.server 8099 -d build/web
import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';

import '../blackboard/blackboard.dart';
import '../blackboard/model/board_profile.dart';
import '../blackboard/model/board_transform.dart';
import '../blackboard/runtime/board_viewport_controller.dart';
import 'board_demo_data.g.dart';

void main() {
  runApp(const BoardDemoApp());
}

class BoardDemoApp extends StatelessWidget {
  const BoardDemoApp({super.key});

  @override
  Widget build(BuildContext context) {
    return const MaterialApp(
      debugShowCheckedModeBanner: false,
      home: BoardDemoScreen(),
    );
  }
}

class BoardDemoScreen extends StatefulWidget {
  const BoardDemoScreen({super.key});

  @override
  State<BoardDemoScreen> createState() => _BoardDemoScreenState();
}

class _BoardDemoScreenState extends State<BoardDemoScreen>
    with SingleTickerProviderStateMixin {
  late final BlackboardController _board;
  late final BoardViewportController _viewport;
  final List<Timer> _timers = <Timer>[];
  final Map<String, DateTime> _enqueuedAt = <String, DateTime>{};
  final Map<String, double> _paintMs = <String, double>{};
  final Set<String> _svgIds = <String>{};
  double _worldRight = 0;
  double _cameraX = 0;
  bool _ready = false;
  Size? _lastSize;
  DateTime? _lastAudit;

  @override
  void initState() {
    super.initState();
    _board = BlackboardController();
    _viewport = BoardViewportController(tickerProvider: this);
    _board.addListener(_onBoardChanged);
    // Let the web engine load fonts/canvaskit before the script starts.
    _timers.add(Timer(const Duration(milliseconds: 1800), () {
      if (mounted) setState(() => _ready = true);
      _runScript();
    }));
  }

  @override
  void dispose() {
    for (final timer in _timers) {
      timer.cancel();
    }
    _board.removeListener(_onBoardChanged);
    _board.dispose();
    _viewport.dispose();
    super.dispose();
  }

  // ---------------------------------------------------------------- script --
  void _runScript() {
    final size = _lastSize ?? MediaQuery.sizeOf(context);
    final profile = BoardProfile.forViewport(size);
    final source = profile.kind == BoardProfileKind.mobileLandscape
        ? boardDemoMobileJson
        : boardDemoDesktopJson;
    debugPrint('[board-demo] fixture profile ${profile.name} at $size');
    final data = jsonDecode(source) as Map<String, dynamic>;
    final events = (data['events'] as List).cast<Map<String, dynamic>>();
    for (var index = 0; index < events.length; index++) {
      final event = BoardEvent.fromJson(events[index]);
      _timers.add(Timer(Duration(milliseconds: 250 + index * 1100), () {
        if (!mounted) return;
        final id = event.elementId;
        if (id != null) {
          _enqueuedAt[id] = DateTime.now();
          if (event.kind == BoardEventType.svgIllustration) _svgIds.add(id);
        }
        _board.enqueue(event);
      }));
    }
    final end = 250 + events.length * 1100;
    // Gentle manual pan at the end to show backward navigation, then return.
    _timers.add(Timer(Duration(milliseconds: end + 1500), () {
      if (!mounted) return;
      _viewport.suspendFollow();
      _viewport.panByPixels(320);
    }));
    _timers.add(Timer(Duration(milliseconds: end + 2600), () {
      if (!mounted) return;
      _viewport.returnToLive();
    }));
    debugPrint('[board-demo] ${events.length} backend-placed events');
  }

  // ------------------------------------------------------------- rendering --
  void _onBoardChanged() {
    final bounds = _board.measuredContentBounds(clampToExtent: false);
    _viewport.onContentBoundsChanged(bounds);
    if (_ready) {
      unawaited(_viewport.followLatestContent(
        contentBounds: bounds,
        animate: true,
      ));
    }
    WidgetsBinding.instance.addPostFrameCallback((_) {
      if (!mounted) return;
      final now = DateTime.now();
      var painted = false;
      for (final entry in _enqueuedAt.entries) {
        if (_paintMs.containsKey(entry.key)) continue;
        if (_board.renderCache.bounds[entry.key] != null) {
          _paintMs[entry.key] =
              now.difference(entry.value).inMicroseconds / 1000.0;
          painted = true;
        }
      }
      final right = bounds?.right ?? 0;
      final camera = _viewport.cameraX;
      _audit();
      if (painted ||
          (right - _worldRight).abs() > 0.001 ||
          (camera - _cameraX).abs() > 0.001) {
        setState(() {
          _worldRight = right;
          _cameraX = camera;
        });
      }
    });
  }

  /// Emits a machine-readable geometry audit that Playwright asserts on.
  void _audit() {
    final now = DateTime.now();
    if (_lastAudit != null &&
        now.difference(_lastAudit!).inMilliseconds < 500) {
      return;
    }
    _lastAudit = now;
    final rects = _board.renderCache.bounds.entries.toList(growable: false);
    var overlaps = 0;
    for (var i = 0; i < rects.length; i++) {
      for (var j = i + 1; j < rects.length; j++) {
        if (rects[i].value.intersects(rects[j].value)) overlaps++;
      }
    }
    final size = _lastSize ?? MediaQuery.sizeOf(context);
    final profile = BoardProfile.forViewport(size);
    final svg = _paintMs.entries
        .where((entry) => _svgIds.contains(entry.key))
        .map((entry) => entry.value.round())
        .toList(growable: false);
    debugPrint('[board-audit] ${jsonEncode(<String, dynamic>{
      'profile': profile.name,
      'width': size.width,
      'height': size.height,
      'painted': rects.length,
      'overlaps': overlaps,
      'worldRight': double.parse(_worldRight.toStringAsFixed(3)),
      'cameraX': double.parse(_cameraX.toStringAsFixed(3)),
      'visibleWidth': double.parse(_viewport.visibleWidth.toStringAsFixed(3)),
      'svgPaintMs': svg,
    })}');
  }

  String get _svgMetric {
    final values = _paintMs.entries
        .where((entry) => _svgIds.contains(entry.key))
        .map((entry) => '${entry.key}: ${entry.value.toStringAsFixed(0)} ms')
        .toList(growable: false);
    return values.isEmpty ? 'SVG: waiting…' : 'SVG paint → ${values.join('  •  ')}';
  }

  @override
  Widget build(BuildContext context) {
    final size = MediaQuery.sizeOf(context);
    if (_lastSize != size) {
      _lastSize = size;
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) _viewport.onViewportSizeChanged(size);
      });
    }
    final transform = BoardTransform.fromSize(size, cameraX: _viewport.cameraX);
    return Scaffold(
      backgroundColor: const Color(0xFF0B0C0B),
      body: Stack(
        fit: StackFit.expand,
        children: <Widget>[
          BlackboardView(controller: _board, viewportController: _viewport),
          Positioned(
            top: 10,
            left: 12,
            right: 12,
            child: IgnorePointer(
              child: Container(
                padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 8),
                decoration: BoxDecoration(
                  color: const Color(0xCC101210),
                  borderRadius: BorderRadius.circular(10),
                  border: Border.all(color: const Color(0x5560FFC0)),
                ),
                child: Wrap(
                  spacing: 18,
                  runSpacing: 4,
                  children: <Widget>[
                    Text(
                      _ready ? 'CLASRUM BOARD DEMO' : 'BOOTING…',
                      style: const TextStyle(
                        color: Color(0xFF76FF03),
                        fontSize: 12,
                        fontWeight: FontWeight.w700,
                        letterSpacing: 1.2,
                      ),
                    ),
                    Text(
                      'world right ${_worldRight.toStringAsFixed(2)}  •  camera ${_cameraX.toStringAsFixed(2)}'
                      '  •  visible ${transform.visibleWorldRect.w.toStringAsFixed(2)}',
                      style: const TextStyle(color: Color(0xFF9CC9E3), fontSize: 12),
                    ),
                    Text(
                      _svgMetric,
                      style: const TextStyle(color: Color(0xFFFFD740), fontSize: 12),
                    ),
                  ],
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }
}
