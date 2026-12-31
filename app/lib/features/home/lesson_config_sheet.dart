import 'dart:convert' as convert;
import 'dart:typed_data';

import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;

import '../../core/config.dart';
import '../../core/errors.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';
import '../../core/widgets/clasrum_icons.dart';
import '../../core/widgets/water_loading_button.dart';

enum LessonConfigSubmitMode { lesson, room }

class RoomCreationConfig {
  const RoomCreationConfig({
    required this.memberCapacity,
    required this.startNow,
    required this.scheduledStartAt,
    required this.durationMinutes,
    required this.accessMode,
  });

  final int memberCapacity;
  final bool startNow;
  final DateTime? scheduledStartAt;
  final int durationMinutes;
  final String accessMode;
}

class LessonConfigSheet extends StatefulWidget {
  const LessonConfigSheet({
    super.key,
    this.initialTeachingMode = 'detailed',
    required this.initialTopic,
    required this.initialDescription,
    required this.attachedImages,
    required this.onRemoveAttachedImage,
    required this.onTopicChanged,
    required this.onDescriptionChanged,
    required this.onGenerateDescription,
    required this.onAwaitImageDescription,
    required this.onStart,
    required this.config,
    required this.storage,
    this.submitMode = LessonConfigSubmitMode.lesson,
    this.onCreateRoom,
  });

  final String initialTeachingMode;
  final String initialTopic;
  final String initialDescription;

  /// Images attached on the Home input bar, shown in the wizard so it is
  /// clear they travel with the lesson into the realtime session.
  final List<Uint8List> attachedImages;
  final ValueChanged<int> onRemoveAttachedImage;
  final ValueChanged<String> onTopicChanged;
  final ValueChanged<String> onDescriptionChanged;
  final Future<String> Function(String topic) onGenerateDescription;

  /// Waits for any in-flight image description and returns its text, so the
  /// final step can hold (spinner) until the textarea is filled.
  final Future<String?> Function() onAwaitImageDescription;
  final AppConfig config;
  final AppStorage storage;
  final Future<String?> Function({
    required String topic,
    required String description,
    required String teachingMode,
    String? subjectCategory,
    String? teachingMethodology,
    String? lessonObjective,
    String? objectiveMode,
    String? studentQuestion,
    Map<String, dynamic>? lessonConfig,
  }) onStart;

  /// When [LessonConfigSubmitMode.room], shows a Classroom step and submits
  /// room creation instead of starting a lesson.
  final LessonConfigSubmitMode submitMode;
  final Future<String?> Function({
    required String topic,
    required String description,
    required String teachingMode,
    required String subjectCategory,
    required String teachingMethodology,
    required String lessonObjective,
    String? objectiveMode,
    String? studentQuestion,
    required RoomCreationConfig room,
    Map<String, dynamic>? lessonConfig,
  })? onCreateRoom;

  @override
  State<LessonConfigSheet> createState() => LessonConfigSheetState();
}

class LessonConfigSheetState extends State<LessonConfigSheet> {
  static const List<String> _lessonStepTitles = <String>[
    'Topic',
    'Subject',
    'Method',
    'Goal',
    'Style',
  ];
  static const List<String> _roomStepTitles = <String>[
    'Topic',
    'Subject',
    'Method',
    'Goal',
    'Style',
    'Classroom',
  ];

  int _step = 0;
  bool _forward = true;

  late final TextEditingController _topicController;
  late final TextEditingController _descriptionController;
  late final List<Uint8List> _images;
  bool _generating = false;
  bool _starting = false;
  late String _teachingMode;
  String? _error;

  // Teaching catalog (subject / methodology / objective).
  bool _catalogLoading = true;
  String? _catalogError;
  Map<String, dynamic>? _catalog;
  String? _subject;
  String? _methodology;
  String _objective = 'learn_topic';
  String? _objectiveMode;

  // AI lesson configuration suggestion.
  bool _aiLoading = false;
  String? _aiError;
  Map<String, dynamic>? _aiConfig;
  String _aiTopicKey = '';
  late final TextEditingController _subjectLabelController;
  late final TextEditingController _domainController;
  late final TextEditingController _categoryController;
  late final TextEditingController _subcategoryController;
  late final TextEditingController _focusController;
  late final TextEditingController _approachController;
  late final TextEditingController _academicLevelController;

  // Room-only configuration.
  int _memberCapacity = 5;
  bool _startNow = true;
  DateTime? _scheduledDate;
  TimeOfDay? _scheduledTime;
  int _durationMinutes = 30;
  String _accessMode = 'invite_only';

  bool get _isRoomMode => widget.submitMode == LessonConfigSubmitMode.room;
  int get _stepCount =>
      _isRoomMode ? _roomStepTitles.length : _lessonStepTitles.length;
  List<String> get _stepTitles =>
      _isRoomMode ? _roomStepTitles : _lessonStepTitles;

  @override
  void initState() {
    super.initState();
    _teachingMode = widget.initialTeachingMode == 'solution_only'
        ? 'solution_only'
        : 'detailed';
    _topicController = TextEditingController(text: widget.initialTopic);
    _descriptionController =
        TextEditingController(text: widget.initialDescription);
    _subjectLabelController = TextEditingController();
    _domainController = TextEditingController();
    _categoryController = TextEditingController();
    _subcategoryController = TextEditingController();
    _focusController = TextEditingController();
    _approachController = TextEditingController();
    _academicLevelController = TextEditingController();
    _images = List<Uint8List>.from(widget.attachedImages);
    _loadCatalog();
  }

  @override
  void dispose() {
    _topicController.dispose();
    _descriptionController.dispose();
    _subjectLabelController.dispose();
    _domainController.dispose();
    _categoryController.dispose();
    _subcategoryController.dispose();
    _focusController.dispose();
    _approachController.dispose();
    _academicLevelController.dispose();
    super.dispose();
  }

  // ------------------------------------------------------------- catalog --
  Future<void> _loadCatalog() async {
    setState(() {
      _catalogLoading = true;
      _catalogError = null;
    });
    try {
      final token = widget.storage.token;
      final response = await http.get(
        widget.config.apiUri('/teaching-profiles'),
        headers: <String, String>{
          if (token != null && token.isNotEmpty)
            'Authorization': 'Bearer $token',
        },
      );
      if (!mounted) return;
      if (response.statusCode == 200) {
        final catalog =
            convert.jsonDecode(convert.utf8.decode(response.bodyBytes))
                as Map<String, dynamic>;
        setState(() {
          _catalog = catalog;
          _catalogLoading = false;
          _subject =
              _subjects.isEmpty ? null : _subjects.first['code']?.toString();
          _syncMethodology();
          _syncObjectiveMode();
        });
      } else {
        setState(() {
          _catalogLoading = false;
          _catalogError =
              'Could not load teaching options (HTTP ${response.statusCode}).';
        });
      }
    } catch (error) {
      if (!mounted) return;
      setState(() {
        _catalogLoading = false;
        _catalogError = friendlyErrorMessage(error);
      });
    }
  }

  List<Map<String, dynamic>> get _subjects =>
      ((_catalog?['subjects'] as List?) ?? const <dynamic>[])
          .whereType<Map<Object?, Object?>>()
          .map((item) => Map<String, dynamic>.from(item))
          .toList(growable: false);

  Map<String, dynamic>? get _subjectEntry {
    for (final subject in _subjects) {
      if (subject['code'] == _subject) return subject;
    }
    return null;
  }

  List<Map<String, dynamic>> get _methodologies =>
      ((_subjectEntry?['methodologies'] as List?) ?? const <dynamic>[])
          .whereType<Map<Object?, Object?>>()
          .map((item) => Map<String, dynamic>.from(item))
          .toList(growable: false);

  List<Map<String, dynamic>> get _objectives =>
      ((_catalog?['objectives'] as List?) ?? const <dynamic>[])
          .whereType<Map<Object?, Object?>>()
          .map((item) => Map<String, dynamic>.from(item))
          .toList(growable: false);

  Map<String, dynamic>? get _objectiveEntry {
    for (final item in _objectives) {
      if (item['code'] == _objective) return item;
    }
    return null;
  }

  List<Map<String, dynamic>> get _objectiveModes =>
      ((_objectiveEntry?['modes'] as List?) ?? const <dynamic>[])
          .whereType<Map<Object?, Object?>>()
          .map((item) => Map<String, dynamic>.from(item))
          .toList(growable: false);

  void _syncMethodology() {
    final available = _methodologies.map((m) => m['code']).toSet();
    if (!available.contains(_methodology)) {
      _methodology = _methodologies.isEmpty
          ? null
          : _methodologies.first['code']?.toString();
    }
  }

  void _syncObjectiveMode() {
    final available = _objectiveModes.map((m) => m['code']).toSet();
    if (_objective != 'solve_question') {
      _objectiveMode = null;
    } else if (!available.contains(_objectiveMode)) {
      _objectiveMode = _objectiveModes.isEmpty
          ? null
          : _objectiveModes.first['code']?.toString();
    }
  }

  // ---------------------------------------------------------- navigation --
  bool get _canContinue {
    switch (_step) {
      case 0:
        return _topicController.text.trim().length >= 2 && !_aiLoading;
      case 1:
        return !_aiLoading; // AI suggestion is preselected; allow continue.
      case 2:
        return (_methodology != null && _methodology!.isNotEmpty) || _catalogError != null;
      case 3:
        return _objective.isNotEmpty;
      case 4:
        return true;
      case 5:
        return _roomConfigValid;
      default:
        return true;
    }
  }

  bool get _roomConfigValid {
    if (!_isRoomMode) return true;
    if (_subject == null || _subject!.isEmpty) return false;
    if (_methodology == null || _methodology!.isEmpty) return false;
    if (_objective.isEmpty) return false;
    if (_objective == 'solve_question' &&
        (_objectiveMode == null || _objectiveMode!.isEmpty)) {
      return false;
    }
    if (_startNow) return true;
    final when = _scheduledDateTime;
    return when != null && when.isAfter(DateTime.now());
  }

  DateTime? get _scheduledDateTime {
    final date = _scheduledDate;
    final time = _scheduledTime;
    if (date == null || time == null) return null;
    return DateTime(date.year, date.month, date.day, time.hour, time.minute);
  }

  Future<void> _ensureAiConfig({bool force = false}) async {
    final topic = _topicController.text.trim();
    if (topic.length < 2) return;
    final key = topic.toLowerCase();
    if (!force && _aiConfig != null && _aiTopicKey == key) return;
    if (_aiLoading) return;
    setState(() {
      _aiLoading = true;
      _aiError = null;
      _error = null;
    });
    try {
      final token = widget.storage.token;
      final response = await http
          .post(
            widget.config.apiUri('/ai/lesson-config'),
            headers: <String, String>{
              'Content-Type': 'application/json',
              if (token != null && token.isNotEmpty)
                'Authorization': 'Bearer $token',
            },
            body: convert.jsonEncode(<String, dynamic>{
              'topic': topic,
              'description': _descriptionController.text.trim().isEmpty
                  ? null
                  : _descriptionController.text.trim(),
              // Learning level unknown in this sheet; backend may infer.
            }),
          )
          .timeout(const Duration(seconds: 45));
      if (!mounted) return;
      if (response.statusCode >= 200 && response.statusCode < 300) {
        final data =
            convert.jsonDecode(convert.utf8.decode(response.bodyBytes))
                as Map<String, dynamic>;
        _applyAiConfig(data, topicKey: key);
      } else {
        setState(() {
          _aiError =
              'Could not generate suggestions (HTTP ${response.statusCode}). You can still continue.';
          _aiTopicKey = key;
          _applyFallbackAiConfig(topic);
        });
      }
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _aiError = 'Could not generate suggestions. You can still continue.';
        _aiTopicKey = topic.toLowerCase();
        _applyFallbackAiConfig(topic);
      });
    } finally {
      if (mounted) setState(() => _aiLoading = false);
    }
  }

  void _applyFallbackAiConfig(String topic) {
    _applyAiConfig(<String, dynamic>{
      'subject_category': _subject ?? 'mathematics',
      'subject': _subjectEntry?['name'] ?? 'General',
      'domain': _subjectEntry?['name'] ?? 'General',
      'category': 'General',
      'subcategory': topic.trim(),
      'topic': topic.trim(),
      'learning_focus': 'Understand ${topic.trim()}',
      'teaching_methodology': _methodology ?? 'step_by_step',
      'teaching_methodology_name': '',
      'teaching_approach': '',
      'lesson_objective': _objective,
      'objective_mode': _objectiveMode,
      'academic_level': null,
      'reasoning': 'Fallback configuration.',
      'source': 'fallback',
    }, topicKey: topic.toLowerCase(), fromFallback: true);
  }

  void _applyAiConfig(Map<String, dynamic> data, {required String topicKey, bool fromFallback = false}) {
    final subjectCategory = (data['subject_category'] as String?)?.trim();
    final subjectName = (data['subject'] as String?)?.trim();
    final domain = (data['domain'] as String?)?.trim();
    final category = (data['category'] as String?)?.trim();
    final subcategory = (data['subcategory'] as String?)?.trim();
    final focus = (data['learning_focus'] as String?)?.trim();
    final approach = (data['teaching_approach'] as String?)?.trim();
    final method = (data['teaching_methodology'] as String?)?.trim();
    final objective = (data['lesson_objective'] as String?)?.trim();
    final mode = (data['objective_mode'] as String?)?.trim();
    final academic = (data['academic_level'] as String?)?.trim();

    if (subjectCategory != null && subjectCategory.isNotEmpty) {
      final exists = _subjects.any((s) => s['code'] == subjectCategory);
      if (exists) _subject = subjectCategory;
    }
    if (_subject == null && _subjects.isNotEmpty) {
      _subject = _subjects.first['code']?.toString();
    }
    _syncMethodology();
    if (method != null && method.isNotEmpty) {
      final exists = _methodologies.any((m) => m['code'] == method);
      if (exists) _methodology = method;
    }
    if (objective != null && objective.isNotEmpty) {
      final exists = _objectives.any((o) => o['code'] == objective);
      if (exists) _objective = objective;
    }
    _syncObjectiveMode();
    if (mode != null && mode.isNotEmpty) {
      final exists = _objectiveModes.any((m) => m['code'] == mode);
      if (exists) _objectiveMode = mode;
    }

    _subjectLabelController.text = subjectName?.isNotEmpty == true
        ? subjectName!
        : (_subjectEntry?['name']?.toString() ?? 'General');
    _domainController.text = domain?.isNotEmpty == true ? domain! : _subjectLabelController.text;
    _categoryController.text = category?.isNotEmpty == true ? category! : _domainController.text;
    _subcategoryController.text = subcategory?.isNotEmpty == true ? subcategory! : _topicController.text.trim();
    _focusController.text = focus?.isNotEmpty == true ? focus! : '';
    _approachController.text = approach?.isNotEmpty == true ? approach! : '';
    _academicLevelController.text = academic ?? '';

    _aiConfig = data;
    _aiTopicKey = topicKey;
    if (fromFallback && _aiError == null) {
      _aiError = null;
    }
  }

  Map<String, dynamic> get _lessonConfigPayload {
    return <String, dynamic>{
      'subject_category': _subject ?? 'mathematics',
      'subject': _subjectLabelController.text.trim(),
      'domain': _domainController.text.trim(),
      'category': _categoryController.text.trim(),
      'subcategory': _subcategoryController.text.trim(),
      'topic': _topicController.text.trim(),
      'learning_focus': _focusController.text.trim(),
      'teaching_methodology': _methodology ?? 'step_by_step',
      'teaching_methodology_name': (_methodologies.where((m) => m['code'] == _methodology).map((m) => m['name']).cast<String?>().firstWhere((_) => true, orElse: () => null)) ?? '',
      'teaching_approach': _approachController.text.trim(),
      'lesson_objective': _objective,
      'objective_mode': _objectiveMode,
      'academic_level': _academicLevelController.text.trim().isEmpty ? null : _academicLevelController.text.trim(),
      'reasoning': _aiConfig?['reasoning'],
      'source': _aiConfig?['source'] ?? 'user',
    };
  }

  Future<void> _next() async {
    if (_step >= _stepCount - 1) {
      await _start();
      return;
    }
    if (!_canContinue) return;
    if (_step == 0) {
      await _ensureAiConfig();
      if (!mounted) return;
      // Proceed even on AI failure (fallback/defaults applied).
    }
    if (!mounted) return;
    setState(() {
      _forward = true;
      _step++;
      _error = null;
    });
  }

  void _back() {
    if (_step == 0 || _starting) return;
    setState(() {
      _forward = false;
      _step--;
      _error = null;
    });
  }

  void _goToStep(int step) {
    if (step == _step) return;
    setState(() {
      _forward = step > _step;
      _step = step;
    });
  }

  // --------------------------------------------------------------- actions --
  void _removeImage(int index) {
    if (index < 0 || index >= _images.length) return;
    setState(() => _images.removeAt(index));
    widget.onRemoveAttachedImage(index);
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
    if (_generating || _starting) return;
    if (_topicController.text.trim().length < 2) {
      _goToStep(0);
      setState(() => _error = 'Enter a topic to start learning.');
      return;
    }
    if (_isRoomMode) {
      if (_subject == null || _subject!.isEmpty) {
        _goToStep(1);
        setState(() => _error = 'Select a subject for the room.');
        return;
      }
      if (_methodology == null || _methodology!.isEmpty) {
        _goToStep(2);
        setState(() => _error = 'Select a teaching method for the room.');
        return;
      }
      if (_objective == 'solve_question' &&
          (_objectiveMode == null || _objectiveMode!.isEmpty)) {
        _goToStep(3);
        setState(() => _error = 'Select how the question should be solved.');
        return;
      }
      if (!_startNow) {
        final when = _scheduledDateTime;
        if (when == null) {
          setState(() => _error = 'Choose a date and time for the class.');
          return;
        }
        if (!when.isAfter(DateTime.now())) {
          setState(() => _error = 'Scheduled time must be in the future.');
          return;
        }
      }
    }
    FocusScope.of(context).unfocus();
    setState(() {
      _starting = true;
      _error = null;
    });
    try {
      final described = await widget.onAwaitImageDescription();
      if (described != null && described.isNotEmpty && mounted) {
        _descriptionController.text = described;
      }
      final String? error;
      if (_isRoomMode) {
        final createRoom = widget.onCreateRoom;
        if (createRoom == null) {
          error = 'Room creation is not available.';
        } else {
          error = await createRoom(
            topic: _topicController.text,
            description: _descriptionController.text,
            teachingMode: _teachingMode,
            subjectCategory: _subject ?? '',
            teachingMethodology: _methodology ?? '',
            lessonObjective: _objective,
            objectiveMode:
                _objective == 'solve_question' ? _objectiveMode : null,
            studentQuestion:
                _objective == 'solve_question' ? _topicController.text : null,
            room: RoomCreationConfig(
              memberCapacity: _memberCapacity,
              startNow: _startNow,
              scheduledStartAt: _startNow ? null : _scheduledDateTime,
              durationMinutes: _durationMinutes,
              accessMode: _accessMode,
            ),
            lessonConfig: _lessonConfigPayload,
          );
        }
      } else {
        error = await widget.onStart(
          topic: _topicController.text,
          description: _descriptionController.text,
          teachingMode: _teachingMode,
          subjectCategory: _subject,
          teachingMethodology: _methodology,
          lessonObjective: _objective,
          objectiveMode: _objective == 'solve_question' ? _objectiveMode : null,
          studentQuestion:
              _objective == 'solve_question' ? _topicController.text : null,
          lessonConfig: _lessonConfigPayload,
        );
      }
      if (!mounted || error == null) return;
      setState(() => _error = error);
    } finally {
      if (mounted) setState(() => _starting = false);
    }
  }

  // ----------------------------------------------------------------- build --
  @override
  Widget build(BuildContext context) {
    return Column(
      mainAxisSize: MainAxisSize.min,
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        _progressHeader(),
        Flexible(
          child: SingleChildScrollView(
            padding: const EdgeInsets.fromLTRB(24, 2, 24, 6),
            child: AnimatedSwitcher(
              duration: const Duration(milliseconds: 300),
              switchInCurve: Curves.easeOutCubic,
              switchOutCurve: Curves.easeInCubic,
              transitionBuilder: (child, animation) {
                final begin =
                    _forward ? const Offset(0.18, 0) : const Offset(-0.18, 0);
                return FadeTransition(
                  opacity: animation,
                  child: SlideTransition(
                    position: Tween<Offset>(begin: begin, end: Offset.zero)
                        .animate(animation),
                    child: child,
                  ),
                );
              },
              child: KeyedSubtree(
                key: ValueKey<int>(_step),
                child: _buildStep(),
              ),
            ),
          ),
        ),
        if (_error != null)
          Padding(
            padding: const EdgeInsets.fromLTRB(24, 6, 24, 0),
            child: Text(
              _error!,
              style: const TextStyle(
                color: AppColors.darkGraphite,
                fontSize: 12.5,
              ),
            ),
          ),
        _footer(),
      ],
    );
  }

  Widget _progressHeader() {
    return Padding(
      padding: const EdgeInsets.fromLTRB(24, 0, 24, 10),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          Row(
            children: <Widget>[
              Text(
                'Step ${_step + 1} of $_stepCount',
                style: const TextStyle(
                  color: AppColors.mediumGraphite,
                  fontSize: 11,
                  fontWeight: FontWeight.w700,
                  letterSpacing: 0.8,
                ),
              ),
              const Spacer(),
              Text(
                _stepTitles[_step],
                style: const TextStyle(
                  color: AppColors.primary,
                  fontSize: 12,
                  fontWeight: FontWeight.w700,
                ),
              ),
            ],
          ),
          const SizedBox(height: 8),
          ClipRRect(
            borderRadius: BorderRadius.circular(999),
            child: LinearProgressIndicator(
              value: (_step + 1) / _stepCount,
              minHeight: 4,
              backgroundColor: AppColors.silver.withValues(alpha: 0.6),
              color: AppColors.primary,
            ),
          ),
        ],
      ),
    );
  }

  Widget _buildStep() {
    switch (_step) {
      case 0:
        return _topicStep();
      case 1:
        return _subjectStep();
      case 2:
        return _methodologyStep();
      case 3:
        return _goalStep();
      case 4:
        return _styleStep();
      case 5:
        return _classroomStep();
      default:
        return _styleStep();
    }
  }

  Widget _stepIntro(String title, String subtitle) {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: <Widget>[
        Text(
          title,
          style: const TextStyle(
            color: AppColors.ink,
            fontSize: 18,
            fontWeight: FontWeight.w700,
            letterSpacing: -0.3,
          ),
        ),
        const SizedBox(height: 4),
        Text(
          subtitle,
          style: const TextStyle(
            color: AppColors.mediumGraphite,
            fontSize: 12.5,
            height: 1.4,
          ),
        ),
      ],
    );
  }

  Widget _topicStep() {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        _stepIntro('What do you want to learn?',
            'This becomes your lesson topic. Be as specific as you like.'),
        const SizedBox(height: 14),
        TextField(
          controller: _topicController,
          onChanged: (value) {
            widget.onTopicChanged(value);
            setState(() {});
          },
          minLines: 2,
          maxLines: 3,
          maxLength: 500,
          style: const TextStyle(
            color: AppColors.ink,
            fontSize: 15,
            height: 1.4,
            fontWeight: FontWeight.w500,
          ),
          cursorColor: AppColors.primary,
          decoration: InputDecoration(
            hintText: 'e.g. Adding fractions: one half plus one third',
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
              borderSide:
                  const BorderSide(color: AppColors.primary, width: 1.3),
            ),
          ),
        ),
        const SizedBox(height: 10),
        const Text(
          'AI will suggest subject, method and goal on the next step. You can edit everything.',
          style: TextStyle(color: AppColors.mediumGraphite, fontSize: 12, height: 1.35),
        ),
        if (_aiLoading) ...[
          const SizedBox(height: 12),
          _aiStatusBanner(),
        ],
        if (_images.isNotEmpty) ...<Widget>[
          const SizedBox(height: 14),
          const Text(
            'ATTACHED IMAGES',
            style: TextStyle(
              color: AppColors.mediumGraphite,
              fontSize: 11,
              fontWeight: FontWeight.w700,
              letterSpacing: 0.9,
            ),
          ),
          const SizedBox(height: 8),
          SizedBox(
            height: 56,
            child: ListView.separated(
              scrollDirection: Axis.horizontal,
              itemCount: _images.length,
              separatorBuilder: (_, __) => const SizedBox(width: 8),
              itemBuilder: (context, index) {
                return Stack(
                  children: <Widget>[
                    ClipRRect(
                      borderRadius: BorderRadius.circular(10),
                      child: Image.memory(
                        _images[index],
                        width: 56,
                        height: 56,
                        fit: BoxFit.cover,
                      ),
                    ),
                    Positioned(
                      top: -4,
                      right: -4,
                      child: GestureDetector(
                        onTap: () => _removeImage(index),
                        child: Container(
                          width: 20,
                          height: 20,
                          decoration: const BoxDecoration(
                            color: AppColors.primary,
                            shape: BoxShape.circle,
                          ),
                          child: const Center(
                            child: ClasrumIcon(
                              ClasrumIconKind.close,
                              size: 12,
                              color: AppColors.pureWhite,
                            ),
                          ),
                        ),
                      ),
                    ),
                  ],
                );
              },
            ),
          ),
        ],
      ],
    );
  }

  Widget _aiStatusBanner() {
    if (_aiLoading) {
      return Container(
        margin: const EdgeInsets.only(bottom: 12),
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
        decoration: BoxDecoration(color: AppColors.softWhite, borderRadius: BorderRadius.circular(AppRadius.sm), border: Border.all(color: AppColors.silver)),
        child: const Row(children: [
          SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2, color: AppColors.primary)),
          SizedBox(width: 10),
          Expanded(child: Text('Generating suggestions…', style: TextStyle(color: AppColors.mediumGraphite, fontSize: 12.5))),
        ]),
      );
    }
    if (_aiError != null) {
      return Container(
        margin: const EdgeInsets.only(bottom: 12),
        padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
        decoration: BoxDecoration(color: AppColors.softWhite, borderRadius: BorderRadius.circular(AppRadius.sm), border: Border.all(color: AppColors.silver)),
        child: Row(children: [
          Expanded(child: Text(_aiError!, style: const TextStyle(color: AppColors.darkGraphite, fontSize: 12))),
          TextButton(onPressed: () => _ensureAiConfig(force: true), child: const Text('Retry')),
        ]),
      );
    }
    return const SizedBox.shrink();
  }

  Widget _editField(String label, TextEditingController controller, {String? hint, int maxLines = 1}) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: TextField(
        controller: controller,
        minLines: 1,
        maxLines: maxLines,
        onChanged: (_) => setState(() {}),
        style: const TextStyle(color: AppColors.ink, fontSize: 14, height: 1.35),
        cursorColor: AppColors.primary,
        decoration: InputDecoration(
          labelText: label,
          hintText: hint,
          labelStyle: const TextStyle(color: AppColors.mediumGraphite, fontSize: 12),
          hintStyle: const TextStyle(color: AppColors.lightGraphite),
          filled: true,
          fillColor: AppColors.softWhite,
          contentPadding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
          border: OutlineInputBorder(borderRadius: BorderRadius.circular(AppRadius.md), borderSide: const BorderSide(color: AppColors.silver)),
          enabledBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(AppRadius.md), borderSide: const BorderSide(color: AppColors.silver)),
          focusedBorder: OutlineInputBorder(borderRadius: BorderRadius.circular(AppRadius.md), borderSide: const BorderSide(color: AppColors.primary, width: 1.2)),
        ),
      ),
    );
  }

  Widget _subjectStep() {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        _stepIntro('Suggested learning area',
            'AI picked this based on your request. You can edit anything.'),
        const SizedBox(height: 10),
        Row(children: [
          const Spacer(),
          TextButton.icon(
            onPressed: _aiLoading ? null : () => _ensureAiConfig(force: true),
            icon: const Icon(Icons.auto_awesome, size: 16),
            label: const Text('Regenerate'),
          ),
        ]),
        _aiStatusBanner(),
        _editField('Subject', _subjectLabelController, hint: 'e.g. Mathematics'),
        _editField('Domain', _domainController, hint: 'e.g. Algebra'),
        _editField('Category', _categoryController, hint: 'e.g. Equations'),
        _editField('Subcategory', _subcategoryController, hint: 'e.g. Linear equations'),
        _editField('Learning focus', _focusController, hint: 'What to focus on', maxLines: 2),
        if (_academicLevelController.text.trim().isNotEmpty || _aiConfig != null)
          _editField('Academic level (optional)', _academicLevelController, hint: 'e.g. High school / University'),
        const SizedBox(height: 4),
        const Text('TEACHING PROFILE MATCH', style: TextStyle(color: AppColors.mediumGraphite, fontSize: 11, fontWeight: FontWeight.w700, letterSpacing: 0.9)),
        const SizedBox(height: 8),
        if (_catalogLoading)
          _catalogLoadingView('Loading subjects…')
        else if (_catalogError != null)
          Text(_catalogError!, style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 12))
        else
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: <Widget>[
              for (final subject in _subjects)
                _ChoicePill(
                  label: subject['name']?.toString() ?? '',
                  selected: subject['code'] == _subject,
                  onTap: () {
                    setState(() {
                      _subject = subject['code']?.toString();
                      _syncMethodology();
                    });
                  },
                ),
            ],
          ),
      ],
    );
  }

  Widget _methodologyStep() {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        _stepIntro('Recommended teaching method',
            'AI suggested a method for ${_subjectLabelController.text.trim().isEmpty ? (_subjectEntry?['name'] ?? 'this topic') : _subjectLabelController.text.trim()}. You can change it.'),
        const SizedBox(height: 10),
        Row(children: [
          const Spacer(),
          TextButton.icon(
            onPressed: _aiLoading ? null : () => _ensureAiConfig(force: true),
            icon: const Icon(Icons.auto_awesome, size: 16),
            label: const Text('Regenerate'),
          ),
        ]),
        _aiStatusBanner(),
        _editField('Teaching approach', _approachController, hint: 'How the tutor should teach this', maxLines: 3),
        const SizedBox(height: 4),
        const Text('METHOD', style: TextStyle(color: AppColors.mediumGraphite, fontSize: 11, fontWeight: FontWeight.w700, letterSpacing: 0.9)),
        const SizedBox(height: 8),
        if (_catalogLoading)
          _catalogLoadingView('Loading teaching methods…')
        else if (_catalogError != null)
          Text(_catalogError!, style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 12))
        else
          for (final method in _methodologies) ...<Widget>[
            _ChoiceCard(
              title: method['name']?.toString() ?? '',
              subtitle: method['description']?.toString() ?? '',
              selected: method['code'] == _methodology,
              onTap: () {
                setState(() => _methodology = method['code']?.toString());
              },
            ),
            const SizedBox(height: 8),
          ],
      ],
    );
  }

  Widget _goalStep() {
    if (_catalogLoading) {
      return _catalogLoadingView('Loading lesson goals…');
    }
    if (_catalogError != null) {
      return _catalogErrorView(_catalogError!);
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        _stepIntro('What is the goal?',
            'This shapes whether the tutor explains, solves or prepares you for an exam.'),
        const SizedBox(height: 12),
        for (final objective in _objectives) ...<Widget>[
          _ChoiceCard(
            title: objective['name']?.toString() ?? '',
            subtitle: objective['description']?.toString() ?? '',
            selected: objective['code'] == _objective,
            onTap: () {
              setState(() {
                _objective = objective['code']?.toString() ?? 'learn_topic';
                _syncObjectiveMode();
              });
            },
          ),
          const SizedBox(height: 8),
        ],
        if (_objective == 'solve_question' &&
            _objectiveModes.isNotEmpty) ...<Widget>[
          const SizedBox(height: 4),
          const Text(
            'HOW SHOULD WE SOLVE IT?',
            style: TextStyle(
              color: AppColors.mediumGraphite,
              fontSize: 11,
              fontWeight: FontWeight.w700,
              letterSpacing: 0.9,
            ),
          ),
          const SizedBox(height: 8),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: <Widget>[
              for (final mode in _objectiveModes)
                _ChoicePill(
                  label: mode['name']?.toString() ?? '',
                  selected: mode['code'] == _objectiveMode,
                  onTap: () {
                    setState(() => _objectiveMode = mode['code']?.toString());
                  },
                ),
            ],
          ),
        ],
      ],
    );
  }

  Widget _styleStep() {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        _stepIntro('Final touches',
            'Choose how much detail you want and add any learning context.'),
        const SizedBox(height: 12),
        Row(
          children: <Widget>[
            Expanded(
              child: _ChoicePill(
                label: 'Solution only',
                selected: _teachingMode == 'solution_only',
                expand: true,
                onTap: () => setState(() => _teachingMode = 'solution_only'),
              ),
            ),
            const SizedBox(width: 8),
            Expanded(
              child: _ChoicePill(
                label: 'Detailed explanation',
                selected: _teachingMode == 'detailed',
                expand: true,
                onTap: () => setState(() => _teachingMode = 'detailed'),
              ),
            ),
          ],
        ),
        const SizedBox(height: 6),
        Text(
          _teachingMode == 'solution_only'
              ? 'Straight to the solution - the question goes on the board first.'
              : 'A greeting by name first, then a full explanation.',
          style: const TextStyle(
            color: AppColors.mediumGraphite,
            fontSize: 11.5,
          ),
        ),
        const SizedBox(height: 14),
        Row(
          children: <Widget>[
            const Text(
              'LEARNING CONTEXT',
              style: TextStyle(
                color: AppColors.mediumGraphite,
                fontSize: 11,
                fontWeight: FontWeight.w700,
                letterSpacing: 0.9,
              ),
            ),
            const SizedBox(width: 6),
            const Text(
              'optional',
              style: TextStyle(color: AppColors.lightGraphite, fontSize: 11),
            ),
          ],
        ),
        const SizedBox(height: 8),
        Stack(
          children: <Widget>[
            TextField(
              controller: _descriptionController,
              onChanged: widget.onDescriptionChanged,
              minLines: 3,
              maxLines: 6,
              maxLength: 2000,
              style: const TextStyle(
                color: AppColors.ink,
                fontSize: 13.5,
                height: 1.45,
              ),
              cursorColor: AppColors.primary,
              decoration: InputDecoration(
                hintText: 'e.g. Use one worked example, then a short problem.',
                hintStyle: const TextStyle(color: AppColors.lightGraphite),
                filled: true,
                fillColor: AppColors.softWhite,
                counterText: '',
                contentPadding: const EdgeInsets.fromLTRB(14, 12, 50, 12),
                border: OutlineInputBorder(
                  borderRadius: BorderRadius.circular(16),
                  borderSide: const BorderSide(color: AppColors.silver),
                ),
                enabledBorder: OutlineInputBorder(
                  borderRadius: BorderRadius.circular(16),
                  borderSide: const BorderSide(color: AppColors.silver),
                ),
                focusedBorder: OutlineInputBorder(
                  borderRadius: BorderRadius.circular(16),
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
                      width: 32,
                      height: 32,
                      decoration: BoxDecoration(
                        color: AppColors.pureWhite,
                        borderRadius: BorderRadius.circular(10),
                        border: Border.all(color: AppColors.silver),
                      ),
                      child: Center(
                        child: _generating
                            ? const SizedBox(
                                width: 15,
                                height: 15,
                                child: CircularProgressIndicator(
                                  strokeWidth: 2,
                                  color: AppColors.primary,
                                ),
                              )
                            : const ClasrumIcon(
                                ClasrumIconKind.magicWand,
                                size: 17,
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
        const SizedBox(height: 14),
        _reviewCard(),
      ],
    );
  }

  Widget _classroomStep() {
    final scheduled = _scheduledDateTime;
    final scheduleLabel = scheduled == null
        ? 'Pick date and time'
        : '${_formatDate(scheduled)} · ${_formatTimeOfDay(TimeOfDay.fromDateTime(scheduled))}';
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        _stepIntro(
          'Set up your classroom',
          'Choose who can join, when it starts, and how long it runs.',
        ),
        const SizedBox(height: 14),
        const Text(
          'MEMBER CAPACITY',
          style: TextStyle(
            color: AppColors.mediumGraphite,
            fontSize: 11,
            fontWeight: FontWeight.w700,
            letterSpacing: 0.9,
          ),
        ),
        const SizedBox(height: 8),
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: <Widget>[
            for (final value in const <int>[2, 5, 10, 15, 20, 30, 40])
              _ChoicePill(
                label: '$value',
                selected: _memberCapacity == value,
                onTap: () => setState(() => _memberCapacity = value),
              ),
          ],
        ),
        const SizedBox(height: 16),
        const Text(
          'CLASS SCHEDULE',
          style: TextStyle(
            color: AppColors.mediumGraphite,
            fontSize: 11,
            fontWeight: FontWeight.w700,
            letterSpacing: 0.9,
          ),
        ),
        const SizedBox(height: 8),
        Row(
          children: <Widget>[
            Expanded(
              child: _ChoicePill(
                label: 'Start Now',
                selected: _startNow,
                expand: true,
                onTap: () => setState(() => _startNow = true),
              ),
            ),
            const SizedBox(width: 8),
            Expanded(
              child: _ChoicePill(
                label: 'Schedule Class',
                selected: !_startNow,
                expand: true,
                onTap: () => setState(() => _startNow = false),
              ),
            ),
          ],
        ),
        if (!_startNow) ...<Widget>[
          const SizedBox(height: 10),
          _schedulePickerRow(
            label: scheduleLabel,
            icon: Icons.calendar_today_outlined,
            onTap: _pickSchedule,
          ),
          const SizedBox(height: 6),
          const Text(
            'Scheduled time must be in the future.',
            style: TextStyle(color: AppColors.mediumGraphite, fontSize: 11.5),
          ),
        ],
        const SizedBox(height: 16),
        const Text(
          'CLASS DURATION',
          style: TextStyle(
            color: AppColors.mediumGraphite,
            fontSize: 11,
            fontWeight: FontWeight.w700,
            letterSpacing: 0.9,
          ),
        ),
        const SizedBox(height: 8),
        Wrap(
          spacing: 8,
          runSpacing: 8,
          children: <Widget>[
            for (final value in const <int>[15, 30, 45, 60, 90, 120])
              _ChoicePill(
                label: '$value min',
                selected: _durationMinutes == value,
                onTap: () => setState(() => _durationMinutes = value),
              ),
          ],
        ),
        const SizedBox(height: 16),
        const Text(
          'ROOM ACCESS',
          style: TextStyle(
            color: AppColors.mediumGraphite,
            fontSize: 11,
            fontWeight: FontWeight.w700,
            letterSpacing: 0.9,
          ),
        ),
        const SizedBox(height: 8),
        _ChoiceCard(
          title: 'Invite-only room',
          subtitle: 'Only people you invite with the room code can join.',
          selected: _accessMode == 'invite_only',
          onTap: () => setState(() => _accessMode = 'invite_only'),
        ),
        const SizedBox(height: 8),
        _ChoiceCard(
          title: 'Anyone with the room link/code',
          subtitle: 'Anyone who has the room code can request to join.',
          selected: _accessMode == 'link',
          onTap: () => setState(() => _accessMode = 'link'),
        ),
        const SizedBox(height: 14),
        _reviewCard(showRoomSummary: true),
      ],
    );
  }

  Widget _schedulePickerRow({
    required String label,
    required IconData icon,
    required VoidCallback onTap,
  }) {
    return Material(
      color: Colors.transparent,
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(14),
        child: Container(
          padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 13),
          decoration: BoxDecoration(
            color: AppColors.softWhite,
            borderRadius: BorderRadius.circular(14),
            border: Border.all(color: AppColors.silver),
          ),
          child: Row(
            children: <Widget>[
              Icon(icon, size: 18, color: AppColors.primary),
              const SizedBox(width: 10),
              Expanded(
                child: Text(
                  label,
                  style: TextStyle(
                    color: _scheduledDateTime == null
                        ? AppColors.mediumGraphite
                        : AppColors.ink,
                    fontSize: 13.5,
                    fontWeight: FontWeight.w500,
                  ),
                ),
              ),
              const Icon(Icons.chevron_right,
                  size: 18, color: AppColors.mediumGraphite),
            ],
          ),
        ),
      ),
    );
  }

  Future<void> _pickSchedule() async {
    final now = DateTime.now();
    final initialDate = _scheduledDate ?? now.add(const Duration(hours: 1));
    final pickedDate = await showDatePicker(
      context: context,
      initialDate: initialDate.isBefore(now) ? now : initialDate,
      firstDate: DateTime(now.year, now.month, now.day),
      lastDate: now.add(const Duration(days: 365)),
      helpText: 'Select class date',
    );
    if (pickedDate == null || !mounted) return;
    final initialTime = _scheduledTime ??
        TimeOfDay.fromDateTime(now.add(const Duration(hours: 1)));
    final pickedTime = await showTimePicker(
      context: context,
      initialTime: initialTime,
      helpText: 'Select class time',
    );
    if (pickedTime == null || !mounted) return;
    final candidate = DateTime(
      pickedDate.year,
      pickedDate.month,
      pickedDate.day,
      pickedTime.hour,
      pickedTime.minute,
    );
    if (!candidate.isAfter(DateTime.now())) {
      setState(() {
        _scheduledDate = pickedDate;
        _scheduledTime = pickedTime;
        _error = 'Scheduled time must be in the future.';
      });
      return;
    }
    setState(() {
      _scheduledDate = pickedDate;
      _scheduledTime = pickedTime;
      _error = null;
    });
  }

  String _formatDate(DateTime value) {
    const months = <String>[
      'Jan',
      'Feb',
      'Mar',
      'Apr',
      'May',
      'Jun',
      'Jul',
      'Aug',
      'Sep',
      'Oct',
      'Nov',
      'Dec',
    ];
    return '${months[value.month - 1]} ${value.day}, ${value.year}';
  }

  String _formatTimeOfDay(TimeOfDay value) {
    final hour = value.hourOfPeriod == 0 ? 12 : value.hourOfPeriod;
    final minute = value.minute.toString().padLeft(2, '0');
    final suffix = value.period == DayPeriod.am ? 'AM' : 'PM';
    return '$hour:$minute $suffix';
  }

  Widget _reviewCard({bool showRoomSummary = false}) {
    final subjectName = _subjectEntry?['name']?.toString();
    final methodName = _methodologies
        .where((m) => m['code'] == _methodology)
        .map((m) => m['name']?.toString())
        .whereType<String>()
        .firstOrNull;
    final objectiveName = _objectives
        .where((o) => o['code'] == _objective)
        .map((o) => o['name']?.toString())
        .whereType<String>()
        .firstOrNull;
    final chips = <String>[
      if (subjectName != null) subjectName,
      if (methodName != null) methodName,
      if (objectiveName != null) objectiveName,
    ];
    final roomChips = <String>[
      '$_memberCapacity members',
      '$_durationMinutes min',
      _startNow
          ? 'Start now'
          : (_scheduledDateTime == null
              ? 'Schedule not set'
              : '${_formatDate(_scheduledDateTime!)} ${_formatTimeOfDay(TimeOfDay.fromDateTime(_scheduledDateTime!))}'),
      _accessMode == 'invite_only' ? 'Invite only' : 'Link access',
    ];
    return Container(
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: AppColors.softWhite,
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: AppColors.silver),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Row(
            children: <Widget>[
              const Icon(Icons.check_circle_outline,
                  size: 16, color: AppColors.primary),
              const SizedBox(width: 6),
              Text(
                showRoomSummary ? 'Ready to create room' : 'Ready to start',
                style: const TextStyle(
                  color: AppColors.ink,
                  fontSize: 12.5,
                  fontWeight: FontWeight.w700,
                ),
              ),
              const Spacer(),
              for (int i = 0; i < _stepCount - 1; i++)
                GestureDetector(
                  onTap: () => _goToStep(i),
                  child: Padding(
                    padding: const EdgeInsets.only(left: 6),
                    child: Text(
                      '${i + 1}',
                      style: const TextStyle(
                        color: AppColors.mediumGraphite,
                        fontSize: 11,
                        fontWeight: FontWeight.w600,
                        decoration: TextDecoration.underline,
                      ),
                    ),
                  ),
                ),
            ],
          ),
          if (chips.isNotEmpty) ...<Widget>[
            const SizedBox(height: 6),
            Text(
              chips.join('  ·  '),
              style: const TextStyle(
                color: AppColors.mediumGraphite,
                fontSize: 11.5,
              ),
            ),
          ],
          const SizedBox(height: 4),
          Text(
            _topicController.text.trim(),
            maxLines: 2,
            overflow: TextOverflow.ellipsis,
            style: const TextStyle(
              color: AppColors.ink,
              fontSize: 13,
              fontWeight: FontWeight.w600,
            ),
          ),
          if (showRoomSummary) ...<Widget>[
            const SizedBox(height: 6),
            Text(
              roomChips.join('  ·  '),
              style: const TextStyle(
                color: AppColors.mediumGraphite,
                fontSize: 11.5,
              ),
            ),
          ],
        ],
      ),
    );
  }

  Widget _catalogLoadingView(String message) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 24),
      child: Row(
        children: <Widget>[
          const SizedBox(
            width: 16,
            height: 16,
            child: CircularProgressIndicator(strokeWidth: 2),
          ),
          const SizedBox(width: 10),
          Text(message,
              style: const TextStyle(
                  color: AppColors.mediumGraphite, fontSize: 12.5)),
        ],
      ),
    );
  }

  Widget _catalogErrorView(String message) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 16),
      child: Row(
        children: <Widget>[
          Expanded(
            child: Text(message,
                style: const TextStyle(
                    color: AppColors.mediumGraphite, fontSize: 12.5)),
          ),
          TextButton(onPressed: _loadCatalog, child: const Text('Retry')),
        ],
      ),
    );
  }

  Widget _footer() {
    final bool last = _step == _stepCount - 1;
    return Padding(
      padding: const EdgeInsets.fromLTRB(24, 8, 24, 20),
      child: Row(
        children: <Widget>[
          if (_step > 0) ...<Widget>[
            Expanded(
              child: OutlinedButton(
                onPressed: _starting ? null : _back,
                style: OutlinedButton.styleFrom(
                  foregroundColor: AppColors.primary,
                  side: const BorderSide(color: AppColors.silver),
                  minimumSize: const Size.fromHeight(48),
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(AppRadius.capsule),
                  ),
                ),
                child: const Text('Back',
                    style:
                        TextStyle(fontSize: 14, fontWeight: FontWeight.w600)),
              ),
            ),
            const SizedBox(width: 10),
          ],
          Expanded(
            flex: 2,
            child: WaterLoadingButton(
              label: last
                  ? (_isRoomMode ? 'Create Room' : 'Start Learning')
                  : (_aiLoading && _step == 0 ? 'Generating...' : 'Continue'),
              loading: _starting || (_aiLoading && _step == 0),
              onPressed:
                  (_starting || _generating || _aiLoading || !_canContinue) ? null : () async { await _next(); },
              icon: ClasrumIcon(
                last
                    ? (_isRoomMode
                        ? ClasrumIconKind.room
                        : ClasrumIconKind.startLearning)
                    : ClasrumIconKind.chevronRight,
                size: 17,
                color: AppColors.pureWhite,
              ),
            ),
          ),
        ],
      ),
    );
  }
}

/// Compact selectable pill used by the wizard's subject / mode / style steps.
class _ChoicePill extends StatelessWidget {
  const _ChoicePill({
    required this.label,
    required this.selected,
    required this.onTap,
    this.expand = false,
  });

  final String label;
  final bool selected;
  final VoidCallback onTap;
  final bool expand;

  @override
  Widget build(BuildContext context) {
    final pill = Semantics(
      button: true,
      selected: selected,
      label: label,
      // The visible Text is presentation: without excluding it the
      // accessible name becomes "Mathematics Mathematics".
      excludeSemantics: true,
      child: Material(
        color: Colors.transparent,
        child: InkWell(
          onTap: onTap,
          borderRadius: BorderRadius.circular(AppRadius.capsule),
          child: AnimatedContainer(
            duration: const Duration(milliseconds: 180),
            curve: Curves.easeOutCubic,
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 9),
            decoration: BoxDecoration(
              color: selected ? AppColors.primary : AppColors.softWhite,
              borderRadius: BorderRadius.circular(AppRadius.capsule),
              border: Border.all(
                color: selected ? AppColors.primary : AppColors.silver,
              ),
            ),
            child: Text(
              label,
              textAlign: TextAlign.center,
              style: TextStyle(
                color: selected ? AppColors.pureWhite : AppColors.primary,
                fontSize: 12.5,
                fontWeight: FontWeight.w600,
              ),
            ),
          ),
        ),
      ),
    );
    return expand ? pill : IntrinsicWidth(child: pill);
  }
}

/// Full-width selectable card used by the wizard's methodology / goal steps.
class _ChoiceCard extends StatelessWidget {
  const _ChoiceCard({
    required this.title,
    required this.subtitle,
    required this.selected,
    required this.onTap,
  });

  final String title;
  final String subtitle;
  final bool selected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return Semantics(
      button: true,
      selected: selected,
      label: title,
      excludeSemantics: true,
      child: Material(
        color: Colors.transparent,
        child: InkWell(
          onTap: onTap,
          borderRadius: BorderRadius.circular(14),
          child: AnimatedContainer(
            duration: const Duration(milliseconds: 180),
            curve: Curves.easeOutCubic,
            padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 11),
            decoration: BoxDecoration(
              color: selected
                  ? AppColors.primary.withValues(alpha: 0.06)
                  : AppColors.softWhite,
              borderRadius: BorderRadius.circular(14),
              border: Border.all(
                color: selected ? AppColors.primary : AppColors.silver,
                width: selected ? 1.4 : 1,
              ),
            ),
            child: Row(
              children: <Widget>[
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: <Widget>[
                      Text(
                        title,
                        style: const TextStyle(
                          color: AppColors.ink,
                          fontSize: 13.5,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                      if (subtitle.isNotEmpty) ...<Widget>[
                        const SizedBox(height: 2),
                        Text(
                          subtitle,
                          maxLines: 2,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(
                            color: AppColors.mediumGraphite,
                            fontSize: 11,
                            height: 1.35,
                          ),
                        ),
                      ],
                    ],
                  ),
                ),
                const SizedBox(width: 10),
                AnimatedContainer(
                  duration: const Duration(milliseconds: 180),
                  width: 19,
                  height: 19,
                  decoration: BoxDecoration(
                    shape: BoxShape.circle,
                    color: selected ? AppColors.primary : Colors.transparent,
                    border: Border.all(
                      color: selected ? AppColors.primary : AppColors.silver,
                      width: 1.4,
                    ),
                  ),
                  child: selected
                      ? const Icon(Icons.check,
                          size: 13, color: AppColors.pureWhite)
                      : null,
                ),
              ],
            ),
          ),
        ),
      ),
    );
  }
}
