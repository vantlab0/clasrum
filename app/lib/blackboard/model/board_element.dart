import 'board_event.dart';
import 'board_geometry.dart';
import 'board_table.dart';
import 'board_text_segments.dart';

/// Immutable board element DTO (CONTRACTS §5).
///
/// `payload` is the original per-type payload (CONTRACTS §3). `level` is
/// derived from the type (CONTRACTS §2) but validated on the way in. Deletion is
/// soft: [removedAtSequence] is set instead of dropping the record, so replay is
/// stable.
class BoardElement {
  const BoardElement({
    required this.elementId,
    required this.type,
    required this.level,
    required this.payload,
    this.position,
    this.size,
    this.style,
    this.color,
    this.groupId,
    this.parentId,
    this.pageIndex = 0,
    required this.createdSequence,
    this.updatedSequence,
    this.removedAtSequence,
    this.visibility = 'visible',
    this.zIndex = 0,
    this.animation = const <String, dynamic>{},
  });

  /// Tolerant parse of a §5 `BoardElement`. Never throws; unknown types map to
  /// level 6 with a warning through [BoardElement.fromEvent] callers.
  factory BoardElement.fromJson(Map<String, dynamic> json) {
    final rawPayload = _map(json['payload']) ?? <String, dynamic>{};
    final type = _str(json['type']) ?? '';
    final kind = BoardEventType.fromWire(type);
    final rawLevel = asDouble(json['level'])?.round() ?? kind.layer;
    final position = BoardPoint.tryParse(json['position']);
    final size = BoardSize.tryParse(json['size']);
    return BoardElement(
      elementId: _str(json['element_id']) ?? '',
      type: type,
      level: rawLevel.clamp(1, 6),
      payload: Map<String, dynamic>.unmodifiable(rawPayload),
      position: position,
      size: size,
      style: _str(json['style']),
      color: _str(json['color']),
      groupId: _str(json['group_id'] ??
          json['groupId'] ??
          rawPayload['group_id'] ??
          rawPayload['groupId']),
      parentId: _str(json['parent_id'] ??
          json['parentId'] ??
          rawPayload['parent_id'] ??
          rawPayload['parentId']),
      pageIndex:
          (asDouble(json['page_index'] ?? rawPayload['page_index'])?.round() ??
                  0)
              .clamp(0, 100000),
      createdSequence: asDouble(json['created_sequence'])?.round() ?? 0,
      updatedSequence: asDouble(json['updated_sequence'])?.round(),
      removedAtSequence: asDouble(json['removed_at_sequence'])?.round(),
      visibility: _str(json['visibility'] ?? rawPayload['visibility']) ?? 'visible',
      zIndex: asDouble(json['z_index'] ?? rawPayload['z_index'])?.round() ?? 0,
      animation: Map<String, dynamic>.unmodifiable(
        _map(json['animation']) ?? const <String, dynamic>{},
      ),
    );
  }

  final String elementId;
  final String type;
  final int level;
  final Map<String, dynamic> payload;
  final BoardPoint? position;
  final BoardSize? size;
  final String? style;
  final String? color;

  /// Optional layout relationship from the authoritative backend layout engine.
  /// Same-group and parent/child overlaps are intentional; unrelated overlaps
  /// are validation failures, never silently accepted.
  final String? groupId;
  final String? parentId;

  /// 0-based index of the board page this element was written on. Elements
  /// from before page tracking default to page 0.
  final int pageIndex;

  final int createdSequence;
  final int? updatedSequence;
  final int? removedAtSequence;

  /// AI/system visibility (`visible` | `hidden`). Hidden objects stay in the
  /// document for replay but are not painted or hit-tested.
  final String visibility;

  /// Paint-order rank within the element's layer (higher paints later).
  final int zIndex;

  bool get isHidden => visibility == 'hidden';

  /// Student-authored annotation (the backend stamps this; it is not visual).
  bool get isStudentOwned => payload['owner'] == 'student';

  String? get authorId {
    final raw = payload['author_id'] ?? payload['authorId'];
    if (raw == null) return null;
    final v = raw.toString().trim();
    return v.isEmpty ? null : v;
  }

  String? get authorDisplayName {
    final raw = payload['author_display_name'] ?? payload['authorDisplayName'] ?? payload['author_name'];
    if (raw == null) return null;
    final v = raw.toString().trim();
    return v.isEmpty ? null : v;
  }

  String? get roomId {
    final raw = payload['room_id'] ?? payload['roomId'];
    if (raw == null) return null;
    final v = raw.toString().trim();
    return v.isEmpty ? null : v;
  }

  /// Optional animation metadata from the backend (e.g. `duration_ms`).
  final Map<String, dynamic> animation;

  BoardEventType get kind => BoardEventType.fromWire(type);

  /// Structured segments of this element's written text (inline/display
  /// math, bold, highlight, plain). Empty for non-textual elements.
  List<BoardTextSegment> get textSegments {
    final raw = payload['text'];
    if (raw is String && raw.isNotEmpty) return parseBoardTextSegments(raw);
    final items = payload['items'];
    if (items is List && items.isNotEmpty) {
      final joined = items.map((item) => '• $item').join('\n');
      return parseBoardTextSegments(joined);
    }
    return const <BoardTextSegment>[];
  }

  /// True when the widget overlay (not the canvas) must paint this element:
  /// whole-element LaTeX, or prose containing inline math/emphasis markup.
  bool get hasRichText =>
      textSegments.any((s) => s.kind != BoardSegmentKind.text);

  bool get isVisible => removedAtSequence == null;

  /// True when this element already carries continuous-world coordinates.
  /// Legacy page-local elements are projected by the document on display.
  bool get isWorldSpace =>
      payload['coordinate_space'] == 'world' ||
      payload['world_space'] == true ||
      payload['world_position'] is Map ||
      (payload['world_x'] != null && payload['world_y'] != null);

  bool get isTextual => kind.isTextual;

  bool get isTable => kind == BoardEventType.writeTable;

  /// Structured table content parsed from the `write_table` payload.
  BoardTableData? get table => isTable ? BoardTableData.fromPayload(payload) : null;

  bool get isEquation =>
      type == BoardEventType.writeEquation.wireName ||
      type == BoardEventType.updateEquation.wireName;

  /// True for anything that must be rendered by the LaTeX engine: equation
  /// events, direct `write_text` with `style: "equation"`, and forward-compatible
  /// `math` payloads carrying a `latex` field.
  bool get isLatex {
    if (isEquation) return true;
    final styleName = _str(payload['style'])?.toLowerCase();
    if (styleName == 'equation') return true;
    if (styleName == 'math' &&
        _str(payload['latex'])?.trim().isNotEmpty == true) {
      return true;
    }
    return false;
  }

  String? get latex => _str(payload['latex']);

  bool get isDrawing => level == 4;

  bool get isGraph => level == 5;

  bool get isAnnotation =>
      type == BoardEventType.highlight.wireName ||
      type == BoardEventType.highlightEquation.wireName;

  bool get isCoordinateSystem =>
      type == BoardEventType.createCoordinateSystem.wireName;

  bool get isPlotFunction => type == BoardEventType.plotFunction.wireName;

  bool get isPlotPoints => type == BoardEventType.plotPoints.wireName;

  bool get isGraphLabel => type == BoardEventType.addGraphLabel.wireName;

  /// Normalized bounds from the declared position/size when both are present.
  /// Callers that need a reliable box for annotations should use
  /// `BoardDocument.boundsOf` or the renderer's measured bounds registry.
  BoardRect? get declaredBounds {
    final pos = position;
    final sz = size;
    if (pos == null) return null;
    if (sz == null) return null;
    return BoardRect.fromPositionSize(pos, sz);
  }

  /// Requested reveal duration from backend animation metadata, if any.
  int? get requestedDurationMs {
    final direct = asDouble(animation['duration_ms']);
    if (direct != null && direct > 0) return direct.round().clamp(80, 10000);
    final seconds = asDouble(animation['duration_s']);
    if (seconds != null && seconds > 0) {
      return (seconds * 1000).round().clamp(80, 10000);
    }
    return null;
  }

  BoardElement copyWith({
    String? elementId,
    String? type,
    int? level,
    Map<String, dynamic>? payload,
    BoardPoint? position,
    bool clearPosition = false,
    BoardSize? size,
    bool clearSize = false,
    String? style,
    bool clearStyle = false,
    String? color,
    bool clearColor = false,
    String? groupId,
    bool clearGroupId = false,
    String? parentId,
    bool clearParentId = false,
    int? pageIndex,
    int? createdSequence,
    int? updatedSequence,
    bool clearUpdatedSequence = false,
    int? removedAtSequence,
    bool clearRemovedAtSequence = false,
    String? visibility,
    int? zIndex,
    Map<String, dynamic>? animation,
  }) {
    return BoardElement(
      elementId: elementId ?? this.elementId,
      type: type ?? this.type,
      level: level ?? this.level,
      payload: payload ?? this.payload,
      position: clearPosition ? null : (position ?? this.position),
      size: clearSize ? null : (size ?? this.size),
      style: clearStyle ? null : (style ?? this.style),
      color: clearColor ? null : (color ?? this.color),
      groupId: clearGroupId ? null : (groupId ?? this.groupId),
      parentId: clearParentId ? null : (parentId ?? this.parentId),
      pageIndex: pageIndex ?? this.pageIndex,
      createdSequence: createdSequence ?? this.createdSequence,
      updatedSequence: clearUpdatedSequence
          ? null
          : (updatedSequence ?? this.updatedSequence),
      removedAtSequence: clearRemovedAtSequence
          ? null
          : (removedAtSequence ?? this.removedAtSequence),
      visibility: visibility ?? this.visibility,
      zIndex: zIndex ?? this.zIndex,
      animation: animation ?? this.animation,
    );
  }

  /// Builds an element from a creating event per CONTRACTS §3.
  static BoardElement? fromEvent(BoardEvent event, {required int sequence}) {
    if (!event.createsElement) return null;
    final id = event.elementId;
    if (id == null || id.trim().isEmpty) return null;
    if (!event.payloadParsed.isValid) return null;
    final payload = Map<String, dynamic>.unmodifiable(event.payload);
    final position = event.position;
    final size = event.size;
    return BoardElement(
      elementId: id,
      type: event.type,
      level: event.layer == 0 ? 2 : event.layer,
      payload: payload,
      position: position,
      size: size,
      style: event.style,
      color: event.color,
      groupId: event.groupId ??
          _str(payload['group_id'] ?? payload['groupId']) ??
          // Every element of one generated drawing plan is intentionally one
          // composite group, even when the plan expands into several records.
          (event.kind == BoardEventType.drawPlan ? 'plan:$id' : null),
      parentId:
          event.parentId ?? _str(payload['parent_id'] ?? payload['parentId']),
      pageIndex:
          (asDouble(payload['page_index'])?.round() ?? 0).clamp(0, 100000),
      createdSequence: sequence,
      visibility: _str(payload['visibility']) ?? 'visible',
      zIndex: asDouble(payload['z_index'])?.round() ?? 0,
    );
  }

  Map<String, dynamic> toJson() => <String, dynamic>{
        'element_id': elementId,
        'type': type,
        'level': level,
        'payload': payload,
        if (position != null) 'position': position!.toJson(),
        if (size != null) 'size': size!.toJson(),
        if (style != null) 'style': style,
        if (color != null) 'color': color,
        if (groupId != null) 'group_id': groupId,
        if (parentId != null) 'parent_id': parentId,
        'page_index': pageIndex,
        'created_sequence': createdSequence,
        if (updatedSequence != null) 'updated_sequence': updatedSequence,
        if (removedAtSequence != null) 'removed_at_sequence': removedAtSequence,
        'visibility': visibility,
        'z_index': zIndex,
        if (animation.isNotEmpty) 'animation': animation,
      };

  @override
  String toString() =>
      'BoardElement($elementId $type l=$level seq=$createdSequence'
      '${removedAtSequence != null ? ' removed@$removedAtSequence' : ''})';
}

String? _str(Object? value) {
  if (value == null) return null;
  if (value is String) return value;
  return value.toString();
}

Map<String, dynamic>? _map(Object? value) {
  if (value is Map<String, dynamic>) return value;
  if (value is Map) {
    return value.map<String, dynamic>(
      (dynamic key, dynamic val) =>
          MapEntry<String, dynamic>(key.toString(), val),
    );
  }
  return null;
}
