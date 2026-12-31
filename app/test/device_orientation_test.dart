import 'dart:ui' show Size;

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/blackboard/blackboard.dart';
import 'package:clasrum/blackboard/model/board_transform.dart';
import 'package:clasrum/features/live/device_orientation.dart';

void main() {
  group('DeviceOrientationPolicy', () {
    test('phone portrait requires landscape', () {
      expect(DeviceOrientationPolicy.requiresLandscape(const Size(390, 780)),
          isTrue);
      expect(DeviceOrientationPolicy.requiresLandscape(const Size(780, 390)),
          isFalse);
    });

    test('tablets and desktops never force landscape', () {
      expect(DeviceOrientationPolicy.requiresLandscape(const Size(820, 1180)),
          isFalse);
      expect(DeviceOrientationPolicy.requiresLandscape(const Size(1440, 900)),
          isFalse);
      expect(DeviceOrientationPolicy.isPhone(const Size(820, 1180)), isFalse);
      expect(DeviceOrientationPolicy.isPhone(const Size(390, 780)), isTrue);
    });

    test('the board is fixed-height with a horizontal world on every device',
        () {
      final portrait =
          BoardTransform.fromSize(const Size(390, 780));
      expect(portrait.visibleWorldRect.h, 1.0);
      expect(portrait.visibleWorldRect.y, 0.0);
      final landscape =
          BoardTransform.fromSize(const Size(780, 390));
      expect(landscape.visibleWorldRect.h, 1.0);
      expect(landscape.visibleWorldRect.y, 0.0);
      // Height is the world unit on every device: a wider board simply shows
      // more of the same continuous world.
      expect(landscape.visibleWorldRect.w,
          greaterThan(portrait.visibleWorldRect.w));
    });
  });

  group('RotateDeviceScreen', () {
    testWidgets('explains the landscape requirement and offers a retry',
        (tester) async {
      var requested = false;
      await tester.pumpWidget(
        MaterialApp(
          home: Scaffold(
            body: RotateDeviceScreen(
              onRequestLandscape: () => requested = true,
            ),
          ),
        ),
      );
      expect(find.text('Rotate your device'), findsOneWidget);
      expect(find.textContaining('horizontal blackboard'), findsOneWidget);
      await tester.tap(find.text('Go landscape'));
      expect(requested, isTrue);
    });

    testWidgets('renders without a retry button when the lock is native',
        (tester) async {
      await tester.pumpWidget(
        const MaterialApp(home: Scaffold(body: RotateDeviceScreen())),
      );
      expect(find.text('Rotate your device'), findsOneWidget);
      expect(find.text('Go landscape'), findsNothing);
    });
  });
}
