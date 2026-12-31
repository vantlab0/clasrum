import 'dart:ui';

import 'package:flutter/material.dart';

import '../../core/config.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';
import '../../features/settings/settings_screen.dart';
import '../../features/subscription/subscription_screen.dart';
import '../../main.dart';
import '../../services/realtime_client.dart';
import 'clasrum_icons.dart';

/// Small circular profile control that opens an anchored glass account menu.
class ProfileMenuButton extends StatefulWidget {
  const ProfileMenuButton({
    super.key,
    required this.config,
    required this.storage,
    this.size = 36,
    this.avatarUrl,
    this.light = false,
  });

  final AppConfig config;
  final AppStorage storage;
  final double size;

  /// Optional avatar image URL. If null/empty/unavailable, a custom profile
  /// icon is shown.
  final String? avatarUrl;

  /// Light frosted variant for the white home surface. Menu actions are
  /// unchanged; only the material and text contrast are adapted.
  final bool light;

  @override
  State<ProfileMenuButton> createState() => _ProfileMenuButtonState();
}

class _ProfileMenuButtonState extends State<ProfileMenuButton>
    with SingleTickerProviderStateMixin {
  final LayerLink _link = LayerLink();
  final GlobalKey _targetKey = GlobalKey();
  OverlayEntry? _entry;
  late final AnimationController _controller;
  late final Animation<double> _fade;
  late final Animation<Offset> _slide;
  late final Animation<double> _scale;
  bool _opening = false;

  @override
  void initState() {
    super.initState();
    _controller = AnimationController(
      vsync: this,
      duration: const Duration(milliseconds: 480),
      reverseDuration: const Duration(milliseconds: 360),
    );
    final curved = CurvedAnimation(
      parent: _controller,
      curve: Curves.easeOutCubic,
      reverseCurve: Curves.easeInCubic,
    );
    _fade = curved;
    _slide = Tween<Offset>(begin: const Offset(0, -0.04), end: Offset.zero)
        .animate(curved);
    _scale = Tween<double>(begin: 0.96, end: 1.0).animate(curved);
  }

  @override
  void dispose() {
    _removeEntry(immediate: true);
    _controller.dispose();
    super.dispose();
  }

  void _toggleMenu() {
    if (_entry != null || _opening) {
      _closeMenu();
    } else {
      _openMenu();
    }
  }

  Future<void> _openMenu() async {
    if (!mounted || _entry != null || _opening) return;
    _opening = true;
    final overlay = Overlay.of(context, rootOverlay: true);
    final renderBox =
        _targetKey.currentContext?.findRenderObject() as RenderBox?;
    final overlayBox = overlay.context.findRenderObject() as RenderBox?;
    if (renderBox == null || overlayBox == null || !renderBox.hasSize) {
      _opening = false;
      return;
    }

    final targetOffset =
        renderBox.localToGlobal(Offset.zero, ancestor: overlayBox);
    final targetSize = renderBox.size;
    final screenSize = overlayBox.size;
    const menuWidth = 280.0;
    const edge = 12.0;
    const rightInset = 10.0;
    final top = (targetOffset.dy + targetSize.height + 8).clamp(
      edge,
      screenSize.height - edge - 8,
    );
    // Right-align the enlarged menu close to the viewport edge.
    final left = (screenSize.width - menuWidth - rightInset).clamp(
      edge,
      screenSize.width - menuWidth - edge,
    );

    _entry = OverlayEntry(
      builder: (context) {
        return Stack(
          children: <Widget>[
            Positioned.fill(
              child: GestureDetector(
                behavior: HitTestBehavior.translucent,
                onTap: _closeMenu,
                child: const SizedBox.expand(),
              ),
            ),
            Positioned(
              left: left,
              top: top,
              width: menuWidth,
              child: FadeTransition(
                opacity: _fade,
                child: SlideTransition(
                  position: _slide,
                  child: ScaleTransition(
                    scale: _scale,
                    alignment: Alignment.topRight,
                    child: Material(
                      type: MaterialType.transparency,
                      child: _AccountDropdownMenu(
                        onSettings: () => _handleSelection(_openSettings),
                        onUpgrade: () => _handleSelection(_openUpgrade),
                        onLogout: () => _handleSelection(_logout),
                        light: widget.light,
                      ),
                    ),
                  ),
                ),
              ),
            ),
          ],
        );
      },
    );

    overlay.insert(_entry!);
    _opening = false;
    await _controller.forward(from: 0);
  }

  Future<void> _handleSelection(Future<void> Function() action) async {
    await _closeMenu();
    if (!mounted) return;
    await action();
  }

  Future<void> _closeMenu() async {
    if (_entry == null) return;
    try {
      if (_controller.status != AnimationStatus.dismissed) {
        await _controller.reverse();
      }
    } catch (_) {}
    _removeEntry(immediate: true);
  }

  void _removeEntry({bool immediate = false}) {
    _entry?.remove();
    _entry = null;
    if (immediate) {
      _controller.reset();
    }
  }

  Future<void> _openSettings() async {
    if (!mounted) return;
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => SettingsScreen(
          config: widget.config,
          storage: widget.storage,
        ),
      ),
    );
  }

  Future<void> _openUpgrade() async {
    if (!mounted) return;
    await showSubscriptionBottomSheet(
      context,
      config: widget.config,
      storage: widget.storage,
    );
  }

  Future<void> _logout() async {
    if (!mounted) return;
    final confirmed = await showDialog<bool>(
          context: context,
          barrierColor: Colors.black.withValues(alpha: 0.55),
          builder: (dialogContext) => Dialog(
            backgroundColor: Colors.transparent,
            elevation: 0,
            insetPadding:
                const EdgeInsets.symmetric(horizontal: 24, vertical: 24),
            child: ClipRRect(
              borderRadius: BorderRadius.circular(20),
              child: BackdropFilter(
                filter: ImageFilter.blur(sigmaX: 24, sigmaY: 24),
                child: Container(
                  padding: const EdgeInsets.all(18),
                  decoration: BoxDecoration(
                    color: AppColors.surface.withValues(alpha: 0.6),
                    borderRadius: BorderRadius.circular(20),
                    border: Border.all(
                      color: AppColors.glassTint.withValues(alpha: 0.45),
                    ),
                  ),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: <Widget>[
                      const Text(
                        'Log out?',
                        style: TextStyle(
                          color: AppColors.white,
                          fontSize: 17,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                      const SizedBox(height: 8),
                      const Text(
                        'You will be signed out of this device.',
                        style: TextStyle(
                          color: AppColors.muted,
                          fontSize: 14,
                          height: 1.45,
                        ),
                      ),
                      const SizedBox(height: 16),
                      Row(
                        children: <Widget>[
                          Expanded(
                            child: OutlinedButton(
                              onPressed: () =>
                                  Navigator.of(dialogContext).pop(false),
                              style: OutlinedButton.styleFrom(
                                foregroundColor: AppColors.white,
                                side: BorderSide(
                                  color:
                                      AppColors.border.withValues(alpha: 0.7),
                                ),
                                shape: RoundedRectangleBorder(
                                  borderRadius: BorderRadius.circular(12),
                                ),
                              ),
                              child: const Text('Cancel'),
                            ),
                          ),
                          const SizedBox(width: 10),
                          Expanded(
                            child: FilledButton(
                              onPressed: () =>
                                  Navigator.of(dialogContext).pop(true),
                              style: FilledButton.styleFrom(
                                backgroundColor: AppColors.accent,
                                foregroundColor: AppColors.white,
                                side: BorderSide(
                                  color: AppColors.glassTint
                                      .withValues(alpha: 0.22),
                                ),
                                shape: RoundedRectangleBorder(
                                  borderRadius: BorderRadius.circular(12),
                                ),
                              ),
                              child: const Text('Log out'),
                            ),
                          ),
                        ],
                      ),
                    ],
                  ),
                ),
              ),
            ),
          ),
        ) ??
        false;
    if (!confirmed || !mounted) return;

    try {
      final realtime = RealtimeClientScope.maybeOf(context);
      if (realtime != null) {
        await realtime.disconnect();
      }
    } catch (_) {}
    if (!mounted) return;
    final auth = AuthScope.maybeOf(context)?.authService;
    if (auth != null) {
      await auth.signOut();
    } else {
      await widget.storage.clearUserScopedData();
    }
    // AuthGate reacts to auth state changes and returns to authentication.
  }

  @override
  Widget build(BuildContext context) {
    final avatarUrl = widget.avatarUrl?.trim();
    final hasAvatar = avatarUrl != null && avatarUrl.isNotEmpty;
    final button = Semantics(
      button: true,
      label: 'Account menu',
      child: CompositedTransformTarget(
        link: _link,
        child: SizedBox(
          key: _targetKey,
          width: widget.size,
          height: widget.size,
          child: ClipOval(
            child: BackdropFilter(
              filter: ImageFilter.blur(sigmaX: 20, sigmaY: 20),
              child: Material(
                type: MaterialType.transparency,
                child: InkWell(
                  onTap: _toggleMenu,
                  customBorder: const CircleBorder(),
                  child: Ink(
                    decoration: BoxDecoration(
                      shape: BoxShape.circle,
                      color: widget.light
                          ? AppColors.pureWhite.withValues(alpha: 0.74)
                          : AppColors.surface.withValues(alpha: 0.42),
                      border: Border.all(
                        color: widget.light
                            ? AppColors.pureWhite.withValues(alpha: 0.95)
                            : AppColors.glassTint.withValues(alpha: 0.4),
                      ),
                      boxShadow: widget.light ? AppShadows.lightGlass : null,
                    ),
                    child: Center(
                      child: hasAvatar
                          ? ClipOval(
                              child: Image.network(
                                avatarUrl,
                                width: widget.size,
                                height: widget.size,
                                fit: BoxFit.cover,
                                errorBuilder: (_, __, ___) => ClasrumIcon(
                                  ClasrumIconKind.profile,
                                  size: widget.size * 0.5,
                                  color: widget.light
                                      ? AppColors.primary
                                      : AppColors.muted,
                                ),
                              ),
                            )
                          : ClasrumIcon(
                              ClasrumIconKind.profile,
                              size: widget.size * 0.5,
                              color: widget.light
                                  ? AppColors.primary
                                  : AppColors.muted,
                            ),
                    ),
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
    return button;
  }
}

class _AccountDropdownMenu extends StatelessWidget {
  const _AccountDropdownMenu({
    required this.onSettings,
    required this.onUpgrade,
    required this.onLogout,
    this.light = false,
  });

  final VoidCallback onSettings;
  final VoidCallback onUpgrade;
  final VoidCallback onLogout;
  final bool light;

  @override
  Widget build(BuildContext context) {
    final Color foreground = light ? AppColors.primary : AppColors.white;
    return ClipRRect(
      borderRadius: BorderRadius.circular(22),
      child: BackdropFilter(
        filter: ImageFilter.blur(sigmaX: 24, sigmaY: 24),
        child: Container(
          decoration: BoxDecoration(
            color: light
                ? AppColors.pureWhite.withValues(alpha: 0.94)
                : AppColors.surface.withValues(alpha: 0.58),
            borderRadius: BorderRadius.circular(22),
            border: Border.all(
              color: light
                  ? AppColors.pureWhite.withValues(alpha: 0.9)
                  : AppColors.glassTint.withValues(alpha: 0.45),
            ),
            boxShadow: light
                ? AppShadows.lightGlass
                : <BoxShadow>[
                    BoxShadow(
                      color: AppColors.accent.withValues(alpha: 0.5),
                      blurRadius: 24,
                      offset: const Offset(0, 10),
                    ),
                  ],
          ),
          padding: const EdgeInsets.symmetric(vertical: 12),
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: <Widget>[
              _MenuItem(
                icon: ClasrumIconKind.settings,
                label: 'Settings',
                onTap: onSettings,
                foreground: foreground,
                light: light,
              ),
              _MenuItem(
                icon: ClasrumIconKind.upgradePro,
                label: 'Subscription',
                onTap: onUpgrade,
                foreground: foreground,
                light: light,
              ),
              Padding(
                padding:
                    const EdgeInsets.symmetric(horizontal: 10, vertical: 4),
                child: Divider(
                  height: 1,
                  thickness: 1,
                  color: light
                      ? AppColors.silver
                      : AppColors.border.withValues(alpha: 0.35),
                ),
              ),
              _MenuItem(
                icon: ClasrumIconKind.logout,
                label: 'Logout',
                onTap: onLogout,
                foreground: foreground,
                light: light,
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _MenuItem extends StatefulWidget {
  const _MenuItem({
    required this.icon,
    required this.label,
    required this.onTap,
    required this.foreground,
    this.light = false,
  });

  final ClasrumIconKind icon;
  final String label;
  final VoidCallback onTap;
  final Color foreground;
  final bool light;

  @override
  State<_MenuItem> createState() => _MenuItemState();
}

class _MenuItemState extends State<_MenuItem> {
  bool _hovered = false;
  bool _pressed = false;

  @override
  Widget build(BuildContext context) {
    final active = _hovered || _pressed;
    final bg = active
        ? (widget.light
            ? AppColors.primary.withValues(alpha: 0.07)
            : AppColors.white.withValues(alpha: 0.06))
        : Colors.transparent;
    return Padding(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
      child: MouseRegion(
        onEnter: (_) => setState(() => _hovered = true),
        onExit: (_) => setState(() => _hovered = false),
        child: GestureDetector(
          onTapDown: (_) => setState(() => _pressed = true),
          onTapCancel: () => setState(() => _pressed = false),
          onTapUp: (_) => setState(() => _pressed = false),
          onTap: widget.onTap,
          behavior: HitTestBehavior.opaque,
          child: AnimatedContainer(
            duration: const Duration(milliseconds: 140),
            curve: Curves.easeOutCubic,
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 17),
            decoration: BoxDecoration(
              color: bg,
              borderRadius: BorderRadius.circular(14),
            ),
            child: Row(
              children: <Widget>[
                ClasrumIcon(widget.icon, size: 20, color: widget.foreground),
                const SizedBox(width: 14),
                Expanded(
                  child: Text(
                    widget.label,
                    style: TextStyle(
                      color: widget.foreground,
                      fontSize: 15,
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
