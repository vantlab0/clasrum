import 'dart:async';

import 'dart:ui' show Offset, Size;

import 'package:pwony/blackboard/model/board_document.dart';
import 'package:pwony/blackboard/model/board_event.dart';

import 'package:flutter/foundation.dart';
import 'package:flutter/scheduler.dart';
import 'package:flutter_test/flutter_test.dart';

import 'package:pwony/blackboard/model/board_geometry.dart';
import 'package:pwony/blackboard/runtime/board_viewport_controller.dart';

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
        // Ticker callbacks receive elapsed time since start. A deterministic
        // fixed step is enough for the viewport cancellation tests.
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

  group('BoardViewportController defaults', () {
    test('starts at zero offset and unit scale', () {
      final c = BoardViewportController();
      expect(c.offset, Offset.zero);
      expect(c.scale, 1.0);
      expect(c.isManuallyInteracting, isFalse);
      expect(c.isAnimating, isFalse);
    });

    test('isMobile is false with no viewport size', () {
      final c = BoardViewportController();
      expect(c.isMobile, isFalse);
      expect(c.autoPanEnabled, isFalse);
    });

    test('isMobile is true below breakpoint', () {
      final c = BoardViewportController(mobileBreakpoint: 600);
      c.onViewportSizeChanged(const Size(400, 800));
      expect(c.isMobile, isTrue);
      expect(c.autoPanEnabled, isTrue);
    });

    test('isMobile is false above breakpoint', () {
      final c = BoardViewportController(mobileBreakpoint: 600);
      c.onViewportSizeChanged(const Size(1024, 768));
      expect(c.isMobile, isFalse);
      expect(c.autoPanEnabled, isFalse);
    });

    test('forceAutoPan enables auto-pan on large viewports', () {
      final c = BoardViewportController(
        mobileBreakpoint: 600,
        forceAutoPan: true,
      );
      c.onViewportSizeChanged(const Size(1024, 768));
      expect(c.isMobile, isFalse);
      expect(c.autoPanEnabled, isTrue);
    });
  });

  group('setViewport and clamping', () {
    test('clamps offset within valid range', () {
      final c = BoardViewportController();
      c.onViewportSizeChanged(const Size(400, 800));
      // Pan far right — should clamp.
      c.setViewport(const Offset(5.0, 0.0), 1.0);
      expect(c.offset.dx, greaterThanOrEqualTo(0.0));
      expect(c.offset.dx, lessThanOrEqualTo(1.0));
    });

    test('supports virtual vertical extent beyond first screen', () {
      final c = BoardViewportController();
      c.onViewportSizeChanged(const Size(400, 400));
      c.onContentBoundsChanged(const BoardRect(0, 0, 1, 2.5));
      expect(c.contentExtent, greaterThan(2.5));
      c.setViewport(const Offset(0, 2.0), 1.0);
      expect(c.offset.dy, greaterThan(0.5));
      expect(c.visibleRect.bottom, lessThanOrEqualTo(c.contentExtent + 0.0001));
    });

    test('clamps scale to min/max', () {
      final c = BoardViewportController();
      c.onViewportSizeChanged(const Size(400, 800));
      c.setViewport(Offset.zero, 0.1);
      expect(c.scale, 0.5); // minScale
      c.setViewport(Offset.zero, 10.0);
      expect(c.scale, 2.0); // maxScale
    });

    test('cancels in-flight animation on setViewport', () async {
      final c = BoardViewportController();
      c.attachTickerProvider(_FakeTickerProvider());
      c.onViewportSizeChanged(const Size(400, 800));

      // Start an animation.
      // Extend past the comfortable margin so the controller has to move.
      c.focusOnRect(
        const BoardRect(0.8, 0.8, 0.4, 0.4),
        animate: true,
      );
      expect(c.isAnimating, isTrue);

      // Immediately override with setViewport.
      c.setViewport(const Offset(0.1, 0.1), 2.0);
      expect(c.offset, const Offset(0.1, 0.1));
      expect(c.isAnimating, isFalse);
    });
  });

  group('content bounds clamping', () {
    test('clamps to content bounds when set', () {
      final c = BoardViewportController();
      c.onViewportSizeChanged(const Size(400, 400));
      c.onContentBoundsChanged(
        const BoardRect(0.5, 0.0, 0.5, 1.0),
      );
      c.setViewport(const Offset(-1.0, 0.0), 2.0);
      expect(c.offset.dx, greaterThanOrEqualTo(0.0));
      expect(c.offset.dx, lessThanOrEqualTo(0.5));
    });
  });

  group('comfortable visibility check', () {
    test('rect already visible returns true', () {
      final c = BoardViewportController();
      c.onViewportSizeChanged(const Size(400, 400));
      // Full board visible at scale 1.
      expect(
        c.isComfortablyVisible(const BoardRect(0.2, 0.2, 0.6, 0.6)),
        isTrue,
      );
    });

    test('rect outside viewport returns false', () {
      final c = BoardViewportController();
      c.onViewportSizeChanged(const Size(400, 400));
      expect(
        c.isComfortablyVisible(const BoardRect(0.85, 0.85, 0.3, 0.3)),
        isFalse,
      );
    });
  });

  group('auto-pan gating', () {
    test('auto-pan disabled on desktop without force', () {
      final c = BoardViewportController(mobileBreakpoint: 600);
      c.onViewportSizeChanged(const Size(1024, 768)); // desktop
      expect(c.autoPanEnabled, isFalse);
      // focusOnRect should be a no-op — offset stays zero.
      c.focusOnRect(const BoardRect(0.9, 0.9, 0.1, 0.1));
      expect(c.offset, Offset.zero);
    });

    test('auto-pan enabled on mobile', () {
      final c = BoardViewportController(mobileBreakpoint: 600);
      c.onViewportSizeChanged(const Size(400, 800)); // mobile
      expect(c.autoPanEnabled, isTrue);
    });
  });

  group('manual interaction cooldown', () {
    test('cooldown suspends auto-pan then resumes', () async {
      final c = BoardViewportController(
        mobileBreakpoint: 600,
        manualCooldown: const Duration(milliseconds: 50),
      );
      c.onViewportSizeChanged(const Size(400, 800));

      c.onManualInteractionStart();
      expect(c.isManuallyInteracting, isTrue);
      expect(c.followLatest, isFalse);
      c.onManualInteractionEnd();
      expect(c.isManuallyInteracting, isTrue);

      await Future<void>.delayed(const Duration(milliseconds: 100));
      expect(c.isManuallyInteracting, isFalse);
      expect(c.followLatest, isTrue);
    });
  });

  group('virtual scroll and follow', () {
    test('followLatestContent scrolls to bottom with headroom', () async {
      final c = BoardViewportController(mobileBreakpoint: 600);
      c.onViewportSizeChanged(const Size(400, 400));
      c.onContentBoundsChanged(const BoardRect(0, 0, 1, 2.2));
      await c.followLatestContent(animate: false);
      expect(c.visibleRect.bottom, greaterThan(2.2));
      expect(c.visibleRect.bottom, lessThanOrEqualTo(c.contentExtent + 0.0001));
      expect(c.offset.dy, greaterThan(0.5));
    });

    test('manual suspend preserves offset until cooldown resumes follow', () async {
      final c = BoardViewportController(
        mobileBreakpoint: 600,
        manualCooldown: const Duration(milliseconds: 40),
      );
      c.onViewportSizeChanged(const Size(400, 400));
      c.onContentBoundsChanged(const BoardRect(0, 0, 1, 2.5));
      c.setViewport(const Offset(0, 0.3), 1.0, userInitiated: true);
      expect(c.followLatest, isFalse);
      await c.followLatestContent(animate: false);
      expect(c.offset.dy, closeTo(0.3, 0.0001));
      await Future<void>.delayed(const Duration(milliseconds: 80));
      expect(c.followLatest, isTrue);
      await c.followLatestContent(animate: false);
      expect(c.offset.dy, greaterThan(0.3));
    });

    test('focusOnElements uses virtual bounds', () async {
      final c = BoardViewportController(mobileBreakpoint: 600, forceAutoPan: true);
      c.onViewportSizeChanged(const Size(400, 400));
      c.onContentBoundsChanged(const BoardRect(0, 0, 1, 3.0));
      final doc = BoardDocument.fromSnapshotEnvelope(<String, dynamic>{
        'session_id': 's',
        'snapshot': <String, dynamic>{
          'session_id': 's',
          'revision': 1,
          'last_sequence': 1,
          'elements': <Map<String, dynamic>>[
            <String, dynamic>{
              'element_id': 'e1',
              'type': 'write_text',
              'level': 2,
              'payload': <String, dynamic>{
                'text': 'late',
                'position': <String, dynamic>{'x': 0.1, 'y': 2.4},
                'size': <String, dynamic>{'w': 0.2, 'h': 0.1},
              },
              'position': <String, dynamic>{'x': 0.1, 'y': 2.4},
              'size': <String, dynamic>{'w': 0.2, 'h': 0.1},
              'created_sequence': 1,
            }
          ],
        },
        'board_events': <dynamic>[],
      });
      await c.focusOnElements(<String>['e1'], document: doc, animate: false);
      expect(c.visibleRect.bottom, greaterThan(2.0));
    });
  });

  group('listener notification', () {
    test('notifies listeners on change', () {
      final c = BoardViewportController();
      var notifyCount = 0;
      c.addListener(() => notifyCount++);
      c.onViewportSizeChanged(const Size(400, 800));
      expect(notifyCount, greaterThan(0));
    });
  });

  group('dispose', () {
    test('disposes without error', () {
      final c = BoardViewportController();
      c.attachTickerProvider(_FakeTickerProvider());
      expect(() => c.dispose(), returnsNormally);
    });
  });

  group('infinite world navigation', () {    test('horizontal clamping spans the whole world, not one viewport', () {
      final c = BoardViewportController(forceAutoPan: true)
        ..onViewportSizeChanged(const Size(400, 800))
        ..setHorizontalExtent(6.0)
        ..onContentBoundsChanged(const BoardRect(0, 0, 6.0, 1.0));
      c.setViewport(const Offset(4.75, 0), 1.0);
      expect(c.offset.dx, closeTo(4.75, 1e-6));
      c.setViewport(const Offset(99, 0), 1.0);
      expect(c.offset.dx, closeTo(5.0, 1e-6));
    });

    test('follow keeps the newest content on screen, not the world centre', () async {
      final c = BoardViewportController(forceAutoPan: true)
        ..onViewportSizeChanged(const Size(400, 800))
        ..setHorizontalExtent(8.0);
      // A long world whose latest content sits at x=7.4: centring the union
      // would park at 3.5 and hide the lesson.
      await c.followLatestContent(
        contentBounds: const BoardRect(0, 0, 7.6, 1.0),
        animate: false,
      );
      final visible = c.visibleRect;
      expect(visible.right, greaterThanOrEqualTo(7.4));
      expect(visible.x, greaterThan(5.0));
    });

    test('student exploration suspends following until they return', () {
      final c = BoardViewportController(forceAutoPan: true)
        ..onViewportSizeChanged(const Size(400, 800))
        ..setHorizontalExtent(4.5)
        ..onContentBoundsChanged(const BoardRect(0, 0, 4.0, 1.0));
      c.onManualInteractionStart();
      expect(c.followLatest, isFalse);
      c.resumeFollow(snapToLatest: true);
      expect(c.followLatest, isTrue);
      expect(c.offset.dx, greaterThan(0));
    });

    test('animateToWorldX addresses a world position without a page index', () async {
      final c = BoardViewportController()
        ..onViewportSizeChanged(const Size(400, 800))
        ..setHorizontalExtent(5.0);
      await c.animateToWorldX(2.5, animate: false);
      expect(c.offset.dx, closeTo(2.5, 1e-6));
    });

    test('desktop follows the newest world content when forceAutoPan is on', () async {
      final c = BoardViewportController(forceAutoPan: true)
        ..onViewportSizeChanged(const Size(1024, 768))
        ..setHorizontalExtent(8.0);
      await c.followLatestContent(
        contentBounds: const BoardRect(0, 0, 7.6, 1.0),
        animate: false,
      );
      // The newest slice (x≈7.4) is on screen, not the world centre (3.8).
      expect(c.visibleRect.right, greaterThanOrEqualTo(7.4));
      expect(c.offset.dx, greaterThan(5.0));
    });

    test('desktop without forceAutoPan keeps following disabled', () async {
      final c = BoardViewportController()
        ..onViewportSizeChanged(const Size(1024, 768))
        ..setHorizontalExtent(8.0);
      expect(c.autoPanEnabled, isFalse);
      await c.followLatestContent(
        contentBounds: const BoardRect(0, 0, 7.6, 1.0),
        animate: false,
      );
      expect(c.offset, Offset.zero);
    });
  });
}
