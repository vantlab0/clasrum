/// Structured segments of one board text run: plain text, emphasis,
/// highlight, and inline/display mathematics.
///
/// The tutor writes teaching text with lightweight, predictable markup:
///
/// * `\(...\)` — inline math (KaTeX-compatible via flutter_math_fork)
/// * `$...$` — inline math (guarded: single token or math-bearing content)
/// * `$$...$$` — display math block
/// * `**...**` — bold emphasis
/// * `==...==` — highlighted phrase
///
/// Unclosed delimiters (streaming partials, invalid input) degrade to
/// literal text — parsing never throws and never loses characters.
library;

enum BoardSegmentKind { text, bold, highlight, mathInline, mathDisplay }

class BoardTextSegment {
  const BoardTextSegment(this.kind, this.text);

  final BoardSegmentKind kind;

  /// Raw text for text/bold/highlight; LaTeX source (delimiters stripped)
  /// for math kinds.
  final String text;

  bool get isMath =>
      kind == BoardSegmentKind.mathInline ||
      kind == BoardSegmentKind.mathDisplay;

  bool get isEmphasis =>
      kind == BoardSegmentKind.bold || kind == BoardSegmentKind.highlight;

  @override
  bool operator ==(Object other) =>
      other is BoardTextSegment && other.kind == kind && other.text == text;

  @override
  int get hashCode => Object.hash(kind, text);

  @override
  String toString() => 'BoardTextSegment($kind, "$text")';
}

/// Whether a `$...$` candidate is plausibly math rather than prices/prose:
/// single-token content always qualifies; multi-word content must contain
/// a math-bearing character and short length.
/// Selective-emphasis guard: emphasis is for a key term or a single
/// remembered phrase inside a sentence — never a whole paragraph, never
/// across a line break, and never swallowing intervening mathematics.
bool _isSelectiveEmphasis(String content) {
  if (content.isEmpty || content.length > 120) return false;
  if (content.contains('\n')) return false;
  if (content.contains(r'\(') || content.contains(r'$')) return false;
  final words = content.trim().split(RegExp(r'\s+')).where((w) => w.isNotEmpty);
  return words.length <= 12;
}

bool _looksLikeInlineMath(String content) {
  if (content.isEmpty || content.length > 80) return false;
  if (!content.contains(RegExp(r'\s'))) return true;
  return content.contains(RegExp(r'[\\^_{}=<>+*/]'));
}

/// Parses [raw] into segments. Adjacent plain text is merged; empty
/// segments are dropped. Incomplete markup stays literal.
List<BoardTextSegment> parseBoardTextSegments(String raw) {
  if (raw.isEmpty) return const <BoardTextSegment>[];
  final segments = <BoardTextSegment>[];
  final buffer = StringBuffer();

  void flushText() {
    if (buffer.isNotEmpty) {
      segments.add(BoardTextSegment(BoardSegmentKind.text, buffer.toString()));
      buffer.clear();
    }
  }

  void push(BoardSegmentKind kind, String content) {
    if (content.isEmpty) return;
    flushText();
    segments.add(BoardTextSegment(kind, content));
  }

  var i = 0;
  while (i < raw.length) {
    // Display math $$...$$
    if (raw.startsWith(r'$$', i)) {
      final end = raw.indexOf(r'$$', i + 2);
      if (end > i + 2) {
        push(BoardSegmentKind.mathDisplay, raw.substring(i + 2, end));
        i = end + 2;
        continue;
      }
    }
    // Inline math \(...\)
    if (raw.startsWith(r'\(', i)) {
      final end = raw.indexOf(r'\)', i + 2);
      if (end > i + 2) {
        push(BoardSegmentKind.mathInline, raw.substring(i + 2, end));
        i = end + 2;
        continue;
      }
    }
    // Bold **...** (selective only; oversized spans stay literal)
    if (raw.startsWith('**', i)) {
      final end = raw.indexOf('**', i + 2);
      if (end > i + 2) {
        final content = raw.substring(i + 2, end);
        if (_isSelectiveEmphasis(content)) {
          push(BoardSegmentKind.bold, content);
          i = end + 2;
          continue;
        }
      }
    }
    // Highlight ==...== (selective only; oversized spans stay literal)
    if (raw.startsWith('==', i)) {
      final end = raw.indexOf('==', i + 2);
      if (end > i + 2) {
        final content = raw.substring(i + 2, end);
        if (_isSelectiveEmphasis(content)) {
          push(BoardSegmentKind.highlight, content);
          i = end + 2;
          continue;
        }
      }
    }
    // Inline math $...$ (single line, guarded)
    if (raw[i] == r'$') {
      final end = raw.indexOf(r'$', i + 1);
      if (end > i + 1) {
        final content = raw.substring(i + 1, end);
        final singleLine = !content.contains('\n');
        final boundariesOk = !content.startsWith(' ') && !content.endsWith(' ');
        if (singleLine && boundariesOk && _looksLikeInlineMath(content)) {
          push(BoardSegmentKind.mathInline, content);
          i = end + 1;
          continue;
        }
      }
    }
    buffer.write(raw[i]);
    i++;
  }
  flushText();
  return segments;
}

/// True when [raw] contains any math or emphasis markup.
bool boardTextHasRichSegments(String raw) =>
    parseBoardTextSegments(raw).any((s) => s.kind != BoardSegmentKind.text);
