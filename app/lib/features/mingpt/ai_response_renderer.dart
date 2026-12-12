import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:flutter_markdown_plus/flutter_markdown_plus.dart';
import 'package:flutter_math_fork/flutter_math.dart';
import 'package:flutter_svg/flutter_svg.dart';
import 'package:markdown/markdown.dart' as md;
import 'package:url_launcher/url_launcher.dart';

import '../../core/theme.dart';
import 'ai_content_sanitizer.dart';
import 'ai_html_renderer.dart';

/// Renders AI responses as a clean document on the conversation surface —
/// NOT inside rectangular chat bubbles. Only user messages use bubbles.
///
/// Supports Markdown, sanitized HTML, headings, paragraphs, lists, tables,
/// inline + block LaTeX (KaTeX-compatible via flutter_math_fork), sanitized
/// SVG illustrations, images, code blocks with light syntax highlighting.
///
/// Security: model output is untrusted. No scripts, no event handlers, no
/// local-file access, no arbitrary navigation, no unrestricted WebView.
/// Incomplete Markdown / HTML / LaTeX (e.g. during streaming) never crashes.
///
/// Performance: designed to rebuild only the single message being streamed;
/// the caller lists messages with ListView.builder. We never rebuild the
/// whole conversation per token.
class AiResponseRenderer extends StatelessWidget {
  const AiResponseRenderer({
    super.key,
    required this.data,
    this.textColor,
    this.isStreaming = false,
    this.styleSheet,
  });

  final String data;
  final Color? textColor;
  final bool isStreaming;
  final MarkdownStyleSheet? styleSheet;

  @override
  Widget build(BuildContext context) {
    final color = textColor ?? AppColors.primary; // Deep Slate Navy on Ice White
    final blocks = _splitBlocks(_stripEmojis(data));
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      mainAxisSize: MainAxisSize.min,
      children: <Widget>[
        for (final block in blocks) _renderBlock(context, block, color),
        if (isStreaming) ...[
          // typing animation while the AI response is still streaming
          if (blocks.isEmpty)
            _TypingIndicator(color: color)
          else
            _TypingCursor(color: color),
        ],
      ],
    );
  }

  Widget _renderBlock(BuildContext context, _AiBlock block, Color color) {
    switch (block.type) {
      case _BlockType.mathBlock:
        return Padding(
          padding: const EdgeInsets.symmetric(vertical: 8),
          child: _MathBlock(tex: block.content, color: color),
        );
      case _BlockType.svg:
        final safe = AiContentSanitizer.sanitizeSvg(block.content);
        if (safe.isEmpty) return const SizedBox.shrink();
        return Padding(
          padding: const EdgeInsets.symmetric(vertical: 8),
          child: ClipRRect(
            borderRadius: BorderRadius.circular(12),
            child: SvgPicture.string(safe, fit: BoxFit.contain, errorBuilder: (_, __, ___) => const SizedBox.shrink()),
          ),
        );
      case _BlockType.html:
        final safe = AiContentSanitizer.sanitizeHtml(block.content);
        if (safe.trim().isEmpty) return const SizedBox.shrink();
        return Padding(
          padding: const EdgeInsets.symmetric(vertical: 4),
          child: AiHtmlRenderer(html: safe, color: color),
        );
      case _BlockType.markdown:
        if (block.content.trim().isEmpty) return const SizedBox.shrink();
        return _MarkdownBlock(
          data: block.content,
          color: color,
          styleSheet: styleSheet,
          onLinkTap: _openLink,
        );
    }
  }


  static Future<void> _openLink(String? url) async {
    if (url == null) return;
    if (!AiContentSanitizer.isSafeLinkUrl(url)) return; // never local file / arbitrary nav
    final uri = Uri.tryParse(url);
    if (uri == null) return;
    if (uri.scheme != 'http' && uri.scheme != 'https') return;
    try {
      await launchUrl(uri, mode: LaunchMode.externalApplication);
    } catch (_) {/* offline / no handler */}
  }
}

class _MarkdownBlock extends StatelessWidget {
  const _MarkdownBlock({required this.data, required this.color, this.styleSheet, required this.onLinkTap});
  final String data;
  final Color color;
  final MarkdownStyleSheet? styleSheet;
  final void Function(String?) onLinkTap;

  @override
  Widget build(BuildContext context) {
    final base = styleSheet ?? MarkdownStyleSheet.fromTheme(Theme.of(context));
    final sheet = base.copyWith(
      p: base.p?.copyWith(color: color, height: 1.5, fontSize: 17) ?? TextStyle(color: color, height: 1.5, fontSize: 17),
      a: (base.a ?? const TextStyle()).copyWith(color: AppColors.primary, decoration: TextDecoration.underline),
      code: (base.code ?? const TextStyle()).copyWith(color: color, backgroundColor: AppColors.surfaceHigh),
      // clear hierarchy: heading + sub-heading text sizes
      h1: base.h1?.copyWith(color: color, fontWeight: FontWeight.bold, fontSize: 27) ?? TextStyle(color: color, fontSize: 27, fontWeight: FontWeight.bold),
      h2: base.h2?.copyWith(color: color, fontWeight: FontWeight.bold, fontSize: 23) ?? TextStyle(color: color, fontSize: 23, fontWeight: FontWeight.bold),
      h3: base.h3?.copyWith(color: color, fontWeight: FontWeight.w600, fontSize: 20) ?? TextStyle(color: color, fontSize: 20, fontWeight: FontWeight.w600),
      h4: base.h4?.copyWith(color: color, fontWeight: FontWeight.w600, fontSize: 18) ?? TextStyle(color: color, fontSize: 18, fontWeight: FontWeight.w600),
      h5: base.h5?.copyWith(color: color, fontWeight: FontWeight.w600, fontSize: 17) ?? TextStyle(color: color, fontSize: 17, fontWeight: FontWeight.w600),
      h6: base.h6?.copyWith(color: color, fontWeight: FontWeight.w600, fontSize: 16) ?? TextStyle(color: color, fontSize: 16, fontWeight: FontWeight.w600),
      // well-structured tables: border + header + readable cells + scroll
      tableBorder: TableBorder.all(color: AppColors.border, width: 1),
      tableHead: (base.tableHead ?? const TextStyle()).copyWith(color: color, fontWeight: FontWeight.bold),
      tableBody: (base.tableBody ?? const TextStyle()).copyWith(color: color),
      tableCellsPadding: const EdgeInsets.symmetric(horizontal: 10, vertical: 8),
      tableColumnWidth: const FlexColumnWidth(),
      tableScrollbarThumbVisibility: true,
      listBullet: (base.listBullet ?? const TextStyle()).copyWith(color: color),
      blockquote: base.blockquote?.copyWith(color: color.withValues(alpha: 0.85)),
    );
    return MarkdownBody(
      data: data,
      selectable: false,
      shrinkWrap: true,
      styleSheet: sheet,
      onTapLink: (text, href, title) => onLinkTap(href),
      imageBuilder: (uri, title, alt) => _SafeImage(uri: uri, alt: alt),
      syntaxHighlighter: _SimpleSyntaxHighlighter(),
      inlineSyntaxes: <md.InlineSyntax>[InlineMathSyntax.dollar(), InlineMathSyntax.paren()],
      builders: <String, MarkdownElementBuilder>{
        'inlineMath': InlineMathBuilder(color: color),
      },
    );
  }
}

class _SafeImage extends StatelessWidget {
  const _SafeImage({required this.uri, this.alt});
  final Uri uri;
  final String? alt;

  @override
  Widget build(BuildContext context) {
    final url = uri.toString();
    if (!AiContentSanitizer.isSafeImageUrl(url)) return const SizedBox.shrink();
    Widget img;
    if (url.startsWith('data:image')) {
      img = Image.memory(_dataBytes(url), errorBuilder: (_, __, ___) => _alt(alt));
    } else if (uri.scheme == 'http' || uri.scheme == 'https') {
      img = Image.network(url, errorBuilder: (_, __, ___) => _alt(alt), loadingBuilder: (ctx, child, progress) {
        if (progress == null) return child;
        return const Padding(padding: EdgeInsets.all(8), child: Center(child: CircularProgressIndicator(strokeWidth: 2)));
      });
    } else {
      return _alt(alt);
    }
    return Padding(padding: const EdgeInsets.symmetric(vertical: 8), child: ClipRRect(borderRadius: BorderRadius.circular(12), child: img));
  }

  Widget _alt(String? alt) => alt == null || alt.isEmpty ? const SizedBox.shrink() : Text(alt, style: const TextStyle(fontSize: 12));

  static Uint8List _dataBytes(String dataUrl) {
    final comma = dataUrl.indexOf(',');
    final b64 = comma == -1 ? '' : dataUrl.substring(comma + 1);
    try {
      return base64Decode(b64);
    } catch (_) {
      return Uint8List(0);
    }
  }
}

class _MathBlock extends StatelessWidget {
  const _MathBlock({required this.tex, required this.color});
  final String tex;
  final Color color;

  @override
  Widget build(BuildContext context) {
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(color: AppColors.surfaceHigh, borderRadius: BorderRadius.circular(10)),
      child: SingleChildScrollView(
        scrollDirection: Axis.horizontal,
        child: _safeMath(tex.trim(), color, displayMode: true, size: 17),
      ),
    );
  }
}

Widget _safeMath(String tex, Color color, {bool displayMode = false, double size = 16}) {
  try {
    return Math.tex(
      tex,
      textStyle: TextStyle(color: color, fontSize: size),
      mathStyle: displayMode ? MathStyle.display : MathStyle.text,
      onErrorFallback: (err) => Text(tex, style: TextStyle(color: color, fontSize: size)),
    );
  } catch (_) {
    return Text(tex, style: TextStyle(color: color, fontSize: size));
  }
}

/// Inline `$...$` and `\(...\)`.
class InlineMathSyntax extends md.InlineSyntax {
  InlineMathSyntax.dollar() : super(r'\$([^$\n]+?)\$', startCharacter: 0x24);
  InlineMathSyntax.paren() : super(r'\\\((.+?)\\\)');

  @override
  bool onMatch(md.InlineParser parser, Match match) {
    final tex = match.group(1) ?? '';
    parser.addNode(md.Element.text('inlineMath', tex));
    return true;
  }
}

class InlineMathBuilder extends MarkdownElementBuilder {
  InlineMathBuilder({required this.color});
  final Color color;

  @override
  bool isBlockElement() => false;

  @override
  Widget visitElementAfterWithContext(
    BuildContext context,
    md.Element element,
    TextStyle? preferredStyle,
    TextStyle? parentStyle,
  ) {
    return _safeMath(element.textContent, color, size: (preferredStyle?.fontSize ?? 15));
  }

  @override
  Widget? visitElementAfter(md.Element element, TextStyle? preferredStyle) =>
      _safeMath(element.textContent, color);
}

/// Minimal, safe syntax highlighter for common languages (no external grammar).
class _SimpleSyntaxHighlighter extends SyntaxHighlighter {
  _SimpleSyntaxHighlighter();

  static final RegExp _keywords = RegExp(
    r'\b(abstract|and|as|async|await|base|bool|break|case|catch|class|const|continue|def|default|'
    r'do|double|else|enum|extends|false|final|finally|for|from|function|if|implements|import|in|int|'
    r'interface|is|let|new|null|not|or|print|private|protected|public|return|static|string|struct|'
    r'super|switch|this|throw|true|try|typedef|val|var|void|while|with|yield|None|True|False|fn|impl|'
    r'match|pub|use|SELECT|FROM|WHERE|INSERT|UPDATE|DELETE|JOIN|GROUP|ORDER|BY|LIMIT)\b',
  );
  static final RegExp _strings = RegExp(r'''(?:'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|`(?:\\.|[^`\\])*`)''');
  static final RegExp _numbers = RegExp(r'\b\d+\.?\d*\b');
  static final RegExp _comments = RegExp(r'(//[^\n]*|#[^\n]*|/\*[\s\S]*?\*/)');

  @override
  TextSpan format(String source) {
    final spans = <TextSpan>[];
    var index = 0;
    final tokens = <_Tok>[];
    for (final m in _comments.allMatches(source)) { tokens.add(_Tok(m.start, m.end, _TokKind.comment)); }
    for (final m in _strings.allMatches(source)) { tokens.add(_Tok(m.start, m.end, _TokKind.string)); }
    for (final m in _keywords.allMatches(source)) { tokens.add(_Tok(m.start, m.end, _TokKind.keyword)); }
    for (final m in _numbers.allMatches(source)) { tokens.add(_Tok(m.start, m.end, _TokKind.number)); }
    tokens.sort((a, b) => a.start.compareTo(b.start));
    // drop overlapping
    final filtered = <_Tok>[];
    var lastEnd = 0;
    for (final t in tokens) {
      if (t.start < lastEnd) continue;
      filtered.add(t); lastEnd = t.end;
    }
    for (final t in filtered) {
      if (t.start > index) spans.add(TextSpan(text: source.substring(index, t.start)));
      spans.add(TextSpan(text: source.substring(t.start, t.end), style: _style(t.kind)));
      index = t.end;
    }
    if (index < source.length) spans.add(TextSpan(text: source.substring(index)));
    return TextSpan(style: const TextStyle(fontFamily: 'monospace', color: Color(0xFFE5E5E5)), children: spans);
  }

  TextStyle _style(_TokKind kind) => switch (kind) {
        _TokKind.keyword => const TextStyle(color: Color(0xFF2B3E5C)),
        _TokKind.string => const TextStyle(color: Color(0xFF9ECE6A)),
        _TokKind.number => const TextStyle(color: Color(0xFFFF9E64)),
        _TokKind.comment => const TextStyle(color: Color(0xFF8E8E93), fontStyle: FontStyle.italic),
      };
}

class _Tok { _Tok(this.start, this.end, this.kind); final int start; final int end; final _TokKind kind; }
enum _TokKind { keyword, string, number, comment }

// ---------------------------------------------------------------------------
// block segmentation (streaming-safe)
// ---------------------------------------------------------------------------

enum _BlockType { markdown, mathBlock, svg, html }

class _AiBlock { _AiBlock(this.type, this.content); final _BlockType type; final String content; }

final RegExp _fenceRe = RegExp(r'^\s*```');

/// Split content into renderable blocks. Never throws; incomplete trailing
/// blocks fall back to markdown. Skips fenced code blocks when scanning.
List<_AiBlock> _splitBlocks(String input) {
  final out = <_AiBlock>[];
  final lines = input.split('\n');
  final buf = StringBuffer();
  var inFence = false;

  void flushMarkdown() {
    final text = buf.toString();
    if (text.trim().isNotEmpty) out.add(_AiBlock(_BlockType.markdown, text));
    buf.clear();
  }

  var i = 0;
  while (i < lines.length) {
    final line = lines[i];
    if (_fenceRe.hasMatch(line)) inFence = !inFence;
    if (!inFence) {
      final trimmed = line.trim();
      // block LaTeX $$ ... $$
      if (trimmed.startsWith(r'$$')) {
        // single-line $$x$$ (any trailing prose after the close is kept)
        final closeIdx = trimmed.indexOf(r'$$', 2);
        if (closeIdx > 2) {
          flushMarkdown();
          out.add(_AiBlock(_BlockType.mathBlock, trimmed.substring(2, closeIdx)));
          final trailing = trimmed.substring(closeIdx + 2).trim();
          if (trailing.isNotEmpty) out.add(_AiBlock(_BlockType.markdown, trailing));
          i++;
          continue;
        }
        final rest = <String>[trimmed.substring(2)];
        var j = i + 1;
        var closed = false;
        var trailingAfter = '';
        while (j < lines.length) {
          final l = lines[j];
          final idx = l.indexOf(r'$$');
          if (idx != -1) {
            rest.add(l.substring(0, idx));
            trailingAfter = l.substring(idx + 2).trim();
            closed = true; j++; break;
          }
          rest.add(l); j++;
        }
        if (closed) {
          flushMarkdown();
          out.add(_AiBlock(_BlockType.mathBlock, rest.join('\n')));
          if (trailingAfter.isNotEmpty) out.add(_AiBlock(_BlockType.markdown, trailingAfter));
          i = j; continue;
        }
        // incomplete while streaming: keep as markdown
      }
      // block LaTeX \[ ... \]
      if (trimmed.startsWith(r'\[')) {
        final closeIdx = trimmed.indexOf(r'\]', 2);
        if (closeIdx > 2) {
          flushMarkdown();
          out.add(_AiBlock(_BlockType.mathBlock, trimmed.substring(2, closeIdx)));
          final trailing = trimmed.substring(closeIdx + 2).trim();
          if (trailing.isNotEmpty) out.add(_AiBlock(_BlockType.markdown, trailing));
          i++; continue;
        }
        final rest = <String>[trimmed.substring(2)];
        var j = i + 1;
        var closed = false;
        var trailingAfter = '';
        while (j < lines.length) {
          final l = lines[j];
          final idx = l.indexOf(r'\]');
          if (idx != -1) {
            rest.add(l.substring(0, idx));
            trailingAfter = l.substring(idx + 2).trim();
            closed = true; j++; break;
          }
          rest.add(l); j++;
        }
        if (closed) {
          flushMarkdown();
          out.add(_AiBlock(_BlockType.mathBlock, rest.join('\n')));
          if (trailingAfter.isNotEmpty) out.add(_AiBlock(_BlockType.markdown, trailingAfter));
          i = j; continue;
        }
      }
      // SVG block
      if (trimmed.toLowerCase().startsWith('<svg')) {
        final joined = lines.sublist(i).join('\n');
        final end = joined.toLowerCase().indexOf('</svg>');
        if (end != -1) {
          final svg = joined.substring(0, end + '</svg>'.length);
          flushMarkdown(); out.add(_AiBlock(_BlockType.svg, svg));
          // skip consumed lines
          final consumed = svg.split('\n').length;
          i += consumed; continue;
        }
        // incomplete svg while streaming: render nothing yet
        flushMarkdown(); return out;
      }
      // HTML block (a line that starts with an HTML tag and isn't markdown)
      if (_looksLikeHtmlBlock(trimmed) && !inFence) {
        // gather until blank line
        final rest = <String>[line];
        var j = i + 1;
        while (j < lines.length && lines[j].trim().isNotEmpty) { rest.add(lines[j]); j++; }
        flushMarkdown(); out.add(_AiBlock(_BlockType.html, rest.join('\n'))); i = j; continue;
      }
    }
    buf.writeln(line);
    i++;
  }
  flushMarkdown();
  return out;
}

bool _looksLikeHtmlBlock(String trimmed) {
  if (!trimmed.startsWith('<')) return false;
  final tag = RegExp(r'<\s*([a-zA-Z][a-zA-Z0-9]*)').firstMatch(trimmed)?.group(1)?.toLowerCase();
  if (tag == null) return false;
  const htmlTags = <String>{
    'div','span','p','h1','h2','h3','h4','h5','h6','table','thead','tbody','tr','td','th',
    'ul','ol','li','blockquote','pre','code','section','article','figure','figcaption','img','hr','br','a','strong','em','b','i',
  };
  return htmlTags.contains(tag);
}


/// Blinking block cursor shown at the end of a streaming AI response.
class _TypingCursor extends StatefulWidget {
  const _TypingCursor({required this.color});
  final Color color;

  @override
  State<_TypingCursor> createState() => _TypingCursorState();
}

class _TypingCursorState extends State<_TypingCursor> with SingleTickerProviderStateMixin {
  late final AnimationController _c = AnimationController(vsync: this, duration: const Duration(milliseconds: 530))..repeat(reverse: true);

  @override
  void dispose() { _c.dispose(); super.dispose(); }

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.only(top: 2, left: 1, bottom: 2),
      child: FadeTransition(
        opacity: _c,
        child: Container(width: 8, height: 16, color: widget.color),
      ),
    );
  }
}

/// Three-dot typing indicator shown before the first streamed token.
class _TypingIndicator extends StatefulWidget {
  const _TypingIndicator({required this.color});
  final Color color;

  @override
  State<_TypingIndicator> createState() => _TypingIndicatorState();
}

class _TypingIndicatorState extends State<_TypingIndicator> with SingleTickerProviderStateMixin {
  late final AnimationController _c = AnimationController(vsync: this, duration: const Duration(milliseconds: 900))..repeat();

  @override
  void dispose() { _c.dispose(); super.dispose(); }

  @override
  Widget build(BuildContext context) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 6),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: List.generate(3, (i) {
          return AnimatedBuilder(
            animation: _c,
            builder: (_, __) {
              final t = (_c.value - i * 0.2).clamp(0.0, 1.0);
              final opacity = 0.3 + 0.7 * (t < 0.5 ? t * 2 : (1 - t) * 2);
              return Padding(
                padding: const EdgeInsets.symmetric(horizontal: 2),
                child: Opacity(opacity: opacity, child: Container(width: 7, height: 7, decoration: BoxDecoration(color: widget.color, shape: BoxShape.circle))),
              );
            },
          );
        }),
      ),
    );
  }
}


/// Remove emoji / pictographs (no emojis in AI output). Keeps text hierarchy.
final RegExp _emojiRe = RegExp(
  '[\u{1F000}-\u{1FAFF}\u{1F300}-\u{1F6FF}\u{1F900}-\u{1F9FF}\u{1FA70}-\u{1FAFF}\u{2600}-\u{27BF}\u{2190}-\u{21FF}\u{2B00}-\u{2BFF}\u{FE00}-\u{FE0F}\u{200D}\u{2122}\u{2139}\u{00A9}\u{00AE}]',
  unicode: true,
);

String _stripEmojis(String input) => input.replaceAll(_emojiRe, '').replaceAll(RegExp(r'[ \t]+\n'), '\n');
