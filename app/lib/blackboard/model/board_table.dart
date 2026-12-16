import 'dart:math' as math;

/// Structured blackboard table content (`write_table` board event).
///
/// Mirrors the backend contract: columns with flexible widths, rows of cells
/// that may contain plain text and/or LaTeX. Parsing is tolerant like the rest
/// of the board model: malformed input yields an invalid table with warnings
/// instead of throwing.
class BoardTableData {
  const BoardTableData({
    required this.columns,
    required this.rows,
    this.header = true,
    this.caption,
    this.fontSize = 28,
    this.padding = 8,
    this.border = true,
    this.alignment = 'left',
  });

  final List<BoardTableColumn> columns;
  final List<BoardTableRow> rows;
  final bool header;
  final String? caption;
  final double fontSize;
  final double padding;
  final bool border;
  final String alignment;

  bool get isValid =>
      columns.isNotEmpty &&
      rows.isNotEmpty &&
      rows.every((row) => row.cells.isNotEmpty);

  int get columnCount => columns.length;

  int get rowCount => rows.length;

  /// True when any cell must go through the LaTeX widget path.
  bool get hasLatex =>
      rows.any((row) => row.cells.any((cell) => cell.hasLatex));

  factory BoardTableData.fromPayload(Map<String, dynamic> payload) {
    final raw = payload['table'] is Map
        ? Map<String, dynamic>.from(payload['table'] as Map)
        : payload;
    final rawColumns = raw['columns'] is List
        ? raw['columns'] as List<dynamic>
        : const <dynamic>[];
    final columns = <BoardTableColumn>[];
    for (var index = 0; index < rawColumns.length && index < 12; index++) {
      final item = rawColumns[index];
      if (item is Map) {
        columns.add(
            BoardTableColumn.fromJson(Map<String, dynamic>.from(item), index));
      }
    }
    final rawRows =
        raw['rows'] is List ? raw['rows'] as List<dynamic> : const <dynamic>[];
    final rows = <BoardTableRow>[];
    var widest = 0;
    for (final item in rawRows.take(60)) {
      final row = item is Map
          ? BoardTableRow.fromJson(Map<String, dynamic>.from(item))
          : item is List
              ? BoardTableRow.fromCells(item)
              : null;
      if (row == null) continue;
      widest = math.max(widest, row.cells.length);
      rows.add(row);
    }
    if (columns.isEmpty && widest > 0) {
      for (var index = 0; index < widest; index++) {
        columns
            .add(BoardTableColumn(key: 'c$index', flex: 1, alignment: 'left'));
      }
    }
    final style = raw['style'] is Map
        ? Map<String, dynamic>.from(raw['style'] as Map)
        : const <String, dynamic>{};
    final fontSize = _num(style['font_size']) ?? 28;
    return BoardTableData(
      columns: columns,
      rows: rows,
      header: raw['header'] != false,
      caption: _str(raw['caption']),
      fontSize: fontSize.clamp(12, 96).toDouble(),
      padding: (_num(style['padding']) ?? 8).clamp(2, 32).toDouble(),
      border: style['border'] != false,
      alignment: _str(style['alignment']) ?? 'left',
    );
  }

  Map<String, dynamic> toJson() => <String, dynamic>{
        'columns': columns.map((column) => column.toJson()).toList(),
        'rows': rows.map((row) => row.toJson()).toList(),
        'header': header,
        if (caption != null) 'caption': caption,
        'style': <String, dynamic>{
          'font_size': fontSize,
          'padding': padding,
          'border': border,
          'alignment': alignment,
        },
      };
}

class BoardTableColumn {
  const BoardTableColumn({
    required this.key,
    this.label,
    this.flex = 1.0,
    this.alignment = 'left',
  });

  final String key;
  final String? label;
  final double flex;
  final String alignment;

  factory BoardTableColumn.fromJson(Map<String, dynamic> json, int index) {
    return BoardTableColumn(
      key: _str(json['key']) ?? 'c$index',
      label: _str(json['label']),
      flex: (_num(json['width_flex']) ?? 1.0).clamp(0.25, 4.0).toDouble(),
      alignment: _alignment(json['alignment']),
    );
  }

  Map<String, dynamic> toJson() => <String, dynamic>{
        'key': key,
        if (label != null) 'label': label,
        'width_flex': flex,
        'alignment': alignment,
      };
}

class BoardTableRow {
  const BoardTableRow({required this.cells});

  final List<BoardTableCell> cells;

  factory BoardTableRow.fromJson(Map<String, dynamic> json) {
    final raw = json['cells'] is List
        ? json['cells'] as List<dynamic>
        : const <dynamic>[];
    return BoardTableRow(
      cells: <BoardTableCell>[
        for (final item in raw.take(12))
          if (item is Map)
            BoardTableCell.fromJson(Map<String, dynamic>.from(item))
          else if (item is String)
            BoardTableCell(text: item),
      ],
    );
  }

  factory BoardTableRow.fromCells(List<dynamic> cells) => BoardTableRow(
        cells: <BoardTableCell>[
          for (final item in cells.take(12))
            item is Map
                ? BoardTableCell.fromJson(Map<String, dynamic>.from(item))
                : BoardTableCell(text: item?.toString() ?? ''),
        ],
      );

  Map<String, dynamic> toJson() =>
      <String, dynamic>{'cells': cells.map((cell) => cell.toJson()).toList()};
}

class BoardTableCell {
  const BoardTableCell({
    this.text = '',
    this.latex,
    this.header = false,
    this.colspan = 1,
    this.alignment,
  });

  final String text;
  final String? latex;
  final bool header;
  final int colspan;
  final String? alignment;

  bool get hasLatex => latex != null && latex!.trim().isNotEmpty;

  String get plainText => text.isNotEmpty ? text : (latex ?? '');

  factory BoardTableCell.fromJson(Map<String, dynamic> json) {
    final format = _str(json['format']);
    final text = _str(json['text']) ?? '';
    final latex = _str(json['latex']) ??
        (format == 'latex' && text.isNotEmpty ? text : null);
    return BoardTableCell(
      text: text,
      latex: latex,
      header: json['header'] == true,
      colspan: (_num(json['colspan']) ?? 1).round().clamp(1, 4),
      alignment: _str(json['alignment']),
    );
  }

  Map<String, dynamic> toJson() => <String, dynamic>{
        if (text.isNotEmpty) 'text': text,
        if (latex != null) 'latex': latex,
        'header': header,
        'colspan': colspan,
        if (alignment != null) 'alignment': alignment,
      };
}

String _alignment(Object? raw) {
  final value = raw?.toString();
  return value == 'center' || value == 'right' ? value! : 'left';
}

String? _str(Object? value) {
  if (value == null) return null;
  final text = value.toString();
  return text.isEmpty ? null : text;
}

double? _num(Object? value) {
  if (value is num) return value.toDouble();
  if (value is String) return double.tryParse(value);
  return null;
}
