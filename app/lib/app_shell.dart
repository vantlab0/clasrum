import 'dart:convert' as convert;
import 'dart:ui';

import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;

import 'core/config.dart';
import 'core/storage.dart';
import 'core/theme.dart';
import 'core/widgets/premium_bottom_sheet.dart';
import 'core/widgets/clasrum_icons.dart';
import 'features/home/home_screen.dart';
import 'features/live/live_screen.dart';
import 'features/notes/notes_screen.dart';
import 'features/profile/profile_screen.dart';
import 'features/rooms/rooms_screen.dart';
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
  bool _inviteHandled = false;

  @override
  void initState() {
    super.initState();
    WidgetsBinding.instance.addPostFrameCallback((_) => _consumePendingInvite());
  }

  @override
  void dispose() {
    _realtimeClient?.dispose();
    super.dispose();
  }

  Future<void> _consumePendingInvite() async {
    if (_inviteHandled) return;
    final code = widget.storage.pendingInviteCode;
    if (code == null || code.isEmpty) return;
    _inviteHandled = true;
    await widget.storage.setPendingInviteCode(null);
    try {
      final token = widget.storage.token;
      if (token == null || token.isEmpty) return;
      final res = await http.post(
        widget.config.apiUri('/rooms/join'),
        headers: <String, String>{'Authorization': 'Bearer $token', 'Content-Type': 'application/json'},
        body: convert.jsonEncode(<String, dynamic>{'room_code': code}),
      );
      if (!mounted) return;
      if (res.statusCode == 200) {
        final body = convert.jsonDecode(res.body) as Map<String, dynamic>;
        final room = (body['room'] as Map?)?.cast<String, dynamic>() ?? <String, dynamic>{};
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Joined room ${room['room_code'] ?? code}')));
        await _showRoomSheet();
      } else {
        String msg = 'Could not join room ($code).';
        try {
          final body = convert.jsonDecode(res.body) as Map<String, dynamic>;
          final err = body['error'];
          if (err is Map && err['message'] is String) msg = err['message'] as String;
        } catch (_) {}
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(msg)));
        await _showRoomSheet();
      }
    } catch (_) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Could not auto-join room $code.')));
      }
    }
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

  Future<void> _showNotesPage() async {
    await Navigator.of(context).push<void>(
      MaterialPageRoute<void>(
        builder: (_) => Scaffold(
          backgroundColor: const Color(0xFFF7F4F4),
          appBar: AppBar(
            backgroundColor: Colors.white.withValues(alpha: 0.88),
            surfaceTintColor: Colors.transparent,
            elevation: 0,
            scrolledUnderElevation: 0,
            foregroundColor: const Color(0xFF1F1A1A),
            title: const Text('Notes', style: TextStyle(color: Color(0xFF1F1A1A), fontWeight: FontWeight.w700)),
          ),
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

  Future<void> _showRoomSheet() {
    return _showSheet(
      title: 'Rooms',
      builder: (_) => RoomsScreen(
        config: widget.config,
        storage: widget.storage,
        onStartLesson: (lessonId, {roomId}) {
          Navigator.of(context).pop();
          _openLive(lessonId);
        },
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

  /// Home is embedded; secondary destinations open as sheets/pages over it.
  void _onTabChanged(int value) {
    switch (value) {
      case 1:
        _showNotesPage();
        return;
      case 2:
        _showRoomSheet();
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
  final ClasrumIconKind icon;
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
      LiquidNavItem(label: 'Home', icon: ClasrumIconKind.home),
      LiquidNavItem(label: 'Notes', icon: ClasrumIconKind.notes),
      LiquidNavItem(label: 'Room', icon: ClasrumIconKind.room),
      LiquidNavItem(label: 'Profile', icon: ClasrumIconKind.profile),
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
                          ClasrumIcon(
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
