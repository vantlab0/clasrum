import 'dart:ui' show Size;

import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/blackboard/model/board_metrics.dart';
import 'package:clasrum/blackboard/model/board_profile.dart';
import 'package:clasrum/features/live/device_orientation.dart';

void main() {
  const viewports = <Size>[
    Size(640, 360),
    Size(740, 360),
    Size(844, 390),
    Size(915, 412),
    Size(1024, 600),
    Size(768, 1024),
    Size(1024, 768),
    Size(1440, 900),
  ];

  test('profile selection uses real viewport dimensions', () {
    const expected = <(Size, BoardProfileKind)>[
      (Size(640, 360), BoardProfileKind.mobileLandscape),
      (Size(740, 360), BoardProfileKind.mobileLandscape),
      (Size(844, 390), BoardProfileKind.mobileLandscape),
      (Size(915, 412), BoardProfileKind.mobileLandscape),
      (Size(1024, 600), BoardProfileKind.tablet),
      (Size(768, 1024), BoardProfileKind.tablet),
      (Size(1024, 768), BoardProfileKind.tablet),
      (Size(1440, 900), BoardProfileKind.desktop),
    ];
    for (final entry in expected) {
      expect(
        BoardProfile.forViewport(entry.$1).kind,
        entry.$2,
        reason: '${entry.$1}',
      );
    }
  });

  test('portrait phone keeps the landscape-first policy', () {
    const portraitPhone = Size(390, 844);
    expect(BoardProfile.forViewport(portraitPhone).kind, BoardProfileKind.tablet);
    // The board is not shown in phone portrait: the rotate screen is.
    expect(DeviceOrientationPolicy.requiresLandscape(portraitPhone), isTrue);
    expect(
      DeviceOrientationPolicy.requiresLandscape(const Size(844, 390)),
      isFalse,
    );
  });

  test('typography respects pixel floors and heading caps', () {
    for (final viewport in viewports) {
      final profile = BoardProfile.forViewport(viewport);
      for (final entry in BoardTextMetrics.heightFraction.entries) {
        final heading = entry.key.startsWith('h') ||
            entry.key == 'heading' ||
            entry.key == 'subheading';
        final fraction = profile.effectiveFontFraction(
          entry.value,
          heading: heading,
        );
        final px = fraction * viewport.height;
        expect(px, greaterThan(0), reason: '${entry.key} @ $viewport');
        if (heading) {
          expect(
            px,
            lessThanOrEqualTo(profile.maxHeadingPx + 0.001),
            reason: '${entry.key} @ $viewport',
          );
          expect(px, greaterThanOrEqualTo(profile.minHeadingPx - 0.001));
        } else {
          expect(
            px,
            greaterThanOrEqualTo(profile.minTextPx - 0.001),
            reason: '${entry.key} @ $viewport',
          );
        }
      }
    }
  });

  test('desktop typography is unchanged', () {
    final desktop = BoardProfile.forViewport(const Size(1440, 900));
    for (final entry in BoardTextMetrics.heightFraction.entries) {
      final heading = entry.key.startsWith('h');
      expect(
        desktop.effectiveFontFraction(entry.value, heading: heading),
        closeTo(entry.value, 1e-9),
        reason: entry.key,
      );
    }
  });

  test('mobile typography is tuned, not globally shrunk', () {
    final mobile = BoardProfile.forViewport(const Size(844, 390));
    final desktop = BoardProfile.forViewport(const Size(1440, 900));
    expect(mobile.textScale, greaterThan(desktop.textScale));
    expect(mobile.columnWidth, greaterThan(desktop.columnWidth));
    expect(mobile.marginX, lessThan(desktop.marginX));
    expect(mobile.bottomReserved, greaterThan(desktop.bottomReserved));
  });

  test('tutor avatar scales with the viewport', () {
    expect(BoardProfile.forViewport(const Size(640, 360)).avatarSizePx, 72);
    expect(BoardProfile.forViewport(const Size(844, 390)).avatarSizePx, 78);
    expect(BoardProfile.forViewport(const Size(1024, 600)).avatarSizePx, 120);
    expect(BoardProfile.forViewport(const Size(768, 1024)).avatarSizePx, closeTo(153.6, 1e-6));
    expect(BoardProfile.forViewport(const Size(1440, 900)).avatarSizePx, 172);
    for (final viewport in viewports) {
      final size = BoardProfile.forViewport(viewport).avatarSizePx;
      expect(size, inInclusiveRange(72, 172));
    }
  });

  test('microphone keeps an accessible touch target', () {
    expect(BoardProfile.forViewport(const Size(640, 360)).micHeightPx, 57.6);
    expect(BoardProfile.forViewport(const Size(1440, 900)).micHeightPx, 64);
    for (final viewport in viewports) {
      final profile = BoardProfile.forViewport(viewport);
      expect(profile.micHeightPx, greaterThanOrEqualTo(48));
      expect(profile.micListeningWidthPx, greaterThan(profile.micHeightPx));
    }
  });
}
