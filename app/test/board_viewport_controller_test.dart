import 'dart:async';

import 'dart:ui' show Offset, Size;

import 'package:clasrum/blackboard/model/board_geometry.dart';

import 'package:flutter/foundation.dart';
import 'package:flutter/scheduler.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:clasrum/blackboard/runtime/board_viewport_controller.dart';

/// Minimal [TickerProvider] for tests without a Flutter binding.
class _FakeTickerProvider extends ChangeNotifier implements TickerProvider {
  @override
  Ticker createTicker(TickerCallback onTick, {String? debugLabel}) {
    return _FakeTicker(onTick, debugLabel: debugLabel);
  }
}

class _FakeTicker extends Ticker {
  _FakeTicker(TickerCallback onTick, {String? debugLabel})
      : _onTick = onTick,
        super(onTick, debugLabel: debugLabel);

  final TickerCallback _onTick;
  bool _isTicking = false;
  Timer? _timer;

  @override
  bool get isTicking => _isTicking;

  @override
  TickerFuture start() {
    _isTicking = true;
    _timer?.cancel();
    _timer = Timer.periodic(const Duration(milliseconds: 16), (_) {
      if (_isTicking) {
        // ignore: invalid_use_of_visible_for_testing_member
        _onTick(const Duration(milliseconds: 16));
      }
    });
    return TickerFuture.complete();
  }

  @override
  void stop({bool canceled = false}) {
    _isTicking = false;
    _timer?.cancel();
    _timer = null;
  }

  @override
  void dispose() {
    stop();
    super.dispose();
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  group('horizontal camera defaults', () {
    test('starts at x=0, fixed y, no zoom, following', () {
      final c = BoardViewportController();
      expect(c.cameraX, 0.0);
      expect(c.cameraY, 0.0);
      expect(c.scale, 1.0);
      expect(c.followLatest, isTrue);
      expect(c.isManuallyInteracting, isFalse);
      expect(c.isAnimating, isFalse);
    });

    test('visible width comes from the viewport aspect, not a page count', () {
      final c = BoardViewportController()
        ..onViewportSizeChanged(const Size(800, 400));
      expect(c.visibleWidth, closeTo(2.0, 1e-6));
      expect(c.visibleRect.h, 1.0);
      expect(c.visibleRect.y, 0.0);
    });

    test('there is never a vertical camera', () {
      final c = BoardViewportController()
        ..onViewportSizeChanged(const Size(400, 800))
        ..setViewport(const Offset(0.4, 9.9), 1.0);
      expect(c.cameraY, 0.0);
      expect(c.visibleRect.y, 0.0);
      expect(c.visibleRect.h, 1.0);
    });
  });

  group('clamping', () {
    test('clamps the camera to the world, never to one viewport', () {
      final c = BoardViewportController()
        ..onViewportSizeChanged(const Size(400, 400))
        ..onContentBoundsChanged(const BoardRect(0, 0, 6.0, 1.0));
      c.setCameraX(4.75);
      expect(c.cameraX, closeTo(4.75, 1e-6));
      c.setCameraX(99);
      expect(c.cameraX, closeTo(c.maxCameraX, 1e-6));
      expect(c.cameraX, greaterThan(5.0));
      c.setCameraX(-4);
      expect(c.cameraX, 0.0);
    });

    test('pan right reveals earlier content; pan left advances', () {
      final c = BoardViewportController()
        ..onViewportSizeChanged(const Size(400, 400))
        ..onContentBoundsChanged(const BoardRect(0, 0, 4.0, 1.0))
        ..setCameraX(1.0);
      c.panByPixels(100); // finger right -> camera left
      expect(c.cameraX, lessThan(1.0));
      final earlier = c.cameraX;
      c.panByPixels(-200); // finger left -> camera right
      expect(c.cameraX, greaterThan(earlier));
    });
  });

  group('follow and exploration', () {
    test('follow keeps the newest content visible', () async {
      final c = BoardViewportController()
        ..onViewportSizeChanged(const Size(400, 800));
      await c.followLatestContent(
        contentBounds: const BoardRect(0, 0, 7.6, 1.0),
        animate: false,
      );
      expect(c.visibleRect.right, greaterThanOrEqualTo(7.4));
      expect(c.cameraX, greaterThan(5.0));
    });

    test('manual exploration suspends follow until the student returns', () async {
      final c = BoardViewportController()
        ..onViewportSizeChanged(const Size(400, 400))
        ..onContentBoundsChanged(const BoardRect(0, 0, 4.0, 1.0));
      c.onManualInteractionStart();
      c.onManualInteractionEnd();
      expect(c.followLatest, isFalse);
      final x = c.cameraX;
      await c.followLatestContent(animate: false);
      expect(c.cameraX, x); // no forced movement while exploring
      await c.returnToLive(animate: false);
      expect(c.followLatest, isTrue);
      expect(c.cameraX, greaterThan(x));
    });

    test('focusOnRect centres content that is off screen', () async {
      final c = BoardViewportController()
        ..onViewportSizeChanged(const Size(400, 400))
        ..onContentBoundsChanged(const BoardRect(0, 0, 4.0, 1.0));
      await c.focusOnRect(const BoardRect(2.0, 0.2, 0.6, 0.2), animate: false);
      expect(c.cameraX, greaterThan(1.0));
    });

    test('restores the last saved camera position', () {
      final c = BoardViewportController()
        ..onViewportSizeChanged(const Size(400, 400))
        ..onContentBoundsChanged(const BoardRect(0, 0, 4.0, 1.0))
        ..setCameraX(1.5);
      c.saveViewport('lesson-a');
      c.setCameraX(0.0);
      c.restoreViewport('lesson-a');
      expect(c.cameraX, closeTo(1.5, 1e-6));
      expect(c.followLatest, isFalse);
      // A different lesson has no saved camera.
      c.resumeFollow();
      c.restoreViewport('lesson-b');
      expect(c.followLatest, isTrue);
    });
  });

  group('animation', () {
    test('cancels an in-flight camera animation on manual set', () async {
      final c = BoardViewportController()
        ..attachTickerProvider(_FakeTickerProvider())
        ..onViewportSizeChanged(const Size(400, 400))
        ..onContentBoundsChanged(const BoardRect(0, 0, 4.0, 1.0));
      final future = c.focusOnRect(
        const BoardRect(2.5, 0.2, 0.6, 0.2),
        animate: true,
      );
      expect(c.isAnimating, isTrue);
      c.setCameraX(0.25, userInitiated: true);
      expect(c.cameraX, closeTo(0.25, 1e-6));
      expect(c.isAnimating, isFalse);
      await future;
    });
  });

  group('notification and dispose', () {
    test('notifies listeners on change', () {
      final c = BoardViewportController();
      var count = 0;
      c.addListener(() => count++);
      c.onViewportSizeChanged(const Size(400, 800));
      expect(count, greaterThan(0));
    });

    test('disposes without error', () {
      final c = BoardViewportController()
        ..attachTickerProvider(_FakeTickerProvider());
      expect(() => c.dispose(), returnsNormally);
    });
  });
}
