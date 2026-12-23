import 'dart:ui';

import 'package:flutter/material.dart';

import '../theme.dart';

/// App-wide translucent popup modal menu: small rounded corners, frosted
/// white/translucent surface, soft animation. Use instead of `PopupMenuButton` /
/// `DropdownButton` popups.
class TranslucentPopup {
  TranslucentPopup._();
}

/// One menu action.
class TranslucentMenuItem {
  const TranslucentMenuItem({
    required this.label,
    this.icon,
    this.value,
    this.destructive = false,
    this.selected = false,
  });

  final String label;
  final IconData? icon;
  final Object? value;
  final bool destructive; // red text
  final bool selected;
}

/// Show a small rounded translucent popup modal menu centered/small.
/// Returns the chosen [TranslucentMenuItem.value], or null if dismissed.
Future<T?> showTranslucentMenu<T>({
  required BuildContext context,
  required List<TranslucentMenuItem> items,
  String? title,
  double maxWidth = 320,
}) {
  return showGeneralDialog<T>(
    context: context,
    barrierDismissible: true,
    barrierLabel: 'Dismiss',
    barrierColor: Colors.black.withValues(alpha: 0.18),
    transitionDuration: const Duration(milliseconds: 200),
    pageBuilder: (ctx, a, b) => const SizedBox.shrink(),
    transitionBuilder: (ctx, animation, secondary, child) {
      final curved = CurvedAnimation(parent: animation, curve: Curves.easeOutCubic, reverseCurve: Curves.easeInCubic);
      return FadeTransition(
        opacity: curved,
        child: ScaleTransition(
          scale: Tween<double>(begin: 0.94, end: 1.0).animate(curved),
          child: _TranslucentMenuDialog<T>(items: items, title: title, maxWidth: maxWidth),
        ),
      );
    },
  );
}

class _TranslucentMenuDialog<T> extends StatelessWidget {
  const _TranslucentMenuDialog({
    required this.items,
    this.title,
    required this.maxWidth,
    this.anchored = false,
    this.showChevron = false,
  });
  final List<TranslucentMenuItem> items;
  final String? title;
  final double maxWidth;
  final bool showChevron;

  /// True when positioned against an anchor button: skip the screen-centre
  /// padding so the menu sits exactly at the anchored position.
  final bool anchored;

  @override
  Widget build(BuildContext context) {
    final menu = ClipRRect(
      borderRadius: BorderRadius.circular(18),
      child: BackdropFilter(
        filter: ImageFilter.blur(sigmaX: 16, sigmaY: 16),
        child: Material(
          color: Colors.transparent,
          child: Container(
            constraints: BoxConstraints(maxWidth: maxWidth),
                decoration: BoxDecoration(
                  // translucent white / frosted
                  color: Colors.white.withValues(alpha: 0.92),
                  borderRadius: BorderRadius.circular(18),
                  border: Border.all(color: Colors.white.withValues(alpha: 0.85), width: 1),
                  boxShadow: <BoxShadow>[
                    BoxShadow(color: AppColors.primary.withValues(alpha: 0.16), blurRadius: 24, offset: const Offset(0, 8)),
                  ],
                ),
                child: Column(
                  mainAxisSize: MainAxisSize.min,
                  crossAxisAlignment: CrossAxisAlignment.stretch,
                  children: <Widget>[
                    if (title != null) ...[
                      Padding(
                        padding: const EdgeInsets.fromLTRB(16, 14, 16, 10),
                        child: Text(title!, maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(color: AppColors.primary, fontSize: 14, fontWeight: FontWeight.w600)),
                      ),
                      Divider(height: 1, color: AppColors.primary.withValues(alpha: 0.08)),
                    ] else
                      const SizedBox(height: 8),
                    for (var i = 0; i < items.length; i++) _row(context, items[i], i),
                    const SizedBox(height: 8),
                  ],
                ),
              ),
            ),
          ),
        );
    if (anchored) return menu;
    return Center(
      child: Padding(
        padding: const EdgeInsets.symmetric(horizontal: 32, vertical: 24),
        child: menu,
      ),
    );
  }

  Widget _row(BuildContext context, TranslucentMenuItem item, int i) {
    final color = item.destructive ? Colors.redAccent : AppColors.primary;
    return Material(
      color: Colors.transparent,
      child: InkWell(
        onTap: () => Navigator.of(context).pop<T>(item.value as T?),
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
          child: Row(
            children: <Widget>[
              if (item.icon != null) ...[Icon(item.icon, size: 19, color: color), const SizedBox(width: 12)],
              Expanded(child: Text(item.label, style: TextStyle(color: color, fontSize: 15, fontWeight: FontWeight.w500))),
              if (showChevron)
                const Icon(Icons.chevron_right, size: 18, color: AppColors.primary)
              else if (item.selected)
                const Icon(Icons.check, size: 18, color: AppColors.primary),
            ],
          ),
        ),
      ),
    );
  }
}


/// Anchored variant: positions the translucent menu **above** the anchor button
/// (used for per-card three-dot menus) instead of centering on screen.
Future<T?> showTranslucentMenuAnchored<T>({
  required BuildContext context,
  required List<TranslucentMenuItem> items,
  String? title,
  double maxWidth = 240,
  bool showChevron = false,
}) {
  final overlay = Overlay.of(context).context.findRenderObject() as RenderBox?;
  final box = context.findRenderObject() as RenderBox?;
  Rect rect = const Rect.fromLTWH(0, 0, 0, 0);
  if (overlay != null && box != null) {
    final topLeft = box.localToGlobal(Offset.zero, ancestor: overlay);
    rect = topLeft & box.size;
  }
  final screenW = MediaQuery.of(context).size.width;
  final left = (rect.left + rect.width - maxWidth).clamp(8.0, (screenW - maxWidth - 8).clamp(8.0, double.infinity));
  return showGeneralDialog<T>(
    context: context,
    barrierDismissible: true,
    barrierLabel: 'Dismiss',
    barrierColor: Colors.transparent,
    transitionDuration: const Duration(milliseconds: 200),
    pageBuilder: (ctx, a, b) => const SizedBox.shrink(),
    transitionBuilder: (ctx, animation, secondary, child) {
      final curved = CurvedAnimation(parent: animation, curve: Curves.easeOutCubic, reverseCurve: Curves.easeInCubic);
      // anchor just above the three-dot button
      return Stack(
        children: [
          Positioned.fill(child: GestureDetector(behavior: HitTestBehavior.opaque, onTap: () => Navigator.of(ctx).pop(), child: const SizedBox.expand())),
          Positioned(
            left: left,
            bottom: (MediaQuery.of(ctx).size.height - rect.top + 8).clamp(8.0, double.infinity),
            child: FadeTransition(
              opacity: curved,
              child: ScaleTransition(
                scale: Tween<double>(begin: 0.94, end: 1.0).animate(curved),
                alignment: Alignment.bottomRight,
                child: _TranslucentMenuDialog<T>(
                  items: items,
                  title: title,
                  maxWidth: maxWidth,
                  anchored: true,
                  showChevron: showChevron,
                ),
              ),
            ),
          ),
        ],
      );
    },
  );
}
