import 'package:flutter/material.dart';
import 'package:flutter_math_fork/flutter_math.dart';
import 'package:flutter_math_fork/tex.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/blackboard/blackboard.dart';
import 'package:clasrum/blackboard/model/board_text_segments.dart';

/// Regression probe for live board writes (2026-12-12 session): body-style
/// text carrying \(...\) inline math and equation-style payloads must parse
/// and render via flutter_math_fork, not degrade to raw TeX source.
const _expressions = <String>[
  r'x(x-1)^2',
  r'\frac{A}{x} + \frac{B}{x-1} + \frac{C}{(x-1)^2}',
  r'4x^2 - 3x - 4 = A(x-1)^2 + Bx(x-1) + Cx',
  r'\int \frac{-4}{x} dx + \int \frac{8}{x-1} dx + \int \frac{-3}{(x-1)^2} dx',
  r'\int \frac{-4}{x} dx = -4 \ln|x|',
  r'-4 \ln|x| + 8 \ln|x-1| + \frac{3}{x-1} + C',
];

void main() {
  test('body text with inline math parses into math segments', () {
    final segments = parseBoardTextSegments(
      r'The denominator factors as \(x(x-1)^2\).',
    );
    expect(
      segments.where((s) => s.kind == BoardSegmentKind.mathInline).map((s) => s.text),
      contains(r'x(x-1)^2'),
    );
    final display =
        parseBoardTextSegments(r'We set up: $$\frac{A}{x} + \frac{B}{x-1}$$');
    expect(
      display.where((s) => s.kind == BoardSegmentKind.mathDisplay).map((s) => s.text),
      contains(r'\frac{A}{x} + \frac{B}{x-1}'),
    );
    final proseMath = parseBoardTextSegments(
      r'Final answer: \(-4 \ln|x| + 8 \ln|x-1| + \frac{3}{x-1} + C\)',
    );
    expect(
      proseMath.map((s) => s.kind),
      containsAllInOrder(<BoardSegmentKind>[
        BoardSegmentKind.text,
        BoardSegmentKind.mathInline,
      ]),
      reason: 'prose + math must split so the rich renderer can route it',
    );
    final dollar = parseBoardTextSegments(r'The values are $A = -4$ and $B = 8$.');
    expect(
      dollar.where((s) => s.kind == BoardSegmentKind.mathInline).map((s) => s.text),
      containsAll(<String>[r'A = -4', r'B = 8']),
    );
  });

  test('flutter_math_fork parses session expressions', () {
    for (final expr in _expressions) {
      Object? error;
      SyntaxTree? tree;
      try {
        tree = SyntaxTree(greenRoot: TexParser(expr, const TexParserSettings()).parse());
      } catch (e) {
        error = e;
      }
      expect(error, isNull, reason: 'parse failed for: $expr');
      expect(tree, isNotNull, reason: 'no syntax tree for: $expr');
    }
  });

  testWidgets('Math widget renders a session expression without throwing',
      (tester) async {
    final ast = SyntaxTree(
      greenRoot: TexParser(_expressions[1], const TexParserSettings()).parse(),
    );
    await tester.pumpWidget(
      MaterialApp(
        home: Math(
          ast: ast,
          mathStyle: MathStyle.text,
          textStyle: const TextStyle(fontSize: 20),
        ),
      ),
    );
    expect(tester.takeException(), isNull);
    expect(find.byType(Math), findsOneWidget);
  });

  testWidgets('heading with inline math renders through the math overlay',
      (tester) async {
    final controller = BlackboardController(animationsEnabled: false)
      ..enqueue(BoardEvent.fromJson(<String, dynamic>{
        'event_id': 'ev_heading_math',
        'session_id': 'sess_math',
        'sequence': 1,
        'type': 'write_heading',
        'element_id': 'h1',
        'payload': <String, dynamic>{
          'text': r'Pythagoras: \(a^2 + b^2 = c^2\)',
          'level': 2,
          'position': <String, dynamic>{'x': 0.05, 'y': 0.05},
          'size': <String, dynamic>{'w': 0.6, 'h': 0.12},
        },
        'created_at': '2026-12-21T00:00:00.000Z',
        'board_revision': 1,
        'animate': false,
      }));
    await controller.waitForIdle();
    addTearDown(controller.dispose);
    await tester.pumpWidget(
      MaterialApp(
        home: Scaffold(
          body: SizedBox(
            width: 800,
            height: 600,
            child: BlackboardView(controller: controller),
          ),
        ),
      ),
    );
    await tester.pump();
    expect(find.byWidgetPredicate((widget) => widget is Math), findsWidgets);
    expect(find.textContaining(r'\('), findsNothing);
    expect(tester.takeException(), isNull);
  });
}
