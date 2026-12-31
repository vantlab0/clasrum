import 'dart:ui';

import 'package:flutter/material.dart';

import '../theme.dart';
import 'clasrum_icons.dart';

/// Frosted-glass surface with a hairline edge and realistic, restrained shadow.
///
/// `light: false` (default) keeps the original black glass used throughout the
/// app. `light: true` produces the premium white frosted material used on the
/// home screen and its sheets: translucent white, silver hairline, soft dark
/// shadow. Both variants share the same API so no call site needs to change.
class GlassContainer extends StatelessWidget {
  const GlassContainer({
    super.key,
    required this.child,
    this.padding,
    this.margin,
    this.radius = AppRadius.lg,
    this.borderOpacity = 0.65,
    this.blurSigma = 22,
    this.backgroundOpacity,
    this.borderColor,
    this.color,
    this.light = false,
  });

  final Widget child;
  final EdgeInsetsGeometry? padding;
  final EdgeInsetsGeometry? margin;
  final double radius;
  final double borderOpacity;
  final double blurSigma;
  final double? backgroundOpacity;
  final Color? borderColor;
  final Color? color;
  final bool light;

  @override
  Widget build(BuildContext context) {
    final base = color ?? (light ? AppColors.pureWhite : AppColors.surface);
    final border = borderColor ?? (light ? AppColors.pureWhite : AppColors.border);
    // Light glass stays translucent but substantial; dark glass remains in its
    // original frosted range so existing screens are visually unchanged.
    final double requestedFill = backgroundOpacity ?? (light ? 0.78 : 0.38);
    final double fill = light
        ? requestedFill.clamp(0.32, 0.96)
        : requestedFill.clamp(0.18, 0.62);
    // Dark glass historically enforced a minimum frost of 18 sigma. Light
    // glass allows a gentler blur to avoid unnecessary compositing cost.
    final double effectiveBlur =
        light ? blurSigma : (blurSigma > 0 && blurSigma < 18 ? 18.0 : blurSigma);
    Widget content = Container(
      padding: padding,
      decoration: BoxDecoration(
        color: base.withValues(alpha: fill),
        borderRadius: BorderRadius.circular(radius),
        border: Border.all(
          color: border.withValues(alpha: borderOpacity),
          width: light ? 1.0 : 1.2,
        ),
        boxShadow: light ? AppShadows.lightGlass : <BoxShadow>[
          BoxShadow(
            color: AppColors.accent.withValues(alpha: 0.55),
            blurRadius: 28,
            offset: const Offset(0, 10),
          ),
        ],
      ),
      child: child,
    );
    if (effectiveBlur > 0) {
      content = ClipRRect(
        borderRadius: BorderRadius.circular(radius),
        child: BackdropFilter(
          filter: ImageFilter.blur(
            sigmaX: effectiveBlur,
            sigmaY: effectiveBlur,
          ),
          child: content,
        ),
      );
    } else {
      content = ClipRRect(
        borderRadius: BorderRadius.circular(radius),
        child: content,
      );
    }
    if (margin != null) {
      return Padding(padding: margin!, child: content);
    }
    return content;
  }
}

/// Circular/squircle glass icon button for compact actions.
class GlassIconButton extends StatelessWidget {
  const GlassIconButton({
    super.key,
    required this.icon,
    required this.onPressed,
    this.size = 44,
    this.iconSize = 20,
    this.tooltip,
    this.backgroundOpacity,
    this.borderOpacity = 0.6,
    this.blurSigma = 20,
    this.iconColor,
    this.light = false,
  });

  final ClasrumIconKind icon;
  final VoidCallback? onPressed;
  final double size;
  final double iconSize;
  final String? tooltip;
  final double? backgroundOpacity;
  final double borderOpacity;
  final double blurSigma;
  final Color? iconColor;
  final bool light;

  @override
  Widget build(BuildContext context) {
    final button = SizedBox(
      width: size,
      height: size,
      child: GlassContainer(
        radius: size / 2,
        padding: EdgeInsets.zero,
        blurSigma: blurSigma,
        backgroundOpacity: backgroundOpacity ?? (light ? 0.78 : 0.42),
        borderOpacity: borderOpacity,
        light: light,
        child: Material(
          type: MaterialType.transparency,
          child: InkWell(
            onTap: onPressed,
            customBorder: const CircleBorder(),
            child: Center(
              child: ClasrumIcon(
                icon,
                size: iconSize,
                color: iconColor ??
                    (light ? AppColors.darkGraphite : AppColors.white),
              ),
            ),
          ),
        ),
      ),
    );
    if (tooltip == null || tooltip!.isEmpty) return button;
    return Tooltip(message: tooltip!, child: button);
  }
}

/// Compact glass-styled modal/dialog surface.
class GlassModal extends StatelessWidget {
  const GlassModal({
    super.key,
    required this.child,
    this.padding = const EdgeInsets.all(AppSpacing.xl),
    this.radius = AppRadius.xl,
    this.light = false,
  });

  final Widget child;
  final EdgeInsetsGeometry padding;
  final double radius;
  final bool light;

  @override
  Widget build(BuildContext context) {
    return Dialog(
      backgroundColor: Colors.transparent,
      elevation: 0,
      insetPadding: const EdgeInsets.symmetric(horizontal: 20, vertical: 24),
      child: GlassContainer(
        radius: radius,
        padding: padding,
        blurSigma: light ? 22 : 28,
        backgroundOpacity: light ? 0.96 : 0.62,
        borderOpacity: light ? 0.9 : 0.7,
        light: light,
        child: child,
      ),
    );
  }

  static Future<T?> show<T>(
    BuildContext context, {
    required Widget child,
    bool light = false,
  }) {
    return showDialog<T>(
      context: context,
      barrierColor: Colors.black.withValues(alpha: 0.55),
      builder: (_) => GlassModal(light: light, child: child),
    );
  }
}

/// Primary action button — pure black glass with a hairline frost edge.
class PrimaryActionButton extends StatelessWidget {
  const PrimaryActionButton({
    super.key,
    required this.onPressed,
    required this.label,
    this.icon,
    this.compact = false,
  });

  final VoidCallback? onPressed;
  final String label;
  final ClasrumIconKind? icon;
  final bool compact;

  @override
  Widget build(BuildContext context) {
    final style = FilledButton.styleFrom(
      backgroundColor: AppColors.accent,
      foregroundColor: AppColors.white,
      side: BorderSide(color: AppColors.glassTint.withValues(alpha: 0.22)),
      minimumSize: Size(compact ? 0 : 64, compact ? 40 : 48),
      padding: EdgeInsets.symmetric(
        horizontal: compact ? 14 : 20,
        vertical: compact ? 10 : 14,
      ),
      textStyle: TextStyle(
        fontSize: compact ? 13 : 14,
        fontWeight: FontWeight.w600,
      ),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(compact ? 12 : AppRadius.md),
      ),
    );
    if (icon != null) {
      return FilledButton(
        onPressed: onPressed,
        style: style,
        child: Row(
          mainAxisSize: MainAxisSize.min,
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            ClasrumIcon(icon!, size: compact ? 16 : 18, color: AppColors.white),
            const SizedBox(width: 8),
            Text(label),
          ],
        ),
      );
    }
    return FilledButton(onPressed: onPressed, style: style, child: Text(label));
  }
}

/// Secondary/neutral action button.
class SecondaryActionButton extends StatelessWidget {
  const SecondaryActionButton({
    super.key,
    required this.onPressed,
    required this.label,
    this.icon,
    this.compact = false,
    this.light = false,
  });

  final VoidCallback? onPressed;
  final String label;
  final ClasrumIconKind? icon;
  final bool compact;
  final bool light;

  @override
  Widget build(BuildContext context) {
    final foreground = light ? AppColors.primary : AppColors.white;
    final style = OutlinedButton.styleFrom(
      foregroundColor: foreground,
      minimumSize: Size(compact ? 0 : 64, compact ? 40 : 44),
      padding: EdgeInsets.symmetric(
        horizontal: compact ? 14 : 18,
        vertical: compact ? 10 : 12,
      ),
      side: BorderSide(
        color: light
            ? AppColors.silver
            : AppColors.border.withValues(alpha: 0.7),
      ),
      textStyle: TextStyle(
        fontSize: compact ? 13 : 14,
        fontWeight: FontWeight.w500,
      ),
      shape: RoundedRectangleBorder(
        borderRadius: BorderRadius.circular(compact ? 12 : AppRadius.md),
      ),
    );
    if (icon != null) {
      return OutlinedButton(
        onPressed: onPressed,
        style: style,
        child: Row(
          mainAxisSize: MainAxisSize.min,
          mainAxisAlignment: MainAxisAlignment.center,
          children: [
            ClasrumIcon(icon!, size: compact ? 16 : 18, color: foreground),
            const SizedBox(width: 8),
            Text(label),
          ],
        ),
      );
    }
    return OutlinedButton(
        onPressed: onPressed, style: style, child: Text(label));
  }
}
