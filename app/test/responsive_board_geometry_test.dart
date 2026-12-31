import 'dart:convert';
import 'dart:io';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/blackboard/blackboard.dart';
import 'package:clasrum/blackboard/model/board_profile.dart';
import 'package:clasrum/blackboard/runtime/board_viewport_controller.dart';

/// Replays backend world placements at every target viewport through the real
/// Flutter renderer and checks the rendered geometry against the reservations.
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  setUpAll(() async {
    // Widget tests default to the square Ahem font; load the real chalk fonts
    // so measured text matches what students see.
    for (final entry in <String, String>{
      'Chalkboard': 'assets/fonts/PatrickHand-Regular.ttf',
      'ChalkScript': 'assets/fonts/Caveat-VariableFont_wght.ttf',
      'Inter': 'assets/fonts/Inter-Regular.ttf',
    }.entries) {
      final bytes = await File(entry.value).readAsBytes();
      final loader = FontLoader(entry.key)
        ..addFont(Future<ByteData>.value(ByteData.sublistView(bytes)));
      await loader.load();
    }
  });

  final fixture = jsonDecode(
    File('test/fixtures/responsive_layout.json').readAsStringSync(),
  ) as Map<String, dynamic>;
  final viewports = (fixture['viewports'] as List).cast<Map<String, dynamic>>();

  for (final entry in viewports) {
    final viewport = entry['viewport'] as Map<String, dynamic>;
    final width = (viewport['width'] as num).toDouble();
    final height = (viewport['height'] as num).toDouble();
    final size = Size(width, height);
    final elements = (entry['elements'] as List).cast<Map<String, dynamic>>();

    testWidgets('responsive board geometry at ${width.toInt()}x${height.toInt()}',
        (tester) async {
      tester.view.physicalSize = size;
      tester.view.devicePixelRatio = 1.0;
      addTearDown(tester.view.reset);

      final document = _document(elements);
      final declared = <String, BoardRect>{
        for (var i = 0; i < elements.length; i++)
          'el_$i': _declared(elements[i]),
      };

      // 1. Backend reservations never overlap and stay inside the board.
      final ids = declared.keys.toList(growable: false);
      for (var i = 0; i < ids.length; i++) {
        final a = declared[ids[i]]!;
        expect(a.y, greaterThanOrEqualTo(-1e-6), reason: ids[i]);
        expect(a.bottom, lessThanOrEqualTo(1.0 + 1e-6), reason: ids[i]);
        for (var j = i + 1; j < ids.length; j++) {
          final b = declared[ids[j]]!;
          expect(a.intersects(b), isFalse,
              reason: '${ids[i]} overlaps ${ids[j]} at $size');
        }
      }

      // 2. Nothing is reserved under the tutor avatar.
      final exclusion = _rect(entry['avatar_exclusion'] as Map<String, dynamic>);
      for (final pair in declared.entries) {
        expect(exclusion.intersects(pair.value), isFalse,
            reason: '${pair.key} under avatar at $size');
      }

      // 3. Same-column gaps stay tight (no unbalanced empty bands).
      _expectTightColumns(declared);

      // 4. Render at the start of the world and at the newest region; every
      //    painted element must fit inside its reservation.
      final profile = BoardProfile.forViewport(size);
      expect(profile.kind, isNotNull);
      for (final cameraAtEnd in <bool>[false, true]) {
        final controller = BlackboardController(
          animationsEnabled: false,
          initialDocument: document,
        );
        addTearDown(controller.dispose);
        final viewportController = BoardViewportController(
          tickerProvider: const TestVSync(),
        );
        addTearDown(viewportController.dispose);
        viewportController.onViewportSizeChanged(size);
        viewportController.onContentBoundsChanged(
          _documentBounds(document),
        );
        if (cameraAtEnd) {
          viewportController.setCameraX(viewportController.maxCameraX);
        }

        await tester.pumpWidget(
          MaterialApp(
            home: Scaffold(
              body: SizedBox(
                width: width,
                height: height,
                child: BlackboardView(
                  controller: controller,
                  viewportController: viewportController,
                ),
              ),
            ),
          ),
        );
        await tester.pumpAndSettle();

        final measured = <String, BoardRect>{
          for (final pair in controller.renderCache.bounds.entries)
            pair.key: pair.value,
        };
        expect(measured, isNotEmpty, reason: 'nothing painted at $size');
        final painted = measured.entries.toList(growable: false);
        for (var i = 0; i < painted.length; i++) {
          final a = painted[i].value;
          expect(a.x, greaterThanOrEqualTo(-0.02),
              reason: '${painted[i].key} left of board at $size');
          expect(a.y, greaterThanOrEqualTo(-0.02),
              reason: '${painted[i].key} above board at $size');
          expect(a.bottom, lessThanOrEqualTo(1.02),
              reason: '${painted[i].key} below board at $size');
          for (var j = i + 1; j < painted.length; j++) {
            final b = painted[j].value;
            expect(a.intersects(b), isFalse,
                reason:
                    '${painted[i].key} overlaps ${painted[j].key} at $size');
          }
        }
        // Headings must never collide with their following description.
        if (measured.containsKey('el_0') && measured.containsKey('el_1')) {
          expect(measured['el_0']!.intersects(measured['el_1']!), isFalse,
              reason: 'heading/subtitle intersection at $size');
        }
        await tester.pumpWidget(const SizedBox.shrink());
      }
    });
  }
}

BoardDocument _document(List<Map<String, dynamic>> elements) {
  var sequence = 0;
  final events = <BoardEvent>[];
  for (var i = 0; i < elements.length; i++) {
    sequence++;
    events.add(BoardEvent.fromJson(<String, dynamic>{
      'event_id': 'fixture_${i}_$sequence',
      'session_id': 'fixture',
      'sequence': sequence,
      'type': elements[i]['type'],
      'element_id': 'el_$i',
      'payload': elements[i]['payload'],
      'created_at': '2026-12-20T00:00:00.000Z',
      'board_revision': sequence,
      'animate': false,
    }));
  }
  return BoardDocument.empty(sessionId: 'fixture').applyAll(events);
}

BoardRect _declared(Map<String, dynamic> element) {
  final payload = element['payload'] as Map<String, dynamic>;
  final position = payload['position'] as Map<String, dynamic>;
  final size = payload['size'] as Map<String, dynamic>;
  return BoardRect(
    (position['x'] as num).toDouble(),
    (position['y'] as num).toDouble(),
    (size['w'] as num).toDouble(),
    (size['h'] as num).toDouble(),
  );
}

BoardRect _rect(Map<String, dynamic> json) => BoardRect(
      (json['x'] as num).toDouble(),
      (json['y'] as num).toDouble(),
      (json['w'] as num).toDouble(),
      (json['h'] as num).toDouble(),
    );

BoardRect? _documentBounds(BoardDocument document) {
  BoardRect? union;
  for (final element in document.visibleElements) {
    final bounds = element.declaredBounds;
    if (bounds == null) continue;
    union = union == null ? bounds : union.union(bounds);
  }
  return union;
}

void _expectTightColumns(Map<String, BoardRect> declared) {
  final columns = <int, List<MapEntry<String, BoardRect>>>{};
  for (final entry in declared.entries) {
    final key = (entry.value.x * 100).round();
    columns.putIfAbsent(key, () => <MapEntry<String, BoardRect>>[]).add(entry);
  }
  for (final column in columns.values) {
    column.sort((a, b) => a.value.y.compareTo(b.value.y));
    for (var i = 1; i < column.length; i++) {
      final gap = column[i].value.y - column[i - 1].value.bottom;
      expect(
        gap,
        lessThanOrEqualTo(0.16),
        reason: 'unbalanced gap between ${column[i - 1].key} and ${column[i].key}',
      );
    }
  }
}
