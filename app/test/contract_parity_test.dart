import 'dart:convert';
import 'dart:io';
import 'dart:ui' show Size;

import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/blackboard/blackboard.dart';
import 'package:clasrum/blackboard/model/board_profile.dart';
import 'package:clasrum/services/realtime_client.dart';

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

  test('responsive board profiles match the shared contract', () {
    final data = _fixture()['responsive_profiles'] as Map<String, dynamic>;
    final selection = data['selection'] as Map<String, dynamic>;
    expect(
      BoardProfile.forViewport(
        Size(844, (selection['mobile_landscape_max_height_px'] as num).toDouble()),
      ).kind,
      BoardProfileKind.mobileLandscape,
    );
    expect(BoardProfile.forViewport(const Size(1024, 768)).kind, BoardProfileKind.tablet);
    expect(
      BoardProfile.forViewport(Size(
        (selection['desktop_min_width_px'] as num).toDouble(),
        (selection['desktop_min_height_px'] as num).toDouble(),
      )).kind,
      BoardProfileKind.desktop,
    );
    final viewports = <String, Size>{
      'mobile_landscape': const Size(844, 390),
      'tablet': const Size(1024, 768),
      'desktop': const Size(1440, 900),
    };
    for (final entry in viewports.entries) {
      final profile = BoardProfile.forViewport(entry.value);
      final expected = data[entry.key] as Map<String, dynamic>;
      expect(profile.textScale, expected['text_scale'], reason: entry.key);
      expect(profile.columnWidth, expected['column_width'], reason: entry.key);
      expect(profile.marginX, expected['margin_x'], reason: entry.key);
      expect(profile.marginY, expected['margin_y'], reason: entry.key);
      expect(profile.elementGap, expected['element_gap'], reason: entry.key);
      expect(profile.sectionGap, expected['section_gap'], reason: entry.key);
      expect(profile.minTextPx, expected['min_text_px'], reason: entry.key);
      expect(profile.minHeadingPx, expected['min_heading_px'], reason: entry.key);
      expect(profile.maxHeadingPx, expected['max_heading_px'], reason: entry.key);
      expect(profile.bottomReserved, expected['bottom_reserved'], reason: entry.key);
      expect(profile.safety, expected['safety'], reason: entry.key);
    }
  });

  test('the fixture no longer describes a page-based board', () {
    final raw = jsonEncode(_fixture()).toLowerCase();
    expect(raw.contains('page_transition'), isFalse);
    expect(raw.contains('active_page'), isFalse);
  });
}
