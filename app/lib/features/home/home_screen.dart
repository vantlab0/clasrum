import 'dart:convert' as convert;
import 'dart:typed_data';
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart' show PlatformException;
import 'package:http/http.dart' as http;
import 'package:image_picker/image_picker.dart';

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
import '../flashcards/flashcards_screen.dart';
import '../live/lesson_board_screen.dart';
import '../test_yourself/test_yourself_screen.dart';
import 'session_management_modal.dart';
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
  /// Setup-drawer pill choice: 'detailed' (default) or 'solution_only'.
  String _teachingMode = 'detailed';
  bool _creating = false;
  bool _configSheetOpen = false;
  String? _error;
  bool _topicFocused = false;

  /// Images attached from the home input bar and sent to the AI as grounding.
  final List<_AttachedImage> _attachedImages = <_AttachedImage>[];

  /// True once [_descriptionController] holds the vision-generated TEXT
  /// equivalent of [_attachedImages]: lesson creation then trusts the
  /// description and does not send/deliver the raw images to the tutor.
  bool _imagesDescribed = false;
  String? _imageDescriptionText;
  bool _describingImages = false;
  Future<bool>? _pendingImageDescription;
  int _imageDescribeGeneration = 0;

  List<Map<String, dynamic>> _lessons = const [];
  bool _loadingLessons = true;
  String? _displayName;

  @override
  void initState() {
    super.initState();
    _level = widget.storage.defaultLearningLevel ?? 'beginner';
    // Lesson duration is estimated server-side by the text model.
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

  /// Auth headers with a proactively refreshed Supabase access token.
  ///
  /// Access tokens expire after ~1h; using the stale mirrored token made
  /// every API call (including Recent Sessions) fail 401 until re-login.
  Future<Map<String, String>> _freshAuthHeaders() async {
    String? token = widget.storage.token;
    try {
      final auth = AuthScope.maybeOf(context)?.authService;
      token = await auth?.ensureAccessToken() ?? token;
    } catch (_) {
      // Fall back to the mirrored token; the 401 path handles real expiry.
    }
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
        headers: await _freshAuthHeaders(),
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
        headers: await _freshAuthHeaders(),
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
    String? description,
    String teachingMode = 'detailed',
    String? subjectCategory,
    String? teachingMethodology,
    String? lessonObjective,
    String? objectiveMode,
    String? studentQuestion,
  }) async {
    _teachingMode = teachingMode == 'solution_only' ? 'solution_only' : 'detailed';
    final resolvedTopic = (topic ?? _topicController.text).trim();
    // Hold lesson creation until any in-flight image description lands so
    // the textarea text (and the tutor's context) includes it.
    final pendingDescription = _pendingImageDescription;
    if (pendingDescription != null) {
      try {
        await pendingDescription;
      } catch (_) {}
    }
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
      final attachedImages = await _attachedImageDataUrls();
      final response = await http.post(
        widget.config.apiUri('/lessons'),
        headers: await _freshAuthHeaders(),
        body: convert.jsonEncode(<String, dynamic>{
          'topic': resolvedTopic,
          'learning_level': _level,
          'teaching_mode': _teachingMode,
          if (subjectCategory != null) 'subject_category': subjectCategory,
          if (teachingMethodology != null) 'teaching_methodology': teachingMethodology,
          if (lessonObjective != null) 'lesson_objective': lessonObjective,
          if (objectiveMode != null) 'objective_mode': objectiveMode,
          if (studentQuestion != null && studentQuestion.trim().isNotEmpty)
            'student_question': studentQuestion.trim(),
          // No duration_minutes: the server estimates lesson length with
          // the text model from topic/level/description.
          if (resolvedDescription.isNotEmpty)
            'description': resolvedDescription,
          // When the description already IS the text equivalent of the
          // images (vision-described at attach time), send text only: the
          // server drops raw images and the tutor receives the description.
          // Otherwise images travel with the lesson as the fallback path.
          if (attachedImages.isNotEmpty && !_imagesDescribed)
            'images': attachedImages,
          if (_imagesDescribed && attachedImages.isNotEmpty)
            'images_described': true,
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

  /// Waits for any in-flight image description and returns its text (or
  /// null). Used by the setup sheet Start button so tapping Start holds
  /// (spinner) until the description has filled the textarea, then opens
  /// the lesson.
  Future<String?> _awaitPendingImageDescription() async {
    final pending = _pendingImageDescription;
    if (pending != null) {
      try {
        await pending;
      } catch (_) {}
    }
    return _imageDescriptionText;
  }

  /// Describes the currently attached images to TEXT via the backend vision
  /// model and REPLACES the description area with the result (LaTeX for
  /// math/physics problems), so the realtime tutor receives this text
  /// instead of the raw images. Returns true when described. On failure the
  /// caller keeps the previous behavior (topic brief / raw image fallback).
  Future<bool> _describeAttachedImages() async {
    final generation = ++_imageDescribeGeneration;
    final urls = await _attachedImageDataUrls();
    if (urls.isEmpty) return false;
    final service = LearningContextService(
      config: widget.config,
      storage: widget.storage,
    );
    try {
      final result = await service.describeImagesDetailed(urls);
      final description = result.description;
      if (!mounted || description.isEmpty) return false;
      if (generation != _imageDescribeGeneration) return false;
      setState(() {
        _descriptionController.text = description;
        _imagesDescribed = true;
        _imageDescriptionText = description;
        // Fill the title input with the vision-generated title when the
        // student has not typed one themselves.
        final title = result.title;
        if (title != null &&
            title.isNotEmpty &&
            _topicController.text.trim().isEmpty) {
          _topicController.text = title;
        }
      });
      return true;
    } catch (_) {
      return false;
    } finally {
      service.close();
    }
  }

  /// Calls the existing backend AI helper used by the setup sheet's wand button.
  Future<String> _generateDescription(String topic) async {
    final service = LearningContextService(
      config: widget.config,
      storage: widget.storage,
    );
    try {
      return await service.generate(
        topic: topic,
        learningLevel: _level,
        feature: 'lesson',
        images: await _attachedImageDataUrls(),
      );
    } finally {
      service.close();
    }
  }

  /// Converts attached photos into bounded data URLs for the model request.
  Future<List<String>> _attachedImageDataUrls() async {
    final urls = <String>[];
    for (final attached in _attachedImages.take(4)) {
      urls.add(
          'data:${attached.mime};base64,${convert.base64Encode(attached.bytes)}');
    }
    return urls;
  }

  /// Translucent source picker for the home input bar's plus button.
  Future<void> _showImageSourceSheet() async {
    final source = await showModalBottomSheet<ImageSource>(
      context: context,
      backgroundColor: Colors.transparent,
      barrierColor: AppColors.primary.withValues(alpha: 0.35),
      isScrollControlled: true,
      builder: (sheetContext) {
        return BackdropFilter(
          filter: ui.ImageFilter.blur(sigmaX: 8, sigmaY: 8),
          child: Container(
            decoration: BoxDecoration(
              color: AppColors.pureWhite.withValues(alpha: 0.86),
              borderRadius: const BorderRadius.vertical(
                top: Radius.circular(AppRadius.sheet),
              ),
              border:
                  Border.all(color: AppColors.silver.withValues(alpha: 0.7)),
              boxShadow: AppShadows.lightGlass,
            ),
            padding: const EdgeInsets.fromLTRB(20, 14, 20, 28),
            child: SafeArea(
              top: false,
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.stretch,
                children: <Widget>[
                  Center(
                    child: Container(
                      width: 38,
                      height: 4,
                      decoration: BoxDecoration(
                        color: AppColors.silver,
                        borderRadius: BorderRadius.circular(2),
                      ),
                    ),
                  ),
                  const SizedBox(height: 18),
                  const Text(
                    'Add a picture for the AI',
                    textAlign: TextAlign.center,
                    style: TextStyle(
                      color: AppColors.primary,
                      fontSize: 16,
                      fontWeight: FontWeight.w600,
                    ),
                  ),
                  const SizedBox(height: 6),
                  const Text(
                    'Snap or choose an image to send alongside your topic.',
                    textAlign: TextAlign.center,
                    style: TextStyle(
                        color: AppColors.mediumGraphite, fontSize: 12.5),
                  ),
                  const SizedBox(height: 18),
                  _ImageSourceOption(
                    icon: PwonyIconKind.camera,
                    label: 'Camera',
                    subtitle: 'Take a new photo',
                    onTap: () =>
                        Navigator.of(sheetContext).pop(ImageSource.camera),
                  ),
                  const SizedBox(height: 10),
                  _ImageSourceOption(
                    icon: PwonyIconKind.gallery,
                    label: 'Gallery',
                    subtitle: 'Choose from your photos',
                    onTap: () =>
                        Navigator.of(sheetContext).pop(ImageSource.gallery),
                  ),
                ],
              ),
            ),
          ),
        );
      },
    );
    if (source != null) await _pickImage(source);
  }

  Future<void> _pickImage(ImageSource source) async {
    try {
      final picker = ImagePicker();
      final file = await picker.pickImage(
        source: source,
        // Kept near the realtime model's recommended 720p-1080p band so the
        // JPEG stays small enough for input_image_buffer.append limits
        // (the server transcodes again defensively at delivery time).
        imageQuality: 80,
        maxWidth: 1280,
        maxHeight: 1280,
      );
      if (file == null || !mounted) return;
      final bytes = await file.readAsBytes();
      final declaredMime = file.mimeType?.isNotEmpty == true
          ? file.mimeType!
          : (file.path.toLowerCase().endsWith('.png')
              ? 'image/png'
              : 'image/jpeg');
      final mime = _sniffImageMime(bytes, declaredMime);
      setState(() {
        if (_attachedImages.length >= 4) _attachedImages.removeAt(0);
        _attachedImages.add(
            _AttachedImage(bytes: bytes, mime: mime, name: file.name));
        // The image set changed: any previous image description is stale.
        _imagesDescribed = false;
        _imageDescriptionText = null;
        _describingImages = true;
      });
      // Convert the image(s) to a faithful text equivalent and replace the
      // description area with it (the tutor then receives text, with LaTeX
      // for math/physics problems, instead of the raw images). The Start
      // buttons hold (spinner) while this is in flight. Fall back to the
      // topic brief when describing is unavailable.
      final describeFuture = _describeAttachedImages();
      _pendingImageDescription = describeFuture;
      bool described;
      try {
        described = await describeFuture;
      } finally {
        if (identical(_pendingImageDescription, describeFuture)) {
          _pendingImageDescription = null;
        }
        if (mounted) setState(() => _describingImages = false);
      }
      if (!described && mounted) {
        // Fill an empty title from the file name as a last resort. Never
        // surface an error here: the image IS attached and usable; only
        // the optional auto-description failed.
        if (_topicController.text.trim().isEmpty) {
          final fileTitle = _titleFromFileName(
              _attachedImages.isEmpty ? null : _attachedImages.last.name);
          if (fileTitle != null) {
            setState(() => _topicController.text = fileTitle);
          }
        }
        if (_topicController.text.trim().length >= 2) {
          try {
            final description =
                await _generateDescription(_topicController.text.trim());
            if (mounted && description.isNotEmpty) {
              setState(() => _descriptionController.text = description);
            }
          } catch (_) {
            // Optional brief generation failed; the attached image and any
            // typed title/description remain valid on their own.
          }
        }
      }
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _error = e is PlatformException
            ? 'Could not load that image. Please try a JPG, PNG or WebP photo.'
            : friendlyErrorMessage(e);
      });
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

  Future<void> _openLesson(Map<String, dynamic> lesson) async {
    final id = lesson['id'] as String? ?? '';
    if (id.isEmpty) return;
    await widget.storage.setLastLessonId(id);
    await widget.storage.markLessonOpened(id);
    if (mounted) setState(() {});
    final status = (lesson['status'] as String? ?? '').toLowerCase();
    if (status == 'completed' || status == 'abandoned') {
      // Closed sessions never re-enter a live tutor session; the saved
      // board stays readable instead.
      if (!mounted) return;
      await Navigator.of(context).push(
        MaterialPageRoute<void>(
          builder: (_) => LessonBoardScreen(
            config: widget.config,
            storage: widget.storage,
            lessonId: id,
            title: _lessonTitle(lesson),
          ),
        ),
      );
      return;
    }
    widget.onStartLesson(id);
  }

  /// Opens the centered session-management modal for one saved session.
  Future<void> _openSessionModal(Map<String, dynamic> lesson) async {
    final id = lesson['id'] as String? ?? '';
    if (id.isEmpty) return;
    final lastOpened = _lessonDisplayTime(lesson);
    final status = (lesson['status'] as String? ?? '').trim();
    final subject = (lesson['subject'] as String? ?? '').trim();
    final metadata = <String>[
      if (subject.isNotEmpty) subject,
      if (status.isNotEmpty) status.replaceAll('_', ' '),
      if (lastOpened != null) 'Last opened ${relativeTime(lastOpened)}',
    ].join(' · ');
    await showSessionManagementModal(
      context,
      sessionId: id,
      title: _lessonTitle(lesson),
      metadata: metadata.isEmpty ? null : metadata,
      onContinue: () async {
        if (mounted) Navigator.of(context).pop();
        await _openLesson(lesson);
      },
      onTurnIntoNote: () => _turnSessionIntoNote(lesson),
      onGenerateTest: () async {
        if (mounted) Navigator.of(context).pop();
        await _openTestForSession(lesson);
      },
      onGenerateFlashcards: () async {
        if (mounted) Navigator.of(context).pop();
        await _openFlashcardsForSession(lesson);
      },
      onRename: (title) => _renameSessionRemote(lesson, title),
      onDelete: () => _deleteSessionRemote(lesson),
    );
  }

  String _sessionTopic(Map<String, dynamic> lesson) => _lessonTitle(lesson);

  String? _sessionSubject(Map<String, dynamic> lesson) {
    final value = (lesson['subject'] as String? ?? '').trim();
    return value.isEmpty ? null : value;
  }

  String? _sessionDescription(Map<String, dynamic> lesson) {
    for (final key in <String>['learning_description', 'description', 'summary']) {
      final value = lesson[key];
      if (value is String && value.trim().isNotEmpty) return value.trim();
    }
    return null;
  }

  Map<String, dynamic> _decodeBody(http.Response response) {
    if (response.bodyBytes.isEmpty) return <String, dynamic>{};
    try {
      final decoded = convert.jsonDecode(convert.utf8.decode(response.bodyBytes));
      return decoded is Map ? Map<String, dynamic>.from(decoded) : <String, dynamic>{};
    } catch (_) {
      return <String, dynamic>{};
    }
  }

  Exception _sessionError(http.Response response) {
    final api = ApiException.fromEnvelope(
      statusCode: response.statusCode,
      body: _decodeBody(response),
    );
    return Exception(api.friendlyMessage);
  }

  /// Notes generation reuses the existing consent-gated endpoint.
  Future<String?> _turnSessionIntoNote(Map<String, dynamic> lesson) async {
    final id = lesson['id'] as String? ?? '';
    if (id.isEmpty) return null;
    final response = await http.post(
      widget.config.apiUri('/lessons/$id/notes/generate'),
      headers: await _freshAuthHeaders(),
      body: convert.jsonEncode(<String, dynamic>{'consent': true}),
    );
    if (response.statusCode != 200) throw _sessionError(response);
    final data = _decodeBody(response);
    final note = data['note'] is Map
        ? Map<String, dynamic>.from(data['note'] as Map)
        : <String, dynamic>{};
    return (note['title'] ?? 'Lesson note').toString();
  }

  /// Test generation opens the existing Test Yourself experience seeded with
  /// this session's real topic/context and auto-starts generation there.
  Future<void> _openTestForSession(Map<String, dynamic> lesson) async {
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => TestYourselfScreen(
          config: widget.config,
          storage: widget.storage,
          initialLessonId: lesson['id'] as String?,
          initialTopic: _sessionTopic(lesson),
          initialSubject: _sessionSubject(lesson),
          initialDescription: _sessionDescription(lesson),
          autoGenerate: true,
        ),
      ),
    );
  }

  /// Flashcard generation opens the existing Flashcards experience seeded
  /// with this session and auto-starts generation there.
  Future<void> _openFlashcardsForSession(Map<String, dynamic> lesson) async {
    await Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => FlashcardsScreen(
          config: widget.config,
          storage: widget.storage,
          initialLessonId: lesson['id'] as String?,
          initialNoteTitle: _sessionTopic(lesson),
          initialSubject: _sessionSubject(lesson),
          initialDescription: _sessionDescription(lesson),
          autoGenerate: true,
        ),
      ),
    );
  }

  /// Renames the existing backend record (never creates a new session).
  Future<String?> _renameSessionRemote(
    Map<String, dynamic> lesson,
    String title,
  ) async {
    final id = lesson['id'] as String? ?? '';
    final trimmed = title.trim();
    if (id.isEmpty || trimmed.isEmpty) {
      throw Exception('Session title cannot be empty.');
    }
    final response = await http.patch(
      widget.config.apiUri('/lessons/$id'),
      headers: await _freshAuthHeaders(),
      body: convert.jsonEncode(<String, dynamic>{'topic': trimmed}),
    );
    if (response.statusCode != 200) throw _sessionError(response);
    final saved = (_decodeBody(response)['topic'] ?? trimmed).toString();
    await widget.storage.renameLesson(id, saved);
    if (!mounted) return saved;
    final index = _lessons.indexWhere((item) => item['id'] == id);
    if (index >= 0) {
      final next = List<Map<String, dynamic>>.from(_lessons);
      next[index] = Map<String, dynamic>.from(next[index])..['topic'] = saved;
      setState(() => _lessons = next);
    }
    return saved;
  }

  /// Deletes exactly one session on the backend and removes it from the list.
  Future<bool> _deleteSessionRemote(Map<String, dynamic> lesson) async {
    final id = lesson['id'] as String? ?? '';
    if (id.isEmpty) return false;
    final response = await http.delete(
      widget.config.apiUri('/lessons/$id'),
      headers: await _freshAuthHeaders(),
    );
    if (response.statusCode != 204 && response.statusCode != 200) {
      throw _sessionError(response);
    }
    await widget.storage.hideLesson(id);
    if (mounted) {
      setState(() {
        _lessons = _lessons
            .where((item) => item['id'] != id)
            .toList(growable: false);
      });
    }
    return true;
  }

  /// Opens the dedicated lesson setup sheet built on the shared sheet pattern.
  /// Topic and description feed the same [_createLesson] flow as the inline
  /// Start button; lesson duration is estimated by the server text model.
  Future<void> _showConfigSheet() async {
    _configSheetOpen = true;
    await showPremiumBottomSheet<void>(
      context: context,
      title: 'Lesson setup',
      builder: (_) => _LessonConfigSheet(
        config: widget.config,
        storage: widget.storage,
        initialTeachingMode: _teachingMode,
        initialTopic: _topicController.text,
        initialDescription: _descriptionController.text,
        attachedImages:
            _attachedImages.map((attached) => attached.bytes).toList(),
        onRemoveAttachedImage: (index) {
          if (mounted && index >= 0 && index < _attachedImages.length) {
            setState(() {
              _attachedImages.removeAt(index);
              _imagesDescribed = false;
              _imageDescriptionText = null;
              _imageDescribeGeneration++;
              _pendingImageDescription = null;
              _describingImages = false;
            });
          }
        },
        onTopicChanged: (value) => _topicController.text = value,
        onDescriptionChanged: (value) {
          _descriptionController.text = value;
          // A sheet-generated/edited description that is no longer the
          // vision text means raw images must be described again server-side.
          if (value != _imageDescriptionText) {
            _imagesDescribed = false;
            _imageDescriptionText = null;
          }
        },
        onGenerateDescription: _generateDescription,
        onAwaitImageDescription: _awaitPendingImageDescription,
        onStart: ({
          required topic,
          required description,
          required teachingMode,
          subjectCategory,
          teachingMethodology,
          lessonObjective,
          objectiveMode,
          studentQuestion,
        }) =>
            _createLesson(
          topic: topic,
          description: description,
          teachingMode: teachingMode,
          subjectCategory: subjectCategory,
          teachingMethodology: teachingMethodology,
          lessonObjective: lessonObjective,
          objectiveMode: objectiveMode,
          studentQuestion: studentQuestion,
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
          if (_attachedImages.isNotEmpty) ...<Widget>[
            const SizedBox(height: 12),
            SizedBox(
              height: 44,
              child: ListView.separated(
                scrollDirection: Axis.horizontal,
                itemCount: _attachedImages.length,
                separatorBuilder: (_, __) => const SizedBox(width: 8),
                itemBuilder: (context, index) {
                  final attached = _attachedImages[index];
                  return Stack(
                    children: <Widget>[
                      ClipRRect(
                        borderRadius: BorderRadius.circular(10),
                        child: Image.memory(
                          attached.bytes,
                          width: 44,
                          height: 44,
                          fit: BoxFit.cover,
                        ),
                      ),
                      Positioned(
                        top: -4,
                        right: -4,
                        child: GestureDetector(
                          onTap: () => setState(() {
                            _attachedImages.removeAt(index);
                            _imagesDescribed = false;
                            _imageDescriptionText = null;
                            _imageDescribeGeneration++;
                            _pendingImageDescription = null;
                            _describingImages = false;
                          }),
                          child: Container(
                            width: 18,
                            height: 18,
                            decoration: const BoxDecoration(
                              color: AppColors.primary,
                              shape: BoxShape.circle,
                            ),
                            child: const Center(
                              child: PwonyIcon(
                                PwonyIconKind.close,
                                size: 11,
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
          const SizedBox(height: 12),
          // Plus opens a translucent source picker; images are sent to the AI
          // with the lesson brief. Lesson setup stays on the Start button.
          Row(
            children: <Widget>[
              Semantics(
                button: true,
                label: 'Add image for AI',
                child: Material(
                  color: Colors.transparent,
                  child: InkWell(
                    onTap: _showImageSourceSheet,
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
                          PwonyIconKind.plus,
                          size: 24,
                          color: AppColors.primary,
                        ),
                      ),
                    ),
                  ),
                ),
              ),
              const Spacer(),
              _StartButton(
                loading: _creating || _describingImages,
                onPressed: (_creating || _describingImages)
                    ? null
                    : _showConfigSheet,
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
        .where((l) => !_isChatOnlyLesson(l))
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
        mainAxisExtent: 150, // 10px taller cards
      ),
      itemCount: lessons.length,
      itemBuilder: (context, index) {
        final lesson = lessons[index];
        final id = lesson['id'] as String? ?? '';
        final title = _lessonTitle(lesson);
        final displayTime = _lessonDisplayTime(lesson);
        final timestamp = displayTime != null ? relativeTime(displayTime) : '—';
        final imageUrl = _unsplashPreviewUrl(id: id, topic: title);
        final spentSeconds =
            (lesson['time_spent_seconds'] as num?)?.toInt() ?? 0;
        final lessonTokens = (lesson['total_tokens'] as num?)?.toInt() ??
            (((lesson['input_tokens'] as num?)?.toInt() ?? 0) +
                ((lesson['output_tokens'] as num?)?.toInt() ?? 0));
        final usageParts = <String>[
          if (spentSeconds > 0) '${spentLabel(spentSeconds)} spent',
          if (lessonTokens > 0) '${compactTokens(lessonTokens)} tokens',
        ];
        return _RecentSessionCard(
          imageUrl: imageUrl,
          title: title,
          timestamp: timestamp,
          usageLabel: usageParts.isEmpty ? null : usageParts.join(' · '),
          onTap: id.isEmpty ? null : () => _openSessionModal(lesson),
        );
      },
    );
  }

  /// Historical chat-only rows are not live-tutoring sessions.
  bool _isChatOnlyLesson(Map<String, dynamic> lesson) {
    final conversationMode =
        (lesson['conversation_mode'] ?? lesson['mode'] ?? '').toString();
    final kind =
        (lesson['kind'] ?? lesson['source'] ?? lesson['type'] ?? '').toString();
    if (conversationMode == 'general_chat' || conversationMode == 'minigpt') {
      return true;
    }
    return kind == 'conversation' ||
        kind == 'minigpt' ||
        kind == 'general_chat';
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
              side: BorderSide(
                  color: AppColors.pureWhite.withValues(alpha: 0.22)),
              minimumSize: const Size(132, 52),
              padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 12),
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(AppRadius.capsule),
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

/// Dedicated lesson setup sheet: a five-step wizard (topic, subject,
/// methodology, goal, style) with sliding step cards and one primary action.
/// All values flow back through the existing lesson creation method in
/// [HomeScreen].
class _LessonConfigSheet extends StatefulWidget {
  const _LessonConfigSheet({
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
  }) onStart;

  @override
  State<_LessonConfigSheet> createState() => _LessonConfigSheetState();
}

class _LessonConfigSheetState extends State<_LessonConfigSheet> {
  static const int _stepCount = 5;
  static const List<String> _stepTitles = <String>[
    'Topic',
    'Subject',
    'Method',
    'Goal',
    'Style',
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

  @override
  void initState() {
    super.initState();
    _teachingMode =
        widget.initialTeachingMode == 'solution_only' ? 'solution_only' : 'detailed';
    _topicController = TextEditingController(text: widget.initialTopic);
    _descriptionController =
        TextEditingController(text: widget.initialDescription);
    _images = List<Uint8List>.from(widget.attachedImages);
    _loadCatalog();
  }

  @override
  void dispose() {
    _topicController.dispose();
    _descriptionController.dispose();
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
          if (token != null && token.isNotEmpty) 'Authorization': 'Bearer $token',
        },
      );
      if (!mounted) return;
      if (response.statusCode == 200) {
        final catalog = convert.jsonDecode(
            convert.utf8.decode(response.bodyBytes)) as Map<String, dynamic>;
        setState(() {
          _catalog = catalog;
          _catalogLoading = false;
          _subject = _subjects.isEmpty ? null : _subjects.first['code']?.toString();
          _syncMethodology();
          _syncObjectiveMode();
        });
      } else {
        setState(() {
          _catalogLoading = false;
          _catalogError = 'Could not load teaching options (HTTP ${response.statusCode}).';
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
      _methodology =
          _methodologies.isEmpty ? null : _methodologies.first['code']?.toString();
    }
  }

  void _syncObjectiveMode() {
    final available = _objectiveModes.map((m) => m['code']).toSet();
    if (_objective != 'solve_question') {
      _objectiveMode = null;
    } else if (!available.contains(_objectiveMode)) {
      _objectiveMode =
          _objectiveModes.isEmpty ? null : _objectiveModes.first['code']?.toString();
    }
  }

  // ---------------------------------------------------------- navigation --
  bool get _canContinue {
    switch (_step) {
      case 0:
        return _topicController.text.trim().length >= 2;
      case 1:
        // A catalog outage must not block starting a lesson: the backend
        // falls back to its own defaults when no subject is sent.
        return !_catalogLoading;
      case 2:
        return _methodology != null || _catalogError != null;
      case 3:
        return _objective.isNotEmpty;
      default:
        return true;
    }
  }

  void _next() {
    if (_step >= _stepCount - 1) {
      _start();
      return;
    }
    if (!_canContinue) return;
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
      final error = await widget.onStart(
        topic: _topicController.text,
        description: _descriptionController.text,
        teachingMode: _teachingMode,
        subjectCategory: _subject,
        teachingMethodology: _methodology,
        lessonObjective: _objective,
        objectiveMode: _objective == 'solve_question' ? _objectiveMode : null,
        studentQuestion:
            _objective == 'solve_question' ? _topicController.text : null,
      );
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
            color: AppColors.primary,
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
            color: AppColors.primary,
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
                            child: PwonyIcon(
                              PwonyIconKind.close,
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

  Widget _subjectStep() {
    if (_catalogLoading) {
      return _catalogLoadingView('Loading subjects…');
    }
    if (_catalogError != null) {
      return _catalogErrorView(_catalogError!);
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        _stepIntro('Choose a subject',
            'The tutor adapts its vocabulary, examples and board style.'),
        const SizedBox(height: 14),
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
    if (_catalogLoading) {
      return _catalogLoadingView('Loading teaching methods…');
    }
    if (_catalogError != null) {
      return _catalogErrorView(_catalogError!);
    }
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        _stepIntro('How should it teach?',
            'Pick the teaching method for ${_subjectEntry?['name'] ?? 'this subject'}.'),
        const SizedBox(height: 12),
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
        if (_objective == 'solve_question' && _objectiveModes.isNotEmpty) ...<Widget>[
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
                color: AppColors.primary,
                fontSize: 13.5,
                height: 1.45,
              ),
              cursorColor: AppColors.primary,
              decoration: InputDecoration(
                hintText:
                    'e.g. Use one worked example, then a short problem.',
                hintStyle: const TextStyle(color: AppColors.lightGraphite),
                filled: true,
                fillColor: AppColors.softWhite,
                counterText: '',
                contentPadding:
                    const EdgeInsets.fromLTRB(14, 12, 50, 12),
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
                            : const PwonyIcon(
                                PwonyIconKind.magicWand,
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

  Widget _reviewCard() {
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
              const Text(
                'Ready to start',
                style: TextStyle(
                  color: AppColors.primary,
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
              color: AppColors.primary,
              fontSize: 13,
              fontWeight: FontWeight.w600,
            ),
          ),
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
                    style: TextStyle(fontSize: 14, fontWeight: FontWeight.w600)),
              ),
            ),
            const SizedBox(width: 10),
          ],
          Expanded(
            flex: 2,
            child: FilledButton(
              onPressed: (_starting || _generating || !_canContinue)
                  ? null
                  : _next,
              style: FilledButton.styleFrom(
                backgroundColor: AppColors.primary,
                foregroundColor: AppColors.pureWhite,
                side: BorderSide(
                    color: AppColors.pureWhite.withValues(alpha: 0.2)),
                minimumSize: const Size.fromHeight(48),
                shape: RoundedRectangleBorder(
                  borderRadius: BorderRadius.circular(AppRadius.capsule),
                ),
                elevation: 0,
              ),
              child: _starting
                  ? const SizedBox(
                      width: 18,
                      height: 18,
                      child: CircularProgressIndicator(
                        strokeWidth: 2,
                        color: AppColors.pureWhite,
                      ),
                    )
                  : Row(
                      mainAxisSize: MainAxisSize.min,
                      children: <Widget>[
                        Text(
                          last ? 'Start Learning' : 'Continue',
                          style: const TextStyle(
                              fontSize: 14.5, fontWeight: FontWeight.w600),
                        ),
                        const SizedBox(width: 8),
                        PwonyIcon(
                          last
                              ? PwonyIconKind.startLearning
                              : PwonyIconKind.chevronRight,
                          size: 17,
                          color: AppColors.pureWhite,
                        ),
                      ],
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
                          color: AppColors.primary,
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

/// Full-width session card: diagonal slate-navy → steel → ice-white glass,
/// layered frosted arcs, blue-tinted elevation and a physical press response.
class _RecentSessionCard extends StatefulWidget {
  const _RecentSessionCard({
    required this.imageUrl,
    required this.title,
    required this.timestamp,
    required this.onTap,
    this.usageLabel,
  });

  final String imageUrl;
  final String title;
  final String timestamp;
  /// e.g. `24m spent · 182k tokens`; null hides the stats line.
  final String? usageLabel;
  final VoidCallback? onTap;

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
                    // Title and description stay in the dark upper-left zone.
                    Positioned(
                      left: 18,
                      right: 18,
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
                              color:
                                  Color(0xD1FFFFFF), // rgba(255,255,255,0.82)
                              fontSize: 12.5,
                              height: 1.3,
                            ),
                          ),
                          if (widget.usageLabel != null) ...[
                            const SizedBox(height: 3),
                            Text(
                              widget.usageLabel!,
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: const TextStyle(
                                color: Color(0xB3FFFFFF),
                                fontSize: 11.5,
                                height: 1.3,
                              ),
                            ),
                          ],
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

/// One translucent source row in the home image-source sheet.
class _ImageSourceOption extends StatelessWidget {
  const _ImageSourceOption({
    required this.icon,
    required this.label,
    required this.subtitle,
    required this.onTap,
  });

  final PwonyIconKind icon;
  final String label;
  final String subtitle;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return Semantics(
      button: true,
      label: label,
      child: Material(
        color: Colors.transparent,
        child: InkWell(
          onTap: onTap,
          borderRadius: BorderRadius.circular(16),
          child: Container(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 12),
            decoration: BoxDecoration(
              color: AppColors.softWhite.withValues(alpha: 0.9),
              borderRadius: BorderRadius.circular(16),
              border:
                  Border.all(color: AppColors.silver.withValues(alpha: 0.8)),
            ),
            child: Row(
              children: <Widget>[
                Container(
                  width: 38,
                  height: 38,
                  decoration: const BoxDecoration(
                    color: AppColors.pureWhite,
                    shape: BoxShape.circle,
                  ),
                  child: Center(
                    child: PwonyIcon(icon, size: 21, color: AppColors.primary),
                  ),
                ),
                const SizedBox(width: 14),
                Expanded(
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: <Widget>[
                      Text(
                        label,
                        style: const TextStyle(
                          color: AppColors.primary,
                          fontSize: 14.5,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                      const SizedBox(height: 2),
                      Text(
                        subtitle,
                        style: const TextStyle(
                          color: AppColors.mediumGraphite,
                          fontSize: 12,
                        ),
                      ),
                    ],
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
      ),
    );
  }
}

/// In-memory attached image (works on mobile, desktop and web).
class _AttachedImage {
  const _AttachedImage({required this.bytes, required this.mime, this.name});

  final Uint8List bytes;
  final String mime;

  /// Original file name when the picker provides one (title fallback).
  final String? name;
}

/// Image mime type sniffed from the file's magic bytes. Pickers/browsers
/// variously report null, blob, or mismatched mime types for the same
/// bytes (a PNG labelled image/jpeg breaks downstream validation and
/// model calls), so the bytes themselves are the authority.
String _sniffImageMime(Uint8List bytes, String fallback) {
  bool startsWith(List<int> magic, [int offset = 0]) {
    if (bytes.length < offset + magic.length) return false;
    for (var i = 0; i < magic.length; i++) {
      if (bytes[offset + i] != magic[i]) return false;
    }
    return true;
  }

  if (startsWith(const <int>[0xFF, 0xD8, 0xFF])) return 'image/jpeg';
  if (startsWith(const <int>[0x89, 0x50, 0x4E, 0x47])) return 'image/png';
  if (startsWith(const <int>[0x47, 0x49, 0x46, 0x38])) return 'image/gif';
  if (startsWith(const <int>[0x52, 0x49, 0x46, 0x46]) &&
      startsWith(const <int>[0x57, 0x45, 0x42, 0x50], 8)) {
    return 'image/webp';
  }
  if (startsWith(const <int>[0x42, 0x4D])) return 'image/bmp';
  return fallback;
}

/// Human-readable lesson title derived from an image file name, used only
/// when the vision model could not title/describe the upload. Camera-style
/// names (IMG_20260101, UUIDs) are rejected so the title never looks worse
/// than leaving the field for the student to fill.
String? _titleFromFileName(String? name) {
  if (name == null) return null;
  var base = name.trim();
  final slash = base.lastIndexOf('/');
  if (slash >= 0) base = base.substring(slash + 1);
  final dot = base.lastIndexOf('.');
  if (dot > 0) base = base.substring(0, dot);
  base = base.replaceAll(RegExp(r'[-_]+'), ' ').trim();
  base = base.replaceAll(RegExp(r'\s+'), ' ');
  if (base.length < 3 || base.length > 60) return null;
  if (!base.contains(RegExp(r'[A-Za-z]{3,}'))) return null;
  if (RegExp(r'^(IMG|DSC|PXL|VID|Screenshot|Screenshot\s)', caseSensitive: false)
      .hasMatch(base)) {
    return null;
  }
  if (RegExp(r'^[0-9a-f]{8,}([-\s][0-9a-f]+)*$', caseSensitive: false)
      .hasMatch(base.replaceAll(' ', '-'))) {
    return null;
  }
  return base;
}
