import 'package:flutter/gestures.dart';
import 'package:flutter/material.dart';
import 'package:html/dom.dart' as dom;
import 'package:html/parser.dart' as html_parser;
import 'package:url_launcher/url_launcher.dart';

import '../../core/theme.dart';
import 'ai_content_sanitizer.dart';

/// Minimal safe renderer for SANITIZED HTML on native Flutter widgets.
/// Input is already passed through [AiContentSanitizer.sanitizeHtml]; this
/// renderer adds a second layer of safety. No WebView, no scripts.
class AiHtmlRenderer extends StatelessWidget {
  const AiHtmlRenderer({super.key, required this.html, this.color});
  final String html;
  final Color? color;

  @override
  Widget build(BuildContext context) {
    final safe = AiContentSanitizer.sanitizeHtml(html);
    if (safe.trim().isEmpty) return const SizedBox.shrink();
    final fragment = html_parser.parseFragment(safe);
    final color = this.color ?? AppColors.white;
    final children = <Widget>[];
    for (final node in fragment.nodes) {
      final w = _renderBlock(node, color);
      if (w != null) children.add(w);
    }
    return Column(crossAxisAlignment: CrossAxisAlignment.start, mainAxisSize: MainAxisSize.min, children: children);
  }

  Widget? _renderBlock(dom.Node node, Color color) {
    if (node is dom.Text) {
      final t = node.text.trim();
      if (t.isEmpty) return null;
      return _para(TextSpan(text: node.text, style: TextStyle(color: color, fontSize: 15, height: 1.5)));
    }
    if (node is! dom.Element) return null;
    final tag = node.localName?.toLowerCase() ?? '';
    switch (tag) {
      case 'h1': return _heading(node, color, 22);
      case 'h2': return _heading(node, color, 19);
      case 'h3': return _heading(node, color, 17);
      case 'h4': case 'h5': case 'h6': return _heading(node, color, 15);
      case 'p': case 'div': case 'section': case 'article': case 'figcaption':
        return _para(_inline(node, color));
      case 'br': return const SizedBox(height: 8);
      case 'hr': return const Padding(padding: EdgeInsets.symmetric(vertical: 8), child: Divider());
      case 'blockquote':
        return Container(
          margin: const EdgeInsets.symmetric(vertical: 8),
          padding: const EdgeInsets.only(left: 12),
          decoration: BoxDecoration(border: Border(left: BorderSide(color: AppColors.primary, width: 3))),
          child: _para(_inline(node, color.withValues(alpha: 0.85))),
        );
      case 'pre':
        return Container(
          margin: const EdgeInsets.symmetric(vertical: 8),
          padding: const EdgeInsets.all(12),
          width: double.infinity,
          decoration: BoxDecoration(color: AppColors.surfaceHigh, borderRadius: BorderRadius.circular(10)),
          child: Text(node.text, style: TextStyle(color: color, fontFamily: 'monospace', fontSize: 13)),
        );
      case 'ul': return _list(node, color, ordered: false);
      case 'ol': return _list(node, color, ordered: true);
      case 'table': return _table(node, color);
      case 'img': return _image(node);
      default:
        return _para(_inline(node, color));
    }
  }

  Widget _heading(dom.Element node, Color color, double size) => Padding(
        padding: const EdgeInsets.only(top: 8, bottom: 4),
        child: Text.rich(_inline(node, color, baseStyle: TextStyle(color: color, fontSize: size, fontWeight: FontWeight.bold, height: 1.3))),
      );

  Widget _para(InlineSpan span) => Padding(padding: const EdgeInsets.only(bottom: 8), child: Text.rich(span));

  Widget _list(dom.Element node, Color color, {required bool ordered}) {
    final items = node.children.where((e) => e.localName?.toLowerCase() == 'li').toList();
    return Padding(
      padding: const EdgeInsets.only(left: 8, bottom: 8),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          for (var i = 0; i < items.length; i++)
            Padding(
              padding: const EdgeInsets.only(bottom: 4),
              child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: <Widget>[
                SizedBox(width: 18, child: Text(ordered ? '${i + 1}.' : '•', style: TextStyle(color: color))),
                Expanded(child: Text.rich(_inline(items[i], color))),
              ]),
            ),
        ],
      ),
    );
  }

  Widget _table(dom.Element node, Color color) {
    final rows = <List<InlineSpan>>[];
    for (final tr in node.querySelectorAll('tr')) {
      final cells = tr.children.where((e) => ['td', 'th'].contains(e.localName?.toLowerCase())).toList();
      rows.add(cells.map((c) => _inline(c, color, baseStyle: TextStyle(color: color, fontWeight: c.localName?.toLowerCase() == 'th' ? FontWeight.bold : FontWeight.normal))).toList());
    }
    if (rows.isEmpty) return const SizedBox.shrink();
    final cols = rows.map((r) => r.length).fold<int>(0, (a, b) => a > b ? a : b);
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 8),
      child: SingleChildScrollView(
        scrollDirection: Axis.horizontal,
        child: Table(
          border: TableBorder.all(color: AppColors.border),
          defaultColumnWidth: const IntrinsicColumnWidth(),
          children: <TableRow>[
            for (final r in rows)
              TableRow(children: <Widget>[
                for (var i = 0; i < cols; i++)
                  Padding(padding: const EdgeInsets.all(8), child: Text.rich(i < r.length ? r[i] : const TextSpan(text: ''))),
              ]),
          ],
        ),
      ),
    );
  }

  Widget _image(dom.Element node) {
    final src = node.attributes['src'] ?? '';
    if (!AiContentSanitizer.isSafeImageUrl(src)) return const SizedBox.shrink();
    final alt = node.attributes['alt'] ?? '';
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 8),
      child: ClipRRect(
        borderRadius: BorderRadius.circular(12),
        child: Image.network(src, errorBuilder: (_, __, ___) => alt.isEmpty ? const SizedBox.shrink() : Text(alt)),
      ),
    );
  }

  InlineSpan _inline(dom.Node node, Color color, {TextStyle? baseStyle}) {
    final base = baseStyle ?? TextStyle(color: color, fontSize: 15, height: 1.5);
    if (node is dom.Text) return TextSpan(text: node.text, style: base);
    if (node is! dom.Element) return const TextSpan(text: '');
    final tag = node.localName?.toLowerCase() ?? '';
    final children = node.nodes.map((c) => _inline(c, color, baseStyle: base)).toList();
    switch (tag) {
      case 'b': case 'strong': return TextSpan(children: children, style: base.copyWith(fontWeight: FontWeight.bold));
      case 'i': case 'em': return TextSpan(children: children, style: base.copyWith(fontStyle: FontStyle.italic));
      case 'u': return TextSpan(children: children, style: base.copyWith(decoration: TextDecoration.underline));
      case 's': case 'del': return TextSpan(children: children, style: base.copyWith(decoration: TextDecoration.lineThrough));
      case 'code': return TextSpan(children: children, style: base.copyWith(fontFamily: 'monospace', backgroundColor: AppColors.surfaceHigh));
      case 'sub': return TextSpan(children: children, style: base.copyWith(fontSize: (base.fontSize ?? 15) * 0.75));
      case 'sup': return TextSpan(children: children, style: base.copyWith(fontSize: (base.fontSize ?? 15) * 0.75));
      case 'a':
        final href = node.attributes['href'] ?? '';
        final safe = AiContentSanitizer.isSafeLinkUrl(href);
        return TextSpan(
          children: children,
          style: base.copyWith(color: AppColors.primary, decoration: safe ? TextDecoration.underline : null),
          recognizer: safe ? _LinkRecognizer(href) : null,
        );
      case 'font':
        final c = _parseColor(node.attributes['color']);
        final sz = double.tryParse(node.attributes['size'] ?? '');
        return TextSpan(children: children, style: base.copyWith(color: c ?? base.color, fontSize: sz ?? base.fontSize));
      case 'br': return const TextSpan(text: '\n');
      default: return TextSpan(children: children, style: base);
    }
  }
}

class _LinkRecognizer extends TapGestureRecognizer {
  _LinkRecognizer(String href) {
    onTap = () async {
      if (!AiContentSanitizer.isSafeLinkUrl(href)) return;
      final uri = Uri.tryParse(href);
      if (uri == null) return;
      if (uri.scheme != 'http' && uri.scheme != 'https' && !href.startsWith('#')) return;
      try { await launchUrl(uri, mode: LaunchMode.externalApplication); } catch (_) {}
    };
  }
}


Color? _parseColor(String? raw) {
  if (raw == null) return null;
  var v = raw.trim().toLowerCase();
  if (v.isEmpty) return null;
  const named = <String, int>{
    'white': 0xFFFFFFFF, 'black': 0xFF000000, 'red': 0xFFFF0000, 'green': 0xFF008000,
    'blue': 0xFF0000FF, 'yellow': 0xFFFFFF00, 'orange': 0xFFFFA500, 'purple': 0xFF800080,
    'gray': 0xFF808080, 'grey': 0xFF808080, 'primary': 0xFF2B3E5C,
  };
  if (named.containsKey(v)) return Color(named[v]!);
  if (v.startsWith('#')) {
    var hex = v.substring(1);
    if (hex.length == 3) { hex = hex.split('').map((c) => c + c).join(); }
    if (hex.length == 6) { hex = 'ff' + hex; }
    if (hex.length == 8) {
      final n = int.tryParse(hex, radix: 16);
      if (n != null) return Color(n);
    }
  }
  return null;
}
