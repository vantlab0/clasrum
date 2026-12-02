import 'package:flutter/material.dart';

import '../../core/config.dart';
import '../../core/theme.dart';
import '../mingpt/mingpt_chat_screen.dart';

/// Content for the single Topics bottom sheet.
///
/// The sheet chrome (drag handle, header, close button, rounded surface) is
/// provided by `showPremiumBottomSheet`; this widget renders content only so
/// there is exactly one sheet, never a sheet nested inside another sheet.
///
/// Flow inside the one sheet:
///   1. Courses are listed first.
///   2. Tapping a course swaps this sheet's content to a grid of that
///      course's topics (a back affordance returns to the course list).
///   3. Tapping a topic closes the sheet and opens MiniGPT topic learning
///      with the selected course and topic.
class TopicsBottomDrawer extends StatefulWidget {
  const TopicsBottomDrawer({super.key});

  @override
  State<TopicsBottomDrawer> createState() => _TopicsBottomDrawerState();
}

class _TopicsBottomDrawerState extends State<TopicsBottomDrawer> {
  static const Color _accentBlue = Color(0xFF1E88E5);

  // Placeholder courses - in production these would come from the backend
  final List<Map<String, String>> _courses = const [
    {'id': 'course_1', 'title': 'Introduction to Calculus'},
    {'id': 'course_2', 'title': 'Physics Fundamentals'},
    {'id': 'course_3', 'title': 'Data Structures'},
  ];

  // Placeholder topics per course
  final Map<String, List<Map<String, String>>> _topicsByCourse = const {
    'course_1': [
      {'id': 'topic_1', 'title': 'Limits and Continuity'},
      {'id': 'topic_2', 'title': 'Derivatives'},
    ],
    'course_2': [
      {'id': 'topic_3', 'title': "Newton's Laws"},
      {'id': 'topic_4', 'title': 'Energy Conservation'},
    ],
    'course_3': [
      {'id': 'topic_5', 'title': 'Algorithms'},
      {'id': 'topic_6', 'title': 'Data Structures'},
    ],
  };

  String _courseSearchQuery = '';

  /// Null => showing the course list; otherwise showing this course's topics.
  Map<String, String>? _selectedCourse;

  // Select a course and show its topics inside the same sheet.
  void _onCourseSelected(Map<String, String> course) {
    setState(() => _selectedCourse = course);
  }

  void _onShowCourses() {
    setState(() => _selectedCourse = null);
  }

  // Navigate directly to MiniGPT with topic learning mode
  void _onTopicSelected(Map<String, String> topic) {
    if (!mounted) return;
    final String courseTitle = _selectedCourse?['title'] ?? '';
    final String topicTitle = topic['title'] ?? '';

    // Close the sheet, then navigate to MiniGPT with topic learning mode.
    Navigator.of(context).pop();
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => MinGptChatScreen(
          config: AppConfig.fromEnvironment(),
          conversationMode: 'topic_learning',
          courseTitle: courseTitle,
          topicTitle: topicTitle,
        ),
      ),
    );
  }

  List<Map<String, String>> get _visibleCourses {
    final String query = _safeLower(_courseSearchQuery);
    return _courses
        .where((course) => _safeLower(course['title']).contains(query))
        .toList();
  }

  List<Map<String, String>> get _selectedCourseTopics {
    final String? id = _selectedCourse?['id'];
    return _topicsByCourse[id] ?? const [];
  }

  String _safeLower(String? str) => (str ?? '').toLowerCase();

  // Build a course card widget
  Widget _buildCourseCard(Map<String, String> course) {
    final String title = course['title'] ?? '';
    return GestureDetector(
      onTap: () => _onCourseSelected(course),
      child: Container(
        margin: const EdgeInsets.symmetric(vertical: 4, horizontal: 8),
        padding: const EdgeInsets.symmetric(vertical: 12, horizontal: 16),
        decoration: BoxDecoration(
          color: AppColors.iceWhite,
          borderRadius: BorderRadius.circular(12),
          border: Border.all(color: AppColors.silver),
        ),
        child: Row(
          children: <Widget>[
            const Icon(Icons.menu_book, color: _accentBlue, size: 20),
            const SizedBox(width: 12),
            Expanded(
              child: Text(
                title,
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: const TextStyle(
                  color: AppColors.primary,
                  fontWeight: FontWeight.w600,
                ),
              ),
            ),
            const Icon(Icons.chevron_right, color: _accentBlue, size: 20),
          ],
        ),
      ),
    );
  }

  // Build a topic tile for the topics grid
  Widget _buildTopicGridTile(Map<String, String> topic) {
    final String title = topic['title'] ?? '';
    return GestureDetector(
      onTap: () => _onTopicSelected(topic),
      child: Container(
        padding: const EdgeInsets.symmetric(vertical: 12, horizontal: 12),
        decoration: BoxDecoration(
          color: AppColors.iceWhite,
          borderRadius: BorderRadius.circular(12),
          border: Border.all(color: AppColors.silver),
        ),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            const Icon(Icons.topic, color: _accentBlue, size: 20),
            const SizedBox(height: 8),
            Expanded(
              child: Text(
                title,
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: const TextStyle(
                  color: AppColors.primary,
                  fontWeight: FontWeight.w600,
                ),
              ),
            ),
            const Align(
              alignment: Alignment.bottomRight,
              child: Icon(Icons.chevron_right, color: _accentBlue, size: 16),
            ),
          ],
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final bool showingTopics = _selectedCourse != null;
    final String headerTitle = showingTopics
        ? (_selectedCourse?['title'] ?? 'Topics')
        : 'Your Courses';

    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        // Header (single in-sheet header; the sheet itself adds no second one)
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
                child: Text(
                  headerTitle,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(
                    color: _accentBlue,
                    fontSize: 18,
                    fontWeight: FontWeight.w600,
                    letterSpacing: -0.3,
                  ),
                ),
              ),
            ],
          ),
        ),

        // Course search field (only while choosing a course)
        if (!showingTopics)
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 0, 16, 12),
            child: TextField(
              onChanged: (query) => setState(() => _courseSearchQuery = query),
              decoration: InputDecoration(
                hintText: 'Search courses',
                hintStyle: const TextStyle(color: AppColors.mediumGraphite),
                filled: true,
                fillColor: AppColors.iceWhite,
                border: OutlineInputBorder(
                  borderRadius: BorderRadius.circular(12),
                  borderSide: const BorderSide(color: AppColors.silver),
                ),
                enabledBorder: OutlineInputBorder(
                  borderRadius: BorderRadius.circular(12),
                  borderSide: const BorderSide(color: AppColors.silver),
                ),
                contentPadding:
                    const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
                prefixIcon: const Icon(
                  Icons.search,
                  color: AppColors.mediumGraphite,
                  size: 18,
                ),
              ),
              style: const TextStyle(color: AppColors.primary),
            ),
          ),

        // Content: course list OR topics grid, scrollable inside the one sheet
        Expanded(
          child: showingTopics
              ? GridView.builder(
                  padding: const EdgeInsets.fromLTRB(16, 4, 16, 16),
                  gridDelegate: const SliverGridDelegateWithFixedCrossAxisCount(
                    crossAxisCount: 2,
                    crossAxisSpacing: 8,
                    mainAxisSpacing: 8,
                    childAspectRatio: 1.4,
                  ),
                  itemCount: _selectedCourseTopics.length,
                  itemBuilder: (context, index) =>
                      _buildTopicGridTile(_selectedCourseTopics[index]),
                )
              : ListView(
                  padding: const EdgeInsets.fromLTRB(16, 0, 16, 16),
                  children: _visibleCourses
                      .map((course) => _buildCourseCard(course))
                      .toList(),
                ),
        ),
      ],
    );
  }
}
