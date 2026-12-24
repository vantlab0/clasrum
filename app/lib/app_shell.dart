import 'dart:ui';

import 'package:flutter/material.dart';

import 'core/config.dart';
import 'core/storage.dart';
import 'core/theme.dart';
import 'core/widgets/premium_bottom_sheet.dart';
import 'core/widgets/pwony_icons.dart';
import 'features/flashcards/flashcards_screen.dart';
import 'features/home/home_screen.dart';
import 'features/live/live_screen.dart';
import 'features/notes/notes_screen.dart';
import 'features/profile/profile_screen.dart';
import 'features/test_yourself/test_yourself_screen.dart';
import 'services/realtime_client.dart';

/// App shell: Home stays embedded behind a frosted liquid-glass pill dock.
/// Notes and Live use full-screen routes; secondary destinations use the
/// shared premium modal bottom sheet.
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

  Future<void> _selectFeature(String label) {
    return _showSheet(
      title: label,
      builder: (_) => switch (label) {
        'Flashcards' => FlashcardsScreen(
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

  Future<void> _showNotesPage() async {
    await Navigator.of(context).push<void>(
      MaterialPageRoute<void>(
        builder: (_) => Scaffold(
          backgroundColor: AppColors.background,
          appBar: AppBar(title: const Text('Notes')),
          body: NotesScreen(
            config: widget.config,
            storage: widget.storage,
            onContinueLesson: _openLive,
          ),
        ),
      ),
    );
    if (mounted) setState(() {});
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

  /// Activity gathers the learning tools that are not primary destinations
  /// (flashcards, self-testing) behind the fourth dock item.
  Future<void> _showActivitySheet() {
    return _showSheet(
      title: 'Activity',
      builder: (_) => FeatureMenuSheet(
        onActionSelected: _onMenuActionSelected,
      ),
    );
  }

  /// The activity sheet reports its selected action as a label; map it back to
  /// the existing feature selection so screens and callbacks stay untouched.
  void _onMenuActionSelected(String action) {
    if (action == 'Flashcards' || action == 'Test Yourself') {
      _selectFeature(action);
    }
  }

  /// Home is embedded; Notes, Activity and Profile open as sheets over it.
  void _onTabChanged(int value) {
    switch (value) {
      case 1:
        _showNotesPage();
        return;
      case 2:
        _showActivitySheet();
        return;
      case 3:
        _showProfileSheet();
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

/// One floating translucent dock with four destinations.
///
/// The active destination gets a soft crimson tint and a crimson icon; there
/// is no separate hamburger orb. Secondary learning tools live behind the
/// Activity destination.
class MonochromeLiquidGlassNavBar extends StatelessWidget {
  const MonochromeLiquidGlassNavBar({
    super.key,
    required this.selectedIndex,
    required this.onTabChanged,
    this.items = const <LiquidNavItem>[
      LiquidNavItem(label: 'Home', icon: PwonyIconKind.home),
      LiquidNavItem(label: 'Notes', icon: PwonyIconKind.notes),
      LiquidNavItem(label: 'Activity', icon: PwonyIconKind.flashcard),
      LiquidNavItem(label: 'Profile', icon: PwonyIconKind.profile),
    ],
  });

  final int selectedIndex;
  final ValueChanged<int> onTabChanged;
  final List<LiquidNavItem> items;

  @override
  Widget build(BuildContext context) {
    return Container(
      decoration: BoxDecoration(
        borderRadius: BorderRadius.circular(AppRadius.capsule),
        boxShadow: AppShadows.floatingDock,
      ),
      child: ClipRRect(
        borderRadius: BorderRadius.circular(AppRadius.capsule),
        child: BackdropFilter(
          filter: ImageFilter.blur(sigmaX: 24, sigmaY: 24),
          child: Container(
            padding: const EdgeInsets.all(6),
            decoration: BoxDecoration(
              color: AppColors.pureWhite.withValues(alpha: 0.72),
              borderRadius: BorderRadius.circular(AppRadius.capsule),
              border: Border.all(
                color: AppColors.pureWhite.withValues(alpha: 0.9),
              ),
            ),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: List<Widget>.generate(items.length, (index) {
                final LiquidNavItem item = items[index];
                final bool selected = index == selectedIndex;
                return Semantics(
                  button: true,
                  selected: selected,
                  label: item.label,
                  // The visible label is presentation: without excluding it
                  // the accessible name becomes "Profile Profile".
                  excludeSemantics: true,
                  child: GestureDetector(
                    behavior: HitTestBehavior.opaque,
                    onTap: () => onTabChanged(index),
                    child: AnimatedContainer(
                      duration: const Duration(milliseconds: 220),
                      curve: Curves.easeOutCubic,
                      margin: const EdgeInsets.symmetric(horizontal: 2),
                      padding: const EdgeInsets.symmetric(
                        horizontal: 13,
                        vertical: 10,
                      ),
                      decoration: BoxDecoration(
                        color: selected
                            ? AppColors.primary.withValues(alpha: 0.10)
                            : Colors.transparent,
                        borderRadius: BorderRadius.circular(AppRadius.capsule),
                      ),
                      child: Row(
                        mainAxisSize: MainAxisSize.min,
                        children: <Widget>[
                          PwonyIcon(
                            item.icon,
                            size: 19,
                            color: selected
                                ? AppColors.primary
                                : AppColors.mediumGraphite,
                          ),
                          const SizedBox(width: 6),
                          Text(
                            item.label,
                            style: TextStyle(
                              color: selected
                                  ? AppColors.primary
                                  : AppColors.mediumGraphite,
                              fontSize: 12.5,
                              fontWeight:
                                  selected ? FontWeight.w700 : FontWeight.w500,
                              letterSpacing: -0.1,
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
