import '../model/board_element.dart';
import '../model/board_text_segments.dart';

/// Live speech-to-board word highlighting.
///
/// The tutor speaks math in words ("x squared", "two times x", "one half")
/// while the board shows symbols (`x^2`, `2x`, `1/2`). This matcher
/// canonicalizes BOTH sides to a shared token vocabulary and finds which
/// board tokens have already been spoken (prefix subsequence), so the UI can
/// highlight exactly those words/symbols live while speech progresses.
///
/// Canonical vocabulary examples: digits (`2`, `3.5`), words (`photosynthesis`),
/// operators (`×`, `/`, `+`, `-`, `=`), exponent marker `^` followed by the
/// exponent token, `sqrt`, `π`, `±`, and subscript tokens like `_2`.

class SpeechToken {
  const SpeechToken(
    this.canonical, {
    required this.segmentIndex,
    required this.start,
    required this.end,
    required this.isMath,
  });

  final String canonical;

  /// Index into [BoardElement.textSegments] (0-based, term segment excluded).
  final int segmentIndex;

  /// Char range inside that segment's text (meaningful for non-math tokens).
  final int start;
  final int end;
  final bool isMath;

  @override
  String toString() => 'SpeechToken($canonical, seg=$segmentIndex, $start..$end${isMath ? ",math" : ""})';
}

const Map<String, String> _numberWords = <String, String>{
  'zero': '0', 'one': '1', 'two': '2', 'three': '3', 'four': '4',
  'five': '5', 'six': '6', 'seven': '7', 'eight': '8', 'nine': '9',
  'ten': '10', 'eleven': '11', 'twelve': '12', 'thirteen': '13',
  'fourteen': '14', 'fifteen': '15', 'sixteen': '16', 'seventeen': '17',
  'eighteen': '18', 'nineteen': '19', 'twenty': '20', 'thirty': '30',
  'forty': '40', 'fifty': '50', 'sixty': '60', 'seventy': '70',
  'eighty': '80', 'ninety': '90', 'hundred': '100', 'thousand': '1000',
  'million': '1000000',
};

const Set<String> _tensWords = <String>{
  'twenty', 'thirty', 'forty', 'fifty', 'sixty', 'seventy', 'eighty', 'ninety',
};

String _canonicalBoardWord(String word) {
  if (_numberWords.containsKey(word)) return _numberWords[word]!;
  switch (word) {
    case 'pi':
      return 'π';
    case 'pm':
      return '±';
    case 'infty':
      return 'infinity';
    case 'times':
    case 'cdot':
      return '×';
    case 'div':
      return '/';
    default:
      return word;
  }
}

/// Tokenizes plain (non-math) board text into canonical speech tokens with
/// char ranges into [text]. Letter/digit boundaries split (`2x` → `2`,`x`),
/// math symbols become canonical operator tokens, and ordinary punctuation
/// is dropped (it is never spoken and must not block prefix matching).
List<SpeechToken> _plainTokens(String text, int segmentIndex, {bool isMath = false}) {
  final out = <SpeechToken>[];
  void emit(String canonical, int start, int end) {
    if (canonical.isEmpty) return;
    out.add(SpeechToken(canonical,
        segmentIndex: segmentIndex, start: start, end: end, isMath: isMath));
  }

  bool isLetter(int i) {
    final c = text.codeUnitAt(i);
    return (c >= 65 && c <= 90) || (c >= 97 && c <= 122);
  }

  bool isDigit(int i) {
    final c = text.codeUnitAt(i);
    return c >= 48 && c <= 57;
  }

  var i = 0;
  while (i < text.length) {
    final ch = text[i];
    if (isLetter(i)) {
      var j = i + 1;
      while (j < text.length && isLetter(j)) {
        j++;
      }
      emit(_canonicalBoardWord(text.substring(i, j).toLowerCase()), i, j);
      i = j;
    } else if (isDigit(i)) {
      var j = i + 1;
      while (j < text.length && isDigit(j)) {
        j++;
      }
      // Decimal point inside a number stays part of the token.
      if (j < text.length - 1 && text[j] == '.' && isDigit(j + 1)) {
        j++;
        while (j < text.length && isDigit(j)) {
          j++;
        }
      }
      emit(text.substring(i, j), i, j);
      i = j;
    } else if (ch == '²') {
      emit('^', i, i + 1);
      emit('2', i, i + 1);
      i++;
    } else if (ch == '³') {
      emit('^', i, i + 1);
      emit('3', i, i + 1);
      i++;
    } else if (ch == '×') {
      emit('×', i, i + 1);
      i++;
    } else if (ch == '÷') {
      emit('/', i, i + 1);
      i++;
    } else if (ch == 'π') {
      emit('π', i, i + 1);
      i++;
    } else if (ch == '√') {
      emit('sqrt', i, i + 1);
      i++;
    } else if (ch == '^') {
      emit('^', i, i + 1);
      i++;
    } else if (ch == '=') {
      emit('=', i, i + 1);
      i++;
    } else if (ch == '+') {
      emit('+', i, i + 1);
      i++;
    } else if (ch == '-' || ch == '−') {
      emit('-', i, i + 1);
      i++;
    } else if (ch == '/') {
      emit('/', i, i + 1);
      i++;
    } else if (ch == '_') {
      var j = i + 1;
      while (j < text.length && (isLetter(j) || isDigit(j))) {
        j++;
      }
      if (j > i + 1) emit('_${text.substring(i + 1, j).toLowerCase()}', i, j);
      i = j;
    } else {
      i++;
    }
  }
  return out;
}

/// Flattens LaTeX source to a plain token stream: `\frac{a}{b}` → `a / b`,
/// `\sqrt{x}` → `sqrt x`, commands keep their spoken names (`\alpha` →
/// `alpha`, `\pi` → `π`), braces/delimiters vanish.
String _mathToPlain(String source) {
  var t = source;
  for (var k = 0; k < 5; k++) {
    final m = RegExp(r'\\[dt]?frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}').firstMatch(t);
    if (m == null) break;
    t = t.replaceRange(m.start, m.end, ' ${m.group(1)} / ${m.group(2)} ');
  }
  t = t.replaceAllMapped(
    RegExp(r'\\sqrt\s*\{([^{}]*)\}'),
    (m) => ' sqrt ${m.group(1)} ',
  );
  t = t.replaceAllMapped(
    RegExp(r'\\([a-zA-Z]+)'),
    (m) => ' ${m.group(1)} ',
  );
  return t.replaceAll('{', ' ').replaceAll('}', ' ').replaceAll(r'\', ' ');
}

List<SpeechToken> _mathTokens(String source, int segmentIndex) {
  // Ranges are meaningless after flattening; only canonical order matters
  // (math segments highlight as a whole when any of their tokens match).
  final plain = _mathToPlain(source);
  return _plainTokens(plain, segmentIndex, isMath: true);
}

final Map<String, List<SpeechToken>> _tokenCache = <String, List<SpeechToken>>{};

/// Canonical speech tokens for one board element, across all its segments
/// (term prefix excluded — matching [BoardElement.textSegments] order).
/// Cached per element content signature.
List<SpeechToken> boardSpeechTokens(BoardElement element) {
  final segments = element.textSegments;
  final signature = StringBuffer('${element.elementId}\u0001');
  for (final s in segments) {
    signature.write(s.kind.index);
    signature.write(':');
    signature.write(s.text);
    signature.write('\u0001');
  }
  if (segments.isEmpty && element.isLatex) {
    final src = element.latex ?? element.payload['text']?.toString() ?? '';
    signature.write('latex:$src');
  }
  final key = signature.toString();
  final cached = _tokenCache[key];
  if (cached != null) return cached;

  final tokens = <SpeechToken>[];
  if (segments.isEmpty) {
    if (element.isLatex) {
      final src = element.latex ?? element.payload['text']?.toString() ?? '';
      if (src.trim().isNotEmpty) tokens.addAll(_mathTokens(src, 0));
    }
  } else {
    for (var i = 0; i < segments.length; i++) {
      final seg = segments[i];
      if (seg.isMath) {
        tokens.addAll(_mathTokens(seg.text, i));
      } else {
        tokens.addAll(_plainTokens(seg.text, i));
      }
    }
  }
  final result = List<SpeechToken>.unmodifiable(tokens);
  if (_tokenCache.length > 128) _tokenCache.clear();
  _tokenCache[key] = result;
  return result;
}

List<String> _rawSpokenTokens(String text) {
  final out = <String>[];
  final lower = text.toLowerCase();
  var i = 0;
  bool isLetterAt(int p) {
    final c = lower.codeUnitAt(p);
    return (c >= 65 && c <= 90) || (c >= 97 && c <= 122);
  }

  bool isDigitAt(int p) {
    final c = lower.codeUnitAt(p);
    return c >= 48 && c <= 57;
  }

  while (i < lower.length) {
    if (isLetterAt(i)) {
      var j = i + 1;
      while (j < lower.length && isLetterAt(j)) {
        j++;
      }
      out.add(lower.substring(i, j));
      i = j;
    } else if (isDigitAt(i)) {
      var j = i + 1;
      while (j < lower.length && isDigitAt(j)) {
        j++;
      }
      if (j < lower.length - 1 && lower[j] == '.' && isDigitAt(j + 1)) {
        j++;
        while (j < lower.length && isDigitAt(j)) {
          j++;
        }
      }
      out.add(lower.substring(i, j));
      i = j;
    } else {
      final ch = lower[i];
      if (!ch.trim().isEmpty) out.add(ch);
      i++;
    }
  }
  return out;
}

/// Canonicalizes a tutor transcript (spoken words) into the same token
/// vocabulary as board tokens: "x squared" → `[x, ^, 2]`, "two times x" →
/// `[2, ×, x]`, "divided by" → `[/]`, "one half" → `[1, /, 2]`.
List<String> canonicalSpokenTokens(String text) {
  final raw = _rawSpokenTokens(text);
  final out = <String>[];
  bool isDigitToken(String t) =>
      t.isNotEmpty && t.codeUnitAt(0) >= 48 && t.codeUnitAt(0) <= 57;

  String? peek(int idx) => idx < raw.length ? raw[idx] : null;

  for (var i = 0; i < raw.length; i++) {
    final w = raw[i];
    final next = peek(i + 1);
    final next2 = peek(i + 2);
    final next3 = peek(i + 3);

    // Multi-word math phrases first.
    if (w == 'square' && next == 'root') {
      out.add('sqrt');
      i++;
      continue;
    }
    if (w == 'divided' && next == 'by') {
      out.add('/');
      i++;
      continue;
    }
    if (w == 'multiplied' && next == 'by') {
      out.add('×');
      i++;
      continue;
    }
    if (w == 'to' && next == 'the' && next2 == 'power' && next3 == 'of') {
      out.add('^');
      i += 3;
      continue;
    }
    if (w == 'plus' && next == 'or' && next2 == 'minus') {
      out.add('±');
      i += 2;
      continue;
    }
    if (w == 'sub' && next != null) {
      final n = _numberWords[next] ?? next;
      out.add('_$n');
      i++;
      continue;
    }

    switch (w) {
      case 'squared':
        out.addAll(const ['^', '2']);
        continue;
      case 'cubed':
        out.addAll(const ['^', '3']);
        continue;
      case 'times':
        out.add('×');
        continue;
      case 'over':
        out.add('/');
        continue;
      case 'half':
        out.addAll(const ['/', '2']);
        continue;
      case 'quarter':
        out.addAll(const ['/', '4']);
        continue;
      case 'pi':
        out.add('π');
        continue;
      case 'minus':
      case 'negative':
        out.add('-');
        continue;
      case 'plus':
        out.add('+');
        continue;
      case 'equals':
      case 'equal':
        out.add('=');
        continue;
      case 'power':
        out.add('^');
        continue;
      case 'sqrt':
        out.add('sqrt');
        continue;
      case 'point':
        // Decimal speech: "three point five" -> "3.5" (merged into prev).
        if (out.isNotEmpty && isDigitToken(out.last) && next != null) {
          final n = _numberWords[next] ?? next;
          if (isDigitToken(n)) {
            out[out.length - 1] = '${out.last}.$n';
            i++;
            continue;
          }
        }
        continue;
      case '²':
        out.addAll(const ['^', '2']);
        continue;
      case '³':
        out.addAll(const ['^', '3']);
        continue;
      case '×':
        out.add('×');
        continue;
      case '÷':
        out.add('/');
        continue;
      case 'π':
        out.add('π');
        continue;
      case '√':
        out.add('sqrt');
        continue;
      case '-':
      case '−':
        out.add('-');
        continue;
      case '=':
        out.add('=');
        continue;
      case '+':
        out.add('+');
        continue;
      case '/':
        out.add('/');
        continue;
      case '^':
        out.add('^');
        continue;
    }

    if (_tensWords.contains(w) && next != null) {
      final ones = _numberWords[next];
      final tens = _numberWords[w]!;
      if (ones != null && ones.length == 1) {
        out.add('${int.parse(tens) + int.parse(ones)}');
        i++;
        continue;
      }
    }
    if (w == 'hundred' && out.isNotEmpty && isDigitToken(out.last)) {
      out[out.length - 1] = '${out.last}00';
      continue;
    }
    if (w == 'thousand' && out.isNotEmpty && isDigitToken(out.last)) {
      out[out.length - 1] = '${out.last}000';
      continue;
    }
    final mapped = _numberWords[w];
    if (mapped != null) {
      out.add(mapped);
      continue;
    }
    if (isDigitToken(w)) {
      out.add(w);
      continue;
    }
    // Ordinary words pass through (letters only).
    if (w.isNotEmpty && w.codeUnitAt(0) >= 97 && w.codeUnitAt(0) <= 122) {
      out.add(w);
    }
  }
  return out;
}

/// Longest prefix of [board] that appears as a subsequence of [spoken]
/// (search window 12 spoken tokens per board token; `×` is optional —
/// implicit multiplication on the board need not be spoken). Returns the
/// matched board-token indexes.
Set<int> matchedBoardTokenIndexes(List<SpeechToken> board, List<String> spoken) {
  final result = <int>{};
  final pendingOptional = <int>[];
  var j = 0;
  for (var i = 0; i < board.length; i++) {
    final token = board[i].canonical;
    if (token == '×') {
      pendingOptional.add(i);
      if (j < spoken.length && spoken[j] == '×') j++;
      continue;
    }
    var found = -1;
    final end = (j + 12).clamp(0, spoken.length);
    for (var k = j; k < end; k++) {
      if (spoken[k] == token) {
        found = k;
        break;
      }
    }
    if (found < 0) break;
    result.addAll(pendingOptional);
    pendingOptional.clear();
    result.add(i);
    j = found + 1;
  }
  return result;
}

/// Stateful per-lesson highlighter: accumulates the current tutor response's
/// spoken tokens (deltas append, the final transcript replaces) and reports
/// matched board-token indexes per element for the candidate elements.
class SpeechWordHighlighter {
  String? _responseId;
  final List<String> _spoken = <String>[];

  /// Feeds one transcript entry (accumulates the response's spoken tokens).
  ///
  /// Returns the fully-spoken projection; live callers should prefer
  /// [highlightsFor] with the real playback fraction.
  Map<String, Set<int>> update({
    required String? responseId,
    required String text,
    required bool isFinal,
    required Iterable<BoardElement> candidateElements,
  }) {
    if (responseId != null && responseId.isNotEmpty && responseId != _responseId) {
      _responseId = responseId;
      _spoken.clear();
    }
    final tokens = canonicalSpokenTokens(text);
    if (isFinal) {
      _spoken
        ..clear()
        ..addAll(tokens);
    } else {
      _spoken.addAll(tokens);
    }
    return highlightsFor(fraction: 1.0, candidateElements: candidateElements);
  }

  /// Projects the accumulated transcript onto [fraction] of the response's
  /// audio that has actually played.
  ///
  /// Grok emits coarse transcript deltas without word timestamps, so exact
  /// word timing is unavailable; this reveals words in step with real playback
  /// instead of dumping the whole sentence at once. It never runs ahead of the
  /// spoken prefix.
  Map<String, Set<int>> highlightsFor({
    required double fraction,
    required Iterable<BoardElement> candidateElements,
  }) {
    final result = <String, Set<int>>{};
    if (_spoken.isEmpty) return result;
    final clamped = fraction.isFinite ? fraction.clamp(0.0, 1.0) : 1.0;
    if (clamped <= 0) return result;
    final count = clamped >= 1.0
        ? _spoken.length
        : (clamped * _spoken.length).floor().clamp(0, _spoken.length);
    if (count <= 0) return result;
    final visible = _spoken.take(count).toList(growable: false);
    for (final element in candidateElements) {
      final boardTokens = boardSpeechTokens(element);
      if (boardTokens.isEmpty) continue;
      final matched = matchedBoardTokenIndexes(boardTokens, visible);
      if (matched.isNotEmpty) result[element.elementId] = matched;
    }
    return result;
  }

  int get spokenTokenCount => _spoken.length;

  void reset() {
    _responseId = null;
    _spoken.clear();
  }

  List<String> get spokenTokens => List<String>.unmodifiable(_spoken);
}
