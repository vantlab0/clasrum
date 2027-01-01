import 'dart:convert' as convert;
import 'dart:math' as math;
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
import '../../core/widgets/clasrum_icons.dart';
import '../../core/widgets/profile_menu.dart';
import '../../main.dart';
import '../../services/learning_context_service.dart';
import '../flashcards/flashcards_screen.dart';
import '../test_yourself/test_yourself_screen.dart';
import 'session_management_modal.dart';
import 'lesson_config_sheet.dart';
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
    Map<String, dynamic>? lessonConfig,
  }) async {
    _teachingMode =
        teachingMode == 'solution_only' ? 'solution_only' : 'detailed';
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
          if (teachingMethodology != null)
            'teaching_methodology': teachingMethodology,
          if (lessonObjective != null) 'lesson_objective': lessonObjective,
          if (objectiveMode != null) 'objective_mode': objectiveMode,
          if (studentQuestion != null && studentQuestion.trim().isNotEmpty)
            'student_question': studentQuestion.trim(),
          if (lessonConfig != null) 'lesson_config': lessonConfig,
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
                    icon: ClasrumIconKind.camera,
                    label: 'Camera',
                    subtitle: 'Take a new photo',
                    onTap: () =>
                        Navigator.of(sheetContext).pop(ImageSource.camera),
                  ),
                  const SizedBox(height: 10),
                  _ImageSourceOption(
                    icon: ClasrumIconKind.gallery,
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
        _attachedImages
            .add(_AttachedImage(bytes: bytes, mime: mime, name: file.name));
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
    // Continue means re-enter the live classroom (even for ended sessions).
    // The backend reopens ended lessons in place so board/transcript context
    // is preserved and the tutor can pick up where the session left off.
    if (status == 'completed' || status == 'abandoned') {
      // Best-effort reopen so the session is live before WS connect.
      try {
        final token = widget.storage.token;
        await http.post(
          widget.config.apiUri('/lessons/$id/resume'),
          headers: <String, String>{
            'Content-Type': 'application/json',
            if (token != null && token.isNotEmpty) 'Authorization': 'Bearer $token',
          },
        );
      } catch (_) {
        // WS connect also reopens ended sessions; ignore transient failures.
      }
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
      // The modal dismisses itself before opening these destinations.
      onGenerateTest: () => _openTestForSession(lesson),
      onGenerateFlashcards: () => _openFlashcardsForSession(lesson),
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
    for (final key in <String>[
      'learning_description',
      'description',
      'summary'
    ]) {
      final value = lesson[key];
      if (value is String && value.trim().isNotEmpty) return value.trim();
    }
    return null;
  }

  Map<String, dynamic> _decodeBody(http.Response response) {
    if (response.bodyBytes.isEmpty) return <String, dynamic>{};
    try {
      final decoded =
          convert.jsonDecode(convert.utf8.decode(response.bodyBytes));
      return decoded is Map
          ? Map<String, dynamic>.from(decoded)
          : <String, dynamic>{};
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

  /// Test generation opens the existing Test Yourself setup drawer seeded with
  /// this session's real topic/context; user confirms by tapping Generate.
  Future<void> _openTestForSession(Map<String, dynamic> lesson) async {
    await showPremiumBottomSheet<void>(
      context: context,
      title: 'Test Yourself',
      builder: (_) => TestYourselfScreen(
        config: widget.config,
        storage: widget.storage,
        initialLessonId: lesson['id'] as String?,
        initialTopic: _sessionTopic(lesson),
        initialSubject: _sessionSubject(lesson),
        initialDescription: _sessionDescription(lesson),
      ),
    );
  }

  /// Flashcard generation opens the existing Flashcards setup drawer seeded
  /// with this session's real topic/context; user confirms by tapping Generate.
  Future<void> _openFlashcardsForSession(Map<String, dynamic> lesson) async {
    await showPremiumBottomSheet<void>(
      context: context,
      title: 'Flashcards',
      builder: (_) => FlashcardsScreen(
        config: widget.config,
        storage: widget.storage,
        initialLessonId: lesson['id'] as String?,
        initialNoteTitle: _sessionTopic(lesson),
        initialSubject: _sessionSubject(lesson),
        initialDescription: _sessionDescription(lesson),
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
        _lessons =
            _lessons.where((item) => item['id'] != id).toList(growable: false);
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
      builder: (_) => LessonConfigSheet(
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
          lessonConfig,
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
          lessonConfig: lessonConfig,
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
                    const SizedBox(height: 22),
                    const Text(
                      'Ready to learn something new?',
                      style: TextStyle(
                        color: AppColors.ink,
                        fontSize: 26,
                        fontWeight: FontWeight.w600,
                        height: 1.2,
                        letterSpacing: -0.6,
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
                    const SizedBox(height: 24),
                    GestureDetector(
                      behavior: HitTestBehavior.opaque,
                      onLongPress: _showUsageSummaryModal,
                      child: Row(
                        children: [
                          const Expanded(
                            child: Text(
                              'Recent sessions',
                              style: TextStyle(color: AppColors.ink, fontSize: 16, fontWeight: FontWeight.w600, letterSpacing: -0.2),
                            ),
                          ),
                          if (_lessons.where((l) => !widget.storage.isLessonHidden(l['id'] as String? ?? '') && !_isChatOnlyLesson(l)).length > 3)
                            GestureDetector(
                              onTap: () => _showAllSessions(_lessons.where((l) => !widget.storage.isLessonHidden(l['id'] as String? ?? '') && !_isChatOnlyLesson(l)).toList()),
                              child: const Text('View all', style: TextStyle(color: AppColors.primary, fontSize: 13, fontWeight: FontWeight.w600)),
                            ),
                        ],
                      ),
                    ),
                    const SizedBox(height: 12),
                    _buildRecentSessions(),
                    const SizedBox(height: 14),
                    _buildInsightsCharts(),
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
    final hour = DateTime.now().hour;
    final part = hour < 12
        ? 'morning'
        : hour < 17
            ? 'afternoon'
            : 'evening';
    final greeting = (name != null && name.isNotEmpty)
        ? 'Good $part, $name.'
        : 'Good $part.';
    return Row(
      children: <Widget>[
        Expanded(
          child: Text(
            greeting,
            maxLines: 1,
            overflow: TextOverflow.ellipsis,
            style: const TextStyle(
              color: AppColors.mediumGraphite,
              fontSize: 14,
              fontWeight: FontWeight.w500,
              height: 1.25,
              letterSpacing: -0.1,
            ),
          ),
        ),
        const SizedBox(width: 12),
        ProfileMenuButton(
          config: widget.config,
          storage: widget.storage,
          size: 38,
          light: true,
        ),
      ],
    );
  }

  Widget _buildTopicCard() {
    return GlassContainer(
      light: true,
      radius: 24,
      blurSigma: 24,
      backgroundOpacity: 0.68,
      borderOpacity: 0.9,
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
                color: AppColors.ink,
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
                              child: ClasrumIcon(
                                ClasrumIconKind.close,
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
                        child: ClasrumIcon(
                          ClasrumIconKind.plus,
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
                onPressed:
                    (_creating || _describingImages) ? null : _showConfigSheet,
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _buildInsightsCharts() {
    final now = DateTime.now();
    final lessons = _lessons.where((l) => !_isChatOnlyLesson(l)).toList();
    int spentInWindow(Duration window) {
      int total = 0;
      for (final l in lessons) {
        final t = _lessonDisplayTime(l);
        if (t == null) continue;
        if (now.difference(t) <= window) {
          total += (l['time_spent_seconds'] as num?)?.toInt() ?? 0;
        }
      }
      return total;
    }
    final s7h = spentInWindow(const Duration(hours: 7));
    final s24h = spentInWindow(const Duration(hours: 24));
    final s30d = spentInWindow(const Duration(days: 30));
    final maxS = [s7h, s24h, s30d, 1].reduce((a,b)=>a>b?a:b);

    // pie: completed / in progress / other
    int completed=0, active=0, other=0;
    for (final l in lessons) {
      final st = (l['status'] ?? '').toString().toLowerCase();
      if (st == 'completed') completed++; else if (st == 'active' || st == 'paused') active++; else other++;
    }
    final totalCount = [completed, active, other, 0].reduce((a,b)=>a+b);
    final pie = totalCount == 0 ? [1,1,1] : [completed==0?0:completed, active==0?0:active, other==0?0:other];

    Widget bar(String label, int seconds, Color color) {
      final h = 24.0 + 86.0 * (seconds / maxS);
      return Expanded(child: Column(mainAxisAlignment: MainAxisAlignment.end, children: [
        Text(spentLabel(seconds), style: const TextStyle(color: AppColors.darkGraphite, fontSize: 10, fontWeight: FontWeight.w600)),
        const SizedBox(height: 6),
        AnimatedContainer(duration: const Duration(milliseconds: 500), curve: Curves.easeOutCubic, height: h, margin: const EdgeInsets.symmetric(horizontal: 8),
          decoration: BoxDecoration(color: color.withValues(alpha: 0.75), borderRadius: BorderRadius.circular(12), border: Border.all(color: color.withValues(alpha: 0.25)))),
        const SizedBox(height: 8),
        Text(label, style: const TextStyle(color: AppColors.muted, fontSize: 11)),
      ]));
    }

    Widget legend(String label, int value, Color color) {
      return Padding(padding: const EdgeInsets.only(bottom: 6), child: Row(children: [
        Container(width: 9, height: 9, decoration: BoxDecoration(color: color, borderRadius: BorderRadius.circular(99))),
        const SizedBox(width: 8),
        Expanded(child: Text(label, style: const TextStyle(color: AppColors.darkGraphite, fontSize: 12))),
        Text('$value', style: const TextStyle(color: AppColors.ink, fontSize: 12, fontWeight: FontWeight.w600)),
      ]));
    }

    return LayoutBuilder(builder: (context, constraints) {
      final wide = constraints.maxWidth > 700;
      final barCard = GlassContainer(
        light: true, radius: 22, padding: const EdgeInsets.all(16), blurSigma: 18, backgroundOpacity: 0.72,
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          const Text('Time spent', style: TextStyle(color: AppColors.ink, fontSize: 15, fontWeight: FontWeight.w700)),
          const SizedBox(height: 4),
          const Text('Last 7h · 24h · 30 days', style: TextStyle(color: AppColors.muted, fontSize: 12)),
          const SizedBox(height: 16),
          SizedBox(height: 150, child: Row(crossAxisAlignment: CrossAxisAlignment.end, children: [
            bar('7 hrs', s7h, const Color(0xFFEF4444)),
            bar('24 hrs', s24h, const Color(0xFFDC2626)),
            bar('30 days', s30d, const Color(0xFFB91C1C)),
          ])),
        ]),
      );

      final pieColors = [const Color(0xFF111827), const Color(0xFFB8A88A), const Color(0xFFD1D5DB)];
      final pieLabels = ['Completed', 'In progress', 'Other'];
      final pieValues = [completed, active, other];
      final pieCard = GlassContainer(
        light: true, radius: 22, padding: const EdgeInsets.all(16), blurSigma: 18, backgroundOpacity: 0.72,
        child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
          const Text('Session status', style: TextStyle(color: AppColors.ink, fontSize: 15, fontWeight: FontWeight.w700)),
          const SizedBox(height: 4),
          const Text('Your lesson breakdown', style: TextStyle(color: AppColors.muted, fontSize: 12)),
          const SizedBox(height: 16),
          Row(children: [
            SizedBox(width: 120, height: 120, child: CustomPaint(painter: _DonutPainter(values: pieValues.map((e)=>e.toDouble()).toList(), colors: pieColors))),
            const SizedBox(width: 16),
            Expanded(child: Column(children: List.generate(3, (i)=>legend(pieLabels[i], pieValues[i], pieColors[i])))),
          ]),
        ]),
      );

      if (wide) return Row(crossAxisAlignment: CrossAxisAlignment.start, children: [Expanded(child: barCard), const SizedBox(width: 14), Expanded(child: pieCard)]);
      return Column(children: [barCard, const SizedBox(height: 14), pieCard]);
    });
  }

  Widget _buildRecentSessions() {
    if (_loadingLessons) {
      return const Padding(
        padding: EdgeInsets.symmetric(vertical: 24),
        child: Center(
          child: SizedBox(
            width: 22,
            height: 22,
            child: CircularProgressIndicator(strokeWidth: 2, color: AppColors.primary),
          ),
        ),
      );
    }
    final lessons = _lessons
        .where((l) => !widget.storage.isLessonHidden(l['id'] as String? ?? ''))
        .where((l) => !_isChatOnlyLesson(l))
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
          style: TextStyle(color: AppColors.darkGraphite, fontSize: 14, height: 1.5),
        ),
      );
    }
    final visible = lessons.take(3).toList();
    return Column(
      children: <Widget>[
        for (final lesson in visible) ...<Widget>[
          _RecentSessionCard(
            title: _lessonTitle(lesson),
            timestamp: _lessonTimestamp(lesson),
            usageLabel: _lessonUsageLabel(lesson),
            progress: (lesson['progress'] as num?)?.toDouble() ?? 0,
            onTap: (lesson['id'] as String? ?? '').isEmpty ? null : () => _openSessionModal(lesson),
          ),
          const SizedBox(height: 10),
        ],
      ],
    );
  }

  void _showAllSessions(List<Map<String, dynamic>> lessons) {
    showModalBottomSheet<void>(
      context: context,
      isScrollControlled: true,
      backgroundColor: Colors.transparent,
      builder: (context) {
        return DraggableScrollableSheet(
          initialChildSize: 0.82,
          minChildSize: 0.5,
          maxChildSize: 0.95,
          builder: (context, scrollController) {
            return Container(
              decoration: BoxDecoration(
                color: Colors.white.withValues(alpha: 0.92),
                borderRadius: const BorderRadius.vertical(top: Radius.circular(28)),
                border: Border.all(color: Colors.white.withValues(alpha: 0.8)),
                boxShadow: [BoxShadow(color: Colors.black.withValues(alpha: 0.12), blurRadius: 30, offset: const Offset(0, -8))],
              ),
              child: Column(children: [
                const SizedBox(height: 10),
                Container(width: 42, height: 4, decoration: BoxDecoration(color: Colors.black12, borderRadius: BorderRadius.circular(99))),
                const SizedBox(height: 14),
                const Text('All sessions', style: TextStyle(color: AppColors.ink, fontSize: 18, fontWeight: FontWeight.w700)),
                const SizedBox(height: 10),
                Expanded(
                  child: ListView.separated(
                    controller: scrollController,
                    padding: const EdgeInsets.fromLTRB(16, 8, 16, 24),
                    itemCount: lessons.length,
                    separatorBuilder: (_, __) => const SizedBox(height: 10),
                    itemBuilder: (context, i) {
                      final lesson = lessons[i];
                      return _RecentSessionCard(
                        title: _lessonTitle(lesson),
                        timestamp: _lessonTimestamp(lesson),
                        usageLabel: _lessonUsageLabel(lesson),
                        progress: (lesson['progress'] as num?)?.toDouble() ?? 0,
                        onTap: (lesson['id'] as String? ?? '').isEmpty ? null : () { Navigator.pop(context); _openSessionModal(lesson); },
                      );
                    },
                  ),
                ),
              ]),
            );
          },
        );
      },
    );
  }

  Future<void> _showUsageSummaryModal() async {
    showDialog<void>(
      context: context,
      barrierColor: Colors.black26,
      builder: (_) => const Center(child: CircularProgressIndicator(color: AppColors.primary)),
    );
    Map<String, dynamic>? data;
    String? err;
    try {
      final headers = await _freshAuthHeaders();
      final resp = await http.get(
        Uri.parse('${widget.config.apiBaseUrl}/billing/usage-summary'),
        headers: headers,
      );
      if (resp.statusCode == 200) {
        data = convert.jsonDecode(resp.body) as Map<String, dynamic>;
      } else {
        err = 'Could not load usage (${resp.statusCode})';
      }
    } catch (_) {
      err = 'Could not load usage';
    }
    if (!mounted) return;
    Navigator.of(context, rootNavigator: true).pop();
    if (err != null || data == null) {
      ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text(err ?? 'Could not load usage')));
      return;
    }

    final totals = (data['totals'] as Map?)?.cast<String, dynamic>() ?? const <String, dynamic>{};
    final rates = (data['rates'] as Map?)?.cast<String, dynamic>() ?? const <String, dynamic>{};
    final byProvider = ((data['by_provider'] as List?) ?? const []).cast<Object?>();

    String fmtInt(dynamic v) {
      final n = (v as num?)?.toInt() ?? 0;
      final s = n.toString();
      final buf = StringBuffer();
      for (var i = 0; i < s.length; i++) {
        final pos = s.length - i;
        buf.write(s[i]);
        if (pos > 1 && pos % 3 == 1) buf.write(',');
      }
      return buf.toString();
    }

    String fmtRate(dynamic centsPerMillion) {
      final c = (centsPerMillion as num?)?.toDouble() ?? 0;
      final usdPerToken = c / 100.0 / 1000000.0;
      if (usdPerToken == 0) return '${c.toStringAsFixed(0)}¢ / 1M tokens (not set)';
      return '${c.toStringAsFixed(2)}¢ / 1M (\$${usdPerToken.toStringAsFixed(8)}/token)';
    }

    if (!mounted) return;
    showDialog<void>(
      context: context,
      barrierColor: Colors.black.withValues(alpha: 0.10),
      builder: (ctx) {
        return Dialog(
          backgroundColor: Colors.white.withValues(alpha: 0.78),
          elevation: 0,
          insetPadding: const EdgeInsets.symmetric(horizontal: 20, vertical: 24),
          shape: RoundedRectangleBorder(
            borderRadius: BorderRadius.circular(24),
            side: BorderSide(color: Colors.white.withValues(alpha: 0.90)),
          ),
          child: ClipRRect(
            borderRadius: BorderRadius.circular(24),
            child: BackdropFilter(
              filter: ui.ImageFilter.blur(sigmaX: 18, sigmaY: 18),
              child: Padding(
                padding: const EdgeInsets.fromLTRB(20, 18, 20, 20),
                child: SingleChildScrollView(
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        children: [
                          const Expanded(
                            child: Text('Live session usage', style: TextStyle(color: AppColors.ink, fontSize: 18, fontWeight: FontWeight.w700)),
                          ),
                          IconButton(onPressed: () => Navigator.pop(ctx), icon: const Icon(Icons.close, color: AppColors.darkGraphite)),
                        ],
                      ),
                      const SizedBox(height: 6),
                      _usageRow('Live sessions', fmtInt(totals['live_sessions'])),
                      _usageRow('Lessons', fmtInt(totals['lessons'])),
                      _usageRow('Total tokens', fmtInt(totals['total_tokens'])),
                      _usageRow('Input tokens', fmtInt(totals['input_tokens'])),
                      _usageRow('Output tokens', fmtInt(totals['output_tokens'])),
                      _usageRow('Input text / audio', '${fmtInt(totals['input_text_tokens'])} / ${fmtInt(totals['input_audio_tokens'])}'),
                      _usageRow('Output text / audio', '${fmtInt(totals['output_text_tokens'])} / ${fmtInt(totals['output_audio_tokens'])}'),
                      _usageRow('Recorded cost', '\$${(((totals['cost_minor_usd_cents'] as num?)?.toInt() ?? 0) / 100).toStringAsFixed(2)}'),
                      const SizedBox(height: 14),
                      const Text('Token cost (configured)', style: TextStyle(color: AppColors.ink, fontSize: 14, fontWeight: FontWeight.w600)),
                      const SizedBox(height: 6),
                      _usageRow('Grok input', fmtRate(rates['grok_input_usd_cents_per_million_tokens'])),
                      _usageRow('Grok output', fmtRate(rates['grok_output_usd_cents_per_million_tokens'])),
                      _usageRow('Qwen input', fmtRate(rates['qwen_input_usd_cents_per_million_tokens'])),
                      _usageRow('Qwen output', fmtRate(rates['qwen_output_usd_cents_per_million_tokens'])),
                      _usageRow('Grok fallback', '${rates['grok_estimated_cost_per_minute_usd_cents'] ?? 0}¢ / minute'),
                      if (byProvider.isNotEmpty) ...[
                        const SizedBox(height: 14),
                        const Text('By provider / model', style: TextStyle(color: AppColors.ink, fontSize: 14, fontWeight: FontWeight.w600)),
                        const SizedBox(height: 6),
                        for (final item in byProvider)
                          if (item is Map)
                            Padding(
                              padding: const EdgeInsets.only(bottom: 8),
                              child: Container(
                                padding: const EdgeInsets.all(10),
                                decoration: BoxDecoration(
                                  color: Colors.white.withValues(alpha: 0.55),
                                  borderRadius: BorderRadius.circular(12),
                                  border: Border.all(color: Colors.white.withValues(alpha: 0.80)),
                                ),
                                child: Column(
                                  crossAxisAlignment: CrossAxisAlignment.start,
                                  children: [
                                    Text('${item['provider'] ?? ''} · ${item['model'] ?? ''}', style: const TextStyle(color: AppColors.ink, fontSize: 12, fontWeight: FontWeight.w600)),
                                    const SizedBox(height: 4),
                                    Text('Total ${fmtInt(item['total_tokens'])}  (in ${fmtInt(item['input_tokens'])} / out ${fmtInt(item['output_tokens'])})', style: const TextStyle(color: AppColors.darkGraphite, fontSize: 12)),
                                  ],
                                ),
                              ),
                            ),
                      ],
                    ],
                  ),
                ),
              ),
            ),
          ),
        );
      },
    );
  }

  Widget _usageRow(String label, String value) {
    return Padding(
      padding: const EdgeInsets.symmetric(vertical: 4),
      child: Row(
        children: [
          Expanded(child: Text(label, style: const TextStyle(color: AppColors.darkGraphite, fontSize: 13))),
          const SizedBox(width: 12),
          Flexible(child: Text(value, textAlign: TextAlign.right, style: const TextStyle(color: AppColors.ink, fontSize: 13, fontWeight: FontWeight.w600))),
        ],
      ),
    );
  }

  String _lessonTimestamp(Map<String, dynamic> lesson) {
    final displayTime = _lessonDisplayTime(lesson);
    return displayTime != null ? relativeTime(displayTime) : '—';
  }

  String? _lessonUsageLabel(Map<String, dynamic> lesson) {
    final spentSeconds = (lesson['time_spent_seconds'] as num?)?.toInt() ?? 0;
    final lessonTokens = (lesson['total_tokens'] as num?)?.toInt() ??
        (((lesson['input_tokens'] as num?)?.toInt() ?? 0) +
            ((lesson['output_tokens'] as num?)?.toInt() ?? 0));
    final usageParts = <String>[
      if (spentSeconds > 0) '${spentLabel(spentSeconds)} spent',
      if (lessonTokens > 0) '${compactTokens(lessonTokens)} tokens',
    ];
    return usageParts.isEmpty ? null : usageParts.join(' · ');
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
                      ClasrumIcon(
                        ClasrumIconKind.startLearning,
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
/// Compact horizontal session row: one glass surface, a soft crimson icon
/// chip, the lesson title, last-activity metadata and a navigation chevron.
/// No decorative per-session artwork - the content is the star.
class _RecentSessionCard extends StatefulWidget {
  const _RecentSessionCard({
    required this.title,
    required this.timestamp,
    required this.onTap,
    this.usageLabel,
    this.progress = 0,
  });

  final String title;
  final String timestamp;

  /// e.g. `24m spent · 182k tokens`; null hides the stats line.
  final String? usageLabel;

  /// 0..1 lesson progress; a thin crimson bar appears only when > 0.
  final double progress;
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
    final meta = <String>[
      description,
      if (widget.usageLabel != null) widget.usageLabel!,
    ].join('  ·  ');
    return AnimatedScale(
      scale: _pressed ? 0.985 : 1.0,
      duration: const Duration(milliseconds: 160),
      curve: Curves.easeOutCubic,
      child: Listener(
        onPointerDown: (PointerDownEvent _) => _setPressed(true),
        onPointerUp: (PointerUpEvent _) => _setPressed(false),
        onPointerCancel: (PointerCancelEvent _) => _setPressed(false),
        child: Material(
          color: Colors.transparent,
          child: InkWell(
            onTap: widget.onTap,
            borderRadius: BorderRadius.circular(18),
            child: Container(
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
              decoration: BoxDecoration(
                color: AppColors.pureWhite.withValues(alpha: 0.66),
                borderRadius: BorderRadius.circular(18),
                border: Border.all(
                  color: AppColors.pureWhite.withValues(alpha: 0.9),
                ),
                boxShadow: AppShadows.sessionCard,
              ),
              child: Row(
                children: <Widget>[
                  Container(
                    width: 38,
                    height: 38,
                    decoration: BoxDecoration(
                      color: AppColors.primary.withValues(alpha: 0.08),
                      borderRadius: BorderRadius.circular(12),
                    ),
                    child: const Center(
                      child: ClasrumIcon(
                        ClasrumIconKind.startLearning,
                        size: 19,
                        color: AppColors.primary,
                      ),
                    ),
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: <Widget>[
                        Text(
                          widget.title,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(
                            color: AppColors.ink,
                            fontSize: 14.5,
                            fontWeight: FontWeight.w600,
                            height: 1.25,
                          ),
                        ),
                        const SizedBox(height: 3),
                        Text(
                          meta,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(
                            color: AppColors.mediumGraphite,
                            fontSize: 11.5,
                            height: 1.3,
                          ),
                        ),
                        if (widget.progress > 0) ...<Widget>[
                          const SizedBox(height: 7),
                          ClipRRect(
                            borderRadius: BorderRadius.circular(99),
                            child: LinearProgressIndicator(
                              value: widget.progress.clamp(0.0, 1.0),
                              minHeight: 3,
                              backgroundColor: AppColors.silver,
                              color: AppColors.primary,
                            ),
                          ),
                        ],
                      ],
                    ),
                  ),
                  const SizedBox(width: 8),
                  const ClasrumIcon(
                    ClasrumIconKind.chevronRight,
                    size: 16,
                    color: AppColors.lightGraphite,
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}

/// One translucent source row in the home image-source sheet.
class _ImageSourceOption extends StatelessWidget {
  const _ImageSourceOption({
    required this.icon,
    required this.label,
    required this.subtitle,
    required this.onTap,
  });

  final ClasrumIconKind icon;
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
                    child: ClasrumIcon(icon, size: 21, color: AppColors.primary),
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
                const ClasrumIcon(
                  ClasrumIconKind.chevronRight,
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
  if (RegExp(r'^(IMG|DSC|PXL|VID|Screenshot|Screenshot\s)',
          caseSensitive: false)
      .hasMatch(base)) {
    return null;
  }
  if (RegExp(r'^[0-9a-f]{8,}([-\s][0-9a-f]+)*$', caseSensitive: false)
      .hasMatch(base.replaceAll(' ', '-'))) {
    return null;
  }
  return base;
}


class _DonutPainter extends CustomPainter {
  _DonutPainter({required this.values, required this.colors});
  final List<double> values;
  final List<Color> colors;

  @override
  void paint(Canvas canvas, Size size) {
    final total = values.fold<double>(0, (a,b)=>a+b);
    final center = Offset(size.width/2, size.height/2);
    final radius = math.min(size.width, size.height)/2;
    final rect = Rect.fromCircle(center: center, radius: radius);
    if (total <= 0) {
      final paint = Paint()..style=PaintingStyle.stroke..strokeWidth=18..color=const Color(0xFFE5E7EB);
      canvas.drawCircle(center, radius-9, paint);
      return;
    }
    double start = -math.pi/2;
    for (int i=0;i<values.length;i++) {
      final v = values[i];
      if (v <= 0) continue;
      final sweep = (v/total) * math.pi * 2;
      final paint = Paint()..style=PaintingStyle.stroke..strokeWidth=18..strokeCap=StrokeCap.butt..color=colors[i % colors.length];
      canvas.drawArc(rect.deflate(9), start, sweep, false, paint);
      start += sweep;
    }
    final hole = Paint()..color=const Color(0xFFF8F8F8);
    canvas.drawCircle(center, radius-26, hole);
  }

  @override
  bool shouldRepaint(covariant _DonutPainter old) => old.values != values || old.colors != colors;
}
