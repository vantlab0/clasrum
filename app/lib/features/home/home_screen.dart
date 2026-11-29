import 'dart:convert' as convert;

import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;

import '../../core/config.dart';
import '../../core/errors.dart';
import '../../core/formatters.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';
import '../../core/widgets/glass_widgets.dart';
import '../../core/widgets/monochrome_light_background.dart';
import '../../core/widgets/premium_bottom_sheet.dart';
import '../../core/widgets/pwony_icons.dart';
import '../../core/widgets/profile_menu.dart';
import '../../main.dart';
import '../../services/learning_context_service.dart';
import '../../services/realtime_client.dart';

/// Home screen: premium entry point to start or continue learning.
///
/// The presentation uses a static cinematic monochrome light stage and white
/// frosted glass. All topic, lesson, storage and API behavior is unchanged.
class HomeScreen extends StatefulWidget {
  const HomeScreen({
    super.key,
    required this.config,
    required this.storage,
    required this.onStartLesson,
  });

  final AppConfig config;
  final AppStorage storage;
  final void Function(String lessonId) onStartLesson;

  @override
  State<HomeScreen> createState() => _HomeScreenState();
}

class _HomeScreenState extends State<HomeScreen> {
  final _topicController = TextEditingController();
  final _descriptionController = TextEditingController();
  final _topicFocus = FocusNode();
  late String _level;
  late int _duration;
  bool _creating = false;
  bool _configSheetOpen = false;
  String? _error;
  bool _topicFocused = false;

  List<Map<String, dynamic>> _lessons = const [];
  bool _loadingLessons = true;
  String? _displayName;

  @override
  void initState() {
    super.initState();
    _level = widget.storage.defaultLearningLevel ?? 'beginner';
    _duration = widget.storage.defaultDurationMinutes ?? 30;
    _topicFocus.addListener(() {
      if (!mounted) return;
      final focused = _topicFocus.hasFocus;
      if (focused != _topicFocused) setState(() => _topicFocused = focused);
    });
    _loadLessons();
    _loadProfileName();
  }

  @override
  void dispose() {
    _topicFocus.dispose();
    _topicController.dispose();
    _descriptionController.dispose();
    super.dispose();
  }

  Map<String, String> get _authHeaders {
    final token = widget.storage.token;
    return <String, String>{
      if (token != null) 'Authorization': 'Bearer $token',
      'Content-Type': 'application/json',
    };
  }

  Future<void> _handleAuthFailure() async {
    try {
      final realtime = RealtimeClientScope.maybeOf(context);
      if (realtime != null) await realtime.disconnect();
    } catch (_) {}
    if (!mounted) return;
    final auth = AuthScope.maybeOf(context)?.authService;
    if (auth != null) await auth.signOutExpiredSession();
  }

  Future<void> _loadProfileName() async {
    try {
      final token = widget.storage.token;
      if (token == null) return;
      final response = await http.get(
        widget.config.apiUri('/me'),
        headers: _authHeaders,
      );
      if (response.statusCode == 200) {
        final data = convert.jsonDecode(response.body) as Map<String, dynamic>;
        if (mounted) {
          setState(() => _displayName = data['display_name'] as String?);
        }
      } else if (response.statusCode == 401 || response.statusCode == 403) {
        await _handleAuthFailure();
      }
    } catch (_) {
      // Non-critical; greeting falls back gracefully.
    }
  }

  Future<void> _loadLessons() async {
    try {
      final token = widget.storage.token;
      if (token == null) {
        if (mounted) setState(() => _loadingLessons = false);
        return;
      }
      final response = await http.get(
        widget.config.apiUri('/lessons'),
        headers: _authHeaders,
      );
      if (!mounted) return;
      if (response.statusCode == 200) {
        final data = convert.jsonDecode(response.body) as Map<String, dynamic>;
        final items = (data['items'] as List? ?? const <dynamic>[])
            .cast<Map<String, dynamic>>();
        setState(() {
          _lessons = items;
          _loadingLessons = false;
        });
      } else if (response.statusCode == 401 || response.statusCode == 403) {
        await _handleAuthFailure();
        if (mounted) {
          setState(() {
            _lessons = const [];
            _loadingLessons = false;
          });
        }
      } else {
        setState(() => _loadingLessons = false);
      }
    } catch (_) {
      if (mounted) setState(() => _loadingLessons = false);
    }
  }

  /// Creates a lesson through the existing flow. Returns null on success; a
  /// non-null string is the user-facing error, also mirrored into [_error] so
  /// both the inline bar and the setup sheet can show it.
  Future<String?> _createLesson({
    String? topic,
    int? duration,
    String? description,
  }) async {
    final resolvedTopic = (topic ?? _topicController.text).trim();
    final resolvedDuration = duration ?? _duration;
    final resolvedDescription =
        (description ?? _descriptionController.text).trim();

    String fail(String message) {
      if (mounted) setState(() => _error = message);
      return message;
    }

    if (resolvedTopic.length < 2) {
      return fail('Enter a topic to start learning.');
    }
    setState(() {
      _creating = true;
      _error = null;
    });
    try {
      final token = widget.storage.token;
      if (token == null) {
        await _handleAuthFailure();
        return 'Your session expired. Please sign in again.';
      }
      await widget.storage.setDefaultLearningLevel(_level);
      await widget.storage.setDefaultDurationMinutes(resolvedDuration);
      final response = await http.post(
        widget.config.apiUri('/lessons'),
        headers: _authHeaders,
        body: convert.jsonEncode(<String, dynamic>{
          'topic': resolvedTopic,
          'learning_level': _level,
          'duration_minutes': resolvedDuration,
          if (resolvedDescription.isNotEmpty)
            'description': resolvedDescription,
        }),
      );
      if (response.statusCode == 200) {
        final data = convert.jsonDecode(response.body) as Map<String, dynamic>;
        final id = data['id'] as String;
        await widget.storage.setLastLessonId(id);
        await widget.storage.markLessonOpened(id);
        _topicController.text = resolvedTopic;
        _descriptionController.text = resolvedDescription;
        // Close the setup sheet before pushing the Live route so the tutor
        // screen sits directly above the shell (existing navigation unchanged).
        if (_configSheetOpen) {
          _configSheetOpen = false;
          if (mounted) Navigator.of(context).pop();
        }
        widget.onStartLesson(id);
        return null;
      }
      Map<String, dynamic> body = const <String, dynamic>{};
      try {
        final decoded = convert.jsonDecode(response.body);
        if (decoded is Map<String, dynamic>) body = decoded;
      } catch (_) {}
      final exc = ApiException.fromEnvelope(
        statusCode: response.statusCode,
        body: body,
      );
      if (exc.isAuthFailure) {
        await _handleAuthFailure();
        return exc.friendlyMessage;
      }
      return fail(exc.friendlyMessage);
    } catch (e) {
      if (e is ApiException && e.isAuthFailure) {
        await _handleAuthFailure();
        return e.friendlyMessage;
      }
      return fail(friendlyErrorMessage(e));
    } finally {
      if (mounted) setState(() => _creating = false);
    }
  }

  /// Calls the existing backend AI helper used by the setup sheet's wand button.
  Future<String> _generateDescription(String topic) async {
    final service = LearningContextService(
      config: widget.config,
      storage: widget.storage,
    );
    try {
      return await service.generate(topic: topic, learningLevel: _level);
    } finally {
      service.close();
    }
  }

  String _lessonTitle(Map<String, dynamic> lesson) {
    final id = lesson['id'] as String? ?? '';
    return widget.storage.lessonTitleOverride(id) ??
        (lesson['topic'] as String? ?? 'Untitled lesson');
  }

  DateTime? _lessonDisplayTime(Map<String, dynamic> lesson) {
    final id = lesson['id'] as String? ?? '';
    return widget.storage.lessonLastOpened(id) ??
        _parseDate(lesson['updated_at'] ?? lesson['created_at']);
  }

  Future<void> _openLesson(String id) async {
    if (id.isEmpty) return;
    await widget.storage.setLastLessonId(id);
    await widget.storage.markLessonOpened(id);
    if (mounted) setState(() {});
    widget.onStartLesson(id);
  }

  Future<void> _renameLessonDialog(Map<String, dynamic> lesson) async {
    final id = lesson['id'] as String? ?? '';
    if (id.isEmpty) return;
    final controller = TextEditingController(text: _lessonTitle(lesson));
    final result = await showDialog<String>(
      context: context,
      barrierColor: Colors.black.withValues(alpha: 0.55),
      builder: (context) => GlassModal(
        light: true,
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            const Text(
              'Rename session',
              style: TextStyle(
                color: AppColors.primary,
                fontSize: 18,
                fontWeight: FontWeight.w600,
              ),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: controller,
              autofocus: true,
              style: const TextStyle(color: AppColors.primary),
              cursorColor: AppColors.primary,
              decoration: const InputDecoration(
                hintText: 'Session title',
                hintStyle: TextStyle(color: AppColors.mediumGraphite),
                filled: true,
                fillColor: AppColors.softWhite,
                contentPadding:
                    EdgeInsets.symmetric(horizontal: 14, vertical: 12),
                border: OutlineInputBorder(
                  borderRadius: BorderRadius.all(Radius.circular(14)),
                  borderSide: BorderSide(color: AppColors.silver),
                ),
                enabledBorder: OutlineInputBorder(
                  borderRadius: BorderRadius.all(Radius.circular(14)),
                  borderSide: BorderSide(color: AppColors.silver),
                ),
                focusedBorder: OutlineInputBorder(
                  borderRadius: BorderRadius.all(Radius.circular(14)),
                  borderSide:
                      BorderSide(color: AppColors.primary, width: 1.2),
                ),
              ),
            ),
            const SizedBox(height: 16),
            Row(
              children: <Widget>[
                Expanded(
                  child: SecondaryActionButton(
                    onPressed: () => Navigator.of(context).pop(),
                    label: 'Cancel',
                    compact: true,
                    light: true,
                  ),
                ),
                const SizedBox(width: 10),
                Expanded(
                  child: PrimaryActionButton(
                    onPressed: () => Navigator.of(context).pop(controller.text),
                    label: 'Save',
                    compact: true,
                  ),
                ),
              ],
            ),
          ],
        ),
      ),
    );
    controller.dispose();
    if (result == null) return;
    await widget.storage.renameLesson(id, result);
    if (mounted) setState(() {});
  }

  Future<void> _deleteLesson(Map<String, dynamic> lesson) async {
    final id = lesson['id'] as String? ?? '';
    if (id.isEmpty) return;
    final confirmed = await showDialog<bool>(
          context: context,
          barrierColor: Colors.black.withValues(alpha: 0.55),
          builder: (context) => GlassModal(
            light: true,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                const Text(
                  'Delete session?',
                  style: TextStyle(
                    color: AppColors.primary,
                    fontSize: 18,
                    fontWeight: FontWeight.w600,
                  ),
                ),
                const SizedBox(height: 10),
                const Text(
                  'This will remove the session from this device.',
                  style: TextStyle(
                    color: AppColors.mediumGraphite,
                    fontSize: 14,
                    height: 1.45,
                  ),
                ),
                const SizedBox(height: 16),
                Row(
                  children: <Widget>[
                    Expanded(
                      child: SecondaryActionButton(
                        onPressed: () => Navigator.of(context).pop(false),
                        label: 'Cancel',
                        compact: true,
                        light: true,
                      ),
                    ),
                    const SizedBox(width: 10),
                    Expanded(
                      child: PrimaryActionButton(
                        onPressed: () => Navigator.of(context).pop(true),
                        label: 'Delete',
                        compact: true,
                      ),
                    ),
                  ],
                ),
              ],
            ),
          ),
        ) ??
        false;
    if (!confirmed) return;
    await widget.storage.hideLesson(id);
    if (mounted) setState(() {});
  }

  void _shareLessonComingSoon() {
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(content: Text('Sharing will be available soon.')),
    );
  }

  /// Opens the dedicated lesson setup sheet built on the shared sheet pattern.
  /// Topic, duration and description feed the same [_createLesson] flow as the
  /// inline Start button.
  Future<void> _showConfigSheet() async {
    _configSheetOpen = true;
    await showPremiumBottomSheet<void>(
      context: context,
      title: 'Lesson setup',
      builder: (_) => _LessonConfigSheet(
        initialTopic: _topicController.text,
        initialDuration: _duration,
        initialDescription: _descriptionController.text,
        onTopicChanged: (value) => _topicController.text = value,
        onDurationChanged: (value) => setState(() => _duration = value),
        onDescriptionChanged: (value) => _descriptionController.text = value,
        onGenerateDescription: _generateDescription,
        onStart: ({
          required topic,
          required duration,
          required description,
        }) =>
            _createLesson(
          topic: topic,
          duration: duration,
          description: description,
        ),
      ),
    );
    _configSheetOpen = false;
    if (mounted) setState(() {});
  }

  @override
  Widget build(BuildContext context) {
    final bottomPad = 110 + MediaQuery.paddingOf(context).bottom;
    return Scaffold(
      backgroundColor: AppColors.gradientTop,
      body: Stack(
        children: <Widget>[
          const Positioned.fill(child: MonochromeLightBackground()),
          Positioned.fill(
            child: SafeArea(
              bottom: false,
              child: RefreshIndicator(
                color: AppColors.primary,
                backgroundColor: AppColors.pureWhite,
                onRefresh: _loadLessons,
                child: ListView(
                  padding: EdgeInsets.fromLTRB(20, 16, 20, bottomPad),
                  children: <Widget>[
                    _buildHeader(),
                    const SizedBox(height: 26),
                    const Text(
                      'What do you want to learn today?',
                      style: TextStyle(
                        color: AppColors.primary,
                        fontSize: 25,
                        fontWeight: FontWeight.w600,
                        height: 1.24,
                        letterSpacing: -0.5,
                      ),
                    ),
                    const SizedBox(height: 14),
                    _buildTopicCard(),
                    if (_error != null) ...[
                      const SizedBox(height: 12),
                      Text(
                        _error!,
                        style: const TextStyle(
                          color: AppColors.darkGraphite,
                          fontSize: 13,
                          height: 1.35,
                        ),
                      ),
                    ],
                    const SizedBox(height: 30),
                    const Text(
                      'Recent sessions',
                      style: TextStyle(
                        color: AppColors.primary,
                        fontSize: 16,
                        fontWeight: FontWeight.w600,
                        letterSpacing: -0.2,
                      ),
                    ),
                    const SizedBox(height: 12),
                    _buildRecentSessions(),
                  ],
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildHeader() {
    final name = _displayName?.trim();
    final greeting =
        (name != null && name.isNotEmpty) ? 'Hello, $name' : 'Hello';
    return Row(
      children: <Widget>[
        Expanded(
          child: Text(
            greeting,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: const TextStyle(
              color: AppColors.primary,
              fontSize: 21,
              fontWeight: FontWeight.w600,
              height: 1.25,
              letterSpacing: -0.4,
            ),
          ),
        ),
        const SizedBox(width: 12),
        ProfileMenuButton(
          config: widget.config,
          storage: widget.storage,
          size: 40,
          light: true,
        ),
      ],
    );
  }

  Widget _buildTopicCard() {
    return GlassContainer(
      light: true,
      radius: AppRadius.card,
      blurSigma: 20,
      backgroundOpacity: 0.76,
      borderOpacity: 0.92,
      padding: const EdgeInsets.fromLTRB(20, 16, 16, 16),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          AnimatedContainer(
            duration: const Duration(milliseconds: 220),
            curve: Curves.easeOutCubic,
            padding: const EdgeInsets.only(bottom: 8),
            decoration: BoxDecoration(
              border: Border(
                bottom: BorderSide(
                  color: _topicFocused
                      ? AppColors.primary.withValues(alpha: 0.55)
                      : Colors.transparent,
                  width: _topicFocused ? 1.2 : 1.0,
                ),
              ),
            ),
            child: TextField(
              controller: _topicController,
              focusNode: _topicFocus,
              minLines: 2,
              maxLines: 4,
              maxLength: 500,
              style: const TextStyle(
                color: AppColors.primary,
                fontSize: 15.5,
                height: 1.45,
                fontWeight: FontWeight.w500,
              ),
              cursorColor: AppColors.primary,
              decoration: const InputDecoration(
                hintText: 'e.g. Introduction to Differentiation',
                hintStyle: TextStyle(
                  color: AppColors.mediumGraphite,
                  fontSize: 15.5,
                  fontWeight: FontWeight.w400,
                ),
                filled: false,
                border: InputBorder.none,
                enabledBorder: InputBorder.none,
                focusedBorder: InputBorder.none,
                contentPadding: EdgeInsets.zero,
                counterText: '',
                isDense: true,
              ),
            ),
          ),
          const SizedBox(height: 12),
          // One quiet configuration action replaces the old level/duration
          // pills. Lesson setup now lives in a dedicated bottom sheet.
          Row(
            children: <Widget>[
              Semantics(
                button: true,
                label: 'Lesson setup',
                child: Material(
                  color: Colors.transparent,
                  child: InkWell(
                    onTap: _showConfigSheet,
                    borderRadius: BorderRadius.circular(AppRadius.capsule),
                    child: Container(
                      width: 52,
                      height: 52,
                      decoration: BoxDecoration(
                        color: AppColors.softWhite,
                        shape: BoxShape.circle,
                        border: Border.all(color: AppColors.silver),
                      ),
                      child: const Center(
                        child: PwonyIcon(
                          PwonyIconKind.settings,
                          size: 22,
                          color: AppColors.primary,
                        ),
                      ),
                    ),
                  ),
                ),
              ),
              const Spacer(),
              _StartButton(
                loading: _creating,
                onPressed: _creating ? null : _showConfigSheet,
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildRecentSessions() {
    if (_loadingLessons) {
      return const Padding(
        padding: EdgeInsets.symmetric(vertical: 24),
        child: Center(
          child: SizedBox(
            width: 22,
            height: 22,
            child: CircularProgressIndicator(
              strokeWidth: 2,
              color: AppColors.primary,
            ),
          ),
        ),
      );
    }
    final lessons = _lessons
        .where((l) => !widget.storage.isLessonHidden(l['id'] as String? ?? ''))
        .take(12)
        .toList();
    if (lessons.isEmpty) {
      return GlassContainer(
        light: true,
        radius: 18,
        padding: const EdgeInsets.all(20),
        blurSigma: 16,
        backgroundOpacity: 0.7,
        child: const Text(
          'No recent sessions yet. Start your first lesson above.',
          textAlign: TextAlign.center,
          style: TextStyle(
            color: AppColors.darkGraphite,
            fontSize: 14,
            height: 1.5,
          ),
        ),
      );
    }
    return GridView.builder(
      shrinkWrap: true,
      physics: const NeverScrollableScrollPhysics(),
      gridDelegate: const SliverGridDelegateWithFixedCrossAxisCount(
        // Single full-width column with comfortable vertical breathing room.
        crossAxisCount: 1,
        mainAxisSpacing: 14,
        crossAxisSpacing: 0,
        mainAxisExtent: 140,
      ),
      itemCount: lessons.length,
      itemBuilder: (context, index) {
        final lesson = lessons[index];
        final id = lesson['id'] as String? ?? '';
        final title = _lessonTitle(lesson);
        final displayTime = _lessonDisplayTime(lesson);
        final timestamp = displayTime != null ? relativeTime(displayTime) : '—';
        final imageUrl = _unsplashPreviewUrl(id: id, topic: title);
        return _RecentSessionCard(
          imageUrl: imageUrl,
          title: title,
          timestamp: timestamp,
          onTap: id.isEmpty ? null : () => _openLesson(id),
          onMenuSelected: (value) {
            switch (value) {
              case _SessionMenuAction.rename:
                _renameLessonDialog(lesson);
                break;
              case _SessionMenuAction.delete:
                _deleteLesson(lesson);
                break;
              case _SessionMenuAction.share:
                _shareLessonComingSoon();
                break;
            }
          },
        );
      },
    );
  }

  String _unsplashPreviewUrl({required String id, required String topic}) {
    final cleanTitle =
        topic.trim().isEmpty ? 'education learning' : topic.trim();
    final prompt = Uri.encodeComponent(
      '$cleanTitle, educational topic illustration, high quality',
    );
    final seed = (id.isNotEmpty ? id : cleanTitle).hashCode.abs() % 1000000;
    // Title-based preview image for session cards (stable per session via seed).
    return 'https://image.pollinations.ai/prompt/$prompt?width=800&height=600&nologo=true&seed=$seed&model=turbo';
  }

  DateTime? _parseDate(dynamic value) {
    if (value is String && value.isNotEmpty) {
      return DateTime.tryParse(value);
    }
    return null;
  }
}

/// Compact duration choice used inside the lesson setup sheet.
class _ConfigPill extends StatelessWidget {
  const _ConfigPill({
    required this.label,
    required this.semanticsLabel,
    required this.onTap,
    this.selected = false,
  });

  final String label;
  final String semanticsLabel;
  final VoidCallback onTap;
  final bool selected;

  @override
  Widget build(BuildContext context) {
    return Semantics(
      button: true,
      selected: selected,
      label: semanticsLabel,
      child: Material(
        color: Colors.transparent,
        child: InkWell(
          onTap: onTap,
          borderRadius: BorderRadius.circular(AppRadius.capsule),
          child: AnimatedContainer(
            duration: const Duration(milliseconds: 200),
            curve: Curves.easeOutCubic,
            padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 10),
            decoration: BoxDecoration(
              color: selected ? AppColors.primary : AppColors.softWhite,
              borderRadius: BorderRadius.circular(AppRadius.capsule),
              border: Border.all(
                color: selected ? AppColors.primary : AppColors.silver,
              ),
              boxShadow: selected ? AppShadows.activeTab : AppShadows.subtlePill,
            ),
            child: Text(
              label,
              style: TextStyle(
                color: selected ? AppColors.pureWhite : AppColors.primary,
                fontSize: 13,
                fontWeight: FontWeight.w600,
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// Black capsule primary action with a gentle, controlled press response.
class _StartButton extends StatefulWidget {
  const _StartButton({required this.loading, required this.onPressed});

  final bool loading;
  final VoidCallback? onPressed;

  @override
  State<_StartButton> createState() => __StartButtonState();
}

class __StartButtonState extends State<_StartButton>
    with SingleTickerProviderStateMixin {
  late final AnimationController _press = AnimationController(
    vsync: this,
    duration: const Duration(milliseconds: 140),
    reverseDuration: const Duration(milliseconds: 260),
  );
  late final Animation<double> _scale = Tween<double>(
    begin: 1.0,
    end: 0.965,
  ).animate(CurvedAnimation(parent: _press, curve: Curves.easeOutCubic));

  @override
  void dispose() {
    _press.dispose();
    super.dispose();
  }

  void _release() {
    if (_press.status != AnimationStatus.dismissed) _press.reverse();
  }

  @override
  Widget build(BuildContext context) {
    return Listener(
      onPointerDown: (PointerDownEvent _) {
        if (widget.onPressed != null) _press.forward();
      },
      onPointerUp: (PointerUpEvent _) => _release(),
      onPointerCancel: (PointerCancelEvent _) => _release(),
      child: Container(
        decoration: const BoxDecoration(
          borderRadius: BorderRadius.all(Radius.circular(AppRadius.capsule)),
          boxShadow: AppShadows.primaryAction,
        ),
        child: ScaleTransition(
          scale: _scale,
          child: FilledButton(
            onPressed: widget.onPressed,
            style: FilledButton.styleFrom(
              backgroundColor: AppColors.primary,
              disabledBackgroundColor: AppColors.primaryMid,
              foregroundColor: AppColors.pureWhite,
              side:
                  BorderSide(color: AppColors.pureWhite.withValues(alpha: 0.22)),
              minimumSize: const Size(132, 52),
              padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 12),
              shape: RoundedRectangleBorder(
                borderRadius:
                    BorderRadius.circular(AppRadius.capsule),
              ),
              tapTargetSize: MaterialTapTargetSize.shrinkWrap,
              elevation: 0,
              shadowColor: Colors.transparent,
            ),
            child: widget.loading
                ? const SizedBox(
                    width: 20,
                    height: 20,
                    child: CircularProgressIndicator(
                      strokeWidth: 2,
                      color: AppColors.pureWhite,
                    ),
                  )
                : const Row(
                    mainAxisSize: MainAxisSize.min,
                    children: <Widget>[
                      Text(
                        'Start',
                        style: TextStyle(
                          fontSize: 15,
                          fontWeight: FontWeight.w600,
                          letterSpacing: -0.1,
                        ),
                      ),
                      SizedBox(width: 8),
                      PwonyIcon(
                        PwonyIconKind.startLearning,
                        size: 19,
                        color: AppColors.pureWhite,
                      ),
                    ],
                  ),
          ),
        ),
      ),
    );
  }
}

/// Dedicated lesson setup sheet: topic, duration, editable learning context
/// and the primary Start Learning action. All values flow back through the
/// existing lesson creation method in [HomeScreen].
class _LessonConfigSheet extends StatefulWidget {
  const _LessonConfigSheet({
    required this.initialTopic,
    required this.initialDuration,
    required this.initialDescription,
    required this.onTopicChanged,
    required this.onDurationChanged,
    required this.onDescriptionChanged,
    required this.onGenerateDescription,
    required this.onStart,
  });

  final String initialTopic;
  final int initialDuration;
  final String initialDescription;
  final ValueChanged<String> onTopicChanged;
  final ValueChanged<int> onDurationChanged;
  final ValueChanged<String> onDescriptionChanged;
  final Future<String> Function(String topic) onGenerateDescription;
  final Future<String?> Function({
    required String topic,
    required int duration,
    required String description,
  }) onStart;

  @override
  State<_LessonConfigSheet> createState() => _LessonConfigSheetState();
}

class _LessonConfigSheetState extends State<_LessonConfigSheet> {
  late final TextEditingController _topicController;
  late final TextEditingController _descriptionController;
  late int _duration;
  bool _generating = false;
  String? _error;

  @override
  void initState() {
    super.initState();
    _topicController = TextEditingController(text: widget.initialTopic);
    _descriptionController =
        TextEditingController(text: widget.initialDescription);
    _duration = widget.initialDuration;
  }

  @override
  void dispose() {
    _topicController.dispose();
    _descriptionController.dispose();
    super.dispose();
  }

  void _pickDuration(int value) {
    setState(() => _duration = value);
    widget.onDurationChanged(value);
  }

  Future<void> _generateDescription() async {
    final topic = _topicController.text.trim();
    if (topic.length < 2) {
      setState(() => _error = 'Enter a topic before generating context.');
      return;
    }
    setState(() {
      _generating = true;
      _error = null;
    });
    try {
      final description = await widget.onGenerateDescription(topic);
      if (!mounted) return;
      if (description.isEmpty) {
        setState(() => _error = 'No description was generated. Try again.');
        return;
      }
      setState(() => _descriptionController.text = description);
      widget.onDescriptionChanged(description);
    } catch (e) {
      if (!mounted) return;
      setState(() => _error = friendlyErrorMessage(e));
    } finally {
      if (mounted) setState(() => _generating = false);
    }
  }

  Future<void> _start() async {
    if (_generating) return;
    FocusScope.of(context).unfocus();
    final error = await widget.onStart(
      topic: _topicController.text,
      duration: _duration,
      description: _descriptionController.text,
    );
    if (!mounted || error == null) return;
    // The parent mirrors this error too; keep the sheet open so it is visible.
    setState(() => _error = error);
  }

  static Widget _label(String text) => Text(
        text,
        style: const TextStyle(
          color: AppColors.mediumGraphite,
          fontSize: 11,
          fontWeight: FontWeight.w700,
          letterSpacing: 0.9,
        ),
      );

  @override
  Widget build(BuildContext context) {
    return SingleChildScrollView(
      padding: const EdgeInsets.fromLTRB(24, 6, 24, 24),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          _label('TOPIC'),
          const SizedBox(height: 10),
          TextField(
            controller: _topicController,
            onChanged: widget.onTopicChanged,
            minLines: 1,
            maxLines: 3,
            maxLength: 500,
            style: const TextStyle(
              color: AppColors.primary,
              fontSize: 15,
              height: 1.4,
              fontWeight: FontWeight.w500,
            ),
            cursorColor: AppColors.primary,
            decoration: InputDecoration(
              hintText: 'What do you want to learn?',
              hintStyle: const TextStyle(color: AppColors.lightGraphite),
              filled: true,
              fillColor: AppColors.softWhite,
              counterText: '',
              contentPadding:
                  const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
              border: OutlineInputBorder(
                borderRadius: BorderRadius.circular(AppRadius.md),
                borderSide: const BorderSide(color: AppColors.silver),
              ),
              enabledBorder: OutlineInputBorder(
                borderRadius: BorderRadius.circular(AppRadius.md),
                borderSide: const BorderSide(color: AppColors.silver),
              ),
              focusedBorder: OutlineInputBorder(
                borderRadius: BorderRadius.circular(AppRadius.md),
                borderSide: const BorderSide(color: AppColors.primary, width: 1.3),
              ),
            ),
          ),
          const SizedBox(height: 20),
          _label('DURATION'),
          const SizedBox(height: 10),
          Wrap(
            spacing: 10,
            runSpacing: 10,
            children: <Widget>[
              for (final value in supportedDurations)
                _ConfigPill(
                  label: durationLabel(value),
                  semanticsLabel: 'Duration: ${durationLabel(value)}',
                  selected: value == _duration,
                  onTap: () => _pickDuration(value),
                ),
            ],
          ),
          const SizedBox(height: 22),
          Row(
            children: <Widget>[
              _label('LEARNING CONTEXT'),
              const SizedBox(width: 8),
              const Text(
                'optional',
                style: TextStyle(color: AppColors.lightGraphite, fontSize: 11),
              ),
            ],
          ),
          const SizedBox(height: 6),
          const Text(
            'Tell the tutor what to emphasise. You can edit the AI draft.',
            style: TextStyle(
              color: AppColors.mediumGraphite,
              fontSize: 13,
              height: 1.4,
            ),
          ),
          const SizedBox(height: 10),
          Stack(
            children: <Widget>[
              TextField(
                controller: _descriptionController,
                onChanged: widget.onDescriptionChanged,
                minLines: 7,
                maxLines: 12,
                maxLength: 2000,
                style: const TextStyle(
                  color: AppColors.primary,
                  fontSize: 14.5,
                  height: 1.5,
                ),
                cursorColor: AppColors.primary,
                decoration: InputDecoration(
                  hintText:
                      'e.g. Start from first principles, use one worked example, then check understanding with a short problem.',
                  hintStyle: const TextStyle(color: AppColors.lightGraphite),
                  filled: true,
                  fillColor: AppColors.softWhite,
                  counterText: '',
                  contentPadding: const EdgeInsets.fromLTRB(16, 14, 56, 14),
                  border: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(20),
                    borderSide: const BorderSide(color: AppColors.silver),
                  ),
                  enabledBorder: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(20),
                    borderSide: const BorderSide(color: AppColors.silver),
                  ),
                  focusedBorder: OutlineInputBorder(
                    borderRadius: BorderRadius.circular(20),
                    borderSide:
                        const BorderSide(color: AppColors.primary, width: 1.3),
                  ),
                ),
              ),
              Positioned(
                top: 6,
                right: 6,
                child: Semantics(
                  button: true,
                  label: 'Generate learning description with AI',
                  child: Material(
                    color: Colors.transparent,
                    child: InkWell(
                      onTap: _generating ? null : _generateDescription,
                      borderRadius: BorderRadius.circular(10),
                      child: Container(
                        width: 34,
                        height: 34,
                        decoration: BoxDecoration(
                          color: AppColors.pureWhite,
                          borderRadius: BorderRadius.circular(10),
                          border: Border.all(color: AppColors.silver),
                          boxShadow: AppShadows.subtlePill,
                        ),
                        child: Center(
                          child: _generating
                              ? const SizedBox(
                                  width: 16,
                                  height: 16,
                                  child: CircularProgressIndicator(
                                    strokeWidth: 2,
                                    color: AppColors.primary,
                                  ),
                                )
                              : const PwonyIcon(
                                  PwonyIconKind.magicWand,
                                  size: 18,
                                  color: AppColors.primary,
                                ),
                        ),
                      ),
                    ),
                  ),
                ),
              ),
            ],
          ),
          if (_error != null) ...<Widget>[
            const SizedBox(height: 10),
            Text(
              _error!,
              style: const TextStyle(color: AppColors.darkGraphite, fontSize: 12.5),
            ),
          ],
          const SizedBox(height: 24),
          FilledButton(
            onPressed: _generating ? null : _start,
            style: FilledButton.styleFrom(
              backgroundColor: AppColors.primary,
              foregroundColor: AppColors.pureWhite,
              side:
                  BorderSide(color: AppColors.pureWhite.withValues(alpha: 0.2)),
              minimumSize: const Size(double.infinity, 54),
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(AppRadius.capsule),
              ),
              elevation: 0,
            ),
            child: Row(
              mainAxisSize: MainAxisSize.min,
              children: const <Widget>[
                Text(
                  'Start Learning',
                  style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600),
                ),
                SizedBox(width: 8),
                PwonyIcon(
                  PwonyIconKind.startLearning,
                  size: 18,
                  color: AppColors.pureWhite,
                ),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

enum _SessionMenuAction { rename, delete, share }

/// Full-width session card: diagonal slate-navy → steel → ice-white glass,
/// layered frosted arcs, blue-tinted elevation and a physical press response.
class _RecentSessionCard extends StatefulWidget {
  const _RecentSessionCard({
    required this.imageUrl,
    required this.title,
    required this.timestamp,
    required this.onTap,
    required this.onMenuSelected,
  });

  final String imageUrl;
  final String title;
  final String timestamp;
  final VoidCallback? onTap;
  final ValueChanged<_SessionMenuAction> onMenuSelected;

  @override
  State<_RecentSessionCard> createState() => _RecentSessionCardState();
}

class _RecentSessionCardState extends State<_RecentSessionCard> {
  bool _pressed = false;

  void _setPressed(bool value) {
    if (_pressed != value && mounted) setState(() => _pressed = value);
  }

  @override
  Widget build(BuildContext context) {
    final description = widget.timestamp == '—'
        ? 'Not opened yet'
        : 'Last opened ${widget.timestamp}';
    return AnimatedScale(
      scale: _pressed ? 0.98 : 1.0,
      duration: const Duration(milliseconds: 180),
      curve: Curves.easeOutCubic,
      child: Listener(
        onPointerDown: (PointerDownEvent _) => _setPressed(true),
        onPointerUp: (PointerUpEvent _) => _setPressed(false),
        onPointerCancel: (PointerCancelEvent _) => _setPressed(false),
        child: Container(
          decoration: BoxDecoration(
            borderRadius: BorderRadius.circular(20),
            boxShadow: AppShadows.sessionCard,
          ),
          child: ClipRRect(
            borderRadius: BorderRadius.circular(20),
            child: Material(
              color: AppColors.cardGradientStart,
              child: InkWell(
                onTap: widget.onTap,
                splashColor: AppColors.pureWhite.withValues(alpha: 0.16),
                highlightColor: AppColors.pureWhite.withValues(alpha: 0.06),
                child: Stack(
                  fit: StackFit.expand,
                  children: <Widget>[
                    // Exact diagonal surface gradient.
                    const Positioned.fill(
                      child: DecoratedBox(
                        decoration: BoxDecoration(
                          gradient: LinearGradient(
                            begin: Alignment.topLeft,
                            end: Alignment.bottomRight,
                            stops: <double>[0.0, 0.55, 1.0],
                            colors: <Color>[
                              AppColors.cardGradientStart,
                              AppColors.cardGradientMid,
                              AppColors.cardGradientEnd,
                            ],
                          ),
                        ),
                      ),
                    ),
                    // Session imagery is kept as a faint underlay so the
                    // specified gradient stays the dominant surface material.
                    Positioned.fill(
                      child: Opacity(
                        opacity: 0.12,
                        child: Image.network(
                          widget.imageUrl,
                          fit: BoxFit.cover,
                          color: AppColors.lightGraphite,
                          colorBlendMode: BlendMode.saturation,
                          errorBuilder: (_, __, ___) => const SizedBox.shrink(),
                          loadingBuilder: (context, child, progress) {
                            if (progress == null) return child;
                            return const SizedBox.shrink();
                          },
                        ),
                      ),
                    ),
                    // Low-opacity curved glass arcs for layered depth.
                    const Positioned.fill(
                      child: CustomPaint(painter: _CardArcsPainter()),
                    ),
                    // Razor-thin highlight catching the top and left bevel.
                    const Positioned.fill(
                      child: DecoratedBox(
                        decoration: BoxDecoration(
                          borderRadius: BorderRadius.all(Radius.circular(20)),
                          border: Border(
                            top: BorderSide(
                              color: AppColors.cardEdgeHighlight,
                              width: 1,
                            ),
                            left: BorderSide(
                              color: AppColors.cardEdgeHighlight,
                              width: 1,
                            ),
                          ),
                        ),
                      ),
                    ),
                    Positioned(
                      top: 8,
                      right: 8,
                      child: Material(
                        color: AppColors.pureWhite.withValues(alpha: 0.1),
                        shape: const CircleBorder(),
                        clipBehavior: Clip.antiAlias,
                        child: PopupMenuButton<_SessionMenuAction>(
                          tooltip: 'Session options',
                          icon: const PwonyIcon(
                            PwonyIconKind.moreOptions,
                            size: 18,
                            color: AppColors.pureWhite,
                          ),
                          onSelected: widget.onMenuSelected,
                          color: AppColors.cardGradientStart,
                          shape: RoundedRectangleBorder(
                            borderRadius: BorderRadius.circular(14),
                          ),
                          itemBuilder: (context) =>
                              const <PopupMenuEntry<_SessionMenuAction>>[
                            PopupMenuItem<_SessionMenuAction>(
                              value: _SessionMenuAction.rename,
                              child: Text('Rename',
                                  style: TextStyle(color: AppColors.pureWhite)),
                            ),
                            PopupMenuItem<_SessionMenuAction>(
                              value: _SessionMenuAction.delete,
                              child: Text('Delete',
                                  style: TextStyle(color: AppColors.pureWhite)),
                            ),
                            PopupMenuItem<_SessionMenuAction>(
                              value: _SessionMenuAction.share,
                              child: Text('Share',
                                  style: TextStyle(color: AppColors.pureWhite)),
                            ),
                          ],
                        ),
                      ),
                    ),
                    // Title and description stay in the dark upper-left zone.
                    Positioned(
                      left: 18,
                      right: 58,
                      top: 44,
                      child: Column(
                        mainAxisSize: MainAxisSize.min,
                        crossAxisAlignment: CrossAxisAlignment.start,
                        children: <Widget>[
                          Text(
                            widget.title,
                            maxLines: 2,
                            overflow: TextOverflow.ellipsis,
                            style: const TextStyle(
                              color: AppColors.pureWhite,
                              fontSize: 16,
                              fontWeight: FontWeight.w700,
                              height: 1.2,
                            ),
                          ),
                          const SizedBox(height: 6),
                          Text(
                            description,
                            maxLines: 1,
                            overflow: TextOverflow.ellipsis,
                            style: const TextStyle(
                              color: Color(0xD1FFFFFF), // rgba(255,255,255,0.82)
                              fontSize: 12.5,
                              height: 1.3,
                            ),
                          ),
                        ],
                      ),
                    ),
                  ],
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// Curved, low-opacity glass arcs laid over the card gradient.
class _CardArcsPainter extends CustomPainter {
  const _CardArcsPainter();

  @override
  void paint(Canvas canvas, Size size) {
    final Paint wide = Paint()
      ..color = const Color(0x08FFFFFF)
      ..style = PaintingStyle.stroke
      ..strokeWidth = size.height * 0.3;
    final Paint hairline = Paint()
      ..color = const Color(0x14FFFFFF) // rgba(255, 255, 255, 0.08)
      ..style = PaintingStyle.stroke
      ..strokeWidth = 1.2
      ..isAntiAlias = true;

    canvas.save();
    canvas.clipRect(Offset.zero & size);

    canvas.drawPath(
      Path()
        ..moveTo(size.width * -0.08, size.height * 1.05)
        ..cubicTo(
          size.width * 0.24,
          size.height * 0.26,
          size.width * 0.63,
          size.height * 1.12,
          size.width * 1.06,
          size.height * 0.16,
        ),
      wide,
    );
    canvas.drawPath(
      Path()
        ..moveTo(size.width * -0.08, size.height * 1.05)
        ..cubicTo(
          size.width * 0.24,
          size.height * 0.26,
          size.width * 0.63,
          size.height * 1.12,
          size.width * 1.06,
          size.height * 0.16,
        ),
      hairline,
    );
    canvas.drawPath(
      Path()
        ..moveTo(size.width * -0.05, size.height * 1.18)
        ..cubicTo(
          size.width * 0.34,
          size.height * 0.62,
          size.width * 0.72,
          size.height * 1.2,
          size.width * 1.05,
          size.height * 0.46,
        ),
      hairline,
    );
    canvas.drawPath(
      Path()
        ..moveTo(size.width * 0.06, size.height * -0.1)
        ..cubicTo(
          size.width * 0.42,
          size.height * 0.5,
          size.width * 0.7,
          size.height * -0.16,
          size.width * 1.04,
          size.height * 0.62,
        ),
      hairline,
    );

    canvas.restore();
  }

  @override
  bool shouldRepaint(covariant _CardArcsPainter oldDelegate) => false;
}

