// Development-only board harness used for visual regression recordings.
//
// It is NOT part of the shipped application (the production entrypoint is
// lib/main.dart). It drives the real BlackboardController + BlackboardView +
// BoardViewportController with a scripted lesson so browser-based recordings
// can show: chalk writing, horizontal world expansion, and SVG paint latency.
//
// Build/serve:
//   flutter build web --release -t lib/dev/board_demo_main.dart --base-href /
//   python3 -m http.server 8099 -d build/web
import 'dart:async';
import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../blackboard/blackboard.dart';
import '../blackboard/model/board_transform.dart';
import '../blackboard/runtime/board_viewport_controller.dart';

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

class _ScriptedBlock {
  const _ScriptedBlock({
    required this.atMillis,
    required this.type,
    required this.id,
    required this.payload,
  });

  final int atMillis;
  final String type;
  final String id;
  final Map<String, dynamic> payload;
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
  double _worldRight = 0;
  double _cameraX = 0;
  int _sequence = 0;
  bool _ready = false;
  Size? _lastSize;

  static const String _svgOne = '''
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">
  <rect x="250" y="250" width="220" height="140" rx="18" fill="none" stroke="#00D9FF" stroke-width="6"/>
  <line x1="470" y1="320" x2="690" y2="320" stroke="#FFD740" stroke-width="7"/>
  <polygon points="690,320 660,302 660,338" fill="#FFD740"/>
  <line x1="360" y1="250" x2="360" y2="110" stroke="#76FF03" stroke-width="7"/>
  <polygon points="360,110 342,140 378,140" fill="#76FF03"/>
  <line x1="360" y1="390" x2="360" y2="470" stroke="#FF6EC7" stroke-width="7"/>
  <polygon points="360,470 342,440 378,440" fill="#FF6EC7"/>
  <text x="500" y="295" fill="#FFD740" font-size="30" font-family="sans-serif">F</text>
  <text x="375" y="130" fill="#76FF03" font-size="30" font-family="sans-serif">N</text>
  <text x="375" y="455" fill="#FF6EC7" font-size="30" font-family="sans-serif">W</text>
  <text x="300" y="330" fill="#9CC9E3" font-size="28" font-family="sans-serif">m</text>
</svg>''';

  static const String _svgTwo = '''
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">
  <circle cx="200" cy="250" r="110" fill="none" stroke="#B388FF" stroke-width="6"/>
  <circle cx="600" cy="250" r="110" fill="none" stroke="#1DE9B6" stroke-width="6"/>
  <line x1="310" y1="250" x2="490" y2="250" stroke="#FFD740" stroke-width="6"/>
  <polygon points="490,250 462,234 462,266" fill="#FFD740"/>
  <polygon points="310,250 338,234 338,266" fill="#FFD740"/>
  <text x="150" y="255" fill="#B388FF" font-size="30" font-family="sans-serif">A</text>
  <text x="640" y="255" fill="#1DE9B6" font-size="30" font-family="sans-serif">B</text>
  <text x="380" y="225" fill="#FFD740" font-size="26" font-family="sans-serif">x</text>
</svg>''';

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
    final blocks = <_ScriptedBlock>[];
    var x = 0.04;
    var region = 0;
    void heading(String text, int ms, {String? id}) {
      blocks.add(_ScriptedBlock(
        atMillis: ms,
        type: 'write_heading',
        id: id ?? 'h_${blocks.length}',
        payload: <String, dynamic>{
          'text': text,
          'level': 2,
          'color': 'blue',
          'underline': true,
          'coordinate_space': 'world',
          'position': <String, dynamic>{'x': x, 'y': _nextY(blocks, x)},
          'size': <String, dynamic>{'w': 0.62, 'h': 0.10},
        },
      ));
    }

    void body(String text, int ms, {double h = 0.14}) {
      blocks.add(_ScriptedBlock(
        atMillis: ms,
        type: 'write_text',
        id: 't_${blocks.length}',
        payload: <String, dynamic>{
          'text': text,
          'style': 'body',
          'color': 'primary',
          'max_width': 0.62,
          'coordinate_space': 'world',
          'position': <String, dynamic>{'x': x, 'y': _nextY(blocks, x)},
          'size': <String, dynamic>{'w': 0.62, 'h': h},
        },
      ));
    }

    void equation(String latex, int ms) {
      blocks.add(_ScriptedBlock(
        atMillis: ms,
        type: 'write_equation',
        id: 'e_${blocks.length}',
        payload: <String, dynamic>{
          'latex': latex,
          'color': 'yellow',
          'coordinate_space': 'world',
          'position': <String, dynamic>{'x': x, 'y': _nextY(blocks, x)},
          'size': <String, dynamic>{'w': 0.5, 'h': 0.09},
        },
      ));
    }

    void bullets(List<String> items, int ms) {
      blocks.add(_ScriptedBlock(
        atMillis: ms,
        type: 'write_bullet_list',
        id: 'b_${blocks.length}',
        payload: <String, dynamic>{
          'items': items,
          'style': 'bullet',
          'marker_color': 'yellow',
          'color': 'primary',
          'coordinate_space': 'world',
          'position': <String, dynamic>{'x': x, 'y': _nextY(blocks, x)},
          'size': <String, dynamic>{'w': 0.62, 'h': 0.12},
        },
      ));
    }

    void svg(String id, String content, int ms, {bool beside = true}) {
      final y = beside ? 0.06 : _nextY(blocks, x);
      blocks.add(_ScriptedBlock(
        atMillis: ms,
        type: 'svg_illustration',
        id: id,
        payload: <String, dynamic>{
          'svg': content,
          'view_box': '0 0 800 500',
          'content_hash': 'demo_$id',
          'element_count': 12,
          'title': id,
          'alt': id,
          'coordinate_space': 'world',
          'position': <String, dynamic>{'x': x + (beside ? 0.66 : 0.0), 'y': y},
          'size': <String, dynamic>{'w': 0.48, 'h': 0.38},
        },
      ));
    }

    // Region 0 ------------------------------------------------------------
    heading("Newton's Second Law", 0);
    body('The net force on an object equals its mass times its acceleration.', 1200);
    equation(r'F = m\,a', 2400);
    bullets(<String>['Force is a vector', 'Mass resists acceleration'], 3300);
    body('Worked example: a 2 kg block under a 10 N net force accelerates at 5 m/s².', 4500);
    equation(r'a = \frac{F}{m} = \frac{10}{2} = 5\ \mathrm{m/s^2}', 5700);
    svg('force-diagram', _svgOne, 6600);

    // Region 1 ------------------------------------------------------------
    x = 1.85;
    region = 1;
    heading('Why the board never ends', 9000);
    body('Each column holds one readable idea. When it fills, the world opens a new region to the right.', 10200);
    bullets(<String>['No page boundaries', 'No vertical scrolling', 'The camera follows the newest region'], 11400);
    equation(r'\text{world width} \to \infty', 12600);

    // Region 2 ------------------------------------------------------------
    x = 3.65;
    region = 2;
    heading('Horizontal expansion', 14000);
    body('Drag right to revisit earlier material while the tutor keeps writing.', 15200);
    svg('set-diagram', _svgTwo, 16400);
    bullets(<String>['A ∪ B', 'shared element x'], 17600);

    // Region 3 ------------------------------------------------------------
    x = 5.45;
    region = 3;
    heading('One continuous surface', 19000);
    body('Every region stays on the same axis: nothing is erased to make room.', 20200);
    equation(r'x_1 < x_2 < x_3 < \dots', 21400);

    for (final block in blocks) {
      _timers.add(Timer(Duration(milliseconds: block.atMillis + 2000), () {
        if (!mounted) return;
        _enqueuedAt[block.id] = DateTime.now();
        _board.enqueue(_event(block));
      }));
    }
    // Gentle manual pan at the end to show backward navigation.
    _timers.add(Timer(const Duration(milliseconds: 24000), () {
      if (!mounted) return;
      _viewport.suspendFollow();
      _viewport.panByPixels(320);
    }));
    _timers.add(Timer(const Duration(milliseconds: 25000), () {
      if (!mounted) return;
      _viewport.returnToLive();
    }));
    debugPrint('[board-demo] script has ${blocks.length} blocks in $region regions');
  }

  double _nextY(List<_ScriptedBlock> blocks, double regionX) {
    var bottom = 0.05;
    for (final block in blocks) {
      final pos = block.payload['position'];
      final size = block.payload['size'];
      if (pos is! Map || size is! Map) continue;
      if (((pos['x'] as num?)?.toDouble() ?? 0) != regionX) continue;
      bottom = math.max(
        bottom,
        ((pos['y'] as num?)?.toDouble() ?? 0) + ((size['h'] as num?)?.toDouble() ?? 0.1),
      );
    }
    return math.min(0.9, bottom + 0.025);
  }

  BoardEvent _event(_ScriptedBlock block) {
    _sequence++;
    return BoardEvent.fromJson(<String, dynamic>{
      'event_id': 'demo_${block.id}_$_sequence',
      'session_id': 'demo-session',
      'sequence': _sequence,
      'type': block.type,
      'element_id': block.id,
      'payload': block.payload,
      'created_at': DateTime.now().toUtc().toIso8601String(),
      'board_revision': _sequence,
      'animate': true,
    });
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

  String get _svgMetric {
    final values = _paintMs.entries
        .where((entry) => entry.key.contains('diagram'))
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
          BlackboardView(
            controller: _board,
            viewportController: _viewport,
          ),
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
