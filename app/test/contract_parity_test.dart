import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/blackboard/blackboard.dart';
import 'package:pwony/services/realtime_client.dart';

Map<String, dynamic> _fixture() {
  final file = File('${Directory.current.path}/../docs/contracts/event_types.json');
  return jsonDecode(file.readAsStringSync()) as Map<String, dynamic>;
}

void main() {
  test('active board event types are all understood by the Flutter reducer', () {
    final data = _fixture();
    final active = (data['active_board_event_types'] as List).cast<String>();
    for (final name in active) {
      expect(
        BoardEventType.fromWire(name),
        isNot(BoardEventType.unknown),
        reason: name,
      );
    }
  });

  test('every server WebSocket message parses to a known client type', () {
    final data = _fixture();
    for (final name in (data['ws_server_messages'] as List).cast<String>()) {
      expect(
        RealtimeClient.parseType(name),
        isNot(RealtimeMessageType.unknown),
        reason: name,
      );
    }
  });

  test('world coordinate contract matches BoardWorldLayout', () {
    final data = _fixture();
    final coords = data['coordinate_system'] as Map<String, dynamic>;
    expect(coords['legacy_aspect'], BoardWorldLayout.legacyAspect);
    expect((coords['y'] as Map)['min'], 0.0);
    expect((coords['y'] as Map)['max'], 1.0);
    expect((coords['x'] as Map)['bounded'], isFalse);
    expect(coords['camera'], <String>['x']);
  });

  test('the fixture no longer describes a page-based board', () {
    final raw = jsonEncode(_fixture()).toLowerCase();
    expect(raw.contains('page_transition'), isFalse);
    expect(raw.contains('active_page'), isFalse);
  });
}
