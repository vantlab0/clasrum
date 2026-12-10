import 'dart:math' as math;

import 'dart:ui';

import 'package:flutter/material.dart';

import 'core/config.dart';
import 'core/storage.dart';
import 'core/theme.dart';
import 'core/widgets/premium_bottom_sheet.dart';
import 'core/widgets/pwony_icons.dart';
import 'core/widgets/translucent_popup.dart';
import 'features/flashcards/flashcards_screen.dart';
import 'features/home/home_screen.dart';
import 'features/live/live_screen.dart';
import 'features/mingpt/mingpt_chat_screen.dart';
import 'services/conversation_service.dart';
import 'features/profile/profile_screen.dart';
import 'features/test_yourself/test_yourself_screen.dart';
import 'features/videos/videos_screen.dart';
import 'features/topics/topics_bottom_drawer.dart';
import 'services/realtime_client.dart';
import 'package:flutter_svg/flutter_svg.dart';

/// App shell: Home stays embedded behind a frosted liquid-glass pill dock.
/// Every other destination — including Notes and Profile — is presented as a
/// premium modal bottom sheet through [showPremiumBottomSheet].
class AppShell extends StatefulWidget {
  const AppShell({
    super.key,
    required this.config,
    required this.storage,
  });

  final AppConfig config;
  final AppStorage storage;

  @override
  State<AppShell> createState() => _AppShellState();
}

class _AppShellState extends State<AppShell> {
  int _index = 0;
  RealtimeClient? _realtimeClient;

  @override
  void dispose() {
    _realtimeClient?.dispose();
    super.dispose();
  }

  RealtimeClient _client() => _realtimeClient ??= RealtimeClient(
        config: widget.config,
        storage: widget.storage,
      );

  /// Live Tutorial keeps its original full-screen route and client scope.
  void _openLive(String lessonId) {
    _client().connect(lessonId: lessonId);
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => RealtimeClientScope(
          notifier: _client(),
          child: LiveScreen(client: _client()),
        ),
      ),
    );
  }

  /// One shared entry point for all sheet-presented destinations. Reused
  /// screens keep their callbacks and storage; only their presentation is new.
  Future<void> _showSheet({
    required PremiumSheetBuilder builder,
    String? title,
  }) async {
    await showPremiumBottomSheet<void>(
      context: context,
      title: title,
      builder: builder,
    );
    // Sheets can change persisted state (notes, lesson defaults, quiz data).
    // Rebuilding the shell refreshes the always-mounted Home destination.
    if (mounted) setState(() {});
  }

  Future<void> _selectFeature(int index) {
    final String title = switch (index) {
      0 => 'Flashcards',
      1 => 'Discover Videos',
      _ => 'Test Yourself',
    };
    return _showSheet(
      title: title,
      builder: (_) => switch (index) {
        0 => FlashcardsScreen(
            config: widget.config,
            storage: widget.storage,
          ),
        1 => VideosScreen(
            config: widget.config,
            storage: widget.storage,
          ),
        _ => TestYourselfScreen(
            config: widget.config,
            storage: widget.storage,
          ),
      },
    );
  }

  /// MiniGPT is a dedicated full-screen chat page, NOT an old Notes-style
  /// bottom sheet. Opening it directly starts a NEW general_chat conversation.
  Future<void> _openMiniGpt() {
    return Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => MinGptChatScreen(
          config: widget.config,
          storage: widget.storage,
          conversationMode: ConversationMode.generalChat,
        ),
      ),
    );
  }

  Future<void> _showProfileSheet() {
    return _showSheet(
      title: 'Profile',
      builder: (_) => ProfileScreen(
        config: widget.config,
        storage: widget.storage,
      ),
    );
  }

  /// Opens the full-screen topics bottom drawer.
  Future<void> _showTopicsSheet() {
    return _showTopics(
      config: widget.config,
      storage: widget.storage,
    );
  }

  Future<void> _showTopics({required AppConfig config, required AppStorage storage}) {
    return showPremiumBottomSheet<void>(
      context: context,
      title: 'Topics',
      fullHeight: true,
      builder: (_) => TopicsBottomDrawer(config: config, storage: storage),
    ).then((_) { if (mounted) setState(() {}); });
  }

  Future<void> _showFeatureMenu() async {
    // Determine the menu's approximate height for positioning.
    final itemHeight = 32.0;
    final menuItemCount = 3;
    final menuHeight =
        16.0 + // top/bottom padding
        (menuItemCount * itemHeight) +
        8.0; // gap between button and menu

    // Get the hamburger button's rect on screen.
    final box = context.findRenderObject() as RenderBox?;
    if (box == null) return;
    final overlay = Overlay.of(context).context.findRenderObject() as RenderBox?;
    if (overlay == null) return;
    // Position of the button's top-left corner.
    final buttonPos = box.localToGlobal(Offset.zero, ancestor: overlay);
    // Size of the button.
    final buttonSize = box.size;
    // Convenience Rect for .top/.left/.width access.
    // Decide whether placing the menu above the button fits on-screen;
    // if not (orb near top of screen), fall back to below the button.
    final screenPadding = MediaQuery.of(context).viewInsets.bottom;
    final screenHeight = MediaQuery.of(context).size.height - screenPadding;
    // Menu top-edge position if placed above the button.
    final menuTop = buttonPos.dy - menuHeight - 8.0;
    final useAbove = menuTop >= 8.0;

    final maxWidth = 200.0;
    // Right-align the menu with the button's right edge.
    final left = (buttonPos.dx + buttonSize.width - maxWidth).clamp(
      8.0,
      MediaQuery.of(context).size.width - maxWidth - 8.0,
    );

    final action = await showGeneralDialog<String>(
      context: context,
      barrierDismissible: true,
      barrierLabel: 'Dismiss',
      barrierColor: Colors.black.withValues(alpha: 0.18),
      transitionDuration: const Duration(milliseconds: 200),
      pageBuilder: (_, __, ___) => const SizedBox.shrink(),
      transitionBuilder: (ctx, animation, __, ____) {
        final curved = CurvedAnimation(parent: animation, curve: Curves.easeOutCubic, reverseCurve: Curves.easeInCubic);
        return FadeTransition(
          opacity: curved,
          child: ScaleTransition(
            scale: Tween<double>(begin: 0.94, end: 1.0).animate(curved),
            alignment: Alignment.bottomRight,
            // Inline menu matching _TranslucentMenuDialog styling.
            child: ClipRRect(
              borderRadius: BorderRadius.circular(16),
              child: BackdropFilter(
                filter: ImageFilter.blur(sigmaX: 16, sigmaY: 16),
                child: Container(
                  width: maxWidth,
                  decoration: BoxDecoration(
                    color: Colors.white.withValues(alpha: 0.92),
                    borderRadius: BorderRadius.circular(16),
                    border: Border.all(color: Colors.white.withValues(alpha: 0.85), width: 1),
                    boxShadow: [
                      BoxShadow(color: const Color(0xFF2B3E5C).withValues(alpha: 0.16), blurRadius: 24, offset: const Offset(0, 8)),
                    ],
                  ),
                  padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    crossAxisAlignment: CrossAxisAlignment.stretch,
                    children: <Widget>[
                      for (final item in const <TranslucentMenuItem>[
                        TranslucentMenuItem(label: 'Flashcards', value: 'Flashcards'),
                        TranslucentMenuItem(label: 'Discover Videos', value: 'Discover Videos'),
                        TranslucentMenuItem(label: 'Test Yourself', value: 'Test Yourself'),
                      ])
                        Padding(
                          padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 8),
                          child: Row(
                            children: <Widget>[
                              if (item.icon != null)
                                Icon(item.icon, size: 19, color: item.destructive ? Colors.redAccent : const Color(0xFF2B3E5C)),
                              const SizedBox(width: 12),
                              Expanded(child: Text(item.label, style: TextStyle(color: item.destructive ? Colors.redAccent : const Color(0xFF2B3E5C), fontSize: 15, fontWeight: FontWeight.w500))),
                              const PwonyIcon(PwonyIconKind.chevronRight, size: 18, color: Color(0xFF2B3E5C)),
                            ],
                          ),
                        ),
                    ],
                  ),
                ),
              ),
            ),
          ),
        );
      },
    );
    if (action != null) _onMenuActionSelected(action);
    if (mounted) setState(() {});
  }

  /// The menu sheet reports its selected action as a label; map it back to the
  /// existing feature selection so screens and callbacks stay untouched.
  void _onMenuActionSelected(String action) {
    final int? featureIndex = switch (action) {
      'Flashcards' => 0,
      'Discover Videos' => 1,
      'Test Yourself' => 2,
      _ => null,
    };
    if (featureIndex != null) _selectFeature(featureIndex);
  }

  /// Home is the only embedded destination; Topics opens a bottom drawer.
  void _onTabChanged(int value) {
    switch (value) {
      case 1:
        _openMiniGpt();
        return;
      case 2:
        _showTopicsSheet();
        return;
    }
    if (_index != 0 && mounted) setState(() => _index = 0);
  }

  @override
  Widget build(BuildContext context) {
    return RealtimeClientScope(
      notifier: _client(),
      child: Scaffold(
        backgroundColor: AppColors.background,
        extendBody: true,
        body: HomeScreen(
          config: widget.config,
          storage: widget.storage,
          onStartLesson: _openLive,
        ),
        bottomNavigationBar: SafeArea(
          top: false,
          child: Padding(
            padding: const EdgeInsets.fromLTRB(20, 0, 20, 12),
            child: SizedBox(
              height: 78,
              // Keeps the dock fully readable on narrow viewports by scaling
              // the whole bar down instead of clipping its active label.
              child: FittedBox(
                fit: BoxFit.scaleDown,
                alignment: Alignment.center,
                child: MonochromeLiquidGlassNavBar(
                  selectedIndex: _index,
                  onTabChanged: _onTabChanged,
                  onMenuOpened: _showFeatureMenu,
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }

}

/// Data model for each navigation tab in the liquid glass dock.
class LiquidNavItem {
  const LiquidNavItem({required this.label, required this.icon});

  final String label;
  final PwonyIconKind icon;
}

/// Pale frosted monochrome glass dock paired with an organic glossy orb that
/// opens the feature sheet.
class MonochromeLiquidGlassNavBar extends StatefulWidget {
  const MonochromeLiquidGlassNavBar({
    super.key,
    required this.selectedIndex,
    required this.onTabChanged,
    this.onMenuOpened,
    this.items = const <LiquidNavItem>[
      LiquidNavItem(label: 'Home', icon: PwonyIconKind.home),
      LiquidNavItem(label: 'MinGPT', icon: PwonyIconKind.notes),
      LiquidNavItem(label: 'Topics', icon: PwonyIconKind.brainCircuit),
    ],
  });

  final int selectedIndex;
  final ValueChanged<int> onTabChanged;

  /// Opens the feature menu as a modal bottom sheet instead of a popover.
  final VoidCallback? onMenuOpened;
  final List<LiquidNavItem> items;

  @override
  State<MonochromeLiquidGlassNavBar> createState() =>
      _MonochromeLiquidGlassNavBarState();
}

class _MonochromeLiquidGlassNavBarState
    extends State<MonochromeLiquidGlassNavBar> {
  void _toggleMenu() => widget.onMenuOpened?.call();

  @override
  Widget build(BuildContext context) {
    return Row(
      mainAxisSize: MainAxisSize.min,
      mainAxisAlignment: MainAxisAlignment.center,
      children: <Widget>[
        _buildFrostedDock(),
        const SizedBox(width: 16),
        _buildMenuOrb(),
      ],
    );
  }

  Widget _buildFrostedDock() {
    return Container(
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(AppRadius.capsule),
        boxShadow: AppShadows.floatingDock,
      ),
      child: ClipRRect(
        borderRadius: BorderRadius.circular(AppRadius.capsule),
        child: BackdropFilter(
          filter: ImageFilter.blur(sigmaX: 22, sigmaY: 22),
          child: Container(
            padding: const EdgeInsets.all(7),
            decoration: BoxDecoration(
              color: AppColors.pureWhite.withValues(alpha: 0.84),
              borderRadius: BorderRadius.circular(AppRadius.capsule),
              border: Border.all(
                color: AppColors.pureWhite.withValues(alpha: 0.78),
              ),
            ),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: List<Widget>.generate(widget.items.length, (index) {
                final LiquidNavItem item = widget.items[index];
                final bool isSelected = index == widget.selectedIndex;

                return Semantics(
                  button: true,
                  selected: isSelected,
                  label: item.label,
                  child: GestureDetector(
                    behavior: HitTestBehavior.opaque,
                    onTap: () => widget.onTabChanged(index),
                    child: AnimatedContainer(
                      duration: const Duration(milliseconds: 320),
                      curve: Curves.easeOutCubic,
                      height: 56,
                      padding: EdgeInsets.symmetric(
                        horizontal: isSelected ? 18 : 14,
                      ),
                      decoration: BoxDecoration(
                        color: isSelected
                            ? AppColors.pureWhite.withValues(alpha: 0.96)
                            : Colors.transparent,
                        borderRadius:
                            BorderRadius.circular(AppRadius.capsule),
                        boxShadow:
                            isSelected ? AppShadows.activeTab : null,
                      ),
                      child: Row(
                        mainAxisSize: MainAxisSize.min,
                        children: <Widget>[
                          AnimatedScale(
                            scale: isSelected ? 1.0 : 0.96,
                            duration: const Duration(milliseconds: 320),
                            curve: Curves.easeOutCubic,
                            child: _navIcon(item.icon, isSelected),
                          ),
                          Padding(
                            padding: EdgeInsets.only(left: isSelected ? 8 : 6),
                            child: AnimatedDefaultTextStyle(
                              duration: const Duration(milliseconds: 320),
                              curve: Curves.easeOutCubic,
                              style: TextStyle(
                                color: isSelected
                                    ? AppColors.primary
                                    : AppColors.mediumGraphite,
                                fontSize: isSelected ? 15 : 14,
                                fontWeight: isSelected
                                    ? FontWeight.w600
                                : FontWeight.w500,
                                letterSpacing: -0.1,
                              ),
                              child: Text(item.label),
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                );
              }),
            ),
          ),
        ),
      ),
    );
  }

  Widget _buildMenuOrb() {
    return SizedBox(
      width: 78,
      height: 78,
      child: Stack(
        alignment: Alignment.center,
        children: <Widget>[
          const CustomPaint(
            size: Size(78, 78),
            painter: _OrganicLiquidPainter(
              progress: 0.35,
              color: Color(0x382B3E5C), // AppColors.primary at 22% opacity
            ),
          ),
          GestureDetector(
            onTap: _toggleMenu,
            child: Semantics(
              button: true,
              label: 'Open features',
              child: Container(
                decoration: BoxDecoration(
                  shape: BoxShape.circle,
                  boxShadow: AppShadows.floatingDock,
                ),
                child: ClipOval(
                  child: BackdropFilter(
                    filter: ImageFilter.blur(sigmaX: 12, sigmaY: 12),
                    child: AnimatedContainer(
                      duration: const Duration(milliseconds: 350),
                      curve: Curves.easeOutBack,
                      width: 68,
                      height: 68,
                      decoration: BoxDecoration(
                        shape: BoxShape.circle,
                        color: AppColors.primary.withValues(alpha: 0.94),
                        border: Border.all(
                          color: AppColors.pureWhite.withValues(alpha: 0.28),
                        ),
                      ),
                      child: const Center(
                        child: PwonyIcon(
                          PwonyIconKind.menu,
                          size: 26,
                          color: AppColors.pureWhite,
                        ),
                      ),
                    ),
                  ),
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }

  /// Returns a nav icon widget, using SvgPicture for brainCircuit icon.
  Widget _navIcon(PwonyIconKind kind, bool isSelected) {
    final color = isSelected ? AppColors.primary : AppColors.mediumGraphite;
    if (kind == PwonyIconKind.brainCircuit) {
      return SvgPicture.asset(
        'assets/icons/brain_circuit.svg',
        width: 22,
        height: 22,
        colorFilter: ColorFilter.mode(color, BlendMode.srcIn),
      );
    }
    return PwonyIcon(kind, size: 22, color: color);
  }
}

/// Feature menu presented with the same premium sheet pattern as every other
/// destination. It replaces the old anchored glass popover.
class FeatureMenuSheet extends StatelessWidget {
  const FeatureMenuSheet({
    super.key,
    required this.onActionSelected,
  });

  final ValueChanged<String> onActionSelected;

  static const List<({String label, PwonyIconKind icon})> _actions =
      <({String label, PwonyIconKind icon})>[
    (label: 'Flashcards', icon: PwonyIconKind.flashcard),
    (label: 'Discover Videos', icon: PwonyIconKind.play),
    (label: 'Test Yourself', icon: PwonyIconKind.startLearning),
  ];

  @override
  Widget build(BuildContext context) {
    return SingleChildScrollView(
      padding: const EdgeInsets.fromLTRB(16, 4, 16, 20),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        children: <Widget>[
          for (final action in _actions)
            _FeatureMenuTile(
              label: action.label,
              icon: action.icon,
              onTap: () {
                Navigator.of(context).pop();
                onActionSelected(action.label);
              },
            ),
        ],
      ),
    );
  }
}

class _FeatureMenuTile extends StatelessWidget {
  const _FeatureMenuTile({
    required this.label,
    required this.icon,
    required this.onTap,
  });

  final String label;
  final PwonyIconKind icon;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return Material(
      color: Colors.transparent,
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(18),
        splashColor: AppColors.primary.withValues(alpha: 0.08),
        highlightColor: AppColors.primary.withValues(alpha: 0.04),
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 14),
          child: Row(
            children: <Widget>[
              Container(
                width: 42,
                height: 42,
                decoration: BoxDecoration(
                  color: AppColors.softWhite,
                  shape: BoxShape.circle,
                  border: Border.all(color: AppColors.silver),
                ),
                child: Center(
                  child: PwonyIcon(
                    icon,
                    size: 20,
                    color: AppColors.primary,
                  ),
                ),
              ),
              const SizedBox(width: 14),
              Expanded(
                child: Text(
                  label,
                  style: const TextStyle(
                    color: AppColors.primary,
                    fontSize: 15,
                    fontWeight: FontWeight.w600,
                  ),
                ),
              ),
              const PwonyIcon(
                PwonyIconKind.chevronRight,
                size: 18,
                color: AppColors.mediumGraphite,
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// Paints a smooth organic blob around the orb using sinusoidal waves.
class _OrganicLiquidPainter extends CustomPainter {
  const _OrganicLiquidPainter({
    required this.progress,
    required this.color,
  });

  final double progress;
  final Color color;

  @override
  void paint(Canvas canvas, Size size) {
    final Paint paint = Paint()
      ..color = color
      ..style = PaintingStyle.fill;

    final Offset center = Offset(size.width / 2, size.height / 2);
    final double baseRadius = size.width * 0.46;
    final Path path = Path();

    const int points = 64;
    for (int i = 0; i <= points; i++) {
      final double angle = (i / points) * 2 * math.pi;
      final double wave1 =
          math.sin(angle * 3 + progress * 2 * math.pi) * 2.2;
      final double wave2 =
          math.cos(angle * 2 - progress * 2 * math.pi) * 1.8;
      final double radius = baseRadius + wave1 + wave2;

      final double x = center.dx + radius * math.cos(angle);
      final double y = center.dy + radius * math.sin(angle);

      if (i == 0) {
        path.moveTo(x, y);
      } else {
        path.lineTo(x, y);
      }
    }
    path.close();
    canvas.drawPath(path, paint);
  }

  @override
  bool shouldRepaint(covariant _OrganicLiquidPainter oldDelegate) =>
      oldDelegate.progress != progress || oldDelegate.color != color;
}
