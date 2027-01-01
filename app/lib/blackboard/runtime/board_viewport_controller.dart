import 'dart:async';
import 'dart:math' as math;
import 'dart:ui' show Offset, Size;

import 'package:flutter/animation.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/scheduler.dart' show TickerProvider;

import '../model/board_document.dart';
import '../model/board_geometry.dart';

/// Horizontal camera for the infinite classroom board.
///
/// The board has a **fixed vertical height**: [cameraY] is always 0 and there
/// is no vertical scrolling or zoom. [cameraX] selects the visible slice of the
/// continuous world (board-height units).
///
/// Automatic following is enabled by default. Any manual drag suspends it and
/// it stays suspended while the student explores earlier material; the AI keeps
/// writing in the background and [returnToLive] brings the camera back. The
/// camera never forces itself over an active manual interaction.
class BoardViewportController extends ChangeNotifier {
  BoardViewportController({
    this.animationDuration = const Duration(milliseconds: 420),
    this.comfortableMargin = 0.10,
    this.latestContentHeadroom = 0.12,
    TickerProvider? tickerProvider,
  }) : _animationController = tickerProvider != null
            ? AnimationController(
                vsync: tickerProvider,
                duration: animationDuration,
              )
            : null {
    _animationController?.addStatusListener(_handleAnimationStatus);
  }

  // ------------------------------------------------------------------ config --

  /// Duration of animated camera movement.
  final Duration animationDuration;

  /// Comfortable margin (fraction of the viewport) kept around focused content.
  final double comfortableMargin;

  /// Extra visible space kept right of the newest content when following.
  final double latestContentHeadroom;

  // ------------------------------------------------------------------- state --

  AnimationController? _animationController;
  Size? _viewportSize;
  BoardRect? _contentBounds;
  double _cameraX = 0.0;
  bool _followLatest = true;
  bool _manuallyInteracting = false;
  bool _animationInProgress = false;
  double _animStartX = 0.0;
  double _animTargetX = 0.0;
  int _animationGeneration = 0;

  // ------------------------------------------------------------------ getters --

  Size? get viewportSize => _viewportSize;
  BoardRect? get contentBounds => _contentBounds;

  /// Vertical camera is fixed at zero by definition.
  double get cameraY => 0.0;

  /// Horizontal camera position in world units.
  double get cameraX => _cameraX;

  /// Legacy-compatible viewport offset (y is always zero).
  Offset get offset => Offset(_cameraX, 0.0);

  /// There is no zoom: one world unit always equals the board height.
  double get scale => 1.0;

  bool get followLatest => _followLatest;
  bool get isManuallyInteracting => _manuallyInteracting;
  bool get isAnimating => _animationInProgress;

  /// Width of the visible world slice in world units.
  double get visibleWidth {
    final size = _viewportSize;
    if (size == null || size.height <= 0) return 1.0;
    return math.max(0.1, size.width / size.height);
  }

  /// Right edge of the known world (at least one viewport wide).
  double get worldExtent {
    final bounds = _contentBounds;
    final right = bounds == null ? 0.0 : bounds.right;
    return math.max(1.0, right + 0.04);
  }

  /// Legacy alias: horizontal world extent.
  double get horizontalExtent => worldExtent;

  /// The vertical extent is fixed; kept for callers that still ask.
  double get contentExtent => 1.0;

  /// World rectangle currently visible (y is the whole board).
  BoardRect get visibleRect =>
      BoardRect(_cameraX, 0.0, visibleWidth, 1.0);

  double get maxCameraX =>
      math.max(0.0, worldExtent + latestContentHeadroom - visibleWidth);

  // --------------------------------------------------------- configuration --

  void attachTickerProvider(TickerProvider provider) {
    if (_animationController != null) return;
    _animationController = AnimationController(
      vsync: provider,
      duration: animationDuration,
    )..addStatusListener(_handleAnimationStatus);
  }

  void _handleAnimationStatus(AnimationStatus status) {
    if (status == AnimationStatus.completed ||
        status == AnimationStatus.dismissed) {
      _animationInProgress = false;
      notifyListeners();
    }
  }

  void onViewportSizeChanged(Size size) {
    if (_viewportSize == size) return;
    _viewportSize = size;
    _cameraX = _clamp(_cameraX);
    notifyListeners();
  }

  /// Notify the controller of the current world bounds of all visible board
  /// content. Used to clamp navigation and to grow the navigable world.
  void onContentBoundsChanged(BoardRect? bounds) {
    _contentBounds = bounds;
    _cameraX = _clamp(_cameraX);
    notifyListeners();
  }

  // -------------------------------------------------- manual interaction --

  /// Suspends automatic following. Manual exploration always wins.
  void suspendFollow() {
    _followLatest = false;
    _cancelAnimation();
    notifyListeners();
  }

  /// Resumes automatic following without forcing an immediate jump.
  void resumeFollow({bool snapToLatest = false}) {
    _manuallyInteracting = false;
    _followLatest = true;
    if (snapToLatest) {
      final target = _latestTarget();
      _cameraX = target;
      notifyListeners();
    } else {
      notifyListeners();
    }
  }

  /// Return-to-live control: animate back to the newest content.
  Future<void> returnToLive({bool animate = true}) {
    _manuallyInteracting = false;
    _followLatest = true;
    final target = _latestTarget();
    return _animateTo(target, animate: animate);
  }

  void onManualInteractionStart() {
    suspendFollow();
    _manuallyInteracting = true;
  }

  void onManualInteractionEnd() {
    // Following stays suspended until the student explicitly returns to live.
    _manuallyInteracting = false;
    notifyListeners();
  }

  /// Drag the board by [deltaPixels] (positive = finger moved right, which
  /// reveals earlier content, so the camera moves left).
  void panByPixels(double deltaPixels) {
    final size = _viewportSize;
    if (size == null || size.height <= 0) return;
    _cancelAnimation();
    _followLatest = false;
    _manuallyInteracting = true;
    _cameraX = _clamp(_cameraX - deltaPixels / size.height);
    notifyListeners();
  }

  /// Manually set the camera. Only [offset].dx is meaningful; scale is ignored
  /// (the board has no zoom).
  void setViewport(Offset offset, double scale, {bool userInitiated = false}) {
    _cancelAnimation();
    if (userInitiated) {
      _followLatest = false;
      _manuallyInteracting = true;
    }
    _cameraX = _clamp(offset.dx);
    notifyListeners();
  }

  void setCameraX(double x, {bool userInitiated = false}) {
    _cancelAnimation();
    if (userInitiated) {
      _followLatest = false;
      _manuallyInteracting = true;
    }
    _cameraX = _clamp(x);
    notifyListeners();
  }

  /// Last camera per lesson, preserved across screen reconnects.
  static final Map<String, double> _savedCameras = <String, double>{};

  /// Remember the current camera for [lessonKey].
  void saveViewport(String lessonKey) {
    _savedCameras[lessonKey] = _cameraX;
  }

  bool hasSavedViewport(String lessonKey) => _savedCameras.containsKey(lessonKey);

  /// Restore the last camera for [lessonKey], suspending auto-follow so the
  /// student's exploration position is not immediately yanked away.
  void restoreViewport(String lessonKey) {
    final saved = _savedCameras[lessonKey];
    if (saved == null) return;
    _cancelAnimation();
    _cameraX = _clamp(saved);
    _followLatest = false;
    notifyListeners();
  }

  // ---------------------------------------------------------- auto-pan API --

  Future<void> focusOnElement(
    String elementId, {
    BoardDocument? document,
    Map<String, BoardRect>? measuredBounds,
    String priority = 'normal',
    bool animate = true,
  }) {
    BoardRect? rect;
    if (document != null) {
      rect = document.boundsOf(
        <String>[elementId],
        measuredBounds: measuredBounds,
      );
    }
    rect ??= document?[elementId]?.declaredBounds;
    if (rect == null || rect.isEmpty) return Future<void>.value();
    return focusOnRect(rect, priority: priority, animate: animate);
  }

  Future<void> focusOnElements(
    List<String> elementIds, {
    BoardDocument? document,
    Map<String, BoardRect>? measuredBounds,
    String priority = 'normal',
    bool animate = true,
  }) {
    if (elementIds.isEmpty) return Future<void>.value();
    BoardRect? rect = document?.boundsOf(
      elementIds,
      measuredBounds: measuredBounds,
    );
    if (rect == null) {
      BoardRect? union;
      for (final id in elementIds) {
        final b = document?[id]?.declaredBounds;
        if (b == null || b.isEmpty) continue;
        union = union == null ? b : union.union(b);
      }
      rect = union;
    }
    if (rect == null || rect.isEmpty) return Future<void>.value();
    return focusOnRect(rect, priority: priority, animate: animate);
  }

  Future<void> focusOnRect(
    BoardRect rect, {
    String priority = 'normal',
    bool animate = true,
    bool force = false,
  }) {
    if (_manuallyInteracting && !force) return Future<void>.value();
    if (rect.isEmpty) return Future<void>.value();
    if (!force && isComfortablyVisible(rect)) return Future<void>.value();
    // Center the target area in the middle of the viewport.
    final target = _clamp(rect.centerX - visibleWidth / 2);
    if (force) {
      _followLatest = true;
      _manuallyInteracting = false;
    }
    return _animateTo(target, animate: animate);
  }

  /// Auto-follow newest content when following is active. Centers newest
  /// content in the viewport so the latest text/diagram is clearly visible.
  Future<void> followLatestContent({
    BoardRect? contentBounds,
    bool animate = true,
  }) {
    if (contentBounds != null) onContentBoundsChanged(contentBounds);
    if (!_followLatest || _manuallyInteracting) {
      return Future<void>.value();
    }
    final bounds = contentBounds ?? _contentBounds;
    if (bounds == null || bounds.isEmpty) return Future<void>.value();
    final target = _latestTarget();
    if ((target - _cameraX).abs() < 0.01) return Future<void>.value();
    return _animateTo(target, animate: animate);
  }

  bool isComfortablyVisible(BoardRect rect) {
    final visible = visibleRect;
    final marginX = comfortableMargin * visible.w;
    return rect.x >= visible.x - marginX &&
        rect.right <= visible.right + marginX &&
        rect.y >= -marginX &&
        rect.bottom <= 1.0 + marginX;
  }

  // ---------------------------------------------------------- animation --

  Future<void> _animateTo(double targetX, {bool animate = true}) {
    if (_manuallyInteracting) return Future<void>.value();
    final clamped = _clamp(targetX);
    final controller = _animationController;
    if (!animate || controller == null) {
      _cameraX = clamped;
      _animationInProgress = false;
      notifyListeners();
      return Future<void>.value();
    }
    final generation = ++_animationGeneration;
    _animationInProgress = true;
    _animStartX = _cameraX;
    _animTargetX = clamped;
    controller.removeListener(_tickAnimation);
    controller.addListener(_tickAnimation);
    controller.value = 0.0;
    return controller.forward().then((_) {
      if (generation != _animationGeneration) return;
      controller.removeListener(_tickAnimation);
      _animationInProgress = false;
    });
  }

  void _tickAnimation() {
    final controller = _animationController;
    if (controller == null) return;
    final t = Curves.easeOutCubic.transform(controller.value.clamp(0.0, 1.0));
    _cameraX = _animStartX + (_animTargetX - _animStartX) * t;
    notifyListeners();
  }

  void _cancelAnimation() {
    _animationGeneration++;
    _animationController?.removeListener(_tickAnimation);
    _animationController?.stop(canceled: true);
    _animationInProgress = false;
  }

  // ----------------------------------------------------------- clamping --

  double _clamp(double x) {
    if (!x.isFinite) return 0.0;
    return x.clamp(0.0, maxCameraX);
  }

  double _latestTarget() {
    final bounds = _contentBounds;
    if (bounds == null || bounds.isEmpty) return _cameraX;
    // Place newest content in the middle of the viewport so it's clearly visible.
    final targetCenter = bounds.right - math.min(bounds.w, visibleWidth * 0.35) / 2;
    return _clamp(targetCenter - visibleWidth / 2);
  }

  double _targetForRect(BoardRect rect) {
    final margin = comfortableMargin;
    if (rect.w <= visibleWidth * (1 - 2 * margin)) {
      return _clamp(rect.centerX - visibleWidth / 2);
    }
    return _clamp(rect.x - visibleWidth * margin);
  }

  @override
  void dispose() {
    _cancelAnimation();
    _animationController?.dispose();
    super.dispose();
  }
}
