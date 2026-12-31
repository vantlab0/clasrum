import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/blackboard/blackboard.dart';

BoardEvent _event({
  required int sequence,
  required String type,
  String? elementId,
  Map<String, dynamic> payload = const <String, dynamic>{},
}) =>
    BoardEvent.fromJson(<String, dynamic>{
      'event_id': 'evt_$sequence',
      'session_id': 'sess_v',
      'sequence': sequence,
      'type': type,
      'element_id': elementId,
      'payload': payload,
      'created_at': '2026-12-16T00:00:00.000Z',
      'board_revision': sequence,
    });

void main() {
  test('visibility and z-order apply, sort and survive snapshot roundtrip', () {
    final events = <BoardEvent>[
      _event(
        sequence: 1,
        type: 'write_text',
        elementId: 'el_a',
        payload: <String, dynamic>{
          'text': 'alpha',
          'position': {'x': 0.1, 'y': 0.1}
        },
      ),
      _event(
        sequence: 2,
        type: 'write_text',
        elementId: 'el_b',
        payload: <String, dynamic>{
          'text': 'beta',
          'position': {'x': 0.1, 'y': 0.2}
        },
      ),
      _event(
        sequence: 3,
        type: 'set_visibility',
        elementId: 'el_a',
        payload: <String, dynamic>{'visible': false},
      ),
      _event(
        sequence: 4,
        type: 'reorder_element',
        elementId: 'el_b',
        payload: <String, dynamic>{'z_index': -5},
      ),
    ];
    // Out-of-order arrival is sorted by sequence before reduction.
    final document =
        BoardDocument.empty(sessionId: 'sess_v').applyAll(events.reversed);
    expect(document.lastSequence, 4);
    expect(document.elements['el_a']!.isHidden, isTrue);
    expect(document.visibleElements.map((e) => e.elementId),
        isNot(contains('el_a')));
    expect(document.elements['el_b']!.zIndex, -5);
    // Same layer: hidden objects are omitted and the lower z-index paints first.
    final order =
        document.elementsInPaintOrder.map((e) => e.elementId).toList();
    expect(order, isNot(contains('el_a')));
    expect(order.first, 'el_b');

    // Duplicate event is idempotent.
    final duplicate = document.apply(events[2]);
    expect(duplicate.lastSequence, 4);
    expect(duplicate.elements['el_a']!.isHidden, isTrue);

    // Snapshot/restore keeps both attributes.
    final restored = BoardDocument.fromJson(document.toJson());
    expect(restored.elements['el_a']!.isHidden, isTrue);
    expect(restored.elements['el_b']!.zIndex, -5);
    expect(restored.elementsInPaintOrder.first.elementId, 'el_b');
  });

  test('re-showing an object restores it; erase remains terminal', () {
    var document = BoardDocument.empty(sessionId: 'sess_v');
    document = document.applyAll(<BoardEvent>[
      _event(
        sequence: 1,
        type: 'write_text',
        elementId: 'el_a',
        payload: <String, dynamic>{'text': 'alpha'},
      ),
      _event(
        sequence: 2,
        type: 'set_visibility',
        elementId: 'el_a',
        payload: <String, dynamic>{'visible': false},
      ),
      _event(
        sequence: 3,
        type: 'set_visibility',
        elementId: 'el_a',
        payload: <String, dynamic>{'visible': true},
      ),
    ]);
    expect(document.elements['el_a']!.isHidden, isFalse);
    expect(document.visibleElements.length, 1);

    document = document.apply(
      _event(sequence: 4, type: 'erase_element', elementId: 'el_a'),
    );
    expect(document.elements['el_a']!.isVisible, isFalse);
    // Hidden/reordered state of an erased object is irrelevant to painting.
    expect(document.visibleElements, isEmpty);
  });
}
