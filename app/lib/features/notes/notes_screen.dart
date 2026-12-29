import 'dart:async';
import 'dart:convert' as convert;

import 'package:flutter/material.dart';
import 'package:flutter_math_fork/flutter_math.dart';
import 'package:flutter_svg/flutter_svg.dart';
import 'package:page_turn_animation/page_turn_animation.dart';
import '../../core/widgets/translucent_popup.dart';
import 'package:http/http.dart' as http;

import '../../core/config.dart';
import '../../core/errors.dart';
import '../../core/formatters.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';
import '../../core/widgets/pwony_icons.dart';
import '../../core/widgets/glass_widgets.dart';
import '../../core/widgets/premium_bottom_sheet.dart';
import '../../core/widgets/profile_menu.dart';
import '../../main.dart';
import '../../services/realtime_client.dart';
import '../../features/flashcards/flashcard_study_screen.dart';
import '../../features/flashcards/flashcards_screen.dart';
import '../../features/test_yourself/quiz_attempt_review_screen.dart';
import '../../features/test_yourself/test_yourself_screen.dart';

/// Notes screen: recent sessions + saved structured notes.
class NotesScreen extends StatefulWidget {
  const NotesScreen({
    super.key,
    required this.config,
    required this.storage,
    this.onContinueLesson,
  });

  final AppConfig config;
  final AppStorage storage;
  final void Function(String lessonId)? onContinueLesson;

  @override
  State<NotesScreen> createState() => _NotesScreenState();
}

enum _CardMenuAction { rename, delete, share }

class _NotesScreenState extends State<NotesScreen> {
  List<Map<String, dynamic>> _lessons = const [];
  List<Map<String, dynamic>> _notes = const [];
  bool _loading = true;
  bool _showAllSessions = false;
  final _searchController = TextEditingController();

  @override
  void initState() {
    super.initState();
    _load();
    _searchController.addListener(() => setState(() {}));
  }

  @override
  void dispose() {
    _searchController.dispose();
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

  Future<void> _load() async {
    setState(() => _loading = true);
    try {
      final token = widget.storage.token;
      if (token == null) {
        if (mounted) setState(() => _loading = false);
        return;
      }
      final results = await Future.wait<http.Response>([
        http.get(widget.config.apiUri('/lessons'), headers: _authHeaders),
        http.get(widget.config.apiUri('/notes'), headers: _authHeaders),
      ]);

      if (results.any((r) => r.statusCode == 401 || r.statusCode == 403)) {
        await _handleAuthFailure();
        if (mounted) {
          setState(() {
            _lessons = const [];
            _notes = const [];
            _loading = false;
          });
        }
        return;
      }

      List<Map<String, dynamic>> lessons = const [];
      List<Map<String, dynamic>> notes = const [];
      if (results[0].statusCode == 200) {
        final data =
            convert.jsonDecode(results[0].body) as Map<String, dynamic>;
        lessons = (data['items'] as List? ?? const <dynamic>[])
            .cast<Map<String, dynamic>>();
      }
      if (results[1].statusCode == 200) {
        final data =
            convert.jsonDecode(results[1].body) as Map<String, dynamic>;
        notes = (data['items'] as List? ?? const <dynamic>[])
            .cast<Map<String, dynamic>>();
      }
      if (mounted) {
        setState(() {
          _lessons = lessons;
          _notes = notes;
          _loading = false;
        });
      }
    } catch (_) {
      if (mounted) setState(() => _loading = false);
    }
  }

  String get _query => _searchController.text.trim().toLowerCase();

  List<Map<String, dynamic>> get _filteredLessons {
    final base = _lessons.where((l) {
      final id = l['id'] as String? ?? '';
      return !widget.storage.isLessonHidden(id);
    }).toList();
    if (_query.isEmpty) return base;
    return base.where((l) {
      final topic = _lessonTitle(l).toLowerCase();
      final subject = (l['subject'] as String? ?? '').toLowerCase();
      return topic.contains(_query) || subject.contains(_query);
    }).toList();
  }

  List<Map<String, dynamic>> get _filteredNotes {
    final base = _notes.where((n) {
      final id = n['id'] as String? ?? '';
      return !widget.storage.isNoteHidden(id);
    }).toList();
    final filtered = _query.isEmpty
        ? base
        : base.where((n) {
            final title = _noteTitle(n).toLowerCase();
            final subject = (n['subject'] as String? ?? '').toLowerCase();
            final topic = (n['topic'] as String? ?? '').toLowerCase();
            return title.contains(_query) ||
                subject.contains(_query) ||
                topic.contains(_query);
          }).toList();
    int statusRank(Map<String, dynamic> note) {
      final status = (note['status'] as String? ?? '').toLowerCase();
      if (status == 'ready') return 0;
      if (status == 'pending' ||
          status == 'generating' ||
          status == 'processing') {
        return 1;
      }
      return 2;
    }

    filtered.sort((a, b) {
      final rank = statusRank(a).compareTo(statusRank(b));
      if (rank != 0) return rank;
      final aTime =
          _noteDisplayTime(a) ?? DateTime.fromMillisecondsSinceEpoch(0);
      final bTime =
          _noteDisplayTime(b) ?? DateTime.fromMillisecondsSinceEpoch(0);
      return bTime.compareTo(aTime);
    });
    return filtered;
  }

  Map<String, dynamic>? _noteForLesson(String lessonId) {
    for (final n in _notes) {
      if (n['lesson_id'] == lessonId) return n;
    }
    return null;
  }

  String _lessonTitle(Map<String, dynamic> lesson) {
    final id = lesson['id'] as String? ?? '';
    return widget.storage.lessonTitleOverride(id) ??
        (lesson['topic'] as String? ?? 'Untitled session');
  }

  String _noteTitle(Map<String, dynamic> note) {
    final id = note['id'] as String? ?? '';
    return widget.storage.noteTitleOverride(id) ??
        (note['title'] as String? ?? 'Untitled note');
  }

  DateTime? _lessonDisplayTime(Map<String, dynamic> lesson) {
    final id = lesson['id'] as String? ?? '';
    return widget.storage.lessonLastOpened(id) ??
        _parseDate(lesson['updated_at'] ?? lesson['created_at']);
  }

  DateTime? _noteDisplayTime(Map<String, dynamic> note) {
    final id = note['id'] as String? ?? '';
    return widget.storage.noteLastOpened(id) ??
        _parseDate(note['updated_at'] ?? note['created_at']);
  }

  String _unsplashPreviewUrl({required String id, required String topic}) {
    final cleanTitle =
        topic.trim().isEmpty ? 'education learning notes' : topic.trim();
    final prompt = Uri.encodeComponent(
      '$cleanTitle, educational topic illustration, high quality',
    );
    final seed = (id.isNotEmpty ? id : cleanTitle).hashCode.abs() % 1000000;
    // Title-based preview image for cards (stable per item via seed).
    return 'https://image.pollinations.ai/prompt/$prompt?width=800&height=600&nologo=true&seed=$seed&model=turbo';
  }

  void _showComingSoonShare() {
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(content: Text('Sharing will be available soon.')),
    );
  }

  Future<void> _renameLesson(Map<String, dynamic> lesson) async {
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
                  fontWeight: FontWeight.w600),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: controller,
              autofocus: true,
              style: const TextStyle(color: AppColors.primary),
              decoration: const InputDecoration(
                hintText: 'Session title',
                hintStyle: TextStyle(color: AppColors.mediumGraphite),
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
    final confirmed = await _confirmDelete(
        'Delete session?', 'This will remove the session from this device.');
    if (!confirmed) return;
    await widget.storage.hideLesson(id);
    if (mounted) setState(() {});
  }

  Future<void> _renameNote(Map<String, dynamic> note) async {
    final id = note['id'] as String? ?? '';
    if (id.isEmpty) return;
    final controller = TextEditingController(text: _noteTitle(note));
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
              'Rename note',
              style: TextStyle(
                  color: AppColors.primary,
                  fontSize: 18,
                  fontWeight: FontWeight.w600),
            ),
            const SizedBox(height: 12),
            TextField(
              controller: controller,
              autofocus: true,
              style: const TextStyle(color: AppColors.primary),
              decoration: const InputDecoration(
                hintText: 'Note title',
                hintStyle: TextStyle(color: AppColors.mediumGraphite),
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
    final title = result.trim();
    if (title.isEmpty) return;
    await _patchNote(id, <String, dynamic>{'title': title});
    await widget.storage.renameNote(id, title);
    if (mounted) setState(() {});
  }

  Future<void> _patchNote(String id, Map<String, dynamic> body) async {
    try {
      final response = await http.patch(
        widget.config.apiUri('/notes/$id'),
        headers: _authHeaders,
        body: convert.jsonEncode(body),
      );
      if (!mounted) return;
      if (response.statusCode == 200) {
        final updated = convert.jsonDecode(response.body) as Map<String, dynamic>;
        setState(() {
          _notes = _notes
              .map((n) => n['id'] == id ? <String, dynamic>{...n, ...updated} : n)
              .toList(growable: false);
        });
      } else {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text('Could not update the note (HTTP ${response.statusCode}).')),
        );
      }
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text(friendlyErrorMessage(error))),
        );
      }
    }
  }

  Future<void> _deleteNote(Map<String, dynamic> note) async {
    final id = note['id'] as String? ?? '';
    if (id.isEmpty) return;
    final confirmed = await _confirmDelete(
        'Delete note?', 'This permanently deletes the note. Saved flashcards and tests stay available.');
    if (!confirmed) return;
    try {
      final response = await http.delete(
        widget.config.apiUri('/notes/$id'),
        headers: _authHeaders,
      );
      if (!mounted) return;
      if (response.statusCode == 204 || response.statusCode == 200) {
        await widget.storage.hideNote(id);
        setState(() {
          _notes = _notes.where((n) => n['id'] != id).toList(growable: false);
        });
      } else {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text('Could not delete the note (HTTP ${response.statusCode}).')),
        );
      }
    } catch (error) {
      if (mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          SnackBar(content: Text(friendlyErrorMessage(error))),
        );
      }
    }
  }

  Future<bool> _confirmDelete(String title, String message) async {
    return await showDialog<bool>(
          context: context,
          barrierColor: Colors.black.withValues(alpha: 0.55),
          builder: (context) => GlassModal(
            light: true,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Text(
                  title,
                  style: const TextStyle(
                      color: AppColors.primary,
                      fontSize: 18,
                      fontWeight: FontWeight.w600),
                ),
                const SizedBox(height: 10),
                Text(message,
                    style: const TextStyle(
                        color: AppColors.darkGraphite, fontSize: 14)),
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
  }

  Future<void> _generateNotes(String lessonId) async {
    final token = widget.storage.token;
    if (token == null) {
      await _handleAuthFailure();
      return;
    }
    final confirmed = await showDialog<bool>(
          context: context,
          barrierColor: Colors.black.withValues(alpha: 0.55),
          builder: (context) => AlertDialog(
            backgroundColor: AppColors.pureWhite,
            surfaceTintColor: Colors.transparent,
            title: const Text(
              'Generate lesson notes?',
              style: TextStyle(color: AppColors.primary),
            ),
            content: const Text(
              'Would you like me to generate structured lesson notes from this tutorial? '
              'Notes are stored separately from the raw transcript.',
              style: TextStyle(color: AppColors.darkGraphite),
            ),
            actions: <Widget>[
              TextButton(
                onPressed: () => Navigator.pop(context, false),
                style: TextButton.styleFrom(foregroundColor: AppColors.primary),
                child: const Text('Not now'),
              ),
              PrimaryActionButton(
                compact: true,
                onPressed: () => Navigator.pop(context, true),
                label: 'Generate',
              ),
            ],
          ),
        ) ??
        false;
    if (!confirmed) return;
    try {
      final response = await http.post(
        widget.config.apiUri('/lessons/$lessonId/notes/generate'),
        headers: _authHeaders,
        body: convert.jsonEncode(<String, dynamic>{'consent': true}),
      );
      if (!mounted) return;
      if (response.statusCode == 200) {
        await _load();
        if (mounted) {
          ScaffoldMessenger.of(context).showSnackBar(
            const SnackBar(content: Text('Notes are being prepared.')),
          );
        }
      } else {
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
          return;
        }
        ScaffoldMessenger.of(context)
            .showSnackBar(SnackBar(content: Text(exc.friendlyMessage)));
      }
    } catch (e) {
      if (mounted) {
        ScaffoldMessenger.of(context)
            .showSnackBar(SnackBar(content: Text(friendlyErrorMessage(e))));
      }
    }
  }

  Future<void> _createNote() async {
    final titleController = TextEditingController();
    final topicController = TextEditingController();
    bool generating = false;
    String? localError;
    final created = await showDialog<Map<String, dynamic>>(
      context: context,
      barrierColor: Colors.black.withValues(alpha: 0.55),
      builder: (context) => StatefulBuilder(builder: (context, setLocalState) {
        Future<void> generate() async {
          final title = titleController.text.trim();
          final topic = topicController.text.trim();
          if (title.isEmpty && topic.isEmpty) { setLocalState(() => localError = 'Enter a title or topic first.'); return; }
          setLocalState(() { generating = true; localError = null; });
          try {
            final response = await http.post(widget.config.apiUri('/notes/generate'), headers: _authHeaders,
              body: convert.jsonEncode(<String, dynamic>{'title': title.isEmpty ? topic : title, 'topic': topic.isEmpty ? title : topic}));
            if (response.statusCode == 200) {
              final note = convert.jsonDecode(response.body) as Map<String, dynamic>;
              if (context.mounted) Navigator.of(context).pop(note);
              return;
            }
            setLocalState(() { localError = 'Could not generate note (HTTP ${response.statusCode}).'; generating = false; });
          } catch (e) { setLocalState(() { localError = friendlyErrorMessage(e); generating = false; }); }
        }
        return GlassModal(light: true, child: Column(mainAxisSize: MainAxisSize.min, crossAxisAlignment: CrossAxisAlignment.start, children: <Widget>[
          const Text('New AI note', style: TextStyle(color: AppColors.primary, fontSize: 18, fontWeight: FontWeight.w600)),
          const SizedBox(height: 6),
          const Text('Enter a title/topic and generate full formatted notes with AI.', style: TextStyle(color: AppColors.muted, fontSize: 13, height: 1.4)),
          const SizedBox(height: 14),
          TextField(controller: titleController, autofocus: true, enabled: !generating, style: const TextStyle(color: AppColors.primary), decoration: const InputDecoration(hintText: 'Note title')),
          const SizedBox(height: 10),
          TextField(controller: topicController, minLines: 3, maxLines: 5, enabled: !generating, style: const TextStyle(color: AppColors.primary), decoration: const InputDecoration(hintText: 'What should the note cover? (topic/details)')),
          if (localError != null) ...[const SizedBox(height: 10), Text(localError!, style: const TextStyle(color: Color(0xFFC45A5A), fontSize: 12))],
          const SizedBox(height: 16),
          Row(children: <Widget>[
            Expanded(child: SecondaryActionButton(onPressed: generating ? () {} : () => Navigator.of(context).pop(), label: 'Cancel', compact: true, light: true)),
            const SizedBox(width: 10),
            Expanded(child: PrimaryActionButton(onPressed: generating ? () {} : () { generate(); }, label: generating ? 'Generating...' : 'Generate with AI', compact: true)),
          ]),
        ]));
      }),
    );
    titleController.dispose();
    topicController.dispose();
    if (created == null) return;
    final id = created['id']?.toString() ?? '';
    final title = created['title']?.toString() ?? 'Note';
    if (id.isEmpty) return;
    await _load();
    if (mounted) _openNote(id, title: title);
  }

  Future<void> _showNoteMenu(Map<String, dynamic> note) async {
    await showDialog<bool>(
          context: context,
          barrierColor: Colors.black.withValues(alpha: 0.55),
          builder: (context) => GlassModal(
            light: true,
            child: Column(
              mainAxisSize: MainAxisSize.min,
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                const Text(
                  'Note actions',
                  style: TextStyle(
                      color: AppColors.primary,
                      fontSize: 18,
                      fontWeight: FontWeight.w600),
                ),
                const SizedBox(height: 12),
                GlassContainer(
                  light: true,
                  radius: AppRadius.md,
                  padding: const EdgeInsets.all(12),
                  blurSigma: 12,
                  backgroundOpacity: 0.86,
                  borderOpacity: 0.9,
                  child: Column(
                    mainAxisSize: MainAxisSize.min,
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: <Widget>[
                      _MenuItem(
                        label: 'Open note',
                        icon: PwonyIconKind.notes,
                        onTap: () {
                          Navigator.of(context).pop(true);
                          _openNote(note['id']?.toString() ?? '',
                              title: _noteTitle(note));
                        },
                      ),
                      const Divider(color: AppColors.silver, height: 8),
                      _MenuItem(
                        label: 'Generate Quiz',
                        icon: PwonyIconKind.notes,
                        onTap: () {
                          Navigator.of(context).pop(true);
                          _generateQuizFromNote(note);
                        },
                      ),
                      const Divider(
                        color: AppColors.silver,
                        height: 8,
                      ),
                      _MenuItem(
                        label: 'Generate Flashcards',
                        icon: PwonyIconKind.flashcard,
                        onTap: () {
                          Navigator.of(context).pop(true);
                          _generateFlashcardsFromNote(note);
                        },
                      ),
                    ],
                  ),
                ),
              ],
            ),
          ),
        );
    // Menu items perform their action before popping the dialog.
  }

  Future<void> _generateQuizFromNote(Map<String, dynamic> note) async {
    final noteId = note['id'] as String?;
    if (noteId == null || noteId.isEmpty) return;
    // Get note title for reference and pre-populate topic
    final noteTitle = _noteTitle(note);
    // Get actual note content from the saved note (content_markdown field)
    final noteContent = note['content_markdown'] as String? ?? '';
    // Close the contextual menu; the _MenuItem handler already popped it.
    // Open the dedicated sheet with the note title/topic and bounded context.
    final String? seededDescription = noteContent.isEmpty
        ? null
        : (noteContent.length > 2000
            ? noteContent.substring(0, 2000)
            : noteContent);
    await showPremiumBottomSheet<void>(
      context: context,
      title: 'Test Yourself',
      builder: (_) => TestYourselfScreen(
        config: widget.config,
        storage: widget.storage,
        initialTopic: noteTitle,
        initialNoteContent: noteContent.isNotEmpty ? noteContent : null,
        initialDescription: seededDescription,
        initialLessonId: note['lesson_id'] as String?,
        initialSubject: note['subject'] as String?,
        initialNoteId: noteId,
      ),
    );
    // Show indication that quiz generation was triggered from note
    if (mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('Generating quiz from note: $noteTitle')),
      );
    }
  }

  Future<void> _generateFlashcardsFromNote(Map<String, dynamic> note) async {
    final noteId = note['id'] as String?;
    if (noteId == null || noteId.isEmpty) return;
    // Get note title for reference
    final noteTitle = _noteTitle(note);
    // Get note content for flashcard generation
    final noteContent = note['content_markdown'] as String? ?? '';
    // Close the contextual menu; the _MenuItem handler already popped it.
    // Open the dedicated sheet with the note context prefilled.
    final String? seededDescription = noteContent.isEmpty
        ? null
        : (noteContent.length > 2000
            ? noteContent.substring(0, 2000)
            : noteContent);
    await showPremiumBottomSheet<void>(
      context: context,
      title: 'Flashcards',
      builder: (_) => FlashcardsScreen(
        config: widget.config,
        storage: widget.storage,
        initialNoteTitle: noteTitle,
        initialNoteContent: noteContent.isNotEmpty ? noteContent : null,
        initialDescription: seededDescription,
        initialLessonId: note['lesson_id'] as String?,
        initialSubject: note['subject'] as String?,
      ),
    );
    // Show indication that flashcard generation was triggered from note
    if (mounted) {
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text('Generating flashcards from note: $noteTitle')),
      );
    }
  }

  void _showSessionModal(Map<String, dynamic> lesson) {
    final lessonId = lesson['id'] as String? ?? '';
    if (lessonId.isEmpty) return;
    final topic = _lessonTitle(lesson);
    final note = _noteForLesson(lessonId);
    final noteId = note?['id'] as String?;

    GlassModal.show<void>(
      context,
      light: true,
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Text(
            topic,
            maxLines: 2,
            overflow: TextOverflow.ellipsis,
            style: const TextStyle(
              color: AppColors.primary,
              fontSize: 16,
              fontWeight: FontWeight.w600,
            ),
          ),
          const SizedBox(height: 16),
          SizedBox(
            width: double.infinity,
            child: PrimaryActionButton(
              onPressed: () {
                Navigator.of(context).pop();
                if (noteId != null) {
                  _openNote(noteId, title: _noteTitle(note!));
                } else {
                  _generateNotes(lessonId);
                }
              },
              icon: PwonyIconKind.notes,
              label: note != null ? 'View notes' : 'Generate notes',
            ),
          ),
          const SizedBox(height: 10),
          SizedBox(
            width: double.infinity,
            child: SecondaryActionButton(
              onPressed: widget.onContinueLesson == null
                  ? null
                  : () async {
                      Navigator.of(context).pop();
                      await widget.storage.setLastLessonId(lessonId);
                      await widget.storage.markLessonOpened(lessonId);
                      if (mounted) setState(() {});
                      widget.onContinueLesson!(lessonId);
                    },
              icon: PwonyIconKind.resume,
              label: 'Continue Live Session',
              light: true,
            ),
          ),
        ],
      ),
    );
  }

  Future<void> _openNote(String noteId, {String? title}) async {
    if (noteId.isEmpty) return;
    await widget.storage.markNoteOpened(noteId);
    if (mounted) setState(() {});
    if (!mounted) return;
    Navigator.push(
      context,
      MaterialPageRoute<void>(
        builder: (context) => NoteDetailScreen(
          config: widget.config,
          storage: widget.storage,
          noteId: noteId,
          title: title,
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final lessons = _filteredLessons;
    final notes = _filteredNotes;
    final visibleLessons = _showAllSessions ? lessons : lessons.take(3).toList();
    final hasMoreSessions = lessons.length > 3;

    final content = _loading
        ? const Center(
            child: CircularProgressIndicator(strokeWidth: 2, color: AppColors.primary),
          )
        : RefreshIndicator(
            color: AppColors.primary,
            backgroundColor: AppColors.pureWhite,
            onRefresh: _load,
            child: ListView(
              padding: const EdgeInsets.fromLTRB(20, 10, 20, 24),
              children: <Widget>[
                Row(
                  children: <Widget>[
                    const Expanded(
                      child: Text(
                        'Your Notes',
                        style: TextStyle(
                          color: AppColors.primary,
                          fontSize: 19,
                          fontWeight: FontWeight.w600,
                          letterSpacing: -0.3,
                        ),
                      ),
                    ),
                    IconButton.filledTonal(
                      tooltip: 'New note',
                      onPressed: _createNote,
                      icon: const Icon(Icons.add, size: 20),
                    ),
                    const SizedBox(width: 6),
                    ProfileMenuButton(
                      config: widget.config,
                      storage: widget.storage,
                      size: 36,
                      light: true,
                    ),
                  ],
                ),
                const SizedBox(height: 12),
                GlassContainer(
                  light: true,
                  radius: 14,
                  padding: const EdgeInsets.symmetric(horizontal: 12),
                  blurSigma: 12,
                  backgroundOpacity: 0.82,
                  borderOpacity: 0.9,
                  child: TextField(
                    controller: _searchController,
                    style: const TextStyle(color: AppColors.primary),
                    decoration: const InputDecoration(
                      hintText: 'Search notes and sessions',
                      hintStyle: TextStyle(color: AppColors.mediumGraphite),
                      prefixIcon: Padding(
                        padding: EdgeInsets.only(left: 4, right: 4),
                        child: PwonyIcon(PwonyIconKind.search,
                            size: 18, color: AppColors.mediumGraphite),
                      ),
                      prefixIconConstraints:
                          BoxConstraints(minWidth: 34, minHeight: 40),
                      border: InputBorder.none,
                      enabledBorder: InputBorder.none,
                      focusedBorder: InputBorder.none,
                      filled: false,
                      isDense: true,
                      contentPadding: EdgeInsets.symmetric(vertical: 12),
                    ),
                  ),
                ),
                const SizedBox(height: 22),
                _sectionHeading('Recent sessions'),
                const SizedBox(height: 10),
                if (lessons.isEmpty)
                  _emptyText('No recent sessions.')
                else
                  Column(
                    children: <Widget>[
                      for (final lesson in visibleLessons) ...<Widget>[
                        _SessionLikeCard(
                          title: _lessonTitle(lesson),
                          subtitle: () {
                            final displayTime = _lessonDisplayTime(lesson);
                            final ts = displayTime != null ? relativeTime(displayTime) : '—';
                            final desc = ts == '—' ? 'Not opened yet' : 'Last opened $ts';
                            return desc;
                          }(),
                          progress: (lesson['progress'] as num?)?.toDouble().clamp(0.0, 1.0) ?? 0.0,
                          progressColor: AppColors.primary,
                          onTap: () => _showSessionModal(lesson),
                          menuBuilder: (context, onSelected) => _buildCardMenu(context, onSelected),
                          onMenuSelected: (action) {
                            switch (action) {
                              case _CardMenuAction.rename:
                                _renameLesson(lesson);
                                break;
                              case _CardMenuAction.delete:
                                _deleteLesson(lesson);
                                break;
                              case _CardMenuAction.share:
                                _showComingSoonShare();
                                break;
                            }
                          },
                        ),
                        const SizedBox(height: 10),
                      ],
                      if (hasMoreSessions)
                        Align(
                          alignment: Alignment.centerRight,
                          child: TextButton(
                            onPressed: () => setState(() => _showAllSessions = !_showAllSessions),
                            style: TextButton.styleFrom(
                              foregroundColor: AppColors.primary,
                              padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 2),
                              minimumSize: Size.zero,
                              tapTargetSize: MaterialTapTargetSize.shrinkWrap,
                            ),
                            child: Text(
                              _showAllSessions ? 'Show less' : 'View all',
                              style: const TextStyle(
                                color: AppColors.primary,
                                fontSize: 13,
                                fontWeight: FontWeight.w600,
                                decoration: TextDecoration.underline,
                                decorationColor: AppColors.primary,
                              ),
                            ),
                          ),
                        ),
                    ],
                  ),
                const SizedBox(height: 24),
                _sectionHeading('Saved notes'),
                const SizedBox(height: 10),
                if (notes.isEmpty)
                  _emptyText('No saved notes yet.')
                else
                  Column(
                    children: <Widget>[
                      for (final note in notes) ...<Widget>[
                        () {
                          final title = _noteTitle(note);
                          final displayTime = _noteDisplayTime(note);
                          final ts = displayTime != null ? relativeTime(displayTime) : '—';
                          final status = (note['status'] as String? ?? '').toLowerCase();
                          final generating = status == 'pending' || status == 'generating' || status == 'processing';
                          final progress = generating
                              ? ((note['progress'] as num?)?.toDouble().clamp(0.0, 1.0) ?? 0.35)
                              : (status == 'ready' ? 1.0 : 0.0);
                          final subtitle = generating
                              ? 'Generating notes…'
                              : (ts == '—' ? 'Not opened yet' : 'Last opened $ts');
                          final id = note['id'] as String? ?? '';
                          return Padding(
                            padding: const EdgeInsets.only(bottom: 10),
                            child: _SessionLikeCard(
                              title: title,
                              subtitle: subtitle,
                              progress: progress,
                              progressColor: generating ? const Color(0xFFE53935) : AppColors.primary,
                              showProgress: generating || progress > 0,
                              onTap: () => _openNote(id, title: title),
                              onLongPress: () => _showNoteMenu(note),
                              menuBuilder: (context, onSelected) => _buildCardMenu(context, onSelected),
                              onMenuSelected: (action) {
                                switch (action) {
                                  case _CardMenuAction.rename:
                                    _renameNote(note);
                                    break;
                                  case _CardMenuAction.delete:
                                    _deleteNote(note);
                                    break;
                                  case _CardMenuAction.share:
                                    _showComingSoonShare();
                                    break;
                                }
                              },
                            ),
                          );
                        }(),
                      ],
                    ],
                  ),
              ],
            ),
          );

    return Container(
      decoration: const BoxDecoration(
        gradient: LinearGradient(
          begin: Alignment.topLeft,
          end: Alignment.bottomRight,
          colors: <Color>[
            Color(0xFFF8F4F4),
            Color(0xFFF3ECEC),
            Color(0xFFF9F6F6),
          ],
        ),
      ),
      child: SafeArea(bottom: false, child: content),
    );
  }

  Widget _cardGrid({
    required int itemCount,
    required Widget Function(BuildContext, int) itemBuilder,
  }) {
    return GridView.builder(
      shrinkWrap: true,
      physics: const NeverScrollableScrollPhysics(),
      gridDelegate: const SliverGridDelegateWithFixedCrossAxisCount(
        crossAxisCount: 2,
        mainAxisSpacing: 12,
        crossAxisSpacing: 12,
        childAspectRatio: 0.78,
      ),
      itemCount: itemCount,
      itemBuilder: itemBuilder,
    );
  }

  Widget _sectionHeading(String text) => Text(
        text,
        style: const TextStyle(
          color: AppColors.mediumGraphite,
          fontSize: 13,
          fontWeight: FontWeight.w600,
          letterSpacing: 0.2,
        ),
      );

  Widget _emptyText(String text) => Padding(
        padding: const EdgeInsets.symmetric(vertical: 8),
        child: Text(text,
            style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 14)),
      );

  DateTime? _parseDate(dynamic value) {
    if (value is String && value.isNotEmpty) return DateTime.tryParse(value);
    return null;
  }
}

Widget _buildCardMenu(BuildContext context, void Function(_CardMenuAction) onSelected) {
  return PopupMenuButton<_CardMenuAction>(
    tooltip: 'More',
    padding: EdgeInsets.zero,
    icon: const Icon(Icons.more_horiz, size: 20, color: AppColors.mediumGraphite),
    onSelected: onSelected,
    itemBuilder: (context) => const <PopupMenuEntry<_CardMenuAction>>[
      PopupMenuItem<_CardMenuAction>(value: _CardMenuAction.rename, child: Text('Rename')),
      PopupMenuItem<_CardMenuAction>(value: _CardMenuAction.share, child: Text('Share')),
      PopupMenuItem<_CardMenuAction>(value: _CardMenuAction.delete, child: Text('Delete')),
    ],
  );
}

class _SessionLikeCard extends StatefulWidget {
  const _SessionLikeCard({
    required this.title,
    required this.subtitle,
    required this.onTap,
    required this.onMenuSelected,
    this.menuBuilder,
    this.onLongPress,
    this.progress = 0,
    this.progressColor = AppColors.primary,
    this.showProgress = false,
  });

  final String title;
  final String subtitle;
  final VoidCallback? onTap;
  final VoidCallback? onLongPress;
  final ValueChanged<_CardMenuAction> onMenuSelected;
  final Widget Function(BuildContext, void Function(_CardMenuAction))? menuBuilder;
  final double progress;
  final Color progressColor;
  final bool showProgress;

  @override
  State<_SessionLikeCard> createState() => _SessionLikeCardState();
}

class _SessionLikeCardState extends State<_SessionLikeCard> {
  bool _pressed = false;
  void _setPressed(bool value) {
    if (_pressed != value && mounted) setState(() => _pressed = value);
  }

  @override
  Widget build(BuildContext context) {
    final progress = widget.progress.clamp(0.0, 1.0);
    final showBar = widget.showProgress || progress > 0;
    return AnimatedScale(
      scale: _pressed ? 0.985 : 1.0,
      duration: const Duration(milliseconds: 160),
      curve: Curves.easeOutCubic,
      child: Listener(
        onPointerDown: (_) => _setPressed(true),
        onPointerUp: (_) => _setPressed(false),
        onPointerCancel: (_) => _setPressed(false),
        child: Material(
          color: Colors.transparent,
          child: InkWell(
            onTap: widget.onTap,
            onLongPress: widget.onLongPress,
            borderRadius: BorderRadius.circular(18),
            child: Container(
              padding: const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
              decoration: BoxDecoration(
                color: AppColors.pureWhite.withValues(alpha: 0.66),
                borderRadius: BorderRadius.circular(18),
                border: Border.all(color: AppColors.pureWhite.withValues(alpha: 0.9)),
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
                      child: PwonyIcon(
                        PwonyIconKind.startLearning,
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
                          widget.subtitle,
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(
                            color: AppColors.mediumGraphite,
                            fontSize: 11.5,
                            height: 1.3,
                          ),
                        ),
                        if (showBar) ...<Widget>[
                          const SizedBox(height: 7),
                          ClipRRect(
                            borderRadius: BorderRadius.circular(99),
                            child: LinearProgressIndicator(
                              value: progress <= 0 ? null : progress,
                              minHeight: 3,
                              backgroundColor: AppColors.silver,
                              color: widget.progressColor,
                            ),
                          ),
                        ],
                      ],
                    ),
                  ),
                  if (widget.menuBuilder != null)
                    widget.menuBuilder!(context, widget.onMenuSelected),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}

class _ImageCard extends StatelessWidget {
  const _ImageCard({
    required this.imageUrl,
    required this.title,
    required this.timestamp,
    required this.onTap,
    this.onLongPress,
    required this.onMenuSelected,
  });

  final String imageUrl;
  final String title;
  final String timestamp;
  final VoidCallback? onTap;
  final VoidCallback? onLongPress;
  final ValueChanged<_CardMenuAction> onMenuSelected;

  @override
  Widget build(BuildContext context) {
    return ClipRRect(
      borderRadius: BorderRadius.circular(20),
      child: Material(
        color: AppColors.surface,
        child: InkWell(
          onTap: onTap,
          onLongPress: onLongPress,
          child: Stack(
            fit: StackFit.expand,
            children: <Widget>[
              Image.network(
                imageUrl,
                fit: BoxFit.cover,
                errorBuilder: (context, error, stackTrace) => Container(
                  color: AppColors.surfaceHigh,
                  alignment: Alignment.center,
                  child: const PwonyIcon(
                    PwonyIconKind.notes,
                    size: 28,
                    color: AppColors.muted,
                  ),
                ),
                loadingBuilder: (context, child, loadingProgress) {
                  if (loadingProgress == null) return child;
                  return Container(
                    color: AppColors.surfaceHigh,
                    alignment: Alignment.center,
                    child: const SizedBox(
                      width: 20,
                      height: 20,
                      child: CircularProgressIndicator(strokeWidth: 2),
                    ),
                  );
                },
              ),
              const Positioned(
                left: 0,
                right: 0,
                bottom: 0,
                height: 96,
                child: ColoredBox(color: Color(0x99000000)),
              ),
              Positioned(
                top: 6,
                right: 6,
                child: Material(
                  color: Colors.black.withValues(alpha: 0.25),
                  shape: const CircleBorder(),
                  child: GestureDetector(
                    behavior: HitTestBehavior.opaque,
                    onTap: () async {
                      final value = await showTranslucentMenuAnchored<_CardMenuAction>(
                        context: context,
                        items: const [
                          TranslucentMenuItem(label: 'Rename', icon: Icons.edit_outlined, value: _CardMenuAction.rename),
                          TranslucentMenuItem(label: 'Share', icon: Icons.share_outlined, value: _CardMenuAction.share),
                          // delete in red text + last item
                          TranslucentMenuItem(label: 'Delete', icon: Icons.delete_outline, value: _CardMenuAction.delete, destructive: true),
                        ],
                      );
                      if (value != null) onMenuSelected(value);
                    },
                    child: const Padding(
                      padding: EdgeInsets.all(8),
                      child: PwonyIcon(PwonyIconKind.moreOptions, size: 18, color: AppColors.white),
                    ),
                  ),
                ),
              ),
              Align(
                alignment: Alignment.bottomCenter,
                child: Padding(
                  padding: const EdgeInsets.fromLTRB(12, 10, 10, 10),
                  child: Row(
                    crossAxisAlignment: CrossAxisAlignment.end,
                    children: <Widget>[
                      Expanded(
                        child: Column(
                          mainAxisSize: MainAxisSize.min,
                          crossAxisAlignment: CrossAxisAlignment.start,
                          children: <Widget>[
                            Text(
                              title,
                              maxLines: 2,
                              overflow: TextOverflow.ellipsis,
                              style: const TextStyle(
                                color: AppColors.white,
                                fontSize: 14,
                                fontWeight: FontWeight.w600,
                                height: 1.2,
                              ),
                            ),
                            const SizedBox(height: 4),
                            Text(
                              timestamp,
                              maxLines: 1,
                              overflow: TextOverflow.ellipsis,
                              style: TextStyle(
                                color: AppColors.white.withValues(alpha: 0.85),
                                fontSize: 11,
                              ),
                            ),
                          ],
                        ),
                      ),
                      const SizedBox(width: 6),
                      const Padding(
                        padding: EdgeInsets.only(bottom: 2),
                        child: PwonyIcon(
                          PwonyIconKind.chevronRight,
                          size: 16,
                          color: AppColors.white,
                        ),
                      ),
                    ],
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

/// Detail view for one structured note.
class NoteDetailScreen extends StatefulWidget {
  const NoteDetailScreen({
    super.key,
    required this.config,
    required this.storage,
    required this.noteId,
    this.title,
  });

  final AppConfig config;
  final AppStorage storage;
  final String noteId;
  final String? title;

  @override
  State<NoteDetailScreen> createState() => _NoteDetailScreenState();
}

class _NoteDetailScreenState extends State<NoteDetailScreen> {
  Map<String, dynamic>? _note;
  List<Map<String, dynamic>> _decks = const <Map<String, dynamic>>[];
  List<Map<String, dynamic>> _attempts = const <Map<String, dynamic>>[];
  bool _loading = true;
  String? _error;
  bool _editing = false;
  bool _saving = false;
  String? _saveError;
  late final TextEditingController _titleController = TextEditingController();
  late final TextEditingController _contentController = TextEditingController();

  Map<String, String> get _authHeaders {
    final token = widget.storage.token;
    return <String, String>{
      'Content-Type': 'application/json',
      if (token != null && token.isNotEmpty) 'Authorization': 'Bearer $token',
    };
  }

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _titleController.dispose();
    _contentController.dispose();
    super.dispose();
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

  Future<void> _load() async {
    try {
      final token = widget.storage.token;
      if (token == null) {
        await _handleAuthFailure();
        if (mounted) {
          setState(() {
            _loading = false;
            _error = 'Unable to load note.';
          });
        }
        return;
      }
      final responses = await Future.wait(<Future<http.Response>>[
        http.get(widget.config.apiUri('/notes/${widget.noteId}'), headers: _authHeaders),
        http.get(widget.config.apiUri('/notes/${widget.noteId}/flashcards'), headers: _authHeaders),
        http.get(widget.config.apiUri('/notes/${widget.noteId}/quiz-attempts'), headers: _authHeaders),
      ]);
      if (!mounted) return;
      final noteResponse = responses[0];
      if (noteResponse.statusCode == 200) {
        final note = convert.jsonDecode(noteResponse.body) as Map<String, dynamic>;
        _titleController.text = note['title']?.toString() ?? '';
        _contentController.text = note['content_markdown']?.toString() ?? '';
        setState(() {
          _note = note;
          _decks = _parseItems(responses[1]);
          _attempts = _parseItems(responses[2]);
          _loading = false;
        });
      } else if (noteResponse.statusCode == 401 || noteResponse.statusCode == 403) {
        await _handleAuthFailure();
        if (mounted) {
          setState(() {
            _loading = false;
            _error = 'Unable to load note from the server. Please try again later.';
          });
        }
      } else {
        setState(() {
          _loading = false;
          _error = 'Unable to load note.';
        });
      }
    } catch (e) {
      if (mounted) {
        setState(() {
          _loading = false;
          _error = friendlyErrorMessage(e);
        });
      }
    }
  }

  List<Map<String, dynamic>> _parseItems(http.Response response) {
    if (response.statusCode != 200) return const <Map<String, dynamic>>[];
    try {
      final body = convert.jsonDecode(response.body) as Map<String, dynamic>;
      return (body['items'] as List? ?? const <dynamic>[])
          .whereType<Map>()
          .map((item) => Map<String, dynamic>.from(item))
          .toList(growable: false);
    } catch (_) {
      return const <Map<String, dynamic>>[];
    }
  }

  Future<void> _save() async {
    final title = _titleController.text.trim();
    if (title.isEmpty) {
      setState(() => _saveError = 'The note title cannot be empty.');
      return;
    }
    setState(() {
      _saving = true;
      _saveError = null;
    });
    try {
      final response = await http.patch(
        widget.config.apiUri('/notes/${widget.noteId}'),
        headers: _authHeaders,
        body: convert.jsonEncode(<String, dynamic>{
          'title': title,
          'content_markdown': _contentController.text,
        }),
      );
      if (!mounted) return;
      if (response.statusCode == 200) {
        setState(() {
          _note = convert.jsonDecode(response.body) as Map<String, dynamic>;
          _editing = false;
          _saving = false;
        });
      } else {
        setState(() {
          _saveError = 'Could not save the note (HTTP ${response.statusCode}).';
          _saving = false;
        });
      }
    } catch (error) {
      if (mounted) {
        setState(() {
          _saveError = friendlyErrorMessage(error);
          _saving = false;
        });
      }
    }
  }

  void _openDeck(Map<String, dynamic> deck) {
    final id = deck['id']?.toString() ?? '';
    if (id.isEmpty) return;
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => FlashcardStudyScreen(
          config: widget.config,
          storage: widget.storage,
          flashcardSetId: id,
          topic: deck['topic']?.toString() ?? '',
          subject: deck['subject']?.toString(),
        ),
      ),
    );
  }

  void _openAttempt(Map<String, dynamic> attempt) {
    final id = attempt['id']?.toString() ?? '';
    if (id.isEmpty) return;
    Navigator.of(context).push(
      MaterialPageRoute<void>(
        builder: (_) => QuizAttemptReviewScreen(
          config: widget.config,
          storage: widget.storage,
          noteId: widget.noteId,
          attemptId: id,
        ),
      ),
    );
  }

  @override
  Widget build(BuildContext context) {
    final title = _note?['title'] as String? ?? widget.title ?? 'Lesson Notes';
    const accent = Color(0xFFD64545);
    return Scaffold(
      backgroundColor: const Color(0xFFF7F4F4),
      appBar: AppBar(
        backgroundColor: Colors.white.withValues(alpha: 0.88),
        surfaceTintColor: Colors.transparent,
        elevation: 0,
        scrolledUnderElevation: 0,
        foregroundColor: const Color(0xFF1F1A1A),
        title: Text(title, maxLines: 1, overflow: TextOverflow.ellipsis, style: const TextStyle(color: Color(0xFF1F1A1A), fontWeight: FontWeight.w700)),
        actions: _editing
            ? <Widget>[
                TextButton(
                  onPressed: _saving
                      ? null
                      : () => setState(() {
                            _editing = false;
                            _saveError = null;
                          }),
                  child: const Text('Cancel', style: TextStyle(color: accent)),
                ),
                TextButton(
                  onPressed: _saving ? null : _save,
                  child: _saving
                      ? const SizedBox(
                          width: 16,
                          height: 16,
                          child: CircularProgressIndicator(strokeWidth: 2, color: accent),
                        )
                      : const Text('Save', style: TextStyle(color: accent, fontWeight: FontWeight.w700)),
                ),
              ]
            : <Widget>[
                IconButton(
                  tooltip: 'Edit note',
                  onPressed: () => setState(() => _editing = true),
                  icon: const Icon(Icons.edit_outlined, color: accent),
                ),
              ],
      ),
      body: _loading
          ? const Center(child: CircularProgressIndicator(strokeWidth: 2))
          : _error != null
              ? Center(
                  child: Padding(
                    padding: const EdgeInsets.all(24),
                    child: Text(_error!, style: const TextStyle(color: AppColors.muted)),
                  ),
                )
              : _buildContent(context),
    );
  }

  Widget _buildContent(BuildContext context) {
    final note = _note!;
    final status = note['status'] as String? ?? '';
    if (!_editing && status != 'ready' && status.isNotEmpty) {
      return Center(
        child: Padding(
          padding: const EdgeInsets.all(24),
          child: Text(
            'Notes are ${noteStatusLabel(status).toLowerCase()}.',
            style: const TextStyle(color: AppColors.muted),
          ),
        ),
      );
    }
    final sections = (note['sections'] as List?)?.cast<dynamic>() ?? const <dynamic>[];
    final markdown = note['content_markdown'] as String? ?? '';
    final hasSectionPages = !_editing && sections.isNotEmpty;
    if (hasSectionPages) {
      return Padding(
        padding: const EdgeInsets.fromLTRB(16, 0, 16, 8),
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: <Widget>[
            Expanded(child: _reader(sections, markdown)),
          ],
        ),
      );
    }
    return SingleChildScrollView(
      padding: const EdgeInsets.fromLTRB(16, 8, 16, 32),
      child: SizedBox(
        width: double.infinity,
        child: Column(
          crossAxisAlignment: CrossAxisAlignment.stretch,
          children: <Widget>[
            _metaRow(note),
            const SizedBox(height: 12),
            if (_editing) _editor() else _reader(sections, markdown),
            if (_saveError != null) ...<Widget>[
              const SizedBox(height: 8),
              Text(_saveError!, style: const TextStyle(color: Color(0xFFFF8A8A), fontSize: 12)),
            ],
            if (_decks.isNotEmpty) ...<Widget>[
              const SizedBox(height: 24),
              _sectionLabel('Flashcards'),
              for (final deck in _decks) _deckTile(deck),
            ],
            if (_attempts.isNotEmpty) ...<Widget>[
              const SizedBox(height: 20),
              _sectionLabel('Tests'),
              for (final attempt in _attempts) _attemptTile(attempt),
            ],
          ],
        ),
      ),
    );
  }

  Widget _metaRow(Map<String, dynamic> note) {
    final parts = <String>[
      if ((note['subject']?.toString() ?? '').isNotEmpty) note['subject'].toString(),
      if ((note['status']?.toString() ?? '').isNotEmpty) note['status'].toString(),
    ];
    if (parts.isEmpty) return const SizedBox.shrink();
    return Text(
      parts.join(' · '),
      style: const TextStyle(color: AppColors.muted, fontSize: 11.5),
    );
  }

  Widget _reader(List<dynamic> sections, String markdown) {
    return SizedBox(
      width: double.infinity,
      child: sections.isNotEmpty
          ? _SectionsView(sections: sections)
          : SelectableText(
              markdown.isEmpty ? 'No note content available.' : markdown,
              style: const TextStyle(color: AppColors.white, fontSize: 16, height: 1.75),
            ),
    );
  }

  Widget _editor() {
    return Column(
      crossAxisAlignment: CrossAxisAlignment.stretch,
      children: <Widget>[
        TextField(
          controller: _titleController,
          enabled: !_saving,
          style: const TextStyle(color: Color(0xFF1F1A1A), fontSize: 20, fontWeight: FontWeight.w600),
          decoration: const InputDecoration(
            labelText: 'Title',
            labelStyle: TextStyle(color: Color(0xFF8A7F7F)),
            border: InputBorder.none,
            enabledBorder: InputBorder.none,
            focusedBorder: InputBorder.none,
            contentPadding: EdgeInsets.zero,
          ),
        ),
        const SizedBox(height: 8),
        const Divider(color: Color(0x1AD64545), height: 1),
        const SizedBox(height: 12),
        TextField(
          controller: _contentController,
          enabled: !_saving,
          minLines: 16,
          maxLines: null,
          keyboardType: TextInputType.multiline,
          style: const TextStyle(color: Color(0xFF1F1A1A), fontSize: 16, height: 1.75),
          decoration: const InputDecoration(
            hintText: 'Write your note...',
            border: InputBorder.none,
            enabledBorder: InputBorder.none,
            focusedBorder: InputBorder.none,
            contentPadding: EdgeInsets.zero,
          ),
        ),
      ],
    );
  }

  Widget _sectionLabel(String label) => Padding(
        padding: const EdgeInsets.only(bottom: 6),
        child: Text(
          label.toUpperCase(),
          style: const TextStyle(
            color: AppColors.muted,
            fontSize: 10.5,
            fontWeight: FontWeight.w700,
            letterSpacing: 1.1,
          ),
        ),
      );

  Widget _deckTile(Map<String, dynamic> deck) {
    final count = (deck['flashcard_count'] as num?)?.toInt() ?? 0;
    return Container(
      margin: const EdgeInsets.only(bottom: 8),
      padding: const EdgeInsets.fromLTRB(14, 8, 6, 8),
      decoration: BoxDecoration(
        color: AppColors.surface.withValues(alpha: 0.45),
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: AppColors.border.withValues(alpha: 0.35)),
      ),
      child: Row(
        children: <Widget>[
          const Icon(Icons.style_outlined, size: 18, color: AppColors.muted),
          const SizedBox(width: 10),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Text(deck['topic']?.toString() ?? 'Flashcards',
                    maxLines: 1, overflow: TextOverflow.ellipsis,
                    style: const TextStyle(color: AppColors.white, fontSize: 13.5)),
                Text('$count cards · ${deck['status'] ?? 'ready'}',
                    style: const TextStyle(color: AppColors.muted, fontSize: 11)),
              ],
            ),
          ),
          TextButton(onPressed: () => _openDeck(deck), child: const Text('Open')),
        ],
      ),
    );
  }

  Widget _attemptTile(Map<String, dynamic> attempt) {
    final submitted = attempt['status']?.toString() == 'submitted';
    final score = (attempt['percentage'] as num?)?.toInt() ?? 0;
    final total = (attempt['total_questions'] as num?)?.toInt() ?? 0;
    return Container(
      margin: const EdgeInsets.only(bottom: 8),
      padding: const EdgeInsets.fromLTRB(14, 8, 6, 8),
      decoration: BoxDecoration(
        color: AppColors.surface.withValues(alpha: 0.45),
        borderRadius: BorderRadius.circular(14),
        border: Border.all(color: AppColors.border.withValues(alpha: 0.35)),
      ),
      child: Row(
        children: <Widget>[
          const Icon(Icons.fact_check_outlined, size: 18, color: AppColors.muted),
          const SizedBox(width: 10),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Text(attempt['topic']?.toString() ?? 'Test',
                    maxLines: 1, overflow: TextOverflow.ellipsis,
                    style: const TextStyle(color: AppColors.white, fontSize: 13.5)),
                Text(
                  submitted ? '$score% · $total questions' : 'Not submitted · $total questions',
                  style: const TextStyle(color: AppColors.muted, fontSize: 11),
                ),
              ],
            ),
          ),
          TextButton(onPressed: () => _openAttempt(attempt), child: const Text('Open')),
        ],
      ),
    );
  }
}

/// Full-page note reader with realistic page-turn swipe effect.
class _SectionsView extends StatelessWidget {
  const _SectionsView({required this.sections});
  final List<dynamic> sections;

  List<Map<String, dynamic>> get _sections => sections
      .whereType<Map<Object?, Object?>>()
      .map((raw) => Map<String, dynamic>.from(raw))
      .toList(growable: false);

  @override
  Widget build(BuildContext context) {
    final items = _sections;
    if (items.isEmpty) {
      return const Text('No note content available.', style: TextStyle(color: AppColors.muted));
    }
    const accent = Color(0xFFD64545);
    return SizedBox.expand(
      child: PageTurnView.builder(
        itemCount: items.length,
        style: const PageTurnStyle(backgroundColor: Color(0xFFF7F4F4)),
        itemBuilder: (context, i) {
          final section = items[i];
          final heading = section['heading'] as String?;
          final body = section['body'] as String? ?? '';
          final latex = section['latex'] as String?;
          final diagramSvg = section['diagram_svg'] as String?;
          return Container(
            color: const Color(0xFFF7F4F4),
            child: SingleChildScrollView(
              padding: const EdgeInsets.fromLTRB(8, 10, 8, 28),
              child: Column(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Container(
                    height: 4,
                    width: 56,
                    margin: const EdgeInsets.only(bottom: 14),
                    decoration: BoxDecoration(color: accent, borderRadius: BorderRadius.circular(99)),
                  ),
                  if (heading != null && heading.trim().isNotEmpty) ...[
                    Text(
                      heading,
                      style: const TextStyle(
                        color: Color(0xFF1F1A1A),
                        fontSize: 30,
                        fontWeight: FontWeight.w800,
                        height: 1.2,
                      ),
                    ),
                    const SizedBox(height: 14),
                  ],
                  if (body.trim().isNotEmpty) _BodyText(body, dark: true),
                  if (diagramSvg != null && diagramSvg.trim().isNotEmpty) ...[
                    const SizedBox(height: 14),
                    _DiagramBlock(svg: diagramSvg),
                  ],
                  if (latex != null && latex.trim().isNotEmpty) ...[
                    const SizedBox(height: 14),
                    Container(
                      width: double.infinity,
                      padding: const EdgeInsets.all(14),
                      decoration: BoxDecoration(
                        color: Colors.white.withValues(alpha: 0.72),
                        borderRadius: BorderRadius.circular(14),
                        border: Border.all(color: const Color(0x1AD64545)),
                      ),
                      child: SingleChildScrollView(
                        scrollDirection: Axis.horizontal,
                        child: Math.tex(
                          latex,
                          mathStyle: MathStyle.display,
                          textStyle: const TextStyle(color: Color(0xFF1F1A1A), fontSize: 18),
                          onErrorFallback: (_) => SelectableText(
                            latex,
                            style: const TextStyle(color: Color(0xFF1F1A1A), fontSize: 15, fontFamily: 'monospace'),
                          ),
                        ),
                      ),
                    ),
                  ],
                ],
              ),
            ),
          );
        },
      ),
    );
  }
}

class _MenuItem extends StatelessWidget {
  const _MenuItem({
    required this.label,
    required this.icon,
    required this.onTap,
  });

  final String label;
  final PwonyIconKind icon;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return Material(
      type: MaterialType.transparency,
      child: InkWell(
        onTap: onTap,
        borderRadius: BorderRadius.circular(10),
        child: Padding(
          padding: const EdgeInsets.symmetric(horizontal: 4, vertical: 10),
          child: Row(
            children: <Widget>[
              PwonyIcon(icon, size: 18, color: AppColors.primary),
              const SizedBox(width: 12),
              Expanded(
                child: Text(
                  label,
                  style: const TextStyle(
                    color: AppColors.darkGraphite,
                    fontSize: 15,
                    fontWeight: FontWeight.w500,
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}

class _BodyText extends StatelessWidget {
  const _BodyText(this.text, {this.dark = false});
  final String text;
  final bool dark;

  Color get _text => dark ? const Color(0xFF1F1A1A) : AppColors.white;
  Color get _muted => dark ? const Color(0xFF5A5555) : AppColors.muted;
  Color get _accent => const Color(0xFFD64545);

  List<InlineSpan> _inlineSpans(String input, {TextStyle? base}) {
    final style = base ?? TextStyle(color: _text, fontSize: 16, height: 1.75);
    final spans = <InlineSpan>[];
    final re = RegExp(r'(\*\*(.+?)\*\*|==(.*?)==|`(.+?)`|\$(.+?)\$)');
    int start = 0;
    for (final m in re.allMatches(input)) {
      if (m.start > start) spans.add(TextSpan(text: input.substring(start, m.start), style: style));
      final bold = m.group(2);
      final hl = m.group(3);
      final code = m.group(4);
      final math = m.group(5);
      if (bold != null) {
        spans.add(TextSpan(text: bold, style: style.copyWith(fontWeight: FontWeight.w700)));
      } else if (hl != null) {
        spans.add(TextSpan(text: hl, style: style.copyWith(backgroundColor: _accent.withValues(alpha: 0.14), color: _text, fontWeight: FontWeight.w600)));
      } else if (code != null) {
        spans.add(TextSpan(text: code, style: style.copyWith(fontFamily: 'monospace', backgroundColor: _text.withValues(alpha: 0.06))));
      } else if (math != null) {
        spans.add(WidgetSpan(alignment: PlaceholderAlignment.middle, child: Padding(padding: const EdgeInsets.symmetric(horizontal: 2), child: Math.tex(math, mathStyle: MathStyle.text, textStyle: style.copyWith(fontSize: (style.fontSize ?? 16) * 0.95), onErrorFallback: (_) => Text(math, style: style.copyWith(fontFamily: 'monospace'))))));
      }
      start = m.end;
    }
    if (start < input.length) spans.add(TextSpan(text: input.substring(start), style: style));
    if (spans.isEmpty) spans.add(TextSpan(text: input, style: style));
    return spans;
  }

  Widget _richParagraph(String text, {TextStyle? base}) {
    return Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: SelectableText.rich(TextSpan(children: _inlineSpans(text, base: base))),
    );
  }

  @override
  Widget build(BuildContext context) {
    final lines = text.replaceAll('\r\n', '\n').split('\n');
    final out = <Widget>[];
    int i = 0;
    while (i < lines.length) {
      final trimmed = lines[i].trim();
      if (trimmed.isEmpty) { i++; continue; }

      if (trimmed.startsWith('|') && i + 1 < lines.length && lines[i + 1].trim().contains('---')) {
        final tableLines = <String>[];
        while (i < lines.length && lines[i].trim().startsWith('|')) { tableLines.add(lines[i].trim()); i++; }
        out.add(_MarkdownTable(tableLines, dark: dark));
        out.add(const SizedBox(height: 10));
        continue;
      }

      if (trimmed.startsWith(r'$$')) {
        final buf = StringBuffer();
        var first = trimmed.substring(2);
        if (first.trim().endsWith(r'$$') && first.trim().length > 2) {
          buf.write(first.trim().substring(0, first.trim().length - 2));
          i++;
        } else {
          if (first.trim().isNotEmpty) buf.writeln(first);
          i++;
          while (i < lines.length) {
            final l = lines[i].trimRight();
            final t = l.trim();
            if (t.endsWith(r'$$')) { buf.write(t.substring(0, t.length - 2)); i++; break; }
            buf.writeln(l);
            i++;
          }
        }
        final expr = buf.toString().trim();
        if (expr.isNotEmpty) {
          out.add(Container(width: double.infinity, padding: const EdgeInsets.all(14), margin: const EdgeInsets.only(bottom: 10),
            decoration: BoxDecoration(color: dark ? Colors.white.withValues(alpha: 0.72) : Colors.white.withValues(alpha: 0.04), borderRadius: BorderRadius.circular(14), border: Border.all(color: dark ? const Color(0x1AD64545) : Colors.white10)),
            child: SingleChildScrollView(scrollDirection: Axis.horizontal,
              child: Math.tex(expr, mathStyle: MathStyle.display, textStyle: TextStyle(color: _text, fontSize: 18),
                onErrorFallback: (_) => SelectableText(expr, style: TextStyle(color: _text, fontSize: 15, fontFamily: 'monospace'))))));
        }
        continue;
      }

      final imgMatch = RegExp(r'^!\[(.*?)\]\((.+?)\)\s*$').firstMatch(trimmed);
      if (imgMatch != null) {
        final alt = imgMatch.group(1) ?? '';
        final url = imgMatch.group(2) ?? '';
        out.add(Padding(
          padding: const EdgeInsets.only(bottom: 12),
          child: ClipRRect(
            borderRadius: BorderRadius.circular(16),
            child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
              Image.network(url, fit: BoxFit.cover, width: double.infinity,
                loadingBuilder: (context, child, progress) => progress == null ? child : Container(height: 180, color: dark ? Colors.black12 : Colors.white10, alignment: Alignment.center, child: CircularProgressIndicator(strokeWidth: 2, color: _accent)),
                errorBuilder: (_, __, ___) => Container(height: 120, color: dark ? Colors.black12 : Colors.white10, alignment: Alignment.center, child: Text(alt.isEmpty ? 'Image' : alt, style: TextStyle(color: _muted)))),
              if (alt.isNotEmpty) Padding(padding: const EdgeInsets.only(top: 6), child: Text(alt, style: TextStyle(color: _muted, fontSize: 12, fontStyle: FontStyle.italic))),
            ]),
          ),
        ));
        i++; continue;
      }

      final headingMatch = RegExp(r'^(#{1,6})\s+(.*)$').firstMatch(trimmed);
      if (headingMatch != null) {
        final level = headingMatch.group(1)!.length;
        out.add(Padding(padding: const EdgeInsets.only(top: 6, bottom: 8), child: Text(headingMatch.group(2)!.trim(), style: TextStyle(color: _text, fontSize: level <= 2 ? 22 : 18, fontWeight: FontWeight.w700, height: 1.25))));
        i++; continue;
      }

      if (trimmed.startsWith('- ') || trimmed.startsWith('* ') || RegExp(r'^\d+\.\s').hasMatch(trimmed)) {
        while (i < lines.length) {
          final t = lines[i].trim();
          if (t.isEmpty) { i++; break; }
          final isList = t.startsWith('- ') || t.startsWith('* ') || RegExp(r'^\d+\.\s').hasMatch(t);
          if (!isList) break;
          final clean = t.replaceFirst(RegExp(r'^([-*]|\d+\.)\s*'), '');
          out.add(Padding(padding: const EdgeInsets.only(left: 2, bottom: 8), child: Row(crossAxisAlignment: CrossAxisAlignment.start, children: [
            Text('•  ', style: TextStyle(color: _accent, height: 1.7, fontSize: 16, fontWeight: FontWeight.w700)),
            Expanded(child: SelectableText.rich(TextSpan(children: _inlineSpans(clean)))),
          ])));
          i++;
        }
        continue;
      }

      final para = StringBuffer(trimmed);
      i++;
      while (i < lines.length) {
        final t = lines[i].trim();
        if (t.isEmpty || t.startsWith('|') || t.startsWith(r'$$') || t.startsWith('- ') || t.startsWith('* ') || RegExp(r'^\d+\.\s').hasMatch(t) || RegExp(r'^(#{1,6})\s+').hasMatch(t) || RegExp(r'^!\[.*\]\(.+\)$').hasMatch(t)) break;
        para.write(' ');
        para.write(t);
        i++;
      }
      out.add(_richParagraph(para.toString()));
    }
    return Column(crossAxisAlignment: CrossAxisAlignment.start, children: out);
  }
}

class _InlineMathText extends StatelessWidget {
  const _InlineMathText(this.text, {this.dark = false});
  final String text;
  final bool dark;
  @override
  Widget build(BuildContext context) {
    final color = dark ? const Color(0xFF1F1A1A) : AppColors.white;
    final spans = <InlineSpan>[];
    final pattern = RegExp(r'(\\\((.+?)\\\)|\$(.+?)\$)');
    int start = 0;
    for (final m in pattern.allMatches(text)) {
      if (m.start > start) spans.add(TextSpan(text: text.substring(start, m.start)));
      final math = (m.group(2) ?? m.group(3) ?? '').trim();
      if (math.isNotEmpty) {
        spans.add(WidgetSpan(alignment: PlaceholderAlignment.middle, child: Padding(padding: const EdgeInsets.symmetric(horizontal: 2), child: Math.tex(math, mathStyle: MathStyle.text, textStyle: TextStyle(color: color, fontSize: 16), onErrorFallback: (_) => Text(math, style: TextStyle(color: color, fontSize: 15, fontFamily: 'monospace'))))));
      }
      start = m.end;
    }
    if (start < text.length) spans.add(TextSpan(text: text.substring(start)));
    if (spans.isEmpty) return SelectableText(text, style: TextStyle(color: color, fontSize: 16, height: 1.75));
    return SelectableText.rich(TextSpan(style: TextStyle(color: color, fontSize: 16, height: 1.75), children: spans));
  }
}

class _MarkdownTable extends StatelessWidget {
  const _MarkdownTable(this.lines, {this.dark = false});
  final List<String> lines;
  final bool dark;
  List<String> _splitRow(String row) {
    var r = row.trim();
    if (r.startsWith('|')) r = r.substring(1);
    if (r.endsWith('|')) r = r.substring(0, r.length - 1);
    return r.split('|').map((c) => c.trim()).toList();
  }
  @override
  Widget build(BuildContext context) {
    if (lines.isEmpty) return const SizedBox.shrink();
    final header = _splitRow(lines.first);
    final body = lines.length > 2 ? lines.sublist(2).map(_splitRow).toList() : <List<String>>[];
    final border = dark ? const Color(0x1AD64545) : Colors.white12;
    final inner = dark ? const Color(0x14000000) : Colors.white10;
    final headBg = dark ? const Color(0x14D64545) : Colors.white.withValues(alpha: 0.06);
    final text = dark ? const Color(0xFF1F1A1A) : AppColors.white;
    return Padding(
      padding: const EdgeInsets.only(bottom: 10),
      child: SingleChildScrollView(scrollDirection: Axis.horizontal, child: Container(
        decoration: BoxDecoration(border: Border.all(color: border), borderRadius: BorderRadius.circular(12), color: dark ? Colors.white.withValues(alpha: 0.72) : null),
        child: Table(defaultColumnWidth: const IntrinsicColumnWidth(), border: TableBorder.symmetric(inside: BorderSide(color: inner)), children: [
          TableRow(decoration: BoxDecoration(color: headBg), children: header.map((c) => Padding(padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10), child: Text(c, style: TextStyle(color: text, fontWeight: FontWeight.w700, fontSize: 13)))).toList()),
          for (final row in body) TableRow(children: List<Widget>.generate(header.length, (i) { final c = i < row.length ? row[i] : ''; return Padding(padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 10), child: Text(c, style: TextStyle(color: text, fontSize: 13, height: 1.5))); })),
        ]),
      )),
    );
  }
}

class _DiagramBlock extends StatelessWidget {
  const _DiagramBlock({required this.svg});
  final String svg;
  @override
  Widget build(BuildContext context) {
    const accent = Color(0xFFD64545);
    return Container(
      width: double.infinity,
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: Colors.white.withValues(alpha: 0.78),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: const Color(0x1AD64545)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          const Text('Diagram', style: TextStyle(color: accent, fontSize: 11, fontWeight: FontWeight.w800, letterSpacing: 0.8)),
          const SizedBox(height: 10),
          SvgPicture.string(
            svg,
            fit: BoxFit.contain,
            placeholderBuilder: (_) => const SizedBox(height: 120, child: Center(child: CircularProgressIndicator(strokeWidth: 2))),
          ),
        ],
      ),
    );
  }
}
