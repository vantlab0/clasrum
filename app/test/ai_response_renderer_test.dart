import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/features/mingpt/ai_content_sanitizer.dart';
import 'package:pwony/features/mingpt/ai_response_renderer.dart';

Widget _app(String data, {bool streaming = false}) => MaterialApp(
      home: Scaffold(body: SingleChildScrollView(child: AiResponseRenderer(data: data, isStreaming: streaming))),
    );

void main() {
  group('Markdown', () {
    testWidgets('headings, lists, tables render; no rectangular bubble', (tester) async {
      await tester.pumpWidget(_app('# Title\n\n- a\n- b\n\n| x | y |\n|---|---|\n| 1 | 2 |'));
      await tester.pumpAndSettle();
      expect(find.text('Title'), findsOneWidget);
      expect(tester.takeException(), isNull);
    });
  });

  group('LaTeX', () {
    testWidgets('inline + block LaTeX renders without crash', (tester) async {
      await tester.pumpWidget(_app(r'Inline $a^2+b^2=c^2$ and block:' '\n\n' r'$$\int_0^1 x\,dx = \frac{1}{2}$$'));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
    });

    testWidgets('incomplete LaTeX while streaming does not crash', (tester) async {
      await tester.pumpWidget(_app(r'$$\frac{1}{2', streaming: true));
      await tester.pump(); // typing cursor runs an infinite animation; don't settle
      expect(tester.takeException(), isNull);
      await tester.pumpWidget(_app(r'inline $x^2 +', streaming: true));
      await tester.pump();
      expect(tester.takeException(), isNull);
    });


    testWidgets('trailing prose after display math close is kept', (tester) async {
      await tester.pumpWidget(_app(
          r'Before:' + '\n\n' + r'$$x^2$$' + '\n' + 'aftermath sentence.'));
      await tester.pumpAndSettle();
      expect(find.textContaining('aftermath sentence'), findsOneWidget);
      expect(tester.takeException(), isNull);
    });

    testWidgets('multi-line display math keeps prose after closing line', (tester) async {
      await tester.pumpWidget(_app(
          r'$$' + '\n' + r'\frac{a}{b}' + '\n' + r'$$ trailing words here'));
      await tester.pumpAndSettle();
      expect(find.textContaining('trailing words here'), findsOneWidget);
      expect(tester.takeException(), isNull);
    });

    testWidgets('invalid LaTeX falls back, not crash', (tester) async {
      await tester.pumpWidget(_app(r'$\notacommand{$'));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
    });
  });

  group('HTML sanitization', () {
    test('scripts removed', () {
      final out = AiContentSanitizer.sanitizeHtml('<p>hi</p><script>alert(1)</script>');
      expect(out.contains('script'), isFalse);
      expect(out.contains('hi'), isTrue);
    });

    test('event handlers removed', () {
      final out = AiContentSanitizer.sanitizeHtml('<img src="https://x/y.png" onerror="alert(1)">');
      expect(out.contains('onerror'), isFalse);
      expect(out.toLowerCase().contains('alert'), isFalse);
    });

    test('javascript: links removed', () {
      final out = AiContentSanitizer.sanitizeHtml('<a href="javascript:alert(1)">x</a>');
      expect(out.contains('javascript:'), isFalse);
    });

    test('iframes/styles/forms dropped', () {
      final out = AiContentSanitizer.sanitizeHtml('<iframe src="x"></iframe><style>*{}</style><form><input></form><p>ok</p>');
      expect(out.contains('iframe'), isFalse);
      expect(out.contains('style'), isFalse);
      expect(out.contains('form'), isFalse);
      expect(out.contains('ok'), isTrue);
    });

    test('no local file access', () {
      expect(AiContentSanitizer.isSafeImageUrl('file:///etc/passwd'), isFalse);
      expect(AiContentSanitizer.isSafeLinkUrl('file:///etc/passwd'), isFalse);
      expect(AiContentSanitizer.isSafeLinkUrl('javascript:alert(1)'), isFalse);
    });

    testWidgets('sanitized HTML renders', (tester) async {
      await tester.pumpWidget(_app('<h2>Heading</h2><p>text <b>bold</b></p><script>evil()</script>'));
      await tester.pumpAndSettle();
      expect(find.text('Heading'), findsOneWidget);
      expect(tester.takeException(), isNull);
    });
  });

  group('SVG', () {
    test('sanitize removes scripts + event handlers + external refs', () {
      final svg = '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script>'
          '<rect width="10" height="10" onclick="x"/>'
          '<a href="https://evil"><circle r="5"/></a></svg>';
      final out = AiContentSanitizer.sanitizeSvg(svg);
      expect(out.contains('script'), isFalse);
      expect(out.contains('onclick'), isFalse);
      expect(out.contains('evil'), isFalse);
      expect(out.contains('rect'), isTrue);
    });

    testWidgets('safe svg renders', (tester) async {
      await tester.pumpWidget(_app('<svg viewBox="0 0 10 10"><rect width="10" height="10" fill="#2B3E5C"/></svg>'));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
    });

    testWidgets('malicious svg does not crash', (tester) async {
      await tester.pumpWidget(_app('<svg><script>alert(1)</script><rect onload="x" width="1" height="1"/></svg>'));
      await tester.pumpAndSettle();
      expect(tester.takeException(), isNull);
    });
  });

  group('Streaming', () {
    testWidgets('incomplete markdown while streaming does not crash', (tester) async {
      for (final partial in ['**bold', '- item', '| a |', '#', '```dart\nvoid main() {', '<b>open']) {
        await tester.pumpWidget(_app(partial, streaming: true));
        await tester.pump(); // typing cursor runs an infinite animation; don't settle
        expect(tester.takeException(), isNull, reason: 'partial=$partial');
      }
    });
  });
}
