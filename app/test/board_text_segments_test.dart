import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/blackboard/blackboard.dart';

void main() {
  group('parseBoardTextSegments', () {
    test('inline paren math inside a sentence', () {
      final segments = parseBoardTextSegments(
        r'The derivative of x^2 is \(2x\).',
      );
      // Bare x^2 is auto-detected as math too (bare-TeX safety net).
      expect(segments, <BoardTextSegment>[
        const BoardTextSegment(BoardSegmentKind.text, 'The derivative of '),
        const BoardTextSegment(BoardSegmentKind.mathInline, 'x^2'),
        const BoardTextSegment(BoardSegmentKind.text, ' is '),
        const BoardTextSegment(BoardSegmentKind.mathInline, '2x'),
        const BoardTextSegment(BoardSegmentKind.text, '.'),
      ]);
    });

    test('bare TeX command in prose becomes math (no delimiters)', () {
      final segments = parseBoardTextSegments(r'Solve for \frac{dy}{dx}.');
      expect(segments.map((s) => s.kind), <BoardSegmentKind>[
        BoardSegmentKind.text,
        BoardSegmentKind.mathInline,
        BoardSegmentKind.text,
      ]);
      expect(segments[0].text, 'Solve for ');
      expect(segments[1].text, r'\frac{dy}{dx}');
      expect(segments[2].text, '.');
    });

    test('mixed prose and bare TeX command stays readable', () {
      final segments =
          parseBoardTextSegments(r'Apply \frac{d}{dx} to both sides.');
      final math = segments.where((s) => s.isMath).single;
      expect(math.text, r'\frac{d}{dx}');
      expect(segments.map((s) => s.text).join(),
          r'Apply \frac{d}{dx} to both sides.');
    });

    test('full bare-TeX equation line becomes one math span', () {
      final segments =
          parseBoardTextSegments(r'y = f(x) \implies \frac{d}{dx}(y)');
      expect(segments.single.kind, BoardSegmentKind.mathInline);
      expect(segments.single.text, r'y = f(x) \implies \frac{d}{dx}(y)');
    });

    test('symbols and numbers in prose are grouped as math', () {
      final segments =
          parseBoardTextSegments('Implicit differentiation of 4x^2 + 3y = 10');
      expect(segments.first.kind, BoardSegmentKind.text);
      expect(segments.first.text, 'Implicit differentiation of ');
      expect(segments.last.kind, BoardSegmentKind.mathInline);
      expect(segments.last.text, '4x^2 + 3y = 10');
    });

    test('lone numbers in prose are not math', () {
      final segments = parseBoardTextSegments('There are 3 steps.');
      expect(segments.where((s) => s.isMath), isEmpty);
    });

    test('quadratic formula keeps full LaTeX source', () {
      final segments = parseBoardTextSegments(
        r'\(x = \frac{-b \pm \sqrt{b^2 - 4ac}}{2a}\)',
      );
      expect(segments.single.kind, BoardSegmentKind.mathInline);
      expect(segments.single.text, r'x = \frac{-b \pm \sqrt{b^2 - 4ac}}{2a}');
    });

    test('display math block', () {
      final segments =
          parseBoardTextSegments(r'$$\int_0^1 x^2\,dx = \frac{1}{3}$$');
      expect(segments.single.kind, BoardSegmentKind.mathDisplay);
      expect(segments.single.text, r'\int_0^1 x^2\,dx = \frac{1}{3}');
    });

    test('dollar inline math single token', () {
      final segments = parseBoardTextSegments(r'The energy is $E=mc^2$ today.');
      expect(
        segments.map((s) => s.kind),
        contains(BoardSegmentKind.mathInline),
      );
      expect(
        segments.firstWhere((s) => s.kind == BoardSegmentKind.mathInline).text,
        'E=mc^2',
      );
    });

    test('bold and highlight emphasis inside sentences', () {
      final segments = parseBoardTextSegments(
        'The key term is **acceleration** and ==rate of change== matters.',
      );
      expect(
        segments.where((s) => s.kind == BoardSegmentKind.bold).single.text,
        'acceleration',
      );
      expect(
        segments.where((s) => s.kind == BoardSegmentKind.highlight).single.text,
        'rate of change',
      );
    });

    test('mixed text, emphasis and math in one line', () {
      final segments = parseBoardTextSegments(
        r'**Velocity** \(v = \frac{dx}{dt}\) is ==speed with direction==.',
      );
      expect(segments.map((s) => s.kind), <BoardSegmentKind>[
        BoardSegmentKind.bold,
        BoardSegmentKind.text,
        BoardSegmentKind.mathInline,
        BoardSegmentKind.text,
        BoardSegmentKind.highlight,
        BoardSegmentKind.text,
      ]);
    });

    test('incomplete delimiters stay literal (streaming-safe)', () {
      for (final raw in <String>[
        r'The result is \(2x',
        'Value is **bold',
        'Half ==highlight',
        r'Math $$\frac{1}{2}',
      ]) {
        final segments = parseBoardTextSegments(raw);
        expect(
          segments.where((s) => s.isMath || s.isEmphasis),
          isEmpty,
          reason: raw,
        );
        expect(segments.map((s) => s.text).join(), raw);
      }
    });

    test('currency pair does not become math', () {
      final segments =
          parseBoardTextSegments('It costs \$5 today and \$10 tomorrow.');
      expect(segments.where((s) => s.isMath), isEmpty);
    });

    test('oversized emphasis spanning a paragraph stays literal', () {
      final longPhrase = List.filled(30, 'word').join(' ');
      final segments = parseBoardTextSegments('Explain **$longPhrase** fully.');
      expect(segments.where((sq) => sq.isEmphasis), isEmpty,
          reason: 'whole-paragraph emphasis is never selective');
      expect(segments.map((sq) => sq.text).join(), contains(longPhrase));
    });

    test('emphasis cannot cross a newline or swallow math', () {
      final acrossLines = parseBoardTextSegments('**line one\nline two** done');
      expect(acrossLines.where((sq) => sq.isEmphasis), isEmpty);
      final swallowing = parseBoardTextSegments(r'**key \(x^2\) term** end');
      expect(swallowing.where((sq) => sq.isEmphasis), isEmpty);
      expect(swallowing.where((sq) => sq.isMath).single.text, 'x^2');
    });

    test('matrix, greek, sum and integral markup parse as math', () {
      final segments = parseBoardTextSegments(
          r'See \(\begin{pmatrix} a & b \\ c & d \end{pmatrix}\) and \(\alpha + \sum_{i=1}^{n} i + \int_0^1 f(x)\,dx\) done.');
      final maths =
          segments.where((sq) => sq.isMath).map((sq) => sq.text).toList();
      expect(maths.length, 2);
      expect(maths[0], contains('pmatrix'));
      expect(maths[1], contains(r'\sum_{i=1}^{n}'));
      expect(maths[1], contains(r'\int_0^1'));
    });

    test('plain text untouched', () {
      final segments = parseBoardTextSegments('Just a plain sentence.');
      expect(segments.single.kind, BoardSegmentKind.text);
      expect(boardTextHasRichSegments('Just a plain sentence.'), isFalse);
    });
  });

  group('rich board rendering', () {
    testWidgets(
        'mixed math/emphasis element renders via overlay without literal markup',
        (tester) async {
      final controller = BlackboardController(animationsEnabled: false);
      addTearDown(controller.dispose);
      controller.loadReplay(<BoardEvent>[
        BoardEvent.fromJson(<String, dynamic>{
          'event_id': 'rich1',
          'session_id': 'lesson-1',
          'sequence': 1,
          'type': 'write_text',
          'board_revision': 1,
          'element_id': 'el_rich1',
          'payload': <String, dynamic>{
            'text': r'The derivative is \(2x\) and **acceleration** matters.',
            'position': <String, dynamic>{'x': 0.05, 'y': 0.1},
            'size': <String, dynamic>{'w': 0.7, 'h': 0.12},
          },
          'depends_on': <String>[],
          'animate': false,
          'created_at': '2026-01-01T00:00:00.000Z',
        }),
      ]);
      expect(controller.document.visibleElements.single.hasRichText, isTrue);

      await tester.pumpWidget(
        MaterialApp(
          home: SizedBox(
            width: 800,
            height: 600,
            child: BlackboardView(controller: controller),
          ),
        ),
      );
      await tester.pump();
      expect(tester.takeException(), isNull);
      // The literal TeX delimiter must not be painted as prose text.
      expect(find.textContaining(r'\('), findsNothing);
    });
  });

  group('avatar exclusion', () {
    test('avatarExclusionFor maps overlay geometry to normalized rect', () {
      final rect = BoardVerticalLayout.avatarExclusionFor(
        screenSize: const Size(400, 800),
        bottomPadding: 20,
      );
      // Inset to the avatar circle inscribed in the 172px box (15% each side).
      expect(rect.x, closeTo((4 + 25.8) / 400, 0.001));
      expect(rect.w, closeTo(120.4 / 400, 0.001));
      expect(rect.h, closeTo(120.4 / 800, 0.001));
      expect(rect.bottom, closeTo(1 - 93.8 / 800, 0.001));
    });

    test('narrow reflow never places a block inside the exclusion zone', () {
      BoardElement element(String id, double y, double h) => BoardElement(
            elementId: id,
            type: 'write_text',
            level: 2,
            payload: <String, dynamic>{'text': 'Line $id'},
            position: BoardPoint(0.05, y),
            size: BoardSize(0.5, h),
            createdSequence: 1,
          );
      final elements = <String, BoardElement>{
        for (var i = 0; i < 8; i++)
          'el_$i': element('el_$i', 0.05 + i * 0.11, 0.06),
      };
      final document = BoardDocument(
        sessionId: 'lesson-1',
        revision: 1,
        lastSequence: 1,
        elements: elements,
      );
      final exclusion = BoardRect(0.01, 0.62, 0.45, 0.30);
      final positions = BoardVerticalLayout.positions(
        document: document,
        narrow: true,
        exclusionRect: exclusion,
        boundsOf: (e) => BoardRect(
          e.position!.x,
          e.position!.y,
          e.size?.w ?? 0.5,
          e.size?.h ?? 0.06,
        ),
      );
      for (final entry in positions.entries) {
        final original = elements[entry.key]!;
        final block = BoardRect(
          entry.value.x,
          entry.value.y,
          original.size!.w.clamp(0.08, 0.9),
          original.size!.h,
        );
        expect(block.intersects(exclusion), isFalse, reason: entry.key);
      }
    });
  });
}
