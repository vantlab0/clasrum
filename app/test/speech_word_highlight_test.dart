import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/blackboard/model/board_element.dart';
import 'package:clasrum/blackboard/runtime/speech_word_highlight.dart';

BoardElement _element(String id, String text, {String type = 'write_text'}) {
  return BoardElement.fromJson(<String, dynamic>{
    'event_id': 'ev_$id',
    'session_id': 'lesson-1',
    'sequence': 1,
    'type': type,
    'board_revision': 1,
    'element_id': id,
    'payload': <String, dynamic>{
      'text': text,
      'position': <String, dynamic>{'x': 0.1, 'y': 0.1},
    },
  });
}

List<String> _canon(BoardElement el) =>
    boardSpeechTokens(el).map((t) => t.canonical).toList();

void main() {
  group('canonicalSpokenTokens (spoken math -> symbols)', () {
    test('squared/cubed become exponent tokens', () {
      expect(canonicalSpokenTokens('x squared'), ['x', '^', '2']);
      expect(canonicalSpokenTokens('y cubed'), ['y', '^', '3']);
      expect(canonicalSpokenTokens('x to the power of 4'), ['x', '^', '4']);
    });

    test('times/divided/over become operator tokens', () {
      expect(canonicalSpokenTokens('two times x'), ['2', '×', 'x']);
      expect(canonicalSpokenTokens('six divided by three'), ['6', '/', '3']);
      expect(canonicalSpokenTokens('one over two'), ['1', '/', '2']);
      expect(canonicalSpokenTokens('one half'), ['1', '/', '2']);
    });

    test('square root, pi, decimals, tens composition', () {
      expect(canonicalSpokenTokens('the square root of nine'),
          ['the', 'sqrt', 'of', '9']);
      expect(canonicalSpokenTokens('pi r squared'), ['π', 'r', '^', '2']);
      expect(canonicalSpokenTokens('three point five'), ['3.5']);
      expect(canonicalSpokenTokens('twenty five'), ['25']);
      expect(canonicalSpokenTokens('two hundred'), ['200']);
    });

    test('plus/minus/equals/subscript', () {
      expect(canonicalSpokenTokens('x plus two minus three'),
          ['x', '+', '2', '-', '3']);
      expect(canonicalSpokenTokens('x sub 2 equals 9'), ['x', '_2', '=', '9']);
      expect(canonicalSpokenTokens('negative five'), ['-', '5']);
    });
  });

  group('board tokens (symbols -> spoken vocabulary)', () {
    test('plain text splits digit/letter boundaries', () {
      expect(_canon(_element('e1', '2x + 3x')), ['2', 'x', '+', '3', 'x']);
      expect(_canon(_element('e2', 'Photosynthesis is')), ['photosynthesis', 'is']);
    });

    test('inline latex exponent tokenizes as ^ + digit', () {
      expect(_canon(_element('e3', r'\(x^2\)')), ['x', '^', '2']);
      expect(_canon(_element('e4', r'\(2 \times 3\)')), ['2', '×', '3']);
    });

    test('frac and sqrt flatten to spoken order', () {
      expect(_canon(_element('e5', r'\(\frac{1}{2}\)')), ['1', '/', '2']);
      expect(_canon(_element('e6', r'\(\sqrt{9}\)')), ['sqrt', '9']);
      expect(_canon(_element('e7', 'x²')), ['x', '^', '2']);
    });
  });

  group('matching spoken progression to board tokens', () {
    test('"two times x squared" highlights board 2x^2 tokens', () {
      final el = _element('e1', r'\(2x^2\)');
      final board = boardSpeechTokens(el);
      final spoken = canonicalSpokenTokens('two times x squared');
      expect(matchedBoardTokenIndexes(board, spoken),
          board.map((_) => 0).toList().asMap().keys.toSet().union({0, 1, 2, 3}));
    });

    test('implicit multiplication: board 2x matches spoken "two times x"', () {
      final el = _element('e1', '2x');
      final board = boardSpeechTokens(el);
      final matched = matchedBoardTokenIndexes(
          board, canonicalSpokenTokens('so two times x gives us'));
      expect(matched, {0, 1});
    });

    test('only the spoken prefix highlights (no future dumping)', () {
      final el = _element('e1', 'Photosynthesis is the process');
      final board = boardSpeechTokens(el);
      final matched = matchedBoardTokenIndexes(
          board, canonicalSpokenTokens('today photosynthesis is'));
      expect(matched, {0, 1});
    });

    test('fraction spoken as words matches board fraction', () {
      final el = _element('e1', r'\(\frac{3}{4}\)');
      final board = boardSpeechTokens(el);
      final matched = matchedBoardTokenIndexes(
          board, canonicalSpokenTokens('three quarters'));
      // "quarters" is not canonicalized to /4 in prose; only the leading
      // "three" matches — "three over four" is the supported spoken form.
      expect(matched, {0});
      final matched2 = matchedBoardTokenIndexes(
          board, canonicalSpokenTokens('three over four'));
      expect(matched2, {0, 1, 2});
    });

    test('highlighter accumulates deltas and resets per response', () {
      final el = _element('e1', '2x + 3');
      final h = SpeechWordHighlighter();
      var out = h.update(
        responseId: 'r1',
        text: 'So two times',
        isFinal: false,
        candidateElements: [el],
      );
      expect(out['e1'], {0});
      out = h.update(
        responseId: 'r1',
        text: 'x plus three',
        isFinal: false,
        candidateElements: [el],
      );
      expect(out['e1'], {0, 1, 2, 3});
      // New response resets spoken accumulation.
      out = h.update(
        responseId: 'r2',
        text: 'hello there',
        isFinal: false,
        candidateElements: [el],
      );
      expect(out.containsKey('e1'), isFalse);
    });
  });

  group('playback-paced reveal', () {
    test('words appear progressively with the played audio fraction', () {
      final el = _element('e1', 'alpha beta gamma delta');
      final h = SpeechWordHighlighter();
      h.update(
        responseId: 'r1',
        text: 'alpha beta gamma delta',
        isFinal: false,
        candidateElements: <BoardElement>[el],
      );
      expect(h.highlightsFor(fraction: 0.0, candidateElements: <BoardElement>[el]),
          isEmpty);
      expect(
        h.highlightsFor(fraction: 0.5, candidateElements: <BoardElement>[el])['e1'],
        <int>{0, 1},
      );
      expect(
        h.highlightsFor(fraction: 1.0, candidateElements: <BoardElement>[el])['e1'],
        <int>{0, 1, 2, 3},
      );
      expect(h.spokenTokenCount, 4);
    });
  });
}
