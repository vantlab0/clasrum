import 'dart:ui';

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

/// Centered translucent session-management modal.
///
/// Every action is injected by the caller so the modal owns only presentation,
/// loading/duplicate guards and feedback; the home screen keeps the real
/// session services.
Future<void> showSessionManagementModal(
  BuildContext context, {
  required String sessionId,
  required String title,
  String? metadata,
  required Future<void> Function() onContinue,
  required Future<String?> Function() onTurnIntoNote,
  required Future<void> Function() onGenerateTest,
  required Future<void> Function() onGenerateFlashcards,
  required Future<String?> Function(String title) onRename,
  required Future<bool> Function() onDelete,
}) {
  return showGeneralDialog<void>(
    context: context,
    barrierDismissible: true,
    barrierLabel: 'Dismiss session menu',
    barrierColor: Colors.black.withValues(alpha: 0.55),
    transitionDuration: const Duration(milliseconds: 220),
    pageBuilder: (dialogContext, _, __) => SessionManagementModal(
      sessionId: sessionId,
      title: title,
      metadata: metadata,
      onContinue: onContinue,
      onTurnIntoNote: onTurnIntoNote,
      onGenerateTest: onGenerateTest,
      onGenerateFlashcards: onGenerateFlashcards,
      onRename: onRename,
      onDelete: onDelete,
    ),
    transitionBuilder: (context, animation, _, child) {
      final curved = CurvedAnimation(
        parent: animation,
        curve: Curves.easeOutCubic,
        reverseCurve: Curves.easeInCubic,
      );
      return FadeTransition(
        opacity: curved,
        child: ScaleTransition(
          scale: Tween<double>(begin: 0.96, end: 1.0).animate(curved),
          child: child,
        ),
      );
    },
  );
}

class SessionManagementModal extends StatefulWidget {
  const SessionManagementModal({
    super.key,
    required this.sessionId,
    required this.title,
    this.metadata,
    required this.onContinue,
    required this.onTurnIntoNote,
    required this.onGenerateTest,
    required this.onGenerateFlashcards,
    required this.onRename,
    required this.onDelete,
  });

  final String sessionId;
  final String title;
  final String? metadata;
  final Future<void> Function() onContinue;
  final Future<String?> Function() onTurnIntoNote;
  final Future<void> Function() onGenerateTest;
  final Future<void> Function() onGenerateFlashcards;
  final Future<String?> Function(String title) onRename;
  final Future<bool> Function() onDelete;

  @override
  State<SessionManagementModal> createState() => _SessionManagementModalState();
}

class _SessionManagementModalState extends State<SessionManagementModal> {
  static const Color _ink = Color(0xFFF5F6FA);
  static const Color _muted = Color(0x8FFFFFFF);
  static const Color _accent = Color(0xFF9CC9E3);
  static const Color _danger = Color(0xFFFF5A5F);

  late String _title;
  late final TextEditingController _renameController;
  String? _busy;
  bool _renaming = false;
  String? _renameError;
  bool _noteDone = false;
  _Feedback? _feedback;

  @override
  void initState() {
    super.initState();
    _title = widget.title;
    _renameController = TextEditingController(text: widget.title);
  }

  @override
  void dispose() {
    _renameController.dispose();
    super.dispose();
  }

  bool get _locked => _busy != null;

  void _close() {
    if (_locked) return;
    Navigator.of(context).maybePop();
  }

  Future<bool> _run(
    String action,
    Future<void> Function() task, {
    String? success,
    bool closeOnSuccess = false,
  }) async {
    if (_locked) return false;
    setState(() {
      _busy = action;
      _feedback = null;
    });
    var ok = false;
    try {
      await task();
      ok = true;
      if (!mounted) return ok;
      setState(() {
        _feedback = success == null ? null : _Feedback(success, isError: false);
      });
    } catch (error) {
      if (!mounted) return ok;
      setState(() => _feedback = _Feedback(_friendly(error), isError: true));
    } finally {
      if (mounted) setState(() => _busy = null);
    }
    // Actions dismiss the modal once they succeed; failures stay visible
    // with their message so the student can retry.
    if (ok && closeOnSuccess && mounted) {
      // pop(), not maybePop(): PopScope still reports canPop=false until the
      // post-busy rebuild lands a frame later.
      Navigator.of(context).pop();
    }
    return ok;
  }

  String _friendly(Object error) {
    final text = error.toString().replaceFirst(RegExp(r'^(Exception|Error):\s*'), '');
    return text.isEmpty || text.length > 180
        ? 'Something went wrong. Please try again.'
        : text;
  }

  Future<void> _saveRename() async {
    final value = _renameController.text.trim();
    if (value.isEmpty) {
      setState(() => _renameError = 'Enter a session title.');
      return;
    }
    setState(() => _renameError = null);
    await _run('rename', () async {
      final saved = await widget.onRename(value);
      if (saved == null || saved.isEmpty) {
        throw Exception('Could not rename this session.');
      }
      if (!mounted) return;
      setState(() {
        _title = saved;
        _renaming = false;
      });
    }, success: 'Session renamed.', closeOnSuccess: true);
  }

  Future<void> _confirmAndDelete() async {
    final confirmed = await showDialog<bool>(
      context: context,
      barrierColor: Colors.black.withValues(alpha: 0.6),
      builder: (dialogContext) => _ConfirmDeleteDialog(
        title: _title,
        onCancel: () => Navigator.of(dialogContext).pop(false),
        onConfirm: () => Navigator.of(dialogContext).pop(true),
      ),
    );
    if (confirmed != true || !mounted) return;
    await _run('delete', () async {
      final deleted = await widget.onDelete();
      if (!deleted) throw Exception('Could not delete this session.');
    }, success: 'Session deleted.', closeOnSuccess: true);
  }

  @override
  Widget build(BuildContext context) {
    final size = MediaQuery.sizeOf(context);
    final maxHeight = size.height * 0.86;
    return PopScope(
      canPop: !_locked,
      child: CallbackShortcuts(
        bindings: <ShortcutActivator, VoidCallback>{
          const SingleActivator(LogicalKeyboardKey.escape): _close,
        },
        child: Focus(
          autofocus: true,
          child: Center(
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 18, vertical: 24),
              child: ConstrainedBox(
                key: const ValueKey<String>('session-modal-surface'),
                constraints: BoxConstraints(maxWidth: 460, maxHeight: maxHeight),
                child: ClipRRect(
                  borderRadius: BorderRadius.circular(26),
                  child: BackdropFilter(
                    filter: ImageFilter.blur(sigmaX: 24, sigmaY: 24),
                    child: Container(
                      decoration: BoxDecoration(
                        color: const Color(0xFF14161C).withValues(alpha: 0.88),
                        borderRadius: BorderRadius.circular(26),
                        border: Border.all(
                          color: Colors.white.withValues(alpha: 0.10),
                        ),
                        boxShadow: const <BoxShadow>[
                          BoxShadow(
                            color: Color(0x99000000),
                            blurRadius: 40,
                            offset: Offset(0, 18),
                          ),
                        ],
                      ),
                      child: Material(
                        type: MaterialType.transparency,
                        child: SafeArea(
                        top: false,
                        child: SingleChildScrollView(
                          padding: const EdgeInsets.fromLTRB(20, 18, 20, 16),
                          child: Column(
                            crossAxisAlignment: CrossAxisAlignment.stretch,
                            mainAxisSize: MainAxisSize.min,
                            children: <Widget>[
                              _header(),
                              const SizedBox(height: 14),
                              if (_feedback != null) ...<Widget>[
                                _feedbackBanner(_feedback!),
                                const SizedBox(height: 12),
                              ],
                              _action(
                                id: 'continue',
                                icon: Icons.menu_book_outlined,
                                title: 'Continue Session',
                                description:
                                    'Reopen this lesson and keep learning from where you stopped.',
                                onTap: () => _run(
                                  'continue',
                                  widget.onContinue,
                                ),
                              ),
                              _action(
                                id: 'note',
                                icon: Icons.description_outlined,
                                title: 'Turn Into Note',
                                description:
                                    'Organize this session into a readable note with the key ideas and equations.',
                                done: _noteDone,
                                onTap: () async {
                                  await _run('note', () async {
                                    final note = await widget.onTurnIntoNote();
                                    if (!mounted) return;
                                    setState(() => _noteDone = true);
                                    if (note != null && note.isNotEmpty) {
                                      setState(() => _feedback =
                                          _Feedback('Note created: $note', isError: false));
                                    }
                                  }, success: 'Note created from this session.', closeOnSuccess: true);
                                },
                              ),
                              _action(
                                id: 'test',
                                icon: Icons.fact_check_outlined,
                                title: 'Generate Test',
                                description:
                                    'Build a test from what this session actually taught.',
                                onTap: () async {
                                  // Dismiss first so the generated test opens
                                  // on top of the home screen, not this modal.
                                  Navigator.of(context).pop();
                                  await widget.onGenerateTest();
                                },
                              ),
                              _action(
                                id: 'cards',
                                icon: Icons.style_outlined,
                                title: 'Generate Flashcards',
                                description:
                                    'Turn the definitions, formulas and facts into flashcards.',
                                onTap: () async {
                                  // Dismiss first so flashcards open on top of
                                  // the home screen, not this modal.
                                  Navigator.of(context).pop();
                                  await widget.onGenerateFlashcards();
                                },
                              ),
                              if (_renaming)
                                _renameEditor()
                              else
                                _action(
                                  id: 'rename',
                                  icon: Icons.edit_outlined,
                                  title: 'Rename Session',
                                  description: 'Change the title used everywhere this session appears.',
                                  onTap: () => setState(() {
                                    _renaming = true;
                                    _renameController.text = _title;
                                  }),
                                ),
                              const SizedBox(height: 4),
                              Divider(
                                height: 20,
                                color: Colors.white.withValues(alpha: 0.08),
                              ),
                              _action(
                                id: 'delete',
                                icon: Icons.delete_outline,
                                title: 'Delete Session',
                                description: 'Permanently delete this session and its saved content.',
                                destructive: true,
                                onTap: _confirmAndDelete,
                              ),
                            ],
                          ),
                        ),
                      ),
                    ),
                    ),
                  ),
                ),
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _header() {
    return Row(
      crossAxisAlignment: CrossAxisAlignment.start,
      children: <Widget>[
        Expanded(
          child: Column(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: <Widget>[
              Text(
                _title,
                maxLines: 2,
                overflow: TextOverflow.ellipsis,
                style: const TextStyle(
                  color: _ink,
                  fontSize: 18,
                  fontWeight: FontWeight.w700,
                  letterSpacing: -0.3,
                  height: 1.2,
                ),
              ),
              if (widget.metadata != null && widget.metadata!.isNotEmpty) ...<Widget>[
                const SizedBox(height: 5),
                Text(
                  widget.metadata!,
                  maxLines: 1,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(color: _muted, fontSize: 11.5),
                ),
              ],
              const SizedBox(height: 7),
              const Text(
                'Manage this saved session or reuse its content.',
                style: TextStyle(color: _muted, fontSize: 12, height: 1.35),
              ),
            ],
          ),
        ),
        const SizedBox(width: 8),
        IconButton(
          tooltip: 'Close',
          onPressed: _locked ? null : _close,
          icon: const Icon(Icons.close_rounded, color: _muted, size: 20),
        ),
      ],
    );
  }

  Widget _action({
    required String id,
    required IconData icon,
    required String title,
    required String description,
    required VoidCallback onTap,
    bool destructive = false,
    bool done = false,
  }) {
    final busy = _busy == id;
    final disabled = _locked && !busy;
    final color = destructive ? _danger : _ink;
    final iconColor = destructive ? _danger : _accent;
    return Padding(
      padding: const EdgeInsets.only(bottom: 6),
      child: Material(
        color: Colors.transparent,
        child: InkWell(
          onTap: (_locked || done) ? null : onTap,
          borderRadius: BorderRadius.circular(16),
          splashColor: iconColor.withValues(alpha: 0.08),
          highlightColor: iconColor.withValues(alpha: 0.05),
          child: AnimatedOpacity(
            duration: const Duration(milliseconds: 160),
            opacity: disabled ? 0.45 : 1,
            child: Padding(
              padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 10),
              child: Row(
                crossAxisAlignment: CrossAxisAlignment.start,
                children: <Widget>[
                  Container(
                    width: 36,
                    height: 36,
                    decoration: BoxDecoration(
                      color: iconColor.withValues(alpha: 0.12),
                      shape: BoxShape.circle,
                    ),
                    child: Icon(icon, size: 18, color: iconColor),
                  ),
                  const SizedBox(width: 12),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: <Widget>[
                        Text(
                          title,
                          style: TextStyle(
                            color: color,
                            fontSize: 14,
                            fontWeight: FontWeight.w600,
                          ),
                        ),
                        const SizedBox(height: 2),
                        Text(
                          description,
                          maxLines: 2,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(
                            color: _muted,
                            fontSize: 11.5,
                            height: 1.3,
                          ),
                        ),
                      ],
                    ),
                  ),
                  const SizedBox(width: 8),
                  SizedBox(
                    width: 22,
                    height: 22,
                    child: Center(
                      child: busy
                          ? const SizedBox(
                              width: 54,
                              height: 10,
                              child: ClipRRect(
                                borderRadius: BorderRadius.all(Radius.circular(999)),
                                child: LinearProgressIndicator(
                                  backgroundColor: Color(0x22FFFFFF),
                                  valueColor: AlwaysStoppedAnimation<Color>(_accent),
                                ),
                              ),
                            )
                          : done
                              ? const Icon(Icons.check_rounded,
                                  size: 18, color: Color(0xFF8CFFB8))
                              : Icon(
                                  Icons.chevron_right_rounded,
                                  size: 18,
                                  color: _muted.withValues(alpha: 0.7),
                                ),
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }

  Widget _renameEditor() {
    return Container(
      margin: const EdgeInsets.only(bottom: 6, top: 2),
      padding: const EdgeInsets.all(12),
      decoration: BoxDecoration(
        color: Colors.white.withValues(alpha: 0.04),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: Colors.white.withValues(alpha: 0.10)),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          const Text(
            'Session title',
            style: TextStyle(color: _muted, fontSize: 11),
          ),
          const SizedBox(height: 6),
          TextField(
            controller: _renameController,
            autofocus: true,
            enabled: _busy != 'rename',
            maxLength: 120,
            style: const TextStyle(color: _ink, fontSize: 14),
            cursorColor: _accent,
            onSubmitted: (_) => _saveRename(),
            decoration: InputDecoration(
              counterText: '',
              hintText: 'e.g. Newton\'s laws',
              hintStyle: const TextStyle(color: _muted),
              filled: true,
              fillColor: Colors.black.withValues(alpha: 0.25),
              contentPadding:
                  const EdgeInsets.symmetric(horizontal: 12, vertical: 10),
              errorText: _renameError,
              enabledBorder: OutlineInputBorder(
                borderRadius: BorderRadius.circular(12),
                borderSide: BorderSide(color: Colors.white.withValues(alpha: 0.14)),
              ),
              focusedBorder: OutlineInputBorder(
                borderRadius: BorderRadius.circular(12),
                borderSide: const BorderSide(color: _accent, width: 1.2),
              ),
            ),
          ),
          const SizedBox(height: 8),
          Row(
            mainAxisAlignment: MainAxisAlignment.end,
            children: <Widget>[
              TextButton(
                onPressed: _locked ? null : () => setState(() => _renaming = false),
                child: const Text('Cancel',
                    style: TextStyle(color: _muted, fontSize: 12)),
              ),
              const SizedBox(width: 4),
              FilledButton(
                onPressed: _locked ? null : _saveRename,
                style: FilledButton.styleFrom(
                  backgroundColor: Colors.white,
                  foregroundColor: const Color(0xFF111111),
                  minimumSize: const Size(0, 34),
                  padding: const EdgeInsets.symmetric(horizontal: 14),
                  shape: RoundedRectangleBorder(
                    borderRadius: BorderRadius.circular(999),
                  ),
                ),
                child: _busy == 'rename'
                    ? const SizedBox(
                        width: 14,
                        height: 14,
                        child: CircularProgressIndicator(
                          strokeWidth: 2,
                          color: Color(0xFF111111),
                        ),
                      )
                    : const Text('Save',
                        style: TextStyle(fontSize: 12, fontWeight: FontWeight.w700)),
              ),
            ],
          ),
        ],
      ),
    );
  }

  Widget _feedbackBanner(_Feedback feedback) {
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 9),
      decoration: BoxDecoration(
        color: (feedback.isError ? _danger : const Color(0xFF8CFFB8))
            .withValues(alpha: 0.10),
        borderRadius: BorderRadius.circular(12),
        border: Border.all(
          color: (feedback.isError ? _danger : const Color(0xFF8CFFB8))
              .withValues(alpha: 0.28),
        ),
      ),
      child: Text(
        feedback.message,
        style: TextStyle(
          color: feedback.isError ? _danger : const Color(0xFFB8FFD2),
          fontSize: 11.5,
          height: 1.35,
        ),
      ),
    );
  }
}

class _Feedback {
  const _Feedback(this.message, {required this.isError});
  final String message;
  final bool isError;
}

class _ConfirmDeleteDialog extends StatelessWidget {
  const _ConfirmDeleteDialog({
    required this.title,
    required this.onCancel,
    required this.onConfirm,
  });

  final String title;
  final VoidCallback onCancel;
  final VoidCallback onConfirm;

  @override
  Widget build(BuildContext context) {
    return Dialog(
      backgroundColor: const Color(0xFF16181F),
      shape: RoundedRectangleBorder(borderRadius: BorderRadius.circular(22)),
      child: Padding(
        padding: const EdgeInsets.fromLTRB(20, 20, 20, 14),
        child: Column(
          mainAxisSize: MainAxisSize.min,
          crossAxisAlignment: CrossAxisAlignment.start,
          children: <Widget>[
            const Text(
              'Delete session?',
              style: TextStyle(
                color: Color(0xFFF5F6FA),
                fontSize: 17,
                fontWeight: FontWeight.w700,
              ),
            ),
            const SizedBox(height: 8),
            Text(
              '"$title" and its saved board, transcript and generated material '
              'will be permanently removed. This cannot be undone.',
              style: const TextStyle(
                color: Color(0x8FFFFFFF),
                fontSize: 12.5,
                height: 1.4,
              ),
            ),
            const SizedBox(height: 16),
            Wrap(
              alignment: WrapAlignment.end,
              crossAxisAlignment: WrapCrossAlignment.center,
              spacing: 6,
              runSpacing: 4,
              children: <Widget>[
                TextButton(
                  onPressed: onCancel,
                  child: const Text('Cancel',
                      style: TextStyle(color: Color(0x8FFFFFFF))),
                ),
                FilledButton(
                  onPressed: onConfirm,
                  style: FilledButton.styleFrom(
                    backgroundColor: const Color(0xFFFF5A5F),
                    foregroundColor: Colors.white,
                    shape: RoundedRectangleBorder(
                      borderRadius: BorderRadius.circular(999),
                    ),
                  ),
                  child: const Text('Confirm Delete'),
                ),
              ],
            ),
          ],
        ),
      ),
    );
  }
}
