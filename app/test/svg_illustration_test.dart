import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/blackboard/blackboard.dart';
import 'package:clasrum/blackboard/model/board_event.dart';

void main() {
  test('svg_illustration event parses sanitized SVG and turn keywords', () {
    const svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 500">'
        '<rect x="10" y="10" width="80" height="40"/>'
        '<text x="12" y="28" font-size="18">Nucleus</text></svg>';
    final event = BoardEvent.fromJson(<String, dynamic>{
      'event_id': 'evt_svg_1',
      'session_id': 'sess_1',
      'sequence': 7,
      'type': 'svg_illustration',
      'element_id': 'el_svg_1',
      'payload': <String, dynamic>{
        'svg': svg,
        'title': 'Cell nucleus',
        'keywords': <String>['nucleus', 'nuclear envelope', 'chromatin'],
        'position': <String, dynamic>{'x': 0.2, 'y': 0.2},
        'size': <String, dynamic>{'w': 0.5, 'h': 0.35},
        'format': 'svg',
        'complete': true,
      },
      'created_at': '2026-11-30T00:00:00.000Z',
      'board_revision': 7,
      'depends_on': <String>[],
      'animate': false,
    });

    expect(BoardEventType.fromWire('svg_illustration'),
        BoardEventType.svgIllustration);
    expect(event.kind, BoardEventType.svgIllustration);
    expect(event.kind.layer, 4);
    final payload = event.payloadParsed;
    expect(payload, isA<SvgIllustrationPayload>());
    expect(payload.isValid, isTrue);
    expect((payload as SvgIllustrationPayload).svg, svg);
    expect(payload.keywords, <String>['nucleus', 'nuclear envelope', 'chromatin']);

    final doc = BoardDocument.empty(sessionId: 'sess_1').apply(event);
    expect(doc.elements, hasLength(1));
    expect(doc.elements.values.single.type, 'svg_illustration');
  });
}
