import 'dart:math' as math;

import 'package:flutter/material.dart';

import '../../blackboard/blackboard.dart';

/// Tools available on the student blackboard layer.
enum StudentTool {
  move,
  pen,
  highlighter,
  eraser,
  line,
  rectangle,
  ellipse,
  arrow,
  text,
}

/// Owns the student interaction layer: pending stroke preview, tool settings,
/// hit testing against student-owned elements only, and an independent
/// undo/redo history.
///
/// Every mutation is sent to the backend as a validated student operation; the
/// server stamps ownership and persists it as a board event. Nothing here can
/// mutate teacher content.
class StudentBoardController extends ChangeNotifier {
  StudentBoardController({
    required this.sendOp,
    required this.document,
  });

  /// Sends one `board.student_op` operation.
  final void Function(Map<String, dynamic> operation) sendOp;

  /// Current board document (for ownership-aware hit testing).
  final BoardDocument Function() document;

  StudentTool _tool = StudentTool.pen;
  Color _color = const Color(0xFFF2F0E8);
  double _width = 2.4;

  final List<Offset> _points = <Offset>[];
  Offset? _start;
  bool _drawing = false;
  String? _movingId;
  Offset? _moveOrigin;

  final List<_StudentAction> _undo = <_StudentAction>[];
  final List<_StudentAction> _redo = <_StudentAction>[];
  final Map<String, _StudentAction> _bindings = <String, _StudentAction>{};
  int _opCounter = 0;

  // Realtime ink chunking.
  String? _activeStrokeId;
  DateTime _lastInkFlushAt = DateTime.fromMillisecondsSinceEpoch(0);
  int _inkSentPointCount = 0;
  static const int _inkChunkMinPoints = 6;
  static const Duration _inkChunkMinInterval = Duration(milliseconds: 70);

  StudentTool get tool => _tool;
  Color get color => _color;
  double get width => _width;
  List<Offset> get pendingPoints => List<Offset>.unmodifiable(_points);
  Offset? get pendingStart => _start;
  bool get isDrawing => _drawing;
  bool get canUndo => _undo.isNotEmpty;
  bool get canRedo => _redo.isNotEmpty;

  void setTool(StudentTool next) {
    if (_tool == next) return;
    _tool = next;
    _points.clear();
    _start = null;
    _drawing = false;
    _movingId = null;
    notifyListeners();
  }

  void setColor(Color next) {
    _color = next;
    notifyListeners();
  }

  void setWidth(double next) {
    _width = next.clamp(0.8, 10.0);
    notifyListeners();
  }

  String _nextOpId(String prefix) => '$prefix-${DateTime.now().microsecondsSinceEpoch}-${_opCounter++}';

  // ---------------------------------------------------------------- input --
  void pointerDown(Offset world) {
    switch (_tool) {
      case StudentTool.move:
        final element = _studentAt(world);
        if (element != null) {
          _movingId = element.elementId;
          _moveOrigin = Offset(element.position?.x ?? 0, element.position?.y ?? 0);
          _start = world;
          _drawing = true;
          notifyListeners();
        }
      case StudentTool.eraser:
        _drawing = true;
        _points
          ..clear()
          ..add(world);
        notifyListeners();
      case StudentTool.text:
        _start = world;
        notifyListeners();
      default:
        _drawing = true;
        _start = world;
        _activeStrokeId = _nextOpId('stroke');
        _lastInkFlushAt = DateTime.fromMillisecondsSinceEpoch(0);
        _inkSentPointCount = 0;
        _points
          ..clear()
          ..add(world);
        notifyListeners();
    }
  }

  void pointerMove(Offset world) {
    if (!_drawing) return;
    if (_tool == StudentTool.pen || _tool == StudentTool.highlighter) {
      if (_points.isEmpty || (world - _points.last).distance > 0.0015) {
        _points.add(world);
        _maybeFlushInkChunk(force: false);
      }
    } else if (_tool == StudentTool.eraser) {
      _points.add(world);
    } else if (_tool == StudentTool.move) {
      _points
        ..clear()
        ..add(world);
    } else {
      _points
        ..clear()
        ..add(world);
    }
    notifyListeners();
  }

  void _maybeFlushInkChunk({required bool force}) {
    if (!(_tool == StudentTool.pen || _tool == StudentTool.highlighter)) return;
    final unsent = _points.length - _inkSentPointCount;
    if (unsent < 2) return;
    final now = DateTime.now();
    if (!force) {
      if (unsent < _inkChunkMinPoints) return;
      if (now.difference(_lastInkFlushAt) < _inkChunkMinInterval) return;
    }
    final start = _inkSentPointCount == 0 ? 0 : (_inkSentPointCount - 1);
    final chunk = List<Offset>.of(_points.sublist(start));
    if (chunk.length < 2) return;
    _sendInkChunk(chunk);
    _inkSentPointCount = _points.length;
    _lastInkFlushAt = now;
  }

  void _sendInkChunk(List<Offset> points, {bool finalChunk = false}) {
    if (points.length < 2) return;
    final strokeId = _activeStrokeId ?? _nextOpId('stroke');
    final opId = _nextOpId('ink');
    final op = <String, dynamic>{
      'op': 'ink',
      'op_id': opId,
      'tool': _tool == StudentTool.highlighter ? 'highlighter' : 'pen',
      'points': <Map<String, double>>[
        for (final point in points) {'x': point.dx, 'y': point.dy},
      ],
      'color': _hex(_color),
      'width': _width,
    };
    // stroke_id is not in the wire schema; keep local grouping by action only.
    sendOp(op);
    _pushInkChunk(op, strokeId: strokeId);
  }

  void _pushInkChunk(Map<String, dynamic> op, {required String strokeId}) {
    // Group chunks for same active stroke into one undo action.
    if (_undo.isNotEmpty) {
      final last = _undo.last;
      if (last.kind == _ActionKind.create && last.strokeId == strokeId) {
        last.chunkOps.add(op);
        _registerActionOp(op, last);
        notifyListeners();
        return;
      }
    }
    final action = _StudentAction(kind: _ActionKind.create, createOp: op, strokeId: strokeId)
      ..chunkOps.add(op);
    _undo.add(action);
    _redo.clear();
    _register(action);
    if (_undo.length > 60) _undo.removeAt(0);
    notifyListeners();
  }

  /// Finishes the gesture. Returns a text position when the text tool is
  /// active, so the caller can show its editor.
  Offset? pointerUp() {
    if (!_drawing) return null;
    _drawing = false;
    final points = List<Offset>.of(_points);
    final start = _start;
    _points.clear();
    _start = null;
    switch (_tool) {
      case StudentTool.pen:
      case StudentTool.highlighter:
        final sent = _inkSentPointCount;
        if (points.length >= 2) {
          if (sent == 0) {
            _sendInkChunk(points, finalChunk: true);
          } else if (points.length - sent >= 1) {
            final start = (sent - 1).clamp(0, points.length - 1);
            final tail = List<Offset>.of(points.sublist(start));
            if (tail.length >= 2) _sendInkChunk(tail, finalChunk: true);
          }
        }
        _activeStrokeId = null;
        _inkSentPointCount = 0;
      case StudentTool.line:
      case StudentTool.rectangle:
      case StudentTool.ellipse:
      case StudentTool.arrow:
        if (start != null && points.isNotEmpty) _createShape(start, points.last);
      case StudentTool.eraser:
        _eraseAt(points);
      case StudentTool.move:
        final id = _movingId;
        final origin = _moveOrigin;
        if (id != null && origin != null && points.isNotEmpty) {
          final target = points.last;
          _sendMove(id, target);
          _push(_StudentAction(
            kind: _ActionKind.move,
            elementId: id,
            from: origin,
            to: target,
          ));
        }
        _movingId = null;
        _moveOrigin = null;
      case StudentTool.text:
        notifyListeners();
        return start;
    }
    notifyListeners();
    return null;
  }

  void sendText(Offset world, String text) {
    final trimmed = text.trim();
    if (trimmed.isEmpty) return;
    final opId = _nextOpId('text');
    final op = <String, dynamic>{
      'op': 'text',
      'op_id': opId,
      'position': {'x': world.dx, 'y': world.dy},
      'text': trimmed,
      'color': _hex(_color),
    };
    sendOp(op);
    _push(_StudentAction(kind: _ActionKind.create, createOp: op));
  }

  // -------------------------------------------------------------- actions --
  void _createInk(List<Offset> points) {
    final opId = _nextOpId('ink');
    final op = <String, dynamic>{
      'op': 'ink',
      'op_id': opId,
      'tool': _tool == StudentTool.highlighter ? 'highlighter' : 'pen',
      'points': <Map<String, double>>[
        for (final point in points) {'x': point.dx, 'y': point.dy},
      ],
      'color': _hex(_color),
      'width': _width,
    };
    sendOp(op);
    _push(_StudentAction(kind: _ActionKind.create, createOp: op));
  }

  void _createShape(Offset start, Offset end) {
    final opId = _nextOpId('shape');
    final shape = switch (_tool) {
      StudentTool.line => 'line',
      StudentTool.rectangle => 'rect',
      StudentTool.ellipse => 'ellipse',
      _ => 'arrow',
    };
    final op = <String, dynamic>{
      'op': 'shape',
      'op_id': opId,
      'shape': shape,
      'start': {'x': start.dx, 'y': start.dy},
      'end': {'x': end.dx, 'y': end.dy},
      'color': _hex(_color),
    };
    sendOp(op);
    _push(_StudentAction(kind: _ActionKind.create, createOp: op));
  }

  void _eraseAt(List<Offset> points) {
    final targets = <String>{};
    for (final point in points) {
      final element = _studentAt(point);
      if (element != null) targets.add(element.elementId);
    }
    if (targets.isEmpty) return;
    final opId = _nextOpId('erase');
    sendOp(<String, dynamic>{
      'op': 'erase',
      'op_id': opId,
      'element_ids': targets.toList(growable: false),
    });
    final restore = <Map<String, dynamic>>[];
    for (final id in targets) {
      final element = document()[id];
      if (element == null) continue;
      final restoreOp = _createOpFor(element, _nextOpId('restore'));
      if (restoreOp != null) restore.add(restoreOp);
    }
    _push(_StudentAction(
      kind: _ActionKind.erase,
      elementIds: targets.toList(growable: false),
      restoreOps: restore,
    ));
  }

  void _sendMove(String id, Offset to) {
    sendOp(<String, dynamic>{
      'op': 'move',
      'op_id': _nextOpId('move'),
      'element_id': id,
      'position': {'x': to.dx, 'y': to.dy},
    });
  }

  // ---------------------------------------------------------- undo / redo --
  void _push(_StudentAction action) {
    _undo.add(action);
    _redo.clear();
    _register(action);
    if (_undo.length > 60) _undo.removeAt(0);
    notifyListeners();
  }

  void _register(_StudentAction action) {
    for (final op in <Map<String, dynamic>?>[
      action.createOp,
      ...action.restoreOps,
      ...action.chunkOps,
    ]) {
      _registerActionOp(op, action);
    }
  }

  void _registerActionOp(Map<String, dynamic>? op, _StudentAction action) {
    final id = op?['op_id']?.toString();
    if (id != null) _bindings[id] = action;
  }

  /// Binds a server-created element id to the action that produced it.
  void onBoardEvent(BoardEvent event) {
    final opId = event.payload['client_op_id']?.toString();
    final elementId = event.elementId;
    if (opId == null || elementId == null) return;
    final action = _bindings.remove(opId);
    if (action == null) return;
    action.elementIds.add(elementId);
    notifyListeners();
  }

  Future<void> undo() async {
    if (_undo.isEmpty) return;
    final action = _undo.removeLast();
    switch (action.kind) {
      case _ActionKind.create:
        if (action.elementIds.isEmpty) return;
        sendOp(<String, dynamic>{
          'op': 'erase',
          'op_id': _nextOpId('undo'),
          'element_ids': action.elementIds.toList(),
        });
      case _ActionKind.erase:
        for (final op in action.restoreOps) {
          sendOp(op);
        }
      case _ActionKind.move:
        final id = action.elementId;
        if (id != null && action.from != null) _sendMove(id, action.from!);
      case _ActionKind.clear:
        for (final op in action.restoreOps) {
          sendOp(op);
        }
    }
    _redo.add(action);
    _register(action);
    notifyListeners();
  }

  Future<void> redo() async {
    if (_redo.isEmpty) return;
    final action = _redo.removeLast();
    switch (action.kind) {
      case _ActionKind.create:
        if (action.chunkOps.isNotEmpty) {
          final newChunks = <Map<String, dynamic>>[];
          for (final original in action.chunkOps) {
            final op = Map<String, dynamic>.of(original)..['op_id'] = _nextOpId('redo');
            newChunks.add(op);
            sendOp(op);
          }
          action.chunkOps
            ..clear()
            ..addAll(newChunks);
          action.createOp = newChunks.isNotEmpty ? newChunks.last : action.createOp;
        } else {
          final original = action.createOp;
          if (original == null) return;
          final op = Map<String, dynamic>.of(original)..['op_id'] = _nextOpId('redo');
          sendOp(op);
          action.createOp = op;
        }
      case _ActionKind.erase:
        if (action.elementIds.isEmpty) return;
        sendOp(<String, dynamic>{
          'op': 'erase',
          'op_id': _nextOpId('redo'),
          'element_ids': action.elementIds.toList(),
        });
      case _ActionKind.move:
        final id = action.elementId;
        if (id != null && action.to != null) _sendMove(id, action.to!);
      case _ActionKind.clear:
        sendOp(<String, dynamic>{'op': 'clear', 'op_id': _nextOpId('redo')});
    }
    _undo.add(action);
    _register(action);
    notifyListeners();
  }

  void clearWorkspace() {
    final studentElements = document()
        .elements
        .values
        .where((element) => element.isVisible && element.isStudentOwned)
        .toList(growable: false);
    if (studentElements.isEmpty) return;
    sendOp(<String, dynamic>{'op': 'clear', 'op_id': _nextOpId('clear')});
    _push(_StudentAction(
      kind: _ActionKind.clear,
      restoreOps: <Map<String, dynamic>>[
        for (final element in studentElements)
          if (_createOpFor(element, _nextOpId('restore')) case final op?) op,
      ],
    ));
  }

  // -------------------------------------------------------------- helpers --
  BoardElement? _studentAt(Offset world) {
    final element = document().elementAt(BoardPoint(world.dx, world.dy));
    return element != null && element.isStudentOwned && element.isVisible
        ? element
        : null;
  }

  Map<String, dynamic>? _createOpFor(BoardElement element, String opId) {
    final payload = element.payload;
    switch (element.kind) {
      case BoardEventType.drawPath:
        final points = (payload['points'] as List?)
                ?.whereType<Map<String, dynamic>>()
                .map((item) => <String, double>{
                      'x': (item['x'] as num).toDouble(),
                      'y': (item['y'] as num).toDouble(),
                    })
                .toList() ??
            const <Map<String, double>>[];
        if (points.length < 2) return null;
        final opacity = (payload['opacity'] as num?)?.toDouble() ?? 1.0;
        return <String, dynamic>{
          'op': 'ink',
          'op_id': opId,
          'tool': opacity < 1 ? 'highlighter' : 'pen',
          'points': points,
          'color': payload['color']?.toString() ?? 'primary',
          'width': (payload['stroke_width'] as num?)?.toDouble() ?? 2.4,
        };
      case BoardEventType.drawLine:
      case BoardEventType.drawArrow:
        final start = BoardPoint.tryParse(payload['start']);
        final end = BoardPoint.tryParse(payload['end']);
        if (start == null || end == null) return null;
        return <String, dynamic>{
          'op': 'shape',
          'op_id': opId,
          'shape': element.kind == BoardEventType.drawArrow ? 'arrow' : 'line',
          'start': {'x': start.x, 'y': start.y},
          'end': {'x': end.x, 'y': end.y},
          'color': payload['color']?.toString() ?? 'cyan',
        };
      case BoardEventType.drawShape:
        final position = BoardPoint.tryParse(payload['position']);
        final size = BoardSize.tryParse(payload['size']);
        if (position == null || size == null) return null;
        final shape = payload['shape']?.toString();
        return <String, dynamic>{
          'op': 'shape',
          'op_id': opId,
          'shape': shape == 'ellipse' ? 'ellipse' : 'rect',
          'start': {'x': position.x, 'y': position.y},
          'end': {'x': position.x + size.w, 'y': position.y + size.h},
          'color': payload['color']?.toString() ?? 'cyan',
        };
      case BoardEventType.writeText:
        final position = element.position;
        final text = payload['text']?.toString() ?? '';
        if (position == null || text.isEmpty) return null;
        return <String, dynamic>{
          'op': 'text',
          'op_id': opId,
          'position': {'x': position.x, 'y': position.y},
          'text': text,
          'color': payload['color']?.toString() ?? 'primary',
        };
      default:
        return null;
    }
  }

  static String _hex(Color color) {
    final value = color.toARGB32() & 0xFFFFFF;
    return '#${value.toRadixString(16).padLeft(6, '0').toUpperCase()}';
  }

  double get eraserRadius => math.max(0.02, _width * 0.012);
}

enum _ActionKind { create, erase, move, clear }

class _StudentAction {
  _StudentAction({
    required this.kind,
    this.createOp,
    this.restoreOps = const <Map<String, dynamic>>[],
    List<String>? elementIds,
    this.elementId,
    this.from,
    this.to,
    this.strokeId,
  }) : elementIds = elementIds ?? <String>[];

  final _ActionKind kind;
  Map<String, dynamic>? createOp;
  final List<Map<String, dynamic>> restoreOps;
  final List<String> elementIds;
  final String? elementId;
  final Offset? from;
  final Offset? to;
  final String? strokeId;
  final List<Map<String, dynamic>> chunkOps = <Map<String, dynamic>>[];
}
