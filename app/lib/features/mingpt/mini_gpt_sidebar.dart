import 'package:flutter/material.dart';

import '../../core/config.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';
import '../../features/profile/profile_screen.dart';
import '../../features/settings/settings_screen.dart';
import '../../services/conversation_service.dart';
import 'mini_gpt_icons.dart';

/// MiniGPT side drawer: new chat, quick actions, recent conversations grouped
/// by date, profile, settings. Real conversation history from the backend.
class MiniGptSidebar extends StatelessWidget {
  const MiniGptSidebar({
    super.key,
    required this.config,
    required this.storage,
    required this.onNewChat,
    required this.onSelectConversation,
    this.quickActions = const <MiniGptQuickAction>[],
  });

  final AppConfig config;
  final AppStorage storage;
  final VoidCallback onNewChat;
  final ValueChanged<Conversation> onSelectConversation;
  final List<MiniGptQuickAction> quickActions;

  @override
  Widget build(BuildContext context) {
    return Drawer(
      width: 320,
      backgroundColor: AppColors.surface,
      child: SafeArea(
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: <Widget>[
            Padding(
              padding: const EdgeInsets.fromLTRB(16, 12, 16, 8),
              child: Row(
                children: <Widget>[
                  const Text('MiniGPT',
                      style: TextStyle(color: AppColors.white, fontSize: 18, fontWeight: FontWeight.w700)),
                  const Spacer(),
                  IconButton(
                    icon: const Icon(Icons.close, color: AppColors.mediumGraphite),
                    onPressed: () => Navigator.of(context).pop(),
                  ),
                ],
              ),
            ),
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 12),
              child: _SidebarItem(
                icon: MiniGptNewChatIcon(color: AppColors.white, size: 18),
                label: 'New chat',
                onTap: () { Navigator.of(context).pop(); onNewChat(); },
              ),
            ),
            if (quickActions.isNotEmpty) ...<Widget>[
              const SizedBox(height: 4),
              for (final action in quickActions)
                Padding(
                  padding: const EdgeInsets.symmetric(horizontal: 12),
                  child: _SidebarItem(
                    icon: Icon(action.icon, color: AppColors.white, size: 18),
                    label: action.label,
                    onTap: () { Navigator.of(context).pop(); action.onTap(); },
                  ),
                ),
            ],
            const SizedBox(height: 8),
            const Padding(
              padding: EdgeInsets.fromLTRB(16, 4, 16, 4),
              child: Text('Recent', style: TextStyle(color: AppColors.mediumGraphite, fontSize: 12, fontWeight: FontWeight.w600)),
            ),
            Expanded(
              child: _ConversationHistory(
                config: config,
                storage: storage,
                onSelect: (c) { Navigator.of(context).pop(); onSelectConversation(c); },
              ),
            ),
            const Divider(height: 1, color: AppColors.border),
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
              child: _SidebarItem(
                icon: const Icon(Icons.person_outline, color: AppColors.white, size: 18),
                label: 'Profile',
                onTap: () { Navigator.of(context).pop(); _openProfile(context); },
              ),
            ),
            Padding(
              padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 6),
              child: _SidebarItem(
                icon: const Icon(Icons.settings_outlined, color: AppColors.white, size: 18),
                label: 'Settings',
                onTap: () { Navigator.of(context).pop(); _openSettings(context); },
              ),
            ),
          ],
        ),
      ),
    );
  }

  void _openProfile(BuildContext context) {
    Navigator.of(context).push(MaterialPageRoute<void>(
      builder: (_) => ProfileScreen(config: config, storage: storage),
    ));
  }

  void _openSettings(BuildContext context) {
    Navigator.of(context).push(MaterialPageRoute<void>(
      builder: (_) => SettingsScreen(config: config, storage: storage),
    ));
  }
}

class MiniGptQuickAction {
  const MiniGptQuickAction({required this.label, required this.icon, required this.onTap});
  final String label;
  final IconData icon;
  final VoidCallback onTap;
}

class _SidebarItem extends StatelessWidget {
  const _SidebarItem({required this.icon, required this.label, required this.onTap});
  final Widget icon;
  final String label;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return Material(
      color: Colors.transparent,
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(12),
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 12),
          child: Row(children: <Widget>[icon, const SizedBox(width: 12), Text(label, style: const TextStyle(color: AppColors.white, fontSize: 14))]),
        ),
      ),
    );
  }
}

class _ConversationHistory extends StatefulWidget {
  const _ConversationHistory({required this.config, required this.storage, required this.onSelect});
  final AppConfig config;
  final AppStorage storage;
  final ValueChanged<Conversation> onSelect;

  @override
  State<_ConversationHistory> createState() => _ConversationHistoryState();
}

class _ConversationHistoryState extends State<_ConversationHistory> {
  late final ConversationService _service = ConversationService(config: widget.config, storage: widget.storage);
  List<Conversation> _items = const <Conversation>[];
  bool _loading = true;
  String? _error;

  @override
  void initState() { super.initState(); _load(); }

  @override
  void dispose() { _service.dispose(); super.dispose(); }

  Future<void> _load() async {
    setState(() { _loading = true; _error = null; });
    try {
      final items = await _service.listConversations(limit: 100);
      if (!mounted) return;
      setState(() { _items = items; _loading = false; });
    } catch (e) {
      if (!mounted) return;
      setState(() { _error = 'Could not load history'; _loading = false; });
    }
  }

  @override
  Widget build(BuildContext context) {
    if (_loading) return const Center(child: CircularProgressIndicator(strokeWidth: 2));
    if (_error != null) {
      return Center(child: TextButton(onPressed: _load, child: Text('Retry', style: TextStyle(color: AppColors.primary))));
    }
    if (_items.isEmpty) {
      return const Center(child: Padding(padding: EdgeInsets.all(16), child: Text('No conversations yet', style: TextStyle(color: AppColors.mediumGraphite, fontSize: 13))));
    }
    final groups = _groupByDate(_items);
    return ListView.builder(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 4),
      itemCount: groups.length,
      itemBuilder: (context, index) {
        final g = groups[index];
        return Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            Padding(
              padding: const EdgeInsets.fromLTRB(10, 12, 10, 4),
              child: Text(g.$1, style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 11, fontWeight: FontWeight.w600)),
            ),
            for (final c in g.$2)
              Material(
                color: Colors.transparent,
                child: InkWell(
                  onTap: () => widget.onSelect(c),
                  borderRadius: BorderRadius.circular(10),
                  child: Padding(
                    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 10),
                    child: Row(children: <Widget>[
                      Icon(c.isTopicLearning ? Icons.school_outlined : Icons.chat_bubble_outline, size: 15, color: AppColors.primary),
                      const SizedBox(width: 10),
                      Expanded(child: Text(c.title, maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(color: AppColors.white, fontSize: 13))),
                    ]),
                  ),
                ),
              ),
          ],
        );
      },
    );
  }

  List<(String, List<Conversation>)> _groupByDate(List<Conversation> items) {
    final now = DateTime.now();
    final today = DateTime(now.year, now.month, now.day);
    final buckets = <String, List<Conversation>>{};
    for (final c in items) {
      final dt = c.lastActivityAt ?? c.createdAt;
      final day = dt == null ? null : DateTime(dt.year, dt.month, dt.day);
      String label;
      if (day == null) {
        label = 'Earlier';
      } else if (day == today) {
        label = 'Today';
      } else if (day == today.subtract(const Duration(days: 1))) {
        label = 'Yesterday';
      } else if (today.difference(day).inDays < 7) {
        label = 'Previous 7 days';
      } else if (today.difference(day).inDays < 30) {
        label = 'Previous 30 days';
      } else {
        label = 'Earlier';
      }
      (buckets[label] ??= <Conversation>[]).add(c);
    }
    const order = <String>['Today', 'Yesterday', 'Previous 7 days', 'Previous 30 days', 'Earlier'];
    return [for (final k in order) if (buckets.containsKey(k)) (k, buckets[k]!)];
  }
}
