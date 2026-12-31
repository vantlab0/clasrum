import 'package:flutter/material.dart';

import '../../core/config.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';
import '../../core/widgets/feature_input_card.dart';
import '../../core/widgets/clasrum_icons.dart';
import '../../services/learning_context_service.dart';
import 'flashcard_study_screen.dart';
import 'services/flashcard_service.dart';

/// Flashcards entry sheet — students enter a topic and generate flashcards.
///
/// Presentation follows the Home lesson card; generation still goes through
/// [FlashcardService] and the existing lesson-scoped backend endpoints.
class FlashcardsScreen extends StatefulWidget {
  const FlashcardsScreen({
    super.key,
    required this.config,
    required this.storage,
    this.initialNoteTitle,
    this.initialNoteContent,
    this.initialDescription,
    this.initialLessonId,
    this.initialSubject,
    this.initialClassLevel,
    this.autoGenerate = false,
  });

  final AppConfig config;
  final AppStorage storage;
  final String? initialNoteTitle;
  final String? initialNoteContent;
  final String? initialDescription;
  final String? initialLessonId;
  final String? initialSubject;
  final String? initialClassLevel;

  /// Starts the existing flashcard generation once after the first frame.
  final bool autoGenerate;

  @override
  State<FlashcardsScreen> createState() => _FlashcardsScreenState();
}

class _FlashcardsScreenState extends State<FlashcardsScreen> {
  late final TextEditingController _topicController;
  late final TextEditingController _descriptionController;
  late int _cardCount;
  bool _isGenerating = false;
  String? _error;
  String? _subject;
  String? _classLevel;
  String? _lessonId;

  @override
  void initState() {
    super.initState();
    final String seed = widget.initialNoteTitle?.trim().isNotEmpty == true
        ? widget.initialNoteTitle!.trim()
        : _firstLine(widget.initialNoteContent);
    _topicController = TextEditingController(text: seed);
    _descriptionController = TextEditingController(
      text: widget.initialDescription ?? '',
    );
    _subject = widget.initialSubject;
    _classLevel =
        widget.initialClassLevel ?? widget.storage.defaultLearningLevel;
    _lessonId = widget.initialLessonId;
    _cardCount = 10;
    if (widget.autoGenerate) {
      WidgetsBinding.instance.addPostFrameCallback((_) {
        if (mounted) _generateFlashcards();
      });
    }
  }

  @override
  void dispose() {
    _topicController.dispose();
    _descriptionController.dispose();
    super.dispose();
  }

  static String _firstLine(String? value) {
    if (value == null) return '';
    for (final String line in value.split('\n')) {
      final String trimmed = line.trim();
      if (trimmed.isNotEmpty) {
        return trimmed.length > 180
            ? '${trimmed.substring(0, 180)}...'
            : trimmed;
      }
    }
    return '';
  }

  Future<String> _generateDescription(String topic) async {
    final service = LearningContextService(
      config: widget.config,
      storage: widget.storage,
    );
    try {
      return await service.generate(
        topic: topic,
        learningLevel: _classLevel,
        feature: 'flashcards',
      );
    } finally {
      service.close();
    }
  }

  Future<String> _resolveLessonId(
    FlashcardService service,
    String topic,
    String description,
  ) async {
    final String? existing = _lessonId;
    if (existing != null && existing.isNotEmpty) return existing;

    final String? lastLesson = widget.storage.lastLessonId;
    if (lastLesson != null && lastLesson.isNotEmpty) {
      _lessonId = lastLesson;
      return lastLesson;
    }

    final String created = await service.createLesson(
      topic: topic,
      learningLevel: _classLevel ?? 'high_school',
      durationMinutes: widget.storage.defaultDurationMinutes ?? 30,
      subject: _subject,
      description: description,
    );
    _lessonId = created;
    await widget.storage.setLastLessonId(created);
    await widget.storage.markLessonOpened(created);
    return created;
  }

  Future<void> _generateFlashcards() async {
    if (_isGenerating) return;
    final String topic = _topicController.text.trim();
    if (topic.length < 2) {
      setState(() => _error = 'Enter a topic with at least 2 characters.');
      return;
    }

    final String description = _descriptionController.text.trim();
    setState(() {
      _isGenerating = true;
      _error = null;
    });
    final FlashcardService service = FlashcardService(
      config: widget.config,
      storage: widget.storage,
    );

    try {
      final String lessonId = await _resolveLessonId(service, topic, description);
      final FlashcardSetSummary summary = await service.generate(
        lessonId: lessonId,
        topic: topic,
        subject: _subject,
        classLevel: _classLevel,
        description: description,
        cardCount: _cardCount,
      );
      if (!mounted) return;
      // Close the entry sheet before pushing the existing study screen so the
      // study page sits directly above the shell/notes sheet.
      Navigator.of(context).pop();
      await Navigator.of(context).push<void>(
        MaterialPageRoute<void>(
          builder: (_) => FlashcardStudyScreen(
            config: widget.config,
            storage: widget.storage,
            lessonId: lessonId,
            flashcardSetId: summary.id,
            topic: summary.topic,
            subject: summary.subject ?? _subject,
            classLevel: summary.classLevel ?? _classLevel,
          ),
        ),
      );
    } on FlashcardServiceException catch (error) {
      if (!mounted) return;
      setState(() => _error = error.message);
    } catch (_) {
      if (!mounted) return;
      setState(() =>
          _error = 'Could not generate flashcards. Please try again.');
    } finally {
      service.close();
      if (mounted) setState(() => _isGenerating = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return SingleChildScrollView(
      padding: const EdgeInsets.fromLTRB(20, 6, 20, 24),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          const Text(
            'Turn any topic into interactive flashcards that help you remember.',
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
            choiceLabel: 'CARDS',
            choiceOptions: const <int>[5, 10, 15, 20, 30],
            selectedChoice: _cardCount,
            choiceFormatter: (value) => '$value cards',
            onChoiceChanged: (value) => setState(() => _cardCount = value),
            actionLabel: 'Generate Flashcards',
            actionIcon: ClasrumIconKind.flashcard,
            actionError: _error,
            loading: _isGenerating,
            onAction: _generateFlashcards,
          ),
        ],
      ),
    );
  }
}
