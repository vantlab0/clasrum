import 'dart:math' as math;
import 'dart:ui' show Color;

/// Board palette (whiteboard theme).
///
/// Teaching text uses dark ink roles for readability on a white board.
/// Diagrams/visuals use saturated illustration colors with good contrast.
class ChalkPalette {
  const ChalkPalette._();

  /// Whiteboard background.
  static const Color board = Color(0xFFFAFAF8);

  /// Frame/edge color around the board (kept for compatibility; not drawn).
  static const Color frame = Color(0xFFFAFAF8);
  static const Color frameInner = Color(0xFFFAFAF8);

  // -- teaching text ink ----------------------------------------------------

  static const Color primary = Color(0xFF1F1F1F);
  static const Color secondary = Color(0xFF5F6368);
  static const Color blue = Color(0xFF1A56DB);
  static const Color yellow = Color(0xFFB45309);
  static const Color red = Color(0xFFDC2626);
  static const Color green = Color(0xFF15803D);

  /// Hex alternatives for the ink roles.
  static const Map<String, String> hexByRole = <String, String>{
    'primary': '#1F1F1F',
    'secondary': '#5F6368',
    'blue': '#1A56DB',
    'yellow': '#B45309',
    'red': '#DC2626',
    'green': '#15803D',
  };

  static const Map<String, Color> colorsByRole = <String, Color>{
    'primary': primary,
    'secondary': secondary,
    'blue': blue,
    'yellow': yellow,
    'red': red,
    'green': green,
  };

  // -- illustration palette (whiteboard-safe) -------------------------------

  /// Approved, high-contrast colours for visuals on white board.
  static const Map<String, Color> illustrationColors = <String, Color>{
    'cyan': Color(0xFF0891B2),
    'blue': Color(0xFF2563EB),
    'violet': Color(0xFF7C3AED),
    'coral': Color(0xFFDC2626),
    'yellow': Color(0xFFD97706),
    'lime': Color(0xFF65A30D),
    'orange': Color(0xFFEA580C),
    'pink': Color(0xFFDB2777),
    'teal': Color(0xFF0F766E),
  };

  static const List<String> illustrationRoles = <String>[
    'cyan',
    'blue',
    'violet',
    'coral',
    'yellow',
    'lime',
    'orange',
    'pink',
    'teal',
  ];

  /// Legacy roles/names accepted from older events and prompts, remapped to a
  /// visible illustration role.
  static const Map<String, String> illustrationAliases = <String, String>{
    'primary': 'blue',
    'secondary': 'teal',
    'blue': 'blue',
    'electric_blue': 'blue',
    'electricblue': 'blue',
    'yellow': 'yellow',
    'red': 'coral',
    'coral': 'coral',
    'green': 'lime',
    'lime': 'lime',
    'cyan': 'cyan',
    'violet': 'violet',
    'purple': 'violet',
    'orange': 'orange',
    'pink': 'pink',
    'teal': 'teal',
    'white': 'blue',
    'black': 'blue',
    'gray': 'teal',
    'grey': 'teal',
  };

  /// Deterministic complementary colour for index-based diagram parts.
  static Color illustrationForIndex(int index) =>
      illustrationColors[illustrationRoles[index % illustrationRoles.length]]!;

  /// True only for an exact approved illustration hex.
  static bool isApprovedIllustrationHex(Object? value) {
    if (value is! String) return false;
    final raw = value.trim().toUpperCase();
    return illustrationColors.values.any((color) => _hex(color) == raw);
  }

  /// Resolve a palette role or an explicit `#RRGGBB` / `#AARRGGBB` string for
  /// teaching text. Unknown values use [fallback]. Never throws.
  static const Map<String, Color> _legacyLightToInk = <String, Color>{
    '#F2F0E8': primary,
    '#A8A79E': secondary,
    '#9CC9E3': blue,
    '#E8D58C': yellow,
    '#E39C9C': red,
    '#A9D3A0': green,
    '#FFFFFF': primary,
    '#000000': primary,
  };

  static Color resolve(Object? value, {Color fallback = primary}) {
    if (value == null) return fallback;
    if (value is Color) return value;
    final raw = value.toString().trim();
    if (raw.isEmpty) return fallback;
    final role = colorsByRole[raw.toLowerCase()];
    if (role != null) return role;
    final hex = raw.startsWith('#') ? raw.substring(1) : raw;
    if (hex.length == 6 || hex.length == 8) {
      final parsed = int.tryParse(hex, radix: 16);
      if (parsed != null) {
        final color = Color(hex.length == 6 ? 0xFF000000 | parsed : parsed);
        // Map old blackboard-light chalk colors to dark ink for whiteboard.
        final legacy = _legacyLightToInk[_hex(color)];
        return legacy ?? color;
      }
    }
    return fallback;
  }

  /// Resolve an illustration colour safely.
  ///
  /// Palette roles pass through. Legacy names map to a visible counterpart.
  /// Any provided hex is snapped to the closest approved colour so very-light
  /// (invisible on whiteboard) inputs are still readable. Never throws.
  static Color resolveIllustration(
    Object? value, {
    String fallbackRole = 'blue',
  }) {
    final fallback = illustrationColors[fallbackRole] ?? illustrationColors['blue']!;
    if (value is Color) {
      return _nearestIllustration(value);
    }
    if (value == null) return fallback;
    final raw = value.toString().trim();
    if (raw.isEmpty) return fallback;
    final alias = illustrationAliases[raw.toLowerCase()];
    if (alias != null) return illustrationColors[alias]!;
    final approved = illustrationColors[raw.toUpperCase()];
    if (approved != null) return approved;
    final hex = raw.startsWith('#') ? raw.substring(1) : raw;
    final parsed = hex.length == 6 ? int.tryParse(hex, radix: 16) : null;
    if (parsed == null) return fallback;
    return _nearestIllustration(Color(0xFF000000 | parsed));
  }

  static Color _nearestIllustration(Color color) {
    var best = illustrationColors['blue']!;
    var bestDistance = double.infinity;
    for (final candidate in illustrationColors.values) {
      final distance = 2.0 * math.pow(color.r - candidate.r, 2) +
          3.0 * math.pow(color.g - candidate.g, 2) +
          math.pow(color.b - candidate.b, 2);
      if (distance < bestDistance) {
        bestDistance = distance;
        best = candidate;
      }
    }
    return best;
  }

  static String _hex(Color color) =>
      '#${(color.toARGB32() & 0xFFFFFF).toRadixString(16).toUpperCase().padLeft(6, '0')}';

  /// Resolve with an alpha multiplier.
  static Color withOpacity(Color color, double opacity) =>
      color.withValues(alpha: color.a * opacity.clamp(0.0, 1.0));

  /// Named color roles that can be used verbatim by renderers.
  static const List<Color> all = <Color>[
    primary,
    secondary,
    blue,
    yellow,
    red,
    green,
  ];
}
