import 'package:flutter/material.dart';

import '../../core/config.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';
import '../../core/errors.dart';
import '../../services/conversation_service.dart';
import '../../services/course_service.dart';
import '../mingpt/mingpt_chat_screen.dart';

/// Content for the single Topics bottom sheet (full-height premium drawer).
///
/// One sheet only — never a sheet nested inside another. Flow:
///   1. Courses list (the authenticated student's real courses) + search.
///   2. Tapping a course swaps THIS sheet's content to its topic grid + search
///      (back returns to courses). No second modal.
///   3. Tapping a topic: validate course+topic, create a NEW topic_learning
///      conversation through the authenticated backend (LangGraph session +
///      persisted lesson plan), close the sheet, navigate to the dedicated
///      MiniGPT page.
///
/// Primary accent: #2B3E5C. No hardcoded demo courses/topics.
class TopicsBottomDrawer extends StatefulWidget {
  const TopicsBottomDrawer({
    super.key,
    required this.config,
    required this.storage,
    this.courseService,
    this.conversationService,
  });

  final AppConfig config;
  final AppStorage storage;
  final CourseService? courseService;
  final ConversationService? conversationService;

  @override
  State<TopicsBottomDrawer> createState() => _TopicsBottomDrawerState();
}

enum _LoadState { loading, loaded, empty, error }

class _TopicsBottomDrawerState extends State<TopicsBottomDrawer> {
  static const Color _accentBlue = AppColors.primary; // #2B3E5C 

  late final CourseService _courses =
      widget.courseService ?? CourseService(config: widget.config, storage: widget.storage);
  late final ConversationService _conversations =
      widget.conversationService ?? ConversationService(config: widget.config, storage: widget.storage);

  // --- courses ---
  List<Course> _courseItems = const <Course>[];
  _LoadState _coursesState = _LoadState.loading;
  String? _courseError;
  String _courseSearchQuery = '';
  int _courseTotal = 0;
  bool _coursesHasMore = false;
  bool _loadingMoreCourses = false;

  // --- topics ---
  Course? _selectedCourse;
  List<CourseTopic> _topicItems = const <CourseTopic>[];
  _LoadState _topicsState = _LoadState.loading;
  String? _topicError;
  String _topicSearchQuery = '';
  int _topicTotal = 0;

  bool _creatingConversation = false;

  @override
  void initState() {
    super.initState();
    _loadCourses();
  }

  @override
  void dispose() {
    _courses.dispose();
    _conversations.dispose();
    super.dispose();
  }

  // ------------------------------------------------------------- courses ---
  Future<void> _loadCourses({bool forceRefresh = false}) async {
    setState(() { _coursesState = _LoadState.loading; _courseError = null; });
    try {
      final result = await _courses.listCourses(limit: 50, offset: 0, forceRefresh: forceRefresh);
      if (!mounted) return;
      setState(() {
        _courseItems = result.items;
        _courseTotal = result.total;
        _coursesHasMore = result.hasMore;
        _coursesState = result.items.isEmpty ? _LoadState.empty : _LoadState.loaded;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() { _courseError = friendlyErrorMessage(e); _coursesState = _LoadState.error; });
    }
  }

  Future<void> _loadMoreCourses() async {
    if (_loadingMoreCourses || !_coursesHasMore) return;
    setState(() => _loadingMoreCourses = true);
    try {
      final result = await _courses.listCourses(limit: 50, offset: _courseItems.length);
      if (!mounted) return;
      setState(() {
        _courseItems = [..._courseItems, ...result.items];
        _courseTotal = result.total;
        _coursesHasMore = result.hasMore;
      });
    } catch (_) {/* keep existing */} finally {
      if (mounted) setState(() => _loadingMoreCourses = false);
    }
  }

  List<Course> get _visibleCourses {
    final q = _courseSearchQuery.trim().toLowerCase();
    if (q.isEmpty) return _courseItems;
    return _courseItems.where((c) => c.title.toLowerCase().contains(q) ||
        (c.subject?.toLowerCase().contains(q) ?? false)).toList();
  }

  // ------------------------------------------------------------- topics ----
  Future<void> _onCourseSelected(Course course) async {
    setState(() {
      _selectedCourse = course;
      _topicSearchQuery = '';
      _topicsState = _LoadState.loading;
      _topicError = null;
    });
    await _loadTopics(course);
  }

  Future<void> _loadTopics(Course course) async {
    try {
      final result = await _courses.listTopics(course.id, limit: 500);
      if (!mounted) return;
      setState(() {
        _topicItems = result.items; // preserve backend ordering
        _topicTotal = result.total;
        _topicsState = result.items.isEmpty ? _LoadState.empty : _LoadState.loaded;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() { _topicError = friendlyErrorMessage(e); _topicsState = _LoadState.error; });
    }
  }

  void _onShowCourses() {
    setState(() { _selectedCourse = null; _topicSearchQuery = ''; });
  }

  List<CourseTopic> get _visibleTopics {
    final q = _topicSearchQuery.trim().toLowerCase();
    if (q.isEmpty) return _topicItems;
    return _topicItems.where((t) => t.title.toLowerCase().contains(q) ||
        (t.description?.toLowerCase().contains(q) ?? false)).toList();
  }

  Future<void> _createCourse() async {
    final title = await _promptText(context, 'Add course', 'Course title');
    if (title == null || title.trim().isEmpty) return;
    try {
      await _courses.createCourse(title);
      await _loadCourses(forceRefresh: true);
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Could not add course: ${friendlyErrorMessage(e)}')));
    }
  }

  Future<void> _createTopic() async {
    final course = _selectedCourse;
    if (course == null) return;
    final title = await _promptText(context, 'Add topic', 'Topic title');
    if (title == null || title.trim().isEmpty) return;
    try {
      await _courses.createTopic(course.id, title);
      await _loadTopics(course);
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('Could not add topic: ${friendlyErrorMessage(e)}')));
    }
  }

  Future<String?> _promptText(BuildContext context, String title, String hint) async {
    final controller = TextEditingController();
    return showDialog<String>(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text(title),
        content: TextField(controller: controller, autofocus: true, decoration: InputDecoration(hintText: hint)),
        actions: <Widget>[
          TextButton(onPressed: () => Navigator.of(ctx).pop(), child: const Text('Cancel')),
          TextButton(onPressed: () => Navigator.of(ctx).pop(controller.text), child: const Text('Add', style: TextStyle(color: AppColors.primary))),
        ],
      ),
    );
  }

  // ------------------------------------------------------- topic selection
  Future<void> _onTopicSelected(CourseTopic topic) async {
    final course = _selectedCourse;
    if (course == null || topic.id.isEmpty || topic.courseId.isEmpty) return; // validate
    if (_creatingConversation) return;
    setState(() => _creatingConversation = true);
    try {
      // 1-8: validate + create a COMPLETELY NEW backend conversation;
      // mode=topic_learning; store course/topic ids+titles; LangGraph session
      // initialized + structured lesson plan persisted before navigation.
      final conversation = await _conversations.createConversation(
        conversationMode: ConversationMode.topicLearning,
        courseId: course.id,
        topicId: topic.id,
      );
      if (!mounted) return;
      final navigator = Navigator.of(context);
      // Keep the Topics sheet underneath; MiniGPT back returns to this
      // course context. (No second drawer is opened.)
      navigator.push(MaterialPageRoute<void>(
        builder: (_) => MinGptChatScreen(
          config: widget.config,
          storage: widget.storage,
          conversationMode: ConversationMode.topicLearning,
          conversationId: conversation.id,
          courseId: conversation.courseId ?? course.id,
          courseTitle: conversation.courseTitle ?? course.title,
          topicId: conversation.topicId ?? topic.id,
          topicTitle: conversation.topicTitle ?? topic.title,
        ),
      ));
    } catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('Could not start this topic. ${friendlyErrorMessage(e)}')),
      );
    } finally {
      if (mounted) setState(() => _creatingConversation = false);
    }
  }

  // ----------------------------------------------------------------- build
  @override
  Widget build(BuildContext context) {
    final bool showingTopics = _selectedCourse != null;
    final String headerTitle = showingTopics ? (_selectedCourse!.title) : 'Your Courses';

    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
          child: Row(
            children: <Widget>[
              if (showingTopics)
                Padding(
                  padding: const EdgeInsets.only(right: 4),
                  child: IconButton(
                    icon: const Icon(Icons.arrow_back, color: _accentBlue),
                    tooltip: 'Back to courses',
                    onPressed: _onShowCourses,
                  ),
                ),
              const Icon(Icons.menu_book, color: _accentBlue, size: 20),
              const SizedBox(width: 8),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: <Widget>[
                    Text(headerTitle, maxLines: 1, overflow: TextOverflow.ellipsis,
                        style: const TextStyle(color: AppColors.primary, fontSize: 18, fontWeight: FontWeight.w600, letterSpacing: -0.3)),
                    if (!showingTopics && _courseTotal > 0)
                      Text('$_courseTotal ${_courseTotal == 1 ? 'course' : 'courses'}',
                          style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 12))
                    else if (showingTopics && _topicTotal > 0)
                      Text('$_topicTotal ${_topicTotal == 1 ? 'topic' : 'topics'}',
                          style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 12)),
                  ],
                ),
              ),
              if (!showingTopics)
                IconButton(
                  icon: const Icon(Icons.add_circle_outline, color: _accentBlue),
                  tooltip: 'Add course',
                  onPressed: _createCourse,
                )
              else
                IconButton(
                  icon: const Icon(Icons.add_circle_outline, color: _accentBlue),
                  tooltip: 'Add topic',
                  onPressed: _createTopic,
                ),
            ],
          ),
        ),
        // Search bar (top)
        Padding(
          padding: const EdgeInsets.fromLTRB(16, 0, 16, 12),
          child: _SearchField(
            hintText: showingTopics ? 'Search topics' : 'Search courses',
            onChanged: (q) => setState(() {
              if (showingTopics) { _topicSearchQuery = q; } else { _courseSearchQuery = q; }
            }),
          ),
        ),
        Expanded(
          child: showingTopics ? _buildTopics() : _buildCourses(),
        ),
      ],
    );
  }

  Widget _buildCourses() {
    switch (_coursesState) {
      case _LoadState.loading:
        return const Center(child: CircularProgressIndicator(color: _accentBlue));
      case _LoadState.error:
        return _ErrorRetry(message: _courseError ?? 'Could not load courses', onRetry: () => _loadCourses(forceRefresh: true));
      case _LoadState.empty:
        return const _Empty(message: 'No courses yet.', icon: Icons.menu_book_outlined);
      case _LoadState.loaded:
        final visible = _visibleCourses;
        if (visible.isEmpty) return const _Empty(message: 'No courses match your search.', icon: Icons.search_off);
        return NotificationListener<ScrollNotification>(
          onNotification: (n) {
            if (n.metrics.pixels >= n.metrics.maxScrollExtent - 200) _loadMoreCourses();
            return false;
          },
          child: ListView.builder(
            padding: const EdgeInsets.fromLTRB(16, 0, 16, 16),
            itemCount: visible.length + (_coursesHasMore ? 1 : 0),
            itemBuilder: (context, index) {
              if (index >= visible.length) {
                return const Padding(padding: EdgeInsets.all(12), child: Center(child: CircularProgressIndicator(strokeWidth: 2, color: _accentBlue)));
              }
              return _CourseCard(course: visible[index], onTap: () => _onCourseSelected(visible[index]));
            },
          ),
        );
    }
  }

  Widget _buildTopics() {
    final course = _selectedCourse!;
    switch (_topicsState) {
      case _LoadState.loading:
        return const Center(child: CircularProgressIndicator(color: _accentBlue));
      case _LoadState.error:
        return _ErrorRetry(message: _topicError ?? 'Could not load topics', onRetry: () => _loadTopics(course));
      case _LoadState.empty:
        return const _Empty(message: 'No topics in this course yet.', icon: Icons.topic_outlined);
      case _LoadState.loaded:
        final visible = _visibleTopics;
        if (visible.isEmpty) return const _Empty(message: 'No topics match your search.', icon: Icons.search_off);
        // two-column grid; efficient for long lists; consistent heights
        return GridView.builder(
          padding: const EdgeInsets.fromLTRB(16, 4, 16, 16),
          gridDelegate: const SliverGridDelegateWithFixedCrossAxisCount(
            crossAxisCount: 2,
            crossAxisSpacing: 10,
            mainAxisSpacing: 10,
            mainAxisExtent: 108,
          ),
          itemCount: visible.length,
          itemBuilder: (context, index) => _TopicCard(
            topic: visible[index],
            number: visible[index].orderIndex + 1,
            busy: _creatingConversation,
            onTap: () => _onTopicSelected(visible[index]),
          ),
        );
    }
  }
}

class _SearchField extends StatelessWidget {
  const _SearchField({required this.hintText, required this.onChanged});
  final String hintText;
  final ValueChanged<String> onChanged;

  @override
  Widget build(BuildContext context) {
    return TextField(
      onChanged: onChanged,
      style: const TextStyle(color: AppColors.primary),
      decoration: InputDecoration(
        hintText: hintText,
        hintStyle: const TextStyle(color: AppColors.mediumGraphite),
        filled: true,
        fillColor: AppColors.iceWhite,
        border: OutlineInputBorder(borderRadius: BorderRadius.circular(12), borderSide: const BorderSide(color: AppColors.silver)),
        enabledBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(12), borderSide: const BorderSide(color: AppColors.silver)),
        focusedBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(12), borderSide: const BorderSide(color: AppColors.primary, width: 1.5)),
        contentPadding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
        prefixIcon: const Icon(Icons.search, color: AppColors.mediumGraphite, size: 18),
        isDense: true,
      ),
    );
  }
}

class _CourseCard extends StatelessWidget {
  const _CourseCard({required this.course, required this.onTap});
  final Course course;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return Material(
      color: Colors.transparent,
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(14),
        splashColor: AppColors.primary.withValues(alpha: 0.08),
        child: Container(
          margin: const EdgeInsets.symmetric(vertical: 4),
          padding: const EdgeInsets.symmetric(vertical: 10, horizontal: 12),
          constraints: const BoxConstraints(minHeight: 56), // compact
          decoration: BoxDecoration(
            color: AppColors.pureWhite, // white surface, restrained blue accent
            borderRadius: BorderRadius.circular(14),
            border: Border.all(color: AppColors.silver),
          ),
          child: Row(
            children: <Widget>[
              _courseIcon(course),
              const SizedBox(width: 12),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  mainAxisAlignment: MainAxisAlignment.center,
                  children: <Widget>[
                    Text(course.title, maxLines: 1, overflow: TextOverflow.ellipsis,
                        style: const TextStyle(color: AppColors.primary, fontWeight: FontWeight.w600, fontSize: 14)),
                    if (course.topicCount > 0)
                      Text('${course.topicCount} ${course.topicCount == 1 ? 'topic' : 'topics'}',
                          style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 11)),
                  ],
                ),
              ),
              const Icon(Icons.chevron_right, color: AppColors.primary, size: 20),
            ],
          ),
        ),
      ),
    );
  }

  Widget _courseIcon(Course course) {
    final art = course.artworkUrl;
    if (art != null && art.isNotEmpty && (art.startsWith('http://') || art.startsWith('https://'))) {
      return ClipRRect(
        borderRadius: BorderRadius.circular(8),
        child: Image.network(art, width: 36, height: 36, fit: BoxFit.cover, errorBuilder: (_, __, ___) => _icon()),
      );
    }
    return _icon();
  }

  Widget _icon() => Container(
        width: 36, height: 36,
        decoration: BoxDecoration(color: AppColors.primary.withValues(alpha: 0.08), borderRadius: BorderRadius.circular(8)),
        child: const Icon(Icons.menu_book, color: AppColors.primary, size: 20),
      );
}

class _TopicCard extends StatelessWidget {
  const _TopicCard({required this.topic, required this.number, required this.onTap, required this.busy});
  final CourseTopic topic;
  final int number;
  final VoidCallback onTap;
  final bool busy;

  @override
  Widget build(BuildContext context) {
    return Material(
      color: Colors.transparent,
      child: InkWell(
        onTap: busy ? null : onTap,
        borderRadius: BorderRadius.circular(14),
        splashColor: AppColors.primary.withValues(alpha: 0.08),
        child: Container(
          padding: const EdgeInsets.all(12),
          decoration: BoxDecoration(
            color: AppColors.pureWhite,
            borderRadius: BorderRadius.circular(14),
            border: Border.all(color: AppColors.silver),
          ),
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: <Widget>[
              Row(children: <Widget>[
                Container(
                  width: 24, height: 24,
                  decoration: BoxDecoration(color: AppColors.primary.withValues(alpha: 0.10), shape: BoxShape.circle),
                  child: Center(child: Text('$number', style: const TextStyle(color: AppColors.primary, fontSize: 11, fontWeight: FontWeight.w600))),
                ),
                const Spacer(),
                Container(width: 6, height: 6, decoration: const BoxDecoration(color: AppColors.primary, shape: BoxShape.circle)),
              ]),
              const SizedBox(height: 8),
              Expanded(
                child: Text(topic.title, maxLines: 3, overflow: TextOverflow.ellipsis,
                    style: const TextStyle(color: AppColors.primary, fontWeight: FontWeight.w600, fontSize: 13, height: 1.25)),
              ),
              const Align(alignment: Alignment.bottomRight, child: Icon(Icons.arrow_forward, color: AppColors.primary, size: 16)),
            ],
          ),
        ),
      ),
    );
  }
}

class _Empty extends StatelessWidget {
  const _Empty({required this.message, required this.icon});
  final String message;
  final IconData icon;
  @override
  Widget build(BuildContext context) => Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(mainAxisSize: MainAxisSize.min, children: <Widget>[
            Icon(icon, color: AppColors.mediumGraphite, size: 36),
            const SizedBox(height: 12),
            Text(message, textAlign: TextAlign.center, style: const TextStyle(color: AppColors.mediumGraphite)),
          ]),
        ),
      );
}

class _ErrorRetry extends StatelessWidget {
  const _ErrorRetry({required this.message, required this.onRetry});
  final String message;
  final VoidCallback onRetry;
  @override
  Widget build(BuildContext context) => Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Column(mainAxisSize: MainAxisSize.min, children: <Widget>[
            const Icon(Icons.error_outline, color: AppColors.mediumGraphite, size: 36),
            const SizedBox(height: 12),
            Text(message, textAlign: TextAlign.center, style: const TextStyle(color: AppColors.mediumGraphite)),
            const SizedBox(height: 12),
            OutlinedButton.icon(
              onPressed: onRetry,
              icon: const Icon(Icons.refresh, color: AppColors.primary),
              label: const Text('Retry', style: TextStyle(color: AppColors.primary)),
              style: OutlinedButton.styleFrom(side: const BorderSide(color: AppColors.primary)),
            ),
          ]),
        ),
      );
}
