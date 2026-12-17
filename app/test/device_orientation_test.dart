import 'dart:ui' show Size;

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/blackboard/blackboard.dart';
import 'package:pwony/features/live/device_orientation.dart';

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

    test('phone portrait never uses the vertical teaching reflow', () {
      // Landscape-first phones show the rotate screen instead of stacking the
      // board into a portrait column.
      expect(BoardVerticalLayout.isNarrow(const Size(390, 780)), isFalse);
      expect(BoardVerticalLayout.isNarrow(const Size(820, 1180)), isTrue);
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
