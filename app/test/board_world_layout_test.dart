import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/blackboard/blackboard.dart';

BoardEvent _event({
  required int sequence,
  required String type,
  String? elementId,
  Map<String, dynamic> payload = const <String, dynamic>{},
}) =>
    BoardEvent.fromJson(<String, dynamic>{
      'event_id': 'world_$sequence',
      'session_id': 'sess_world',
      'sequence': sequence,
      'type': type,
      'element_id': elementId,
      'payload': payload,
      'created_at': '2026-12-17T00:00:00.000Z',
      'board_revision': sequence,
    });

BoardEvent _text(int sequence, String id, double x, double y,
        {double w = 0.4, double h = 0.1, String type = 'write_text'}) =>
    _event(
      sequence: sequence,
      type: type,
      elementId: id,
      payload: <String, dynamic>{
        'text': 'content $id',
        'position': <String, dynamic>{'x': x, 'y': y},
        'size': <String, dynamic>{'w': w, 'h': h},
      },
    );

BoardEvent _workspace(int sequence, int toPage, {double? worldOrigin}) => _event(
      sequence: sequence,
      type: 'clear',
      payload: <String, dynamic>{
        'scope': 'all',
        'page_transition': true,
        'from_page': toPage - 1,
        'to_page': toPage,
        'page_id': 'page_$toPage',
        if (worldOrigin != null) 'world_origin_x': worldOrigin,
      },
    );

void main() {
  group('BoardWorldLayout origins', () {
    test('legacy workspaces pack by real content, not fixed page multiples',
        () {
      var document = BoardDocument.empty(sessionId: 'sess_world');
      document = document.applyAll(<BoardEvent>[
        _text(1, 'a', 0.05, 0.1, w: 0.3),
        _workspace(2, 1),
        _text(3, 'b', 0.05, 0.1, w: 0.3),
        _workspace(4, 2),
        _text(5, 'c', 0.05, 0.1, w: 0.3),
      ]);
      final origins = document.worldOrigins;
      expect(origins[0], 0.0);
      // Workspace advance follows actual content: 0.35 + margin + gap.
      expect(origins[1]!, lessThan(1.0));
      expect(origins[2]!, greaterThan(origins[1]!));
      // Every workspace starts right of the previous content.
      expect(origins[1]!, greaterThan(0.35));
    });

    test('persisted workspace origin wins over packed migration', () {
      var document = BoardDocument.empty(sessionId: 'sess_world');
      document = document.applyAll(<BoardEvent>[
        _text(1, 'a', 0.05, 0.1),
        _workspace(2, 1, worldOrigin: 2.75),
      ]);
      expect(document.worldOriginOf(1), 2.75);
    });

    test('origins are monotonic and never overlap', () {
      var document = BoardDocument.empty(sessionId: 'sess_world');
      var sequence = 1;
      for (var page = 1; page <= 8; page++) {
        document = document.apply(_workspace(sequence++, page));
        document = document.apply(
          _text(sequence++, 'e$page', 0.05, 0.2, w: 0.2 + page * 0.05),
        );
      }
      final origins = document.worldOrigins;
      final ordered = origins.keys.toList()..sort();
      for (var i = 1; i < ordered.length; i++) {
        expect(
          origins[ordered[i]]!,
          greaterThan(origins[ordered[i - 1]]!),
        );
      }
    });

    test('snapshot round-trip preserves resolved world origins', () {
      var document = BoardDocument.empty(sessionId: 'sess_world');
      document = document.applyAll(<BoardEvent>[
        _text(1, 'a', 0.05, 0.1, w: 0.4),
        _workspace(2, 1),
        _text(3, 'b', 0.05, 0.1, w: 0.4),
      ]);
      final before = document.worldOrigins;
      final restored = BoardDocument.fromJson(document.toJson());
      expect(restored.worldOrigins, before);
      expect(restored.worldOriginOf(1), before[1]);
    });

    test('stamped world_position wins over page migration', () {
      final event = _event(
        sequence: 1,
        type: 'write_text',
        elementId: 'stamped',
        payload: <String, dynamic>{
          'text': 'placed',
          'position': <String, dynamic>{'x': 0.1, 'y': 0.2},
          'world_position': <String, dynamic>{'x': 7.25, 'y': 0.2},
        },
      );
      final document = BoardDocument.empty(sessionId: 'sess_world').apply(event);
      final element = document.visibleElements.single;
      expect(
        BoardWorldLayout.worldPositionOf(element, document.worldOrigins),
        const BoardPoint(7.25, 0.2),
      );
    });

    test('canvas display places workspaces on one continuous axis', () {
      var document = BoardDocument.empty(sessionId: 'sess_world');
      document = document.applyAll(<BoardEvent>[
        _text(1, 'a', 0.05, 0.1, w: 0.3),
        _workspace(2, 1),
        _text(3, 'b', 0.05, 0.1, w: 0.3),
      ]);
      final canvas = document.asCanvas();
      final paint = canvas.elementsInPaintOrder;
      final a = paint.firstWhere((e) => e.elementId == 'a');
      final b = paint.firstWhere((e) => e.elementId == 'b');
      expect(b.position!.x, greaterThan(a.position!.x + 0.3));
      // History stays reachable: the world extent covers both workspaces.
      expect(canvas.worldExtent, greaterThan(b.position!.x));
    });

    test('workspaceAt navigates backwards through the world', () {
      var document = BoardDocument.empty(sessionId: 'sess_world');
      document = document.applyAll(<BoardEvent>[
        _text(1, 'a', 0.05, 0.1),
        _workspace(2, 1, worldOrigin: 1.5),
        _text(3, 'b', 0.05, 0.1),
      ]);
      final origins = document.worldOrigins;
      expect(BoardWorldLayout.workspaceAt(0.1, origins), 0);
      expect(BoardWorldLayout.workspaceAt(1.55, origins), 1);
      expect(BoardWorldLayout.workspaceAt(99.0, origins), 1);
    });
  });

  group('BoardWorldLayout lanes', () {
    BoardElement element(String type) => BoardElement(
          elementId: 'e',
          type: type,
          level: 2,
          payload: const <String, dynamic>{},
          createdSequence: 1,
        );

    test('written content is left, diagrams are right', () {
      expect(BoardWorldLayout.laneFor(element('write_text')), 'text');
      expect(BoardWorldLayout.laneFor(element('write_heading')), 'text');
      expect(BoardWorldLayout.laneFor(element('write_equation')), 'text');
      expect(BoardWorldLayout.laneFor(element('write_table')), 'text');
      expect(BoardWorldLayout.laneFor(element('draw_diagram')), 'visual');
      expect(BoardWorldLayout.laneFor(element('svg_illustration')), 'visual');
      expect(BoardWorldLayout.laneFor(element('create_coordinate_system')), 'visual');
    });

    test('lane geometry keeps both lanes inside the board', () {
      expect(BoardWorldLayout.textLaneStart, lessThan(BoardWorldLayout.textLaneEnd));
      expect(
        BoardWorldLayout.textLaneEnd,
        lessThanOrEqualTo(BoardWorldLayout.visualLaneStart),
      );
      expect(
        BoardWorldLayout.visualLaneEnd,
        lessThanOrEqualTo(1.0),
      );
    });
  });
}
