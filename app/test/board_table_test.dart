import 'package:flutter/material.dart';
import 'package:flutter_math_fork/flutter_math.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/blackboard/blackboard.dart';
import 'package:clasrum/blackboard/model/board_table.dart';

Map<String, dynamic> _position(double x, double y) =>
    <String, dynamic>{'x': x, 'y': y};

Map<String, dynamic> _size(double w, double h) =>
    <String, dynamic>{'w': w, 'h': h};

Map<String, dynamic> _tablePayload() => <String, dynamic>{
      'columns': <dynamic>[
        <String, dynamic>{
          'key': 'quantity',
          'label': 'Quantity',
          'width_flex': 1.4
        },
        <String, dynamic>{'key': 'value', 'label': 'Value', 'width_flex': 1.0},
      ],
      'rows': <dynamic>[
        <String, dynamic>{
          'cells': <dynamic>[
            <String, dynamic>{'text': 'Quantity', 'header': true},
            <String, dynamic>{'text': 'Value', 'header': true},
          ],
        },
        <String, dynamic>{
          'cells': <dynamic>[
            <String, dynamic>{'text': 'Mass'},
            <String, dynamic>{'latex': r'm', 'text': 'mass'},
          ],
        },
        <String, dynamic>{
          'cells': <dynamic>[
            <String, dynamic>{'text': 'Acceleration'},
            <String, dynamic>{'latex': r'a = \frac{F}{m}'},
          ],
        },
      ],
      'header': true,
      'caption': "Newton's second law",
      'style': <String, dynamic>{'font_size': 26, 'padding': 6, 'border': true},
      'row_count': 3,
      'column_count': 2,
      'position': _position(0.08, 0.12),
      'size': _size(0.7, 0.3),
      'page_index': 0,
      'page_id': 'page_0',
    };

BoardEvent _tableEvent({int sequence = 1}) =>
    BoardEvent.fromJson(<String, dynamic>{
      'event_id': 'table_$sequence',
      'session_id': 'sess_table',
      'sequence': sequence,
      'type': 'write_table',
      'element_id': 'tbl_1',
      'payload': _tablePayload(),
      'created_at': '2026-12-16T00:00:00.000Z',
      'board_revision': sequence,
      'animate': false,
    });

void main() {
  group('BoardTableData', () {
    test('parses structured columns, rows, headers, latex and style', () {
      final table = BoardTableData.fromPayload(_tablePayload());
      expect(table.isValid, isTrue);
      expect(table.columnCount, 2);
      expect(table.rowCount, 3);
      expect(table.header, isTrue);
      expect(table.caption, "Newton's second law");
      expect(table.fontSize, 26);
      expect(table.padding, 6);
      expect(table.columns[0].flex, 1.4);
      expect(table.rows[1].cells[1].hasLatex, isTrue);
      expect(table.rows[1].cells[1].latex, r'm');
      expect(table.hasLatex, isTrue);
    });

    test('tolerates legacy rows-as-lists and derives columns', () {
      final table = BoardTableData.fromPayload(<String, dynamic>{
        'rows': <dynamic>[
          <dynamic>['a', 'b'],
          <dynamic>['c', 'd'],
        ],
      });
      expect(table.isValid, isTrue);
      expect(table.columnCount, 2);
      expect(table.rowCount, 2);
    });

    test('malformed payload is invalid but never throws', () {
      final table =
          BoardTableData.fromPayload(<String, dynamic>{'rows': 'nope'});
      expect(table.isValid, isFalse);
    });

    test('round-trips through toJson', () {
      final table = BoardTableData.fromPayload(_tablePayload());
      final restored = BoardTableData.fromPayload(table.toJson());
      expect(restored.rowCount, table.rowCount);
      expect(restored.columns[0].flex, table.columns[0].flex);
    });
  });

  test('write_table is a known layer-2 board event with a typed payload', () {
    final event = _tableEvent();
    expect(event.kind, BoardEventType.writeTable);
    expect(event.layer, 2);
    expect(event.payloadParsed, isA<WriteTablePayload>());
    expect((event.payloadParsed as WriteTablePayload).table.isValid, isTrue);
    expect(kBoardEventWireTypes, contains('write_table'));
    expect(event.warnings, isEmpty);
  });

  test('document applies, updates and replays table events idempotently', () {
    var document = BoardDocument.empty(sessionId: 'sess_table');
    document = document.apply(_tableEvent(sequence: 1));
    expect(document.elements['tbl_1'], isNotNull);
    expect(document.elements['tbl_1']!.isTable, isTrue);

    final update = BoardEvent.fromJson(<String, dynamic>{
      'event_id': 'table_update',
      'session_id': 'sess_table',
      'sequence': 2,
      'type': 'update_text',
      'element_id': 'tbl_1',
      'payload': <String, dynamic>{
        'caption': 'updated caption',
        'size': _size(0.5, 0.2),
      },
      'created_at': '2026-12-16T00:00:01.000Z',
      'board_revision': 2,
    });
    document = document.apply(update);
    expect(document.elements['tbl_1']!.payload['caption'], 'updated caption');

    // Duplicate sequence is ignored; replay from a snapshot converges.
    final replayed = document.apply(_tableEvent(sequence: 1));
    expect(replayed.lastSequence, document.lastSequence);
    expect(replayed.elements.length, document.elements.length);

    final restored = BoardDocument.fromJson(document.toJson());
    expect(restored.elements['tbl_1']!.payload['caption'], 'updated caption');
    expect(restored.elements['tbl_1']!.table!.rowCount, 3);
  });

  testWidgets('table renders native text and LaTeX cells on the board',
      (tester) async {
    final controller = BlackboardController(animationsEnabled: false);
    addTearDown(controller.dispose);
    controller.enqueueAll(<BoardEvent>[_tableEvent()]);
    await controller.waitForIdle();

    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 1000,
          height: 700,
          child: BlackboardView(controller: controller),
        ),
      ),
    ));
    await tester.pump();

    expect(find.text('Mass'), findsOneWidget);
    expect(find.text('Acceleration'), findsOneWidget);
    expect(find.text("Newton's second law"), findsOneWidget);
    expect(find.byType(Math), findsWidgets);
    expect(tester.takeException(), isNull);
  });

  testWidgets('legacy monospace table through write_text still renders',
      (tester) async {
    final controller = BlackboardController(animationsEnabled: false);
    addTearDown(controller.dispose);
    controller.enqueue(BoardEvent.fromJson(<String, dynamic>{
      'event_id': 'legacy_table',
      'session_id': 'sess_table',
      'sequence': 1,
      'type': 'write_text',
      'element_id': 'legacy_tbl',
      'payload': <String, dynamic>{
        'text': 'Quantity | Value\nMass     | 2 kg',
        'style': 'code',
        'position': _position(0.1, 0.1),
      },
      'created_at': '2026-12-16T00:00:00.000Z',
      'board_revision': 1,
    }));
    await controller.waitForIdle();
    await tester.pumpWidget(MaterialApp(
      home: Scaffold(
        body: SizedBox(
          width: 800,
          height: 600,
          child: BlackboardView(controller: controller),
        ),
      ),
    ));
    await tester.pump();
    expect(controller.document.elements['legacy_tbl'], isNotNull);
    expect(tester.takeException(), isNull);
  });
}
