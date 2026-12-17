import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/blackboard/blackboard.dart';

BoardEvent _text(int sequence, String id, double x, double y,
        {String type = 'write_text', double w = 0.3, double h = 0.08}) =>
    BoardEvent.fromJson(<String, dynamic>{
      'event_id': 'spatial_$sequence',
      'session_id': 'sess_spatial',
      'sequence': sequence,
      'type': type,
      'element_id': id,
      'payload': <String, dynamic>{
        'text': 'element $id',
        'position': <String, dynamic>{'x': x, 'y': y},
        'size': <String, dynamic>{'w': w, 'h': h},
      },
      'created_at': '2026-12-17T00:00:00.000Z',
      'board_revision': sequence,
    });

BoardEvent _workspace(int sequence, int toPage) => BoardEvent.fromJson(
      <String, dynamic>{
        'event_id': 'spatial_ws_$sequence',
        'session_id': 'sess_spatial',
        'sequence': sequence,
        'type': 'clear',
        'payload': <String, dynamic>{
          'scope': 'all',
          'page_transition': true,
          'from_page': toPage - 1,
          'to_page': toPage,
          'page_id': 'page_$toPage',
        },
        'created_at': '2026-12-17T00:00:00.000Z',
        'board_revision': sequence,
      },
    );

void main() {
  test('spatial index queries only the visible region of a long world', () {
    var document = BoardDocument.empty(sessionId: 'sess_spatial');
    var sequence = 1;
    for (var workspace = 0; workspace < 20; workspace++) {
      if (workspace > 0) {
        document = document.apply(_workspace(sequence++, workspace));
      }
      for (var line = 0; line < 10; line++) {
        document = document.apply(
          _text(sequence++, 'w${workspace}_$line', 0.05, 0.05 + line * 0.09),
        );
      }
    }
    final canvas = document.asCanvas();
    expect(canvas.spatialIndex.entryCount, 200);
    expect(canvas.spatialIndex.cellCount, greaterThan(10));
    final origin5 = canvas.worldOriginOf(5);
    final nearby = canvas.spatialIndex
        .query(BoardRect(origin5, 0.0, 1.0, 1.0))
        .map((e) => e.elementId)
        .toList();
    expect(nearby, isNotEmpty);
    expect(nearby.length, lessThan(60));
    expect(nearby.any((id) => id.startsWith('w5_')), isTrue);
    expect(nearby.any((id) => id.startsWith('w0_')), isFalse);
    expect(nearby.any((id) => id.startsWith('w19_')), isFalse);
  });

  test('layer lookup in a rect skips far-away elements', () {
    var document = BoardDocument.empty(sessionId: 'sess_spatial');
    var sequence = 1;
    for (var workspace = 0; workspace < 12; workspace++) {
      if (workspace > 0) {
        document = document.apply(_workspace(sequence++, workspace));
      }
      document = document.apply(
        _text(sequence++, 'w$workspace', 0.05, 0.05),
      );
    }
    final canvas = document.asCanvas();
    final layer = canvas.elementsForLayerInRect(2, BoardRect(0, 0, 0.3, 1.0));
    expect(layer.map((e) => e.elementId), contains('w0'));
    expect(layer.length, lessThan(6));
    expect(layer.any((e) => e.elementId == 'w11'), isFalse);
  });

  test('annotations always survive visible-region culling', () {
    var document = BoardDocument.empty(sessionId: 'sess_spatial');
    document = document.applyAll(<BoardEvent>[
      _text(1, 'target', 0.05, 0.05),
      BoardEvent.fromJson(<String, dynamic>{
        'event_id': 'spatial_hl_2',
        'session_id': 'sess_spatial',
        'sequence': 2,
        'type': 'highlight',
        'element_id': 'hl_1',
        'payload': <String, dynamic>{
          'target_ids': <String>['target'],
          'style': 'box',
          'position': <String, dynamic>{'x': 0.05, 'y': 0.05},
          'size': <String, dynamic>{'w': 0.3, 'h': 0.08},
        },
        'created_at': '2026-12-17T00:00:00.000Z',
        'board_revision': 2,
      }),
    ]);
    final canvas = document.asCanvas();
    final annotations =
        canvas.elementsForLayerInRect(6, const BoardRect(8.0, 8.0, 1.0, 1.0));
    expect(annotations.map((e) => e.elementId), contains('hl_1'));
  });

  test('hit testing returns the topmost element at a world point', () {
    var document = BoardDocument.empty(sessionId: 'sess_spatial');
    document = document.applyAll(<BoardEvent>[
      _text(1, 'under', 0.1, 0.1),
      _text(2, 'over', 0.12, 0.12),
    ]);
    final canvas = document.asCanvas();
    expect(canvas.elementAt(const BoardPoint(0.2, 0.15))?.elementId, 'over');
    expect(canvas.elementAt(const BoardPoint(0.8, 0.8)), isNull);
  });
}
