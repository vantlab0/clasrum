import 'package:html/dom.dart' as dom;
import 'package:html/parser.dart' as html_parser;
import 'package:xml/xml.dart';

/// Sanitization for AI-generated HTML and SVG.
///
/// Model output is untrusted. We never execute scripts, never permit local
/// file access, never permit arbitrary navigation, strip event handlers and
/// dangerous URLs, and render on native widgets (no unrestricted WebView).
class AiContentSanitizer {
  AiContentSanitizer._();

  // ------------------------------------------------------------------ HTML

  /// Tags safe to render. Everything else is unwrapped or dropped.
  static const Set<String> _allowedHtmlTags = <String>{
    'a', 'abbr', 'b', 'blockquote', 'br', 'code', 'del', 'div', 'em', 'figure',
    'figcaption', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'hr', 'i', 'img', 'li',
    'ol', 'p', 'pre', 's', 'span', 'strong', 'sub', 'sup', 'table', 'tbody', 'font',
    'td', 'tfoot', 'th', 'thead', 'tr', 'u', 'ul', 'section', 'article',
  };

  /// Tags removed entirely (with contents) — scripts, styling, embeds, forms.
  static const Set<String> _dropHtmlTags = <String>{
    'script', 'style', 'iframe', 'object', 'embed', 'applet', 'form', 'input',
    'button', 'textarea', 'select', 'option', 'link', 'meta', 'base', 'noscript',
    'svg', // SVG handled separately by sanitizeSvg; not embedded in HTML here
    'template', 'audio', 'video', 'source', 'track', 'math',
  };

  /// Attributes allowed on rendered elements. No `on*`, no `style` injection.
  static const Set<String> _allowedHtmlAttrs = <String>{
    'href', 'title', 'alt', 'src', 'colspan', 'rowspan', 'align', 'width', 'height', 'color', 'size',
  };

  static String sanitizeHtml(String input) {
    if (input.trim().isEmpty) return '';
    dom.DocumentFragment fragment;
    try {
      fragment = html_parser.parseFragment(input);
    } catch (_) {
      return _escape(input);
    }
    final buffer = StringBuffer();
    for (final node in fragment.nodes) {
      _writeNode(buffer, node);
    }
    return buffer.toString();
  }

  static void _writeNode(StringBuffer out, dom.Node node) {
    if (node is dom.Text) {
      out.write(_escape(node.text));
      return;
    }
    if (node is! dom.Element) return; // comments etc dropped
    final tag = node.localName?.toLowerCase() ?? '';
    if (_dropHtmlTags.contains(tag)) return;
    if (!_allowedHtmlTags.contains(tag)) {
      // unwrap unknown tags, keep safe children
      for (final child in node.nodes) {
        _writeNode(out, child);
      }
      return;
    }
    out.write('<$tag');
    node.attributes.forEach((name, value) {
      final attr = name.toString().toLowerCase();
      if (attr.startsWith('on')) return; // event handlers
      if (attr == 'style') return;
      if (!_allowedHtmlAttrs.contains(attr)) return;
      if (attr == 'href') {
        if (!isSafeLinkUrl(value)) return;
      }
      if (attr == 'src') {
        if (!isSafeImageUrl(value)) return;
      }
      out.write(' $attr="${_escapeAttr(value)}"');
    });
    out.write('>');
    for (final child in node.nodes) {
      _writeNode(out, child);
    }
    out.write('</$tag>');
  }

  static String _escape(String s) =>
      s.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
  static String _escapeAttr(String s) => _escape(s).replaceAll('"', '&quot;');

  // ------------------------------------------------------------------- SVG

  static const Set<String> _allowedSvgTags = <String>{
    'svg', 'g', 'path', 'rect', 'circle', 'ellipse', 'line', 'polyline',
    'polygon', 'text', 'tspan', 'defs', 'linearGradient', 'radialGradient',
    'stop', 'clipPath', 'mask', 'title', 'desc', 'symbol', 'use', 'marker',
  };
  static const Set<String> _dropSvgTags = <String>{
    'script', 'foreignObject', 'a', 'animate', 'set', 'animateTransform',
    'animateMotion', 'image', 'iframe', 'style',
  };

  /// Sanitize an SVG document string; returns safe SVG or empty string.
  static String sanitizeSvg(String input) {
    final trimmed = input.trim();
    if (trimmed.isEmpty) return '';
    XmlDocument doc;
    try {
      // AI sometimes wraps svg in markdown; extract the <svg>...</svg> span.
      final start = trimmed.toLowerCase().indexOf('<svg');
      final end = trimmed.toLowerCase().lastIndexOf('</svg>');
      var source = trimmed;
      if (start != -1 && end != -1) {
        source = trimmed.substring(start, end + '</svg>'.length);
      }
      doc = XmlDocument.parse(source);
    } catch (_) {
      return '';
    }
    final root = doc.rootElement;
    if (root.name.local.toLowerCase() != 'svg') return '';
    final out = StringBuffer();
    _writeSvg(out, root);
    return out.toString();
  }

  static void _writeSvg(StringBuffer out, XmlElement el) {
    final tag = el.name.local;
    if (_dropSvgTags.contains(tag)) return;
    if (!_allowedSvgTags.contains(tag)) {
      for (final child in el.childElements) {
        _writeSvg(out, child);
      }
      return;
    }
    out.write('<$tag');
    for (final attr in el.attributes) {
      final name = attr.name.local;
      final lower = name.toLowerCase();
      if (lower.startsWith('on')) continue; // event handlers
      if (lower == 'href' || lower == 'xlink:href') {
        // only allow local fragment refs like #id; never external/scripts
        if (!attr.value.trim().startsWith('#')) continue;
      }
      if (lower == 'style') continue;
      out.write(' $name="${_escapeAttr(attr.value)}"');
    }
    final children = el.childElements.toList();
    final text = el.children.whereType<XmlText>().map((t) => t.value).join();
    if (children.isEmpty && text.isEmpty) {
      out.write('/>');
      return;
    }
    out.write('>');
    out.write(_escape(text));
    for (final child in children) {
      _writeSvg(out, child);
    }
    out.write('</$tag>');
  }

  // --------------------------------------------------------------- URLs

  static const List<String> _blockedSchemes = <String>[
    'javascript:', 'vbscript:', 'data:text/html', 'file:', 'about:', 'blob:',
    'filesystem:', 'intent:', 'android-app:', 'content:',
  ];

  static bool _hasBlockedScheme(String url) {
    final v = url.trim().toLowerCase();
    for (final b in _blockedSchemes) {
      if (v.startsWith(b)) return true;
    }
    return false;
  }

  /// Safe outbound link: http(s) only (plus in-page anchors); no JS/file.
  static bool isSafeLinkUrl(String url) {
    final v = url.trim();
    if (v.isEmpty) return false;
    if (v.startsWith('#')) return true;
    if (_hasBlockedScheme(v)) return false;
    final lower = v.toLowerCase();
    return lower.startsWith('http://') || lower.startsWith('https://');
  }

  /// Safe image source: https/http, data:image, relative; never file/js.
  static bool isSafeImageUrl(String url) {
    final v = url.trim();
    if (v.isEmpty) return false;
    if (_hasBlockedScheme(v)) return false;
    final lower = v.toLowerCase();
    if (lower.startsWith('file:')) return false;
    if (lower.startsWith('data:')) return lower.startsWith('data:image/');
    if (lower.startsWith('http://') || lower.startsWith('https://')) return true;
    // relative URLs are resolved against the app origin; block localhost escapes
    return !lower.contains('localhost') && !lower.contains('127.0.0.1');
  }

  /// Hosts we treat as known-good free/legit educational image sources
  /// (attribution still required by their licenses; nothing is invented).
  static const List<String> knownFreeImageHosts = <String>[
    'unsplash.com', 'images.unsplash.com',
    'pexels.com', 'images.pexels.com',
    'wikimedia.org', 'commons.wikimedia.org', 'upload.wikimedia.org',
  ];
}
