import 'dart:collection';
import 'dart:convert';

import 'board_collision.dart';
import 'board_element.dart';
import 'board_event.dart';
import 'board_geometry.dart';
import 'board_metrics.dart';
import 'board_spatial_index.dart';
import 'board_world.dart';
import 'drawing_plan.dart';

/// Fields that change between two copies of the same logical board event.
const Set<String> _fingerprintVolatileKeys = <String>{
  'event_id',
  'sequence',
  'created_at',
  'board_revision',
  'animate',
  'updatedSequence',
};

Object? _canonicalValue(Object? value) {
  if (value is Map) {
    final keys = value.keys.map((dynamic key) => key.toString()).toList()
      ..sort();
    return <String, Object?>{
      for (final key in keys) key: _canonicalValue(value[key]),
    };
  }
  if (value is List) {
    return value.map(_canonicalValue).toList(growable: false);
  }
  return value;
}

/// Stable logical-event key, independent of event id/sequence/timestamp.
///
/// This is the client-side counterpart of the backend's event dedupe: a replay
/// with a fresh id must not create a second visible copy of the same content.
String boardEventFingerprint(
  String type,
  String? elementId,
  Map<String, dynamic> payload,
) {
  final clean = <String, dynamic>{};
  payload.forEach((key, value) {
    if (!_fingerprintVolatileKeys.contains(key)) {
      clean[key] = value;
    }
  });
  return jsonEncode(<Object?>[
    type,
    elementId ?? '',
    _canonicalValue(clean),
  ]);
}

String _stableAnnotationId(
  String prefix,
  Iterable<String> targets,
  String style,
  String? color,
) {
  final parts = targets.toList()..sort();
  final key = jsonEncode(<Object?>[prefix, parts, style, color]);
  var hash = 0x811c9dc5;
  for (final codeUnit in key.codeUnits) {
    hash = ((hash ^ codeUnit) * 0x01000193) & 0xffffffff;
  }
  return '${prefix}_${hash.toRadixString(16).padLeft(8, '0')}';
}

/// Immutable board document (CONTRACTS §5) with the pure event reducer.
///
/// Rules implemented here (CONTRACTS §2/§3/§6):
/// * events are applied in `sequence` order and are idempotent
///   (`sequence <= lastSequence` or duplicate `event_id` are ignored);
/// * deletion is soft (`removed_at_sequence`) so replay is stable;
/// * unknown event types and unknown targets are no-ops with a warning — they
///   never throw and never lose stream position;
/// * every event advances `lastSequence`/`revision` exactly once;
/// * `elements` preserves insertion order, which is z-order within a level;
/// * paint order is level first (`1` bottom … `6` top) then insertion order.
class BoardDocument {
  BoardDocument({
    required this.sessionId,
    required this.revision,
    required this.lastSequence,
    Map<String, BoardElement>? elements,
    Set<String>? appliedEventIds,
    Set<String>? appliedFingerprints,
    this.createdAt,
    this.updatedAt,
    this.activePage = 0,
    Map<int, String>? pageIds,
    Map<int, double>? worldOrigins,
    List<String> warnings = const <String>[],
  })  : _pageIds = Map<int, String>.unmodifiable(
          pageIds ?? const <int, String>{0: 'page_0'},
        ),
        _worldOrigins = Map<int, double>.unmodifiable(
          worldOrigins ?? const <int, double>{0: 0.0},
        ),
        _elements = Map<String, BoardElement>.unmodifiable(
          elements ?? const <String, BoardElement>{},
        ),
        _appliedEventIds = Set<String>.unmodifiable(
          appliedEventIds ?? const <String>{},
        ),
        _appliedFingerprints = Set<String>.unmodifiable(
          appliedFingerprints ??
              (elements?.values
                      .map(
                        (element) => boardEventFingerprint(
                          element.kind.wireName,
                          element.elementId,
                          element.payload,
                        ),
                      )
                      .toSet() ??
                  const <String>{}),
        ),
        _warnings = List<String>.unmodifiable(warnings);

  factory BoardDocument.empty({String sessionId = ''}) => BoardDocument(
        sessionId: sessionId,
        revision: 0,
        lastSequence: 0,
      );

  /// Parses a §5 `BoardDocument` snapshot. Tolerant: wrong shapes produce an
  /// empty document rather than an exception.
  factory BoardDocument.fromJson(Map<String, dynamic> json) {
    final sessionId =
        (json['session_id'] ?? json['sessionId'] ?? '').toString();
    final revision = asDouble(json['revision'])?.round() ?? 0;
    final lastSequence =
        asDouble(json['last_sequence'] ?? json['lastSequence'])?.round() ?? 0;
    final elements = <String, BoardElement>{};
    final rawElements = json['elements'];
    if (rawElements is List) {
      for (final raw in rawElements) {
        if (raw is! Map) continue;
        final element = BoardElement.fromJson(
          raw.map<String, dynamic>(
            (dynamic key, dynamic value) =>
                MapEntry<String, dynamic>(key.toString(), value),
          ),
        );
        if (element.elementId.isNotEmpty) {
          elements.putIfAbsent(element.elementId, () => element);
        }
      }
    } else if (rawElements is Map) {
      for (final entry in rawElements.entries) {
        final raw = entry.value;
        if (raw is! Map) continue;
        final element = BoardElement.fromJson(
          raw.map<String, dynamic>(
            (dynamic key, dynamic value) =>
                MapEntry<String, dynamic>(key.toString(), value),
          ),
        );
        if (element.elementId.isNotEmpty) {
          elements.putIfAbsent(element.elementId, () => element);
        }
      }
    }
    final applied = <String>{};
    final rawApplied = json['applied_event_ids'];
    if (rawApplied is List) {
      for (final id in rawApplied) {
        if (id != null) applied.add(id.toString());
      }
    }
    final appliedFingerprints = <String>{};
    final rawFingerprints = json['applied_fingerprints'];
    if (rawFingerprints is List) {
      for (final fingerprint in rawFingerprints) {
        if (fingerprint != null)
          appliedFingerprints.add(fingerprint.toString());
      }
    }
    final pageIds = <int, String>{0: 'page_0'};
    final worldOrigins = <int, double>{0: 0.0};
    final rawPages = json['pages'];
    if (rawPages is List) {
      for (final raw in rawPages) {
        if (raw is! Map) continue;
        final index = asDouble(raw['page_index'])?.round();
        if (index == null || index < 0) continue;
        pageIds[index] = raw['page_id']?.toString() ?? 'page_$index';
        final origin = asDouble(raw['world_origin_x']);
        if (origin != null && origin.isFinite) worldOrigins[index] = origin;
      }
    }
    final rawWorld = json['world'];
    if (rawWorld is Map) {
      final rawOrigins = rawWorld['origins'];
      if (rawOrigins is Map) {
        rawOrigins.forEach((dynamic key, dynamic value) {
          final index = asDouble(key)?.round();
          final origin = asDouble(value);
          if (index != null && index >= 0 && origin != null && origin.isFinite) {
            worldOrigins[index] = origin;
          }
        });
      }
    }
    var activePage = asDouble(json['active_page'])?.round() ?? 0;
    if (activePage < 0) activePage = 0;
    for (final element in elements.values) {
      pageIds.putIfAbsent(element.pageIndex, () => 'page_${element.pageIndex}');
    }
    return BoardDocument(
      sessionId: sessionId,
      revision: revision,
      lastSequence: lastSequence,
      elements: elements,
      appliedEventIds: applied,
      appliedFingerprints: appliedFingerprints,
      createdAt: _parseDate(json['created_at']),
      updatedAt: _parseDate(json['updated_at']),
      activePage: activePage,
      pageIds: pageIds,
      worldOrigins: worldOrigins,
    );
  }

  /// Parses a `BoardSnapshotEnvelope` (CONTRACTS §5): the snapshot document plus
  /// any buffered `board_events` replayed on top of it.
  factory BoardDocument.fromSnapshotEnvelope(Map<String, dynamic> envelope) {
    final rawSnapshot = envelope['snapshot'];
    var document = BoardDocument.empty(
      sessionId: (envelope['session_id'] ?? '').toString(),
    );
    if (rawSnapshot is Map) {
      document = BoardDocument.fromJson(
        rawSnapshot.map<String, dynamic>(
          (dynamic key, dynamic value) =>
              MapEntry<String, dynamic>(key.toString(), value),
        ),
      );
    }
    final events = <BoardEvent>[];
    final rawEvents =
        envelope['board_events'] ?? envelope['events'] ?? envelope['event'];
    if (rawEvents is List) {
      for (final raw in rawEvents) {
        if (raw is Map) {
          events.add(
            BoardEvent.fromJson(
              raw.map<String, dynamic>(
                (dynamic key, dynamic value) =>
                    MapEntry<String, dynamic>(key.toString(), value),
              ),
            ),
          );
        }
      }
    } else if (rawEvents is Map) {
      events.add(
        BoardEvent.fromJson(
          rawEvents.map<String, dynamic>(
            (dynamic key, dynamic value) =>
                MapEntry<String, dynamic>(key.toString(), value),
          ),
        ),
      );
    }
    return document.replay(events);
  }

  final String sessionId;
  final int revision;
  final int lastSequence;

  /// Insertion-ordered element map (insertion = z-order within a level).
  final Map<String, BoardElement> _elements;
  final Set<String> _appliedEventIds;
  final Set<String> _appliedFingerprints;
  final List<String> _warnings;
  final DateTime? createdAt;
  final DateTime? updatedAt;

  /// Page currently being written/displayed (0-based). Elements on other
  /// pages are retained in [elements] for history but are not visible.
  final int activePage;

  final Map<int, String> _pageIds;

  /// Persisted legacy workspace origin of each page (old page-width units).
  /// Used only to migrate historical documents; new elements carry absolute
  /// world positions and ignore this map.
  final Map<int, double> _worldOrigins;

  Map<int, double>? _resolvedWorldOrigins;

  /// Resolved world origin of every legacy workspace (world units).
  Map<int, double> get worldOrigins =>
      _resolvedWorldOrigins ??= BoardWorldLayout.originsFor(
        _elements.values,
        persisted: _worldOrigins,
      );

  double worldOriginOf(int pageIndex) =>
      worldOrigins[pageIndex] ?? pageIndex * BoardWorldLayout.legacyAspect;

  /// Right edge of the continuous world.
  double get worldExtent =>
      BoardWorldLayout.worldExtent(_elements.values, origins: worldOrigins);

  BoardSpatialIndex? _spatialIndex;

  /// Spatial index over the displayed elements (world coordinates in canvas
  /// mode). Bounds are conservatively inflated because renderers may paint
  /// beyond an element's declared box (wrapped text, equation overflow).
  BoardSpatialIndex get spatialIndex {
    final cached = _spatialIndex;
    if (cached != null) return cached;
    final index = BoardSpatialIndex();
    for (final element in visibleElements) {
      final box = element.declaredBounds ??
          BoardBoundsEstimator.estimate(element) ??
          BoardRect(
            element.position?.x ?? 0,
            element.position?.y ?? 0,
            element.size?.w ?? 0.2,
            element.size?.h ?? 0.1,
          );
      index.insert(element, box.inflate(0.30));
    }
    return _spatialIndex = index;
  }

  /// Projects one element into the continuous world.
  ///
  /// New backend elements already carry world coordinates and pass through.
  /// Legacy page-local elements (normalized to the viewport width) are shifted
  /// to their workspace's world origin and their horizontal geometry is scaled
  /// by [BoardWorldLayout.legacyAspect]. This is the single compatibility
  /// bridge for old saved lessons - pages are never displayed separately.
  BoardElement _displayElement(BoardElement element) {
    final worldSpace = element.isWorldSpace;
    final rawPosition = element.position;
    final localSize = element.size;
    final worldSize = worldSpace
        ? localSize
        : localSize == null
            ? null
            : BoardSize(
                localSize.w * BoardWorldLayout.legacyAspect,
                localSize.h,
              );
    if (rawPosition == null) {
      return worldSize == null ? element : element.copyWith(size: worldSize);
    }
    final world = worldSpace
        ? rawPosition
        : BoardWorldLayout.worldPositionOf(element, worldOrigins);
    // Fixed vertical board: nothing may render below the board height.
    final maxY = worldSize == null ? 1.0 : (1.0 - worldSize.h).clamp(0.0, 1.0);
    final clampedY = world.y.clamp(0.0, maxY);
    final position = clampedY == world.y ? world : BoardPoint(world.x, clampedY);
    if (worldSpace && position == rawPosition && worldSize == localSize) {
      return element;
    }
    final payload = Map<String, dynamic>.of(element.payload)
      ..['position'] = position.toJson();
    if (worldSize != null) payload['size'] = worldSize.toJson();
    final maxWidth = asDouble(element.payload['max_width']);
    if (!worldSpace && maxWidth != null) {
      payload['max_width'] = maxWidth * BoardWorldLayout.legacyAspect;
    }
    return element.copyWith(
      position: position,
      size: worldSize,
      payload: payload,
    );
  }

  /// A live, visible element. Page index is historical metadata only.
  bool _isDisplayable(BoardElement element) =>
      element.isVisible && !element.isHidden;

  /// Page id for a legacy [pageIndex] (defaults to `page_<index>`).
  String pageIdFor(int pageIndex) => _pageIds[pageIndex] ?? 'page_$pageIndex';

  Map<String, BoardElement> get elements => _elements;

  Set<String> get appliedEventIds => _appliedEventIds;

  Set<String> get appliedFingerprints => _appliedFingerprints;

  /// Most recent non-fatal reducer warnings (bounded, newest last).
  List<String> get warnings => _warnings;

  bool get isEmpty => _elements.isEmpty;

  bool get hasVisibleElements => _elements.values.any(_isDisplayable);

  /// All overlaps on the active page, including intentional ones.
  List<BoardCollision> get collisions =>
      BoardCollisionDetector.detect(visibleElements);

  /// Only genuine layout defects: same-group, parent/child, annotation-target
  /// and same-event overlaps are excluded.
  List<BoardCollision> get unrelatedCollisions =>
      BoardCollisionDetector.unrelated(visibleElements);

  BoardElement? operator [](String elementId) => _elements[elementId];

  /// Elements actually displayed: live elements of the active page.
  /// (Previous-page elements remain in [elements] for history.)
  Iterable<BoardElement> get visibleElements =>
      _elements.values.where(_isDisplayable).map(_displayElement);

  /// Paint order: level ascending, then insertion order within the level.
  List<BoardElement> get elementsInPaintOrder {
    final entries = _elements.entries.toList(growable: false);
    final visible = <MapEntry<int, BoardElement>>[];
    var index = 0;
    for (final entry in entries) {
      if (_isDisplayable(entry.value)) {
        visible.add(MapEntry<int, BoardElement>(index, _displayElement(entry.value)));
      }
      index++;
    }
    visible.sort((a, b) {
      final byLevel = a.value.level.compareTo(b.value.level);
      if (byLevel != 0) return byLevel;
      final byZ = a.value.zIndex.compareTo(b.value.zIndex);
      if (byZ != 0) return byZ;
      return a.key.compareTo(b.key);
    });
    return visible.map((entry) => entry.value).toList(growable: false);
  }

  /// Elements for one render layer in paint order (z-index, then insertion).
  List<BoardElement> elementsForLayer(int layer) {
    final result = <BoardElement>[];
    for (final element in _elements.values) {
      if (_isDisplayable(element) && element.level == layer)
        result.add(_displayElement(element));
    }
    result.sort((a, b) {
      final byZ = a.zIndex.compareTo(b.zIndex);
      if (byZ != 0) return byZ;
      return a.createdSequence.compareTo(b.createdSequence);
    });
    return result;
  }

  /// Visible-region variant of [elementsForLayer]: only elements whose
  /// indexed bounds touch [rect] are returned (annotations always survive,
  /// their own box is only a placeholder). This keeps painting proportional
  /// to what is on screen, not to the length of the lesson.
  List<BoardElement> elementsForLayerInRect(int layer, BoardRect rect) {
    final result = <BoardElement>[];
    final seen = <String>{};
    for (final element in spatialIndex.query(rect)) {
      if (element.level != layer) continue;
      if (!seen.add(element.elementId)) continue;
      result.add(element);
    }
    if (layer == 6) {
      for (final element in _visibleAnnotations) {
        if (!seen.add(element.elementId)) continue;
        result.add(element);
      }
    }
    result.sort((a, b) {
      final byZ = a.zIndex.compareTo(b.zIndex);
      if (byZ != 0) return byZ;
      return a.createdSequence.compareTo(b.createdSequence);
    });
    return result;
  }

  List<BoardElement>? _annotationsCache;

  List<BoardElement> get _visibleAnnotations => _annotationsCache ??=
      _elements.values
          .where((element) => _isDisplayable(element) && element.isAnnotation)
          .map(_displayElement)
          .toList(growable: false);

  /// Topmost visible element at a world-space point, using the spatial index.
  BoardElement? elementAt(BoardPoint point) => spatialIndex.elementAt(point);

  BoardElement? elementById(String? id) => id == null ? null : _elements[id];

  /// Union bounds of the given element ids, for highlight annotations.
  ///
  /// Uses declared bounds when present, otherwise deterministic estimation
  /// (see [BoardBoundsEstimator]); annotations resolve their targets
  /// recursively. Returns null when no target exists or all targets are erased.
  BoardRect? boundsOf(
    Iterable<String> elementIds, {
    Map<String, BoardRect>? measuredBounds,
    double verticalExtent = 1.0,
    bool clampToExtent = true,
  }) {
    BoardRect? union;
    for (final id in elementIds) {
      final bounds = _boundsOfId(
        id,
        0,
        measuredBounds: measuredBounds,
        verticalExtent: verticalExtent,
        clampToExtent: clampToExtent,
      );
      if (bounds == null) continue;
      union = union == null ? bounds : union.union(bounds);
    }
    if (union == null) return null;
    return clampToExtent
        ? union.clampToExtent(
            verticalExtent,
            horizontalExtent: worldExtent < 1.0 ? 1.0 : worldExtent,
          )
        : union;
  }

  BoardRect? _boundsOfId(
    String id,
    int depth, {
    Map<String, BoardRect>? measuredBounds,
    double verticalExtent = 1.0,
    bool clampToExtent = true,
  }) {
    final raw = _elements[id];
    if (raw == null || !_isDisplayable(raw)) return null;
    final element = _displayElement(raw);
    final horizontalExtent = worldExtent < 1.0 ? 1.0 : worldExtent;
    BoardRect? fit(BoardRect rect) => clampToExtent
        ? rect.clampToExtent(verticalExtent, horizontalExtent: horizontalExtent)
        : rect;
    // Renderer measurements take precedence for every element kind: equations,
    // graphs, draw plans and wrapped labels can all overflow their declared
    // boxes, and the world extent must grow from what was actually painted.
    final measured = measuredBounds?[id];
    if (measured != null && !measured.isEmpty) {
      return fit(measured);
    }
    final declared = element.declaredBounds;
    if (declared != null && !declared.isEmpty) {
      return fit(declared);
    }
    final estimated = BoardBoundsEstimator.estimate(
      element,
      verticalExtent: verticalExtent,
    );
    if (estimated != null) return fit(estimated);
    if (depth < 2 &&
        (element.kind == BoardEventType.highlight ||
            element.kind == BoardEventType.highlightEquation)) {
      final targets = <String>[];
      final rawTargets = element.payload['target_ids'];
      if (rawTargets is List) {
        for (final target in rawTargets) {
          if (target != null) targets.add(target.toString());
        }
      }
      final single = element.payload['target_id'];
      if (single != null) targets.add(single.toString());
      if (targets.isNotEmpty) {
        return boundsOf(
          targets,
          measuredBounds: measuredBounds,
          verticalExtent: verticalExtent,
          clampToExtent: clampToExtent,
        );
      }
    }
    return null;
  }

  /// Pure reducer: returns this document when the event is stale/duplicate,
  /// otherwise a new document with the event applied (or safely ignored).
  BoardDocument apply(BoardEvent event) {
    if (!event.isWellFormed) return _withWarning('ignored malformed event');
    if (event.sequence <= lastSequence) return this;
    if (_appliedEventIds.contains(event.eventId)) return this;
    final fingerprint = boardEventFingerprint(
      event.kind.wireName,
      event.elementId,
      event.payload,
    );
    if (_appliedFingerprints.contains(fingerprint)) {
      // A replay with a fresh id must not create a second visible element, but
      // it still advances the stream position so later sequences stay live.
      final builder = _DocumentBuilder(this);
      builder.warn('ignored semantic duplicate event ${event.eventId}');
      return builder.commit(event);
    }
    if (sessionId.isNotEmpty &&
        event.sessionId.isNotEmpty &&
        event.sessionId != sessionId) {
      return _withWarning(
        'ignored event ${event.eventId} for foreign session '
        '${event.sessionId}',
      );
    }

    final builder = _DocumentBuilder(this);
    switch (event.kind) {
      case BoardEventType.writeText:
      case BoardEventType.writeHeading:
      case BoardEventType.writeDefinition:
      case BoardEventType.writeBulletList:
      case BoardEventType.writeTable:
      case BoardEventType.writeEquation:
      case BoardEventType.drawLine:
      case BoardEventType.drawShape:
      case BoardEventType.drawPath:
      case BoardEventType.drawArrow:
      case BoardEventType.drawDiagram:
      case BoardEventType.drawPlan:
      case BoardEventType.svgIllustration:
        _applyCreate(builder, event);
        break;
      case BoardEventType.extendDrawPlan:
        _applyExtendDrawPlan(builder, event);
        break;
      case BoardEventType.createCoordinateSystem:
        _applyCreate(builder, event);
        break;
      case BoardEventType.updateText:
        _applyUpdateText(builder, event);
        break;
      case BoardEventType.updateEquation:
        _applyUpdateEquation(builder, event);
        break;
      case BoardEventType.plotFunction:
      case BoardEventType.plotPoints:
        _applyPlot(builder, event);
        break;
      case BoardEventType.addGraphLabel:
        _applyCreate(builder, event);
        break;
      case BoardEventType.highlight:
        _applyHighlight(builder, event);
        break;
      case BoardEventType.highlightEquation:
        _applyHighlightEquation(builder, event);
        break;
      case BoardEventType.erase:
        _applyErase(builder, event);
        break;
      case BoardEventType.eraseElement:
        _applyEraseElement(builder, event);
        break;
      case BoardEventType.clear:
        _applyClear(builder, event);
      case BoardEventType.studentClear:
        _applyStudentClear(builder, event);
        break;
      case BoardEventType.moveElement:
        _applyMove(builder, event);
        break;
      case BoardEventType.setVisibility:
        _applySetVisibility(builder, event);
        break;
      case BoardEventType.reorderElement:
        _applyReorder(builder, event);
        break;
      case BoardEventType.viewportFocus:
        // Viewport focus is a rendering concern, not document content.
        break;
      case BoardEventType.unknown:
        builder.warn('ignored unknown event type "${event.type}"');
        break;
    }
    return builder.commit(event);
  }

  /// Applies events in the given order (they are sorted by sequence first so a
  /// shuffled backfill still converges). Stale/duplicate events are ignored.
  BoardDocument applyAll(Iterable<BoardEvent> events) {
    final sorted = events.toList(growable: false)
      ..sort((a, b) => a.sequence.compareTo(b.sequence));
    var document = this;
    for (final event in sorted) {
      document = document.apply(event);
    }
    return document;
  }

  /// Replays [events] on top of this document (snapshot@revision + events).
  BoardDocument replay(Iterable<BoardEvent> events) => applyAll(events);

  /// Rebuilds a document from scratch by replaying [events] (snapshot restore
  /// or full transcript replay).
  BoardDocument restore(Iterable<BoardEvent> events) {
    final list = events.toList(growable: false)
      ..sort((a, b) => a.sequence.compareTo(b.sequence));
    final session = sessionId.isNotEmpty
        ? sessionId
        : (list.isEmpty ? '' : list.first.sessionId);
    return BoardDocument.empty(sessionId: session).applyAll(list);
  }

  /// Highest legacy page index, kept only so old snapshots round-trip.
  int get _legacyMaxPage {
    var max = activePage;
    for (final index in _pageIds.keys) {
      if (index > max) max = index;
    }
    for (final element in _elements.values) {
      if (element.pageIndex > max) max = element.pageIndex;
    }
    return max;
  }

  Map<String, dynamic> toJson() {
    // Page metadata is legacy replay state: emit it only when the document
    // actually carries historical workspaces, so world documents stay clean.
    final hasLegacyPages = activePage > 0 ||
        _pageIds.length > 1 ||
        _worldOrigins.length > 1 ||
        _elements.values.any((element) => element.pageIndex > 0);
    return <String, dynamic>{
      'session_id': sessionId,
      'revision': revision,
      'last_sequence': lastSequence,
      'elements': _elements.values.map((element) => element.toJson()).toList(),
      if (hasLegacyPages) 'active_page': activePage,
      if (hasLegacyPages)
        'pages': <Map<String, dynamic>>[
          for (var i = 0; i <= _legacyMaxPage; i++)
            <String, dynamic>{
              'page_index': i,
              'page_id': pageIdFor(i),
              if (_worldOrigins.containsKey(i)) 'world_origin_x': _worldOrigins[i],
            },
        ],
      if (hasLegacyPages)
        'world': <String, dynamic>{
          'origins': <String, double>{
            for (final entry in _worldOrigins.entries)
              entry.key.toString(): entry.value,
          },
          'extent': worldExtent,
        },
      if (_appliedEventIds.isNotEmpty)
        'applied_event_ids': _appliedEventIds.toList(growable: false),
      if (_appliedFingerprints.isNotEmpty)
        'applied_fingerprints': _appliedFingerprints.toList(growable: false),
      if (createdAt != null)
        'created_at': createdAt!.toUtc().toIso8601String(),
      if (updatedAt != null)
        'updated_at': updatedAt!.toUtc().toIso8601String(),
    };
  }

  BoardDocument withSession(String newSessionId) => BoardDocument(
        sessionId: newSessionId,
        revision: revision,
        lastSequence: lastSequence,
        elements: _elements,
        appliedEventIds: _appliedEventIds,
        appliedFingerprints: _appliedFingerprints,
        createdAt: createdAt,
        updatedAt: updatedAt,
        activePage: activePage,
        pageIds: _pageIds,
        worldOrigins: _worldOrigins,
        warnings: _warnings,
      );

  BoardDocument _withWarning(String message) => BoardDocument(
        sessionId: sessionId,
        revision: revision,
        lastSequence: lastSequence,
        elements: _elements,
        appliedEventIds: _appliedEventIds,
        appliedFingerprints: _appliedFingerprints,
        createdAt: createdAt,
        updatedAt: updatedAt,
        activePage: activePage,
        pageIds: _pageIds,
        worldOrigins: _worldOrigins,
        warnings: _appendWarning(_warnings, message),
      );

  static List<String> _appendWarning(List<String> current, String warning) {
    final next = <String>[...current, warning];
    if (next.length > 12) next.removeRange(0, next.length - 12);
    return next;
  }

  // ---------------------------------------------------------------------------
  // Reducer operations
  // ---------------------------------------------------------------------------

  static void _applyCreate(_DocumentBuilder builder, BoardEvent event) {
    final id = event.elementId;
    if (id == null || id.trim().isEmpty) {
      builder.warn('${event.type} requires element_id');
      return;
    }
    final created = BoardElement.fromEvent(event, sequence: event.sequence);
    final existing = builder.elements[id];
    if (existing != null) {
      if (!existing.isVisible) {
        builder.warn(
          'ignored ${event.type} for erased element $id',
        );
        return;
      }
      final payload = Map<String, dynamic>.unmodifiable(event.payload);
      builder.elements[id] = existing.copyWith(
        type: event.type,
        level: event.layer == 0 ? existing.level : event.layer,
        payload: payload,
        position: event.position ?? existing.position,
        size: event.size ?? existing.size,
        style: event.style ?? existing.style,
        color: event.color ?? existing.color,
        updatedSequence: event.sequence,
      );
      return;
    }
    if (created == null) {
      builder.warn(
        'ignored ${event.type}: invalid payload for element $id',
      );
      return;
    }
    var element = created;
    if (event.kind == BoardEventType.createCoordinateSystem) {
      element = element.copyWith(
        size: event.size ?? const BoardSize(0.5, 0.5),
      );
    } else if (event.kind == BoardEventType.drawShape && element.size == null) {
      element = element.copyWith(size: const BoardSize(0.2, 0.14));
    } else if (event.kind == BoardEventType.drawPlan) {
      final parsed = event.payloadParsed;
      final plan = parsed is DrawPlanPayload
          ? parsed.plan
          : DrawingPlan.tryParse(event.payload);
      if (plan != null) {
        final bounds = plan.elementBounds;
        BoardRect? union;
        for (final b in bounds) {
          union = union == null ? b : union.union(b);
        }
        // Backend placement is authoritative. Only derive a box from plan-local
        // geometry for legacy events that did not declare position/size.
        element = element.copyWith(
          position: event.position ??
              (union == null ? element.position : BoardPoint(union.x, union.y)),
          size: event.size ??
              (union == null ? element.size : BoardSize(union.w, union.h)),
          animation: <String, dynamic>{
            ...element.animation,
            'duration_ms': plan.totalDurationMs,
          },
        );
      }
    }
    // Page assignment: explicit payload stamp wins, otherwise the page
    // active at this event's sequence (mirrors the backend reducer).
    final explicitPage = asDouble(event.payload['page_index'])?.round();
    element = element.copyWith(
      pageIndex: (explicitPage ?? builder.activePage).clamp(0, 100000),
    );
    builder.pageIds.putIfAbsent(
      element.pageIndex,
      () => 'page_${element.pageIndex}',
    );
    builder.elements[id] = element;
  }

  static void _applyExtendDrawPlan(_DocumentBuilder builder, BoardEvent event) {
    final id = event.elementId;
    if (id == null || id.trim().isEmpty) {
      builder.warn('extend_draw_plan requires element_id');
      return;
    }
    final existing = builder.elements[id];
    if (existing == null) {
      builder.warn('extend_draw_plan: unknown draw_plan target ${id ?? '-'}');
      return;
    }
    if (existing.type != BoardEventType.drawPlan.wireName) {
      builder.warn(
        'extend_draw_plan target $id is not a draw_plan element '
        '(is ${existing.type})',
      );
      return;
    }
    if (!existing.isVisible) {
      builder.warn('extend_draw_plan: target $id is erased');
      return;
    }
    final payload = event.payloadParsed;
    if (payload is! ExtendDrawPlanPayload || !payload.isValid) {
      builder.warn('extend_draw_plan: malformed payload for $id');
      return;
    }
    final merged = Map<String, dynamic>.of(existing.payload);
    final existingElements = merged['elements'];
    final incomingElements = payload.elements;
    if (incomingElements.isNotEmpty) {
      final seenIds = <String>{};
      if (existingElements is List) {
        for (final e in existingElements) {
          if (e is Map) {
            final idValue = e['id'];
            if (idValue != null) seenIds.add(idValue.toString());
          }
        }
      }
      final appended = <Map<String, dynamic>>[];
      if (existingElements is List)
        appended.addAll(List<Map<String, dynamic>>.from(existingElements));
      for (final element in incomingElements) {
        final elementIdValue = element['id'];
        if (elementIdValue == null) continue;
        final sid = elementIdValue.toString();
        if (seenIds.contains(sid)) continue;
        seenIds.add(sid);
        appended.add(element);
      }
      merged['elements'] = appended;
    }
    if (payload.stages.isNotEmpty) {
      final existingStages = merged['stages'];
      final stageByNum = <int, Map<String, dynamic>>{};
      if (existingStages is List) {
        for (final stage in existingStages) {
          if (stage is Map && stage['stage'] is num) {
            stageByNum[stage['stage'] as int] =
                Map<String, dynamic>.from(stage);
          }
        }
      }
      for (final stage in payload.stages) {
        final stageNumRaw = stage['stage'];
        if (stageNumRaw == null || stageNumRaw is! num) continue;
        final stageNum = stageNumRaw.toInt();
        final mergedStage = <String, dynamic>{};
        if (stageByNum.containsKey(stageNum))
          mergedStage.addAll(stageByNum[stageNum]!);
        mergedStage.addAll(stage);
        final oldIds = stageByNum[stageNum]?['element_ids'] as List<dynamic>?;
        final newIds = stage['element_ids'] as List<dynamic>?;
        final ids = <String>[];
        for (final src in <List<dynamic>?>[oldIds, newIds]) {
          if (src != null) {
            for (final item in src) {
              final sid = item.toString();
              if (!ids.contains(sid)) ids.add(sid);
            }
          }
        }
        if (ids.isNotEmpty) mergedStage['element_ids'] = ids;
        stageByNum[stageNum] = mergedStage;
      }
      final ordered = <Map<String, dynamic>>[];
      for (final num in stageByNum.keys.toList()..sort()) {
        ordered.add(stageByNum[num]!);
      }
      merged['stages'] = ordered;
    }
    if (payload.triggers.isNotEmpty) {
      final existingTriggers = merged['triggers'];
      final seen = <String>{};
      if (existingTriggers is List) {
        for (final t in existingTriggers) {
          if (t is Map) {
            seen.add(
                '${t['phrase'] ?? ''}|${t['target'] ?? ''}|${t['action'] ?? ''}');
          }
        }
      }
      final appended = <Map<String, dynamic>>[];
      if (existingTriggers is List)
        appended.addAll(List<Map<String, dynamic>>.from(existingTriggers));
      for (final trigger in payload.triggers) {
        final key =
            '${trigger['phrase'] ?? ''}|${trigger['target'] ?? ''}|${trigger['action'] ?? ''}';
        if (seen.contains(key)) continue;
        seen.add(key);
        appended.add(trigger);
      }
      merged['triggers'] = appended;
    }
    if (payload.batchId != null) {
      final batchMeta = <Map<String, dynamic>>[];
      final existingBatches = merged['batches'];
      if (existingBatches is List)
        batchMeta.addAll(List<Map<String, dynamic>>.from(existingBatches));
      if (!batchMeta.any((b) => b['batch_id'] == payload.batchId)) {
        batchMeta.add(<String, dynamic>{
          'batch_id': payload.batchId,
          'batch_index': payload.batchIndex,
          'element_count': payload.elements.length,
          'sequence': event.sequence,
        });
        merged['batches'] = batchMeta;
      }
    }
    if (payload.complete) merged['complete'] = true;
    merged['last_extended_sequence'] = event.sequence;
    builder.elements[id] = existing.copyWith(
      payload: Map<String, dynamic>.unmodifiable(merged),
      updatedSequence: event.sequence,
    );
  }

  static void _applyUpdateText(_DocumentBuilder builder, BoardEvent event) {
    final id = event.elementId;
    final existing = id == null ? null : builder.elements[id];
    if (existing == null) {
      builder.warn('update_text: unknown target ${id ?? '-'}');
      return;
    }
    if (!existing.isVisible) {
      builder.warn('update_text: target $id is erased');
      return;
    }
    if (!existing.kind.isTextual &&
        existing.kind != BoardEventType.writeHeading &&
        existing.kind != BoardEventType.writeDefinition &&
        existing.kind != BoardEventType.writeBulletList &&
        existing.kind != BoardEventType.writeTable) {
      builder.warn('update_text: target $id is not a text element');
      return;
    }
    final merged = Map<String, dynamic>.of(existing.payload);
    for (final key in const <String>[
      'text',
      'style',
      'color',
      'position',
      'size',
      'align',
      'font_scale',
      'max_width',
      'caption',
      'table',
      'columns',
      'rows',
      'header',
      'row_count',
      'column_count',
    ]) {
      if (event.payload.containsKey(key)) merged[key] = event.payload[key];
    }
    final newPosition =
        BoardPoint.tryParse(merged['position']) ?? existing.position;
    builder.elements[id!] = existing.copyWith(
      payload: Map<String, dynamic>.unmodifiable(merged),
      position: newPosition,
      style: event.payload.containsKey('style')
          ? (event.payload['style']?.toString() ?? existing.style)
          : existing.style,
      color: event.payload.containsKey('color')
          ? (event.payload['color']?.toString() ?? existing.color)
          : existing.color,
      size: BoardSize.tryParse(merged['size']) ?? existing.size,
      updatedSequence: event.sequence,
    );
  }

  static void _applySetVisibility(
    _DocumentBuilder builder,
    BoardEvent event,
  ) {
    final id = event.elementId;
    final existing = id == null ? null : builder.elements[id];
    if (existing == null) {
      builder.warn('set_visibility: unknown target ${id ?? '-'}');
      return;
    }
    final visible = event.payload['visible'] != false;
    final merged = Map<String, dynamic>.of(existing.payload)
      ..['visible'] = visible;
    builder.elements[id!] = existing.copyWith(
      payload: Map<String, dynamic>.unmodifiable(merged),
      visibility: visible ? 'visible' : 'hidden',
      updatedSequence: event.sequence,
    );
  }

  static void _applyReorder(
    _DocumentBuilder builder,
    BoardEvent event,
  ) {
    final id = event.elementId;
    final existing = id == null ? null : builder.elements[id];
    if (existing == null) {
      builder.warn('reorder_element: unknown target ${id ?? '-'}');
      return;
    }
    final raw = asDouble(event.payload['z_index'])?.round() ?? 0;
    final zIndex = raw.clamp(-100, 10000);
    final merged = Map<String, dynamic>.of(existing.payload)
      ..['z_index'] = zIndex;
    builder.elements[id!] = existing.copyWith(
      payload: Map<String, dynamic>.unmodifiable(merged),
      zIndex: zIndex,
      updatedSequence: event.sequence,
    );
  }

  static void _applyUpdateEquation(
    _DocumentBuilder builder,
    BoardEvent event,
  ) {
    final id = event.elementId;
    final existing = id == null ? null : builder.elements[id];
    if (existing == null) {
      builder.warn('update_equation: unknown target ${id ?? '-'}');
      return;
    }
    if (!existing.isVisible) {
      builder.warn('update_equation: target $id is erased');
      return;
    }
    final merged = Map<String, dynamic>.of(existing.payload);
    for (final key in const <String>[
      'latex',
      'color',
      'font_scale',
      'caption',
    ]) {
      if (event.payload.containsKey(key)) merged[key] = event.payload[key];
    }
    builder.elements[id!] = existing.copyWith(
      payload: Map<String, dynamic>.unmodifiable(merged),
      color: event.payload.containsKey('color')
          ? event.payload['color']?.toString()
          : existing.color,
      updatedSequence: event.sequence,
    );
  }

  static void _applyPlot(_DocumentBuilder builder, BoardEvent event) {
    final id = event.elementId;
    if (id == null || id.trim().isEmpty) {
      builder.warn('${event.type} requires element_id');
      return;
    }
    final coordinateSystemId = event.coordinateSystemId;
    final cs = coordinateSystemId == null
        ? null
        : builder.elements[coordinateSystemId];
    if (cs == null || !cs.isVisible || !cs.isCoordinateSystem) {
      builder.warn(
        '${event.type}: unknown coordinate system '
        '${coordinateSystemId ?? '-'}',
      );
      return;
    }
    final csPosition = cs.position ?? BoardPoint.zero;
    final csSize = cs.size ?? const BoardSize(0.5, 0.5);
    final existing = builder.elements[id];
    if (existing != null && !existing.isVisible) {
      builder.warn('${event.type}: element $id is erased');
      return;
    }
    final payload = Map<String, dynamic>.unmodifiable(event.payload);
    if (existing != null) {
      builder.elements[id] = existing.copyWith(
        payload: payload,
        position: csPosition,
        size: csSize,
        color: event.color ?? existing.color,
        style: event.style ?? existing.style,
        updatedSequence: event.sequence,
      );
      return;
    }
    builder.elements[id] = BoardElement(
      elementId: id,
      type: event.type,
      level: event.layer,
      payload: payload,
      position: csPosition,
      size: csSize,
      style: event.style,
      color: event.color,
      pageIndex:
          (asDouble(event.payload['page_index'])?.round() ?? builder.activePage)
              .clamp(0, 100000),
      createdSequence: event.sequence,
    );
    if (!event.payloadParsed.isValid) {
      final warnings = event.payloadParsed.warnings;
      if (warnings.isNotEmpty) builder.warn(warnings.first);
    }
  }

  static void _applyHighlight(_DocumentBuilder builder, BoardEvent event) {
    final payload = event.payloadParsed;
    final targets =
        payload is HighlightPayload ? payload.targetIds : <String>[];
    if (targets.isEmpty) {
      builder.warn('highlight: target_ids is empty');
      return;
    }
    final annotationPayload = Map<String, dynamic>.of(event.payload);
    annotationPayload['target_ids'] = targets;
    final style =
        (annotationPayload['style'] ?? event.style ?? 'box').toString();
    if (style == 'reveal') {
      // A cue-gated draw_plan stage is not an annotation: its targets are plan
      // element ids and may not have been painted yet. Keep the event so the
      // renderer can start that stage's timed reveal.
      final revealId = event.elementId ??
          _stableAnnotationId('rv', targets, 'reveal', event.color);
      final rawDuration = asDouble(annotationPayload['duration_ms']);
      builder.elements[revealId] = BoardElement(
        elementId: revealId,
        type: event.type,
        level: 6,
        payload: Map<String, dynamic>.unmodifiable(annotationPayload),
        style: 'reveal',
        color: event.color,
        pageIndex: builder.activePage,
        createdSequence: event.sequence,
        animation: rawDuration == null
            ? const <String, dynamic>{}
            : <String, dynamic>{'duration_ms': rawDuration.round()},
      );
      return;
    }
    final bounds = builder.document.boundsOf(targets);
    final id = event.elementId ??
        _stableAnnotationId(
          'hl',
          targets,
          event.style ?? 'box',
          event.color,
        );
    if (bounds == null) {
      builder.warn('highlight: no live targets among ${targets.join(',')}');
      return;
    }
    builder.elements[id] = BoardElement(
      elementId: id,
      type: event.type,
      level: 6,
      payload: Map<String, dynamic>.unmodifiable(annotationPayload),
      position: BoardPoint(bounds.x, bounds.y),
      size: BoardSize(bounds.w, bounds.h),
      style: event.style,
      color: event.color,
      pageIndex: builder.activePage,
      createdSequence: event.sequence,
    );
  }

  static void _applyHighlightEquation(
    _DocumentBuilder builder,
    BoardEvent event,
  ) {
    final target = event.elementId;
    final existing = target == null ? null : builder.elements[target];
    if (existing == null) {
      builder.warn('highlight_equation: unknown target ${target ?? '-'}');
      return;
    }
    if (!existing.isVisible) {
      builder.warn('highlight_equation: target $target is erased');
      return;
    }
    if (!existing.isEquation) {
      builder.warn('highlight_equation: target $target is not an equation');
      return;
    }
    final bounds = builder.document.boundsOf(<String>[target!]);
    if (bounds == null) {
      builder.warn('highlight_equation: no bounds for $target');
      return;
    }
    final payload = event.payloadParsed;
    final style =
        payload is HighlightEquationPayload ? (payload.style ?? 'box') : 'box';
    final id = _stableAnnotationId(
      'hle',
      <String>[target],
      style,
      event.color,
    );
    builder.elements[id] = BoardElement(
      elementId: id,
      type: BoardEventType.highlight.wireName,
      level: 6,
      payload: Map<String, dynamic>.unmodifiable(<String, dynamic>{
        'target_ids': <String>[target],
        'style': style,
        if (event.color != null) 'color': event.color,
        'source_event_id': event.eventId,
      }),
      position: BoardPoint(bounds.x, bounds.y),
      size: BoardSize(bounds.w, bounds.h),
      style: style,
      color: event.color,
      pageIndex: builder.activePage,
      createdSequence: event.sequence,
    );
  }

  static void _applyErase(_DocumentBuilder builder, BoardEvent event) {
    final payload = event.payloadParsed;
    if (payload is! ErasePayload) {
      builder.warn('erase: malformed payload');
      return;
    }
    if (payload.scope == 'region') {
      final region = payload.region;
      if (region == null) {
        builder.warn('erase: region required for scope=region');
        return;
      }
      var removed = 0;
      for (final element in builder.elements.values.toList(growable: false)) {
        if (!element.isVisible) continue;
        final bounds = builder.document.boundsOf(<String>[element.elementId]);
        if (bounds == null || !bounds.intersects(region)) continue;
        builder.elements[element.elementId] = element.copyWith(
          removedAtSequence: event.sequence,
        );
        removed++;
      }
      if (removed == 0) builder.warn('erase: region hit no elements');
      return;
    }
    builder.removeAll(event.sequence);
  }

  static void _applyEraseElement(_DocumentBuilder builder, BoardEvent event) {
    final id = event.elementId;
    final existing = id == null ? null : builder.elements[id];
    if (existing == null) {
      builder.warn('erase_element: unknown target ${id ?? '-'}');
      return;
    }
    if (!existing.isVisible) return;
    builder.elements[id!] = existing.copyWith(
      removedAtSequence: event.sequence,
    );
  }

  static void _applyStudentClear(_DocumentBuilder builder, BoardEvent event) {
    // Only student-owned annotations disappear; teacher content is untouched.
    for (final entry in builder.elements.entries.toList(growable: false)) {
      final element = entry.value;
      if (!element.isVisible || !element.isStudentOwned) continue;
      builder.elements[entry.key] = element.copyWith(
        removedAtSequence: event.sequence,
      );
    }
  }

  static void _applyClear(_DocumentBuilder builder, BoardEvent event) {
    if (event.payload['page_transition'] == true) {
      // Workspace allocation: keep every previous workspace intact and move
      // the writing cursor to the next one. This is append-only history, not
      // a page switch; the continuous world renders all of it side by side.
      final toPage = (asDouble(event.payload['to_page'])?.round() ??
              builder.activePage + 1)
          .clamp(builder.activePage, 100000);
      builder.activePage = toPage;
      final pageId = event.payload['page_id']?.toString();
      if (pageId != null && pageId.isNotEmpty) {
        builder.pageIds[toPage] = pageId;
      } else {
        builder.pageIds.putIfAbsent(toPage, () => 'page_$toPage');
      }
      final worldOrigin = asDouble(event.payload['world_origin_x']);
      if (worldOrigin != null && worldOrigin.isFinite) {
        builder.worldOrigins[toPage] = worldOrigin;
      }
      return;
    }
    builder.removeAll(event.sequence);
  }

  static void _applyMove(_DocumentBuilder builder, BoardEvent event) {
    final id = event.elementId;
    final existing = id == null ? null : builder.elements[id];
    if (existing == null) {
      builder.warn('move_element: unknown target ${id ?? '-'}');
      return;
    }
    if (!existing.isVisible) {
      builder.warn('move_element: target $id is erased');
      return;
    }
    final payload = event.payloadParsed;
    if (payload is! MoveElementPayload || !payload.isValid) {
      builder.warn('move_element: requires position or delta');
      return;
    }
    final current = existing.position ?? BoardPoint.zero;
    final newPosition =
        payload.position ?? current + (payload.delta ?? BoardPoint.zero);
    final merged = Map<String, dynamic>.of(existing.payload);
    merged['position'] = newPosition.toJson();
    builder.elements[id!] = existing.copyWith(
      payload: Map<String, dynamic>.unmodifiable(merged),
      position: newPosition,
      updatedSequence: event.sequence,
    );
  }
}

/// Mutable scratch space for one reducer step. Copies the element map lazily so
/// no-op events do not allocate a new map.
class _DocumentBuilder {
  _DocumentBuilder(this.document)
      : activePage = document.activePage,
        pageIds = Map<int, String>.of(document._pageIds),
        worldOrigins = Map<int, double>.of(document._worldOrigins);

  final BoardDocument document;
  int activePage;
  final Map<int, String> pageIds;
  final Map<int, double> worldOrigins;
  Map<String, BoardElement>? _elements;
  final List<String> _warnings = <String>[];

  Map<String, BoardElement> get elements =>
      _elements ??= LinkedHashMap<String, BoardElement>.of(document.elements);

  void warn(String message) {
    _warnings.add(message);
  }

  void removeAll(int sequence) {
    // Legacy clear/erase-all acts on the page being displayed; history
    // pages are never destroyed by it.
    var any = false;
    for (final entry in elements.entries.toList(growable: false)) {
      if (!entry.value.isVisible || entry.value.pageIndex != activePage)
        continue;
      elements[entry.key] = entry.value.copyWith(removedAtSequence: sequence);
      any = true;
    }
    if (!any) {
      _warnings.add('clear/erase hit an empty board');
    }
  }

  BoardDocument commit(BoardEvent event) {
    var warnings = document.warnings;
    final localWarnings = <String>[..._warnings];

    // Validate the positions supplied by the authoritative backend layout
    // manager. We never move an element here: a genuine overlap is reported as
    // a warning while group/parent/annotation overlaps are accepted silently.
    final touched = <String>{
      if (event.elementId != null) event.elementId!,
    };
    for (final element in elements.values) {
      if (element.createdSequence == event.sequence ||
          element.updatedSequence == event.sequence ||
          element.removedAtSequence == event.sequence) {
        touched.add(element.elementId);
      }
    }
    final overlaps =
        BoardCollisionDetector.unrelated(elements.values, focusIds: touched);
    for (final overlap in overlaps.take(3)) {
      localWarnings.add(
        'layout overlap: ${overlap.first.elementId} intersects '
        '${overlap.second.elementId} (${overlap.reason})',
      );
    }

    for (final warning in <String>[...event.warnings, ...localWarnings]) {
      warnings = BoardDocument._appendWarning(warnings, warning);
    }
    final applied = Set<String>.of(document.appliedEventIds)
      ..add(event.eventId);
    if (applied.length > 2048) {
      applied.removeAll(applied.take(applied.length - 2048).toList());
    }
    final fingerprints = Set<String>.of(document.appliedFingerprints)
      ..add(
        boardEventFingerprint(
          event.kind.wireName,
          event.elementId,
          event.payload,
        ),
      );
    if (fingerprints.length > 2048) {
      fingerprints
          .removeAll(fingerprints.take(fingerprints.length - 2048).toList());
    }
    final newRevision = event.boardRevision > document.revision
        ? event.boardRevision
        : document.revision;
    final revision =
        newRevision < event.sequence ? event.sequence : newRevision;
    return BoardDocument(
      sessionId:
          document.sessionId.isNotEmpty ? document.sessionId : event.sessionId,
      revision: revision,
      lastSequence: event.sequence,
      elements: _elements,
      appliedEventIds: applied,
      appliedFingerprints: fingerprints,
      createdAt: document.createdAt ?? event.createdAt,
      updatedAt: event.createdAt,
      activePage: activePage,
      pageIds: pageIds,
      worldOrigins: worldOrigins,
      warnings: warnings,
    );
  }
}

/// Small helper used by BoardDocument.fromJson date parsing.
DateTime? _parseDate(Object? value) {
  if (value == null) return null;
  return DateTime.tryParse(value.toString())?.toUtc();
}
