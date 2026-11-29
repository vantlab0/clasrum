import 'dart:async';
import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;

import '../../core/config.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';
import '../../core/widgets/feature_input_card.dart';
import '../../core/widgets/glass_widgets.dart';
import '../../core/widgets/pwony_icons.dart';
import '../../services/learning_context_service.dart';

/// Test Yourself entry sheet — generate a quick AI-grounded quiz from a topic.
///
/// Generation and assessment stay in the existing backend quiz service; this
/// widget only presents the flow with the Home input-card language.
class TestYourselfScreen extends StatefulWidget {
  const TestYourselfScreen({
    super.key,
    required this.config,
    required this.storage,
    this.initialTopic,
    this.initialNoteContent,
    this.initialDescription,
    this.initialLessonId,
    this.initialSubject,
    this.initialClassLevel,
  });

  final AppConfig config;
  final AppStorage storage;
  final String? initialTopic;
  final String? initialNoteContent;
  final String? initialDescription;
  final String? initialLessonId;
  final String? initialSubject;
  final String? initialClassLevel;

  @override
  State<TestYourselfScreen> createState() => _TestYourselfScreenState();
}

class QuizQuestion {
  const QuizQuestion({
    required this.question,
    required this.options,
    required this.correctIndex,
    this.explanation,
  });

  final String question;
  final List<String> options;
  final int correctIndex;
  final String? explanation;

  factory QuizQuestion.fromJson(Map<String, dynamic> json) {
    final List<dynamic> rawOptions = json['options'] as List<dynamic>? ?? [];
    return QuizQuestion(
      question: json['question'] as String? ?? 'Untitled question',
      options: rawOptions.map((value) => '$value').toList(growable: false),
      correctIndex: (json['correct_index'] as num?)?.toInt() ?? 0,
      explanation: json['explanation'] as String?,
    );
  }
}

class _TestYourselfScreenState extends State<TestYourselfScreen> {
  static const List<int> _questionOptions = <int>[5, 10, 15, 20];
  static const List<int> _durationOptions = <int>[5, 10, 15, 20];

  late final TextEditingController _topicController;
  late final TextEditingController _descriptionController;
  Timer? _timer;
  DateTime? _startedAt;

  int _questionCount = 5;
  int _durationMinutes = 5;
  int _currentIndex = 0;
  int _remainingSeconds = 5 * 60;
  bool _isGenerating = false;
  bool _timerRunning = false;
  bool _showingResults = false;
  List<QuizQuestion> _questions = const <QuizQuestion>[];
  final Map<int, int> _selectedAnswers = <int, int>{};
  String? _error;
  String? _lessonId;
  String? _subject;
  String? _classLevel;

  @override
  void initState() {
    super.initState();
    final String seed = widget.initialTopic?.trim().isNotEmpty == true
        ? widget.initialTopic!.trim()
        : (widget.initialNoteContent != null
            ? _firstLine(widget.initialNoteContent!)
            : '');
    _lessonId = widget.initialLessonId;
    _subject = widget.initialSubject;
    _classLevel = widget.initialClassLevel;
    _topicController = TextEditingController(text: seed);
    _descriptionController =
        TextEditingController(text: widget.initialDescription ?? '');
  }

  @override
  void dispose() {
    _timer?.cancel();
    _topicController.dispose();
    _descriptionController.dispose();
    super.dispose();
  }

  static String _firstLine(String value) {
    for (final String line in value.split('\n')) {
      final String trimmed = line.trim();
      if (trimmed.isNotEmpty) {
        return trimmed.length > 220 ? '${trimmed.substring(0, 220)}…' : trimmed;
      }
    }
    return '';
  }

  Map<String, String> get _authHeaders {
    final String? token = widget.storage.token;
    return <String, String>{
      'Content-Type': 'application/json',
      if (token != null) 'Authorization': 'Bearer $token',
    };
  }

  Future<String> _generateDescription(String topic) async {
    final service = LearningContextService(
      config: widget.config,
      storage: widget.storage,
    );
    try {
      return await service.generate(
        topic: topic,
        learningLevel: _classLevel ?? widget.storage.defaultLearningLevel,
      );
    } finally {
      service.close();
    }
  }

  Future<String> _resolveLessonId(String topic, String description) async {
    final String? existing = _lessonId;
    if (existing != null && existing.isNotEmpty) return existing;

    final String? lastLesson = widget.storage.lastLessonId;
    if (lastLesson != null && lastLesson.isNotEmpty) {
      _lessonId = lastLesson;
      return lastLesson;
    }

    final String level = widget.storage.defaultLearningLevel ?? 'high_school';
    final http.Response response = await http.post(
      widget.config.apiUri('/lessons'),
      headers: _authHeaders,
      body: jsonEncode(<String, dynamic>{
        'topic': topic,
        'learning_level': level,
        'duration_minutes': _durationMinutes,
        if (description.isNotEmpty) 'description': description,
      }),
    );
    if (response.statusCode != 200) {
      throw Exception('Could not create a lesson for this quiz.');
    }
    final Map<String, dynamic> body =
        jsonDecode(utf8.decode(response.bodyBytes)) as Map<String, dynamic>;
    final String id = body['id'] as String;
    _lessonId = id;
    await widget.storage.setLastLessonId(id);
    await widget.storage.markLessonOpened(id);
    return id;
  }

  Future<void> _generateQuiz() async {
    final String topic = _topicController.text.trim();
    if (topic.length < 2) {
      setState(() => _error = 'Enter a topic with at least 2 characters.');
      return;
    }
    final String description = _descriptionController.text.trim();

    setState(() {
      _isGenerating = true;
      _error = null;
      _questions = const <QuizQuestion>[];
      _selectedAnswers.clear();
      _currentIndex = 0;
      _remainingSeconds = _durationMinutes * 60;
      _startedAt = DateTime.now();
      _timerRunning = false;
      _timer?.cancel();
      _showingResults = false;
    });

    try {
      final String lessonId = await _resolveLessonId(topic, description);
      final http.Response response = await http.post(
        widget.config.apiUri('/lessons/$lessonId/quiz/generate'),
        headers: _authHeaders,
        body: jsonEncode(<String, dynamic>{
          'topic': topic,
          'question_count': _questionCount,
          'duration_minutes': _durationMinutes,
          'subject': _subject,
          'class_level': _classLevel ?? widget.storage.defaultLearningLevel,
          if (description.isNotEmpty) 'description': description,
        }),
      );

      if (!mounted) return;
      final Map<String, dynamic> body =
          jsonDecode(utf8.decode(response.bodyBytes)) as Map<String, dynamic>;

      if (response.statusCode == 200) {
        final List<dynamic> rawQuestions =
            body['questions'] as List<dynamic>? ?? const <dynamic>[];
        final List<QuizQuestion> questions = rawQuestions
            .whereType<Map<String, dynamic>>()
            .map(QuizQuestion.fromJson)
            .toList(growable: false);

        setState(() {
          _questions = questions;
          _isGenerating = false;
          _timerRunning = questions.isNotEmpty;
        });
        if (questions.isNotEmpty) _startTimer();
        return;
      }

      final Map<String, dynamic>? error =
          body['error'] as Map<String, dynamic>?;
      setState(() {
        _isGenerating = false;
        _error = error?['message'] as String? ??
            'Quiz generation failed (HTTP ${response.statusCode}).';
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _isGenerating = false;
        _error = 'Could not generate the quiz. Please try again.';
      });
    }
  }

  void _startTimer() {
    _timer?.cancel();
    _timer = Timer.periodic(const Duration(seconds: 1), (timer) {
      if (!mounted) {
        timer.cancel();
        return;
      }
      if (!_timerRunning) return;
      if (_remainingSeconds <= 1) {
        timer.cancel();
        _submitQuiz();
        return;
      }
      setState(() => _remainingSeconds -= 1);
    });
  }

  void _submitQuiz() {
    if (_questions.isEmpty) return;
    _timer?.cancel();
    setState(() {
      _timerRunning = false;
      _showingResults = true;
    });
  }

  int get _correctCount {
    int correct = 0;
    for (int i = 0; i < _questions.length; i++) {
      if (_selectedAnswers[i] == _questions[i].correctIndex) correct++;
    }
    return correct;
  }

  String _formatClock(int seconds) {
    final int minutes = seconds ~/ 60;
    final int remainder = seconds % 60;
    return '${minutes.toString().padLeft(2, '0')}:${remainder.toString().padLeft(2, '0')}';
  }

  Widget _questionCountSelector() {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: <Widget>[
        const Text(
          'QUESTIONS',
          style: TextStyle(
            color: AppColors.mediumGraphite,
            fontSize: 11,
            fontWeight: FontWeight.w700,
            letterSpacing: 0.9,
          ),
        ),
        const SizedBox(height: 10),
        Wrap(
          spacing: 10,
          runSpacing: 10,
          children: <Widget>[
            for (final count in _questionOptions)
              _CountChoice(
                label: '$count',
                selected: count == _questionCount,
                enabled: !_isGenerating,
                onTap: () => setState(() => _questionCount = count),
              ),
          ],
        ),
      ],
    );
  }

  @override
  Widget build(BuildContext context) {
    if (_isGenerating) {
      return ConstrainedBox(
        constraints: BoxConstraints(maxHeight: 320),
        child: Center(
          child: Column(
            mainAxisSize: MainAxisSize.min,
            children: <Widget>[
              CircularProgressIndicator(strokeWidth: 2, color: AppColors.primary),
              SizedBox(height: 16),
              Text(
                'Creating your quiz…',
                style: TextStyle(color: AppColors.mediumGraphite, fontSize: 14),
              ),
            ],
          ),
        ),
      );
    }
    if (_showingResults) return _buildResultsState();
    if (_questions.isNotEmpty) return _buildQuizState();
    return _buildLandingState();
  }

  Widget _buildLandingState() {
    return SingleChildScrollView(
      padding: const EdgeInsets.fromLTRB(20, 6, 20, 24),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          const Text(
            'Create a quick test and see what you have learned.',
            style: TextStyle(
              color: AppColors.mediumGraphite,
              fontSize: 14,
              height: 1.45,
            ),
          ),
          const SizedBox(height: 18),
          FeatureInputCard(
            topicController: _topicController,
            descriptionController: _descriptionController,
            onGenerateDescription: _generateDescription,
            duration: _durationMinutes,
            durationOptions: _durationOptions,
            onDurationChanged: (value) => setState(() {
              _durationMinutes = value;
              _remainingSeconds = value * 60;
            }),
            extraContent: _questionCountSelector(),
            actionLabel: 'Start Test',
            actionIcon: PwonyIconKind.startLearning,
            actionError: _error,
            loading: _isGenerating,
            onAction: _generateQuiz,
          ),
        ],
      ),
    );
  }

  Widget _buildQuizState() {
    final QuizQuestion question = _questions[_currentIndex];
    final int? selected = _selectedAnswers[_currentIndex];

    return SingleChildScrollView(
      padding: const EdgeInsets.fromLTRB(20, 6, 20, 24),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          Row(
            children: <Widget>[
              Text(
                'Question ${_currentIndex + 1}/${_questions.length}',
                style: const TextStyle(
                  color: AppColors.mediumGraphite,
                  fontSize: 12,
                ),
              ),
              const Spacer(),
              Text(
                _formatClock(_remainingSeconds),
                style: const TextStyle(
                  color: AppColors.primary,
                  fontSize: 13,
                  fontWeight: FontWeight.w600,
                ),
              ),
            ],
          ),
          const SizedBox(height: 14),
          GlassContainer(
            light: true,
            radius: AppRadius.card,
            blurSigma: 18,
            backgroundOpacity: 0.82,
            borderOpacity: 0.9,
            padding: const EdgeInsets.fromLTRB(18, 18, 18, 16),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: <Widget>[
                Text(
                  question.question,
                  style: const TextStyle(
                    color: AppColors.primary,
                    fontSize: 19,
                    fontWeight: FontWeight.w600,
                    height: 1.35,
                  ),
                ),
                const SizedBox(height: 18),
                for (int i = 0; i < question.options.length; i++) ...<Widget>[
                  _AnswerOption(
                    label: question.options[i],
                    selected: selected == i,
                    onTap: () {
                      setState(() => _selectedAnswers[_currentIndex] = i);
                    },
                  ),
                  const SizedBox(height: 10),
                ],
              ],
            ),
          ),
          const SizedBox(height: 16),
          Row(
            children: <Widget>[
              if (_currentIndex > 0)
                OutlinedButton(
                  onPressed: () => setState(() => _currentIndex -= 1),
                  style: OutlinedButton.styleFrom(
                    foregroundColor: AppColors.primary,
                    side: const BorderSide(color: AppColors.silver),
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(AppRadius.capsule),
                    ),
                  ),
                  child: const Text('Previous'),
                ),
              const Spacer(),
              FilledButton(
                onPressed: _currentIndex >= _questions.length - 1
                    ? _submitQuiz
                    : () => setState(() => _currentIndex += 1),
                style: FilledButton.styleFrom(
                  backgroundColor: AppColors.primary,
                  foregroundColor: AppColors.pureWhite,
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(AppRadius.capsule),
                  ),
                ),
                child: Text(
                  _currentIndex >= _questions.length - 1 ? 'Submit' : 'Next',
                ),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildResultsState() {
    final int total = _questions.length;
    final int correct = _correctCount;
    final int percentage = total == 0 ? 0 : (correct * 100 / total).round();
    final Duration elapsed = _startedAt == null
        ? Duration.zero
        : DateTime.now().difference(_startedAt!);

    return SingleChildScrollView(
      padding: const EdgeInsets.fromLTRB(20, 12, 20, 28),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          GlassContainer(
            light: true,
            radius: AppRadius.card,
            padding: const EdgeInsets.symmetric(vertical: 34, horizontal: 20),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: <Widget>[
                const PwonyIcon(
                  PwonyIconKind.startLearning,
                  size: 44,
                  color: AppColors.primary,
                ),
                const SizedBox(height: 18),
                Text(
                  '$correct / $total correct',
                  style: const TextStyle(
                    color: AppColors.primary,
                    fontSize: 24,
                    fontWeight: FontWeight.w600,
                  ),
                ),
                const SizedBox(height: 6),
                Text(
                  '$percentage% • ${elapsed.inMinutes}:${(elapsed.inSeconds % 60).toString().padLeft(2, '0')}',
                  style: const TextStyle(
                    color: AppColors.mediumGraphite,
                    fontSize: 14,
                  ),
                ),
              ],
            ),
          ),
          const SizedBox(height: 20),
          FilledButton(
            onPressed: () => setState(() {
              _questions = const <QuizQuestion>[];
              _selectedAnswers.clear();
              _showingResults = false;
              _timerRunning = false;
              _remainingSeconds = _durationMinutes * 60;
            }),
            style: FilledButton.styleFrom(
              backgroundColor: AppColors.primary,
              foregroundColor: AppColors.pureWhite,
              minimumSize: const Size(double.infinity, 52),
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(AppRadius.capsule),
              ),
            ),
            child: const Text(
              'Try another topic',
              style: TextStyle(fontSize: 15, fontWeight: FontWeight.w600),
            ),
          ),
        ],
      ),
    );
  }
}

class _CountChoice extends StatelessWidget {
  const _CountChoice({
    required this.label,
    required this.selected,
    required this.enabled,
    required this.onTap,
  });

  final String label;
  final bool selected;
  final bool enabled;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return Semantics(
      button: true,
      selected: selected,
      enabled: enabled,
      label: 'Questions: $label',
      child: Material(
        color: Colors.transparent,
        child: InkWell(
          onTap: enabled ? onTap : null,
          borderRadius: BorderRadius.circular(AppRadius.capsule),
          child: AnimatedContainer(
            duration: const Duration(milliseconds: 200),
            padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 10),
            decoration: BoxDecoration(
              color: selected ? AppColors.primary : AppColors.softWhite,
              borderRadius: BorderRadius.circular(AppRadius.capsule),
              border: Border.all(
                color: selected ? AppColors.primary : AppColors.silver,
              ),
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

class _AnswerOption extends StatelessWidget {
  const _AnswerOption({
    required this.label,
    required this.selected,
    required this.onTap,
  });

  final String label;
  final bool selected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return Material(
      color: Colors.transparent,
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(AppRadius.md),
        child: AnimatedContainer(
          duration: const Duration(milliseconds: 180),
          padding: const EdgeInsets.all(14),
          decoration: BoxDecoration(
            color: selected
                ? AppColors.primary.withValues(alpha: 0.08)
                : AppColors.softWhite,
            borderRadius: BorderRadius.circular(AppRadius.md),
            border: Border.all(
              color: selected ? AppColors.primary : AppColors.silver,
              width: selected ? 1.3 : 1.0,
            ),
          ),
          child: Text(
            label,
            style: TextStyle(
              color: AppColors.darkGraphite,
              fontSize: 14,
              height: 1.4,
              fontWeight: selected ? FontWeight.w600 : FontWeight.w400,
            ),
          ),
        ),
      ),
    );
  }
}
