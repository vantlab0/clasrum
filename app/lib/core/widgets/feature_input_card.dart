import 'package:flutter/material.dart';

import '../errors.dart';
import '../formatters.dart';
import '../theme.dart';
import 'glass_widgets.dart';
import 'clasrum_icons.dart';

/// Shared input card for AI entry points (Flashcards, Test Yourself).
///
/// It mirrors the Home lesson card: white frosted glass, silver hairlines,
/// slate-navy accents, capsule numeric choices (cards/questions/duration) and a
/// single primary action.
/// The AI wand uses the same backend helper as Home lesson setup.
class FeatureInputCard extends StatefulWidget {
  const FeatureInputCard({
    super.key,
    required this.topicController,
    required this.descriptionController,
    required this.onGenerateDescription,
    required this.actionLabel,
    required this.actionIcon,
    required this.onAction,
    this.onDescriptionChanged,
    this.choiceLabel = 'DURATION',
    this.choiceOptions = const <int>[],
    this.selectedChoice,
    this.onChoiceChanged,
    this.choiceFormatter,
    this.extraContent,
    this.actionError,
    this.loading = false,
    this.topicHint = 'Enter a topic you want to study...',
    this.descriptionHint =
        'e.g. Start from first principles, use one worked example, then check understanding.',
  });

  final TextEditingController topicController;
  final TextEditingController descriptionController;
  final Future<String> Function(String topic) onGenerateDescription;
  final ValueChanged<String>? onDescriptionChanged;
  final String actionLabel;
  final ClasrumIconKind actionIcon;
  final Future<void> Function() onAction;
  /// Generic numeric selector: cards, questions or any other count.
  final String choiceLabel;
  final List<int> choiceOptions;
  final int? selectedChoice;
  final ValueChanged<int>? onChoiceChanged;
  final String Function(int)? choiceFormatter;

  /// Optional controls placed below the numeric selector row.
  final Widget? extraContent;
  final String? actionError;
  final bool loading;
  final String topicHint;
  final String descriptionHint;

  @override
  State<FeatureInputCard> createState() => _FeatureInputCardState();
}

class _FeatureInputCardState extends State<FeatureInputCard> {
  bool _generatingDescription = false;
  String? _descriptionError;

  bool get _busy => widget.loading || _generatingDescription;

  Future<void> _generateDescription() async {
    final topic = widget.topicController.text.trim();
    if (topic.length < 2) {
      setState(() => _descriptionError = 'Enter a topic before generating context.');
      return;
    }
    setState(() {
      _generatingDescription = true;
      _descriptionError = null;
    });
    try {
      final description = await widget.onGenerateDescription(topic);
      if (!mounted) return;
      if (description.isEmpty) {
        setState(() => _descriptionError = 'No description was generated. Try again.');
        return;
      }
      widget.descriptionController.text = description;
      widget.onDescriptionChanged?.call(description);
    } catch (e) {
      if (!mounted) return;
      setState(() => _descriptionError = friendlyErrorMessage(e));
    } finally {
      if (mounted) setState(() => _generatingDescription = false);
    }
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

  InputDecoration _inputDecoration({required String hint, required double radius}) =>
      InputDecoration(
        hintText: hint,
        hintStyle: const TextStyle(color: AppColors.lightGraphite),
        filled: true,
        fillColor: AppColors.softWhite,
        counterText: '',
        contentPadding:
            const EdgeInsets.symmetric(horizontal: 16, vertical: 14),
        border: OutlineInputBorder(
          borderRadius: BorderRadius.circular(radius),
          borderSide: const BorderSide(color: AppColors.silver),
        ),
        enabledBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(radius),
          borderSide: const BorderSide(color: AppColors.silver),
        ),
        focusedBorder: OutlineInputBorder(
          borderRadius: BorderRadius.circular(radius),
          borderSide: const BorderSide(color: AppColors.primary, width: 1.3),
        ),
      );

  @override
  Widget build(BuildContext context) {
    final String? error = _descriptionError ?? widget.actionError;
    return GlassContainer(
      light: true,
      radius: AppRadius.card,
      blurSigma: 20,
      backgroundOpacity: 0.78,
      borderOpacity: 0.92,
      padding: const EdgeInsets.fromLTRB(18, 16, 16, 16),
      child: Column(
        mainAxisSize: MainAxisSize.min,
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: <Widget>[
          _label('TOPIC'),
          const SizedBox(height: 10),
          TextField(
            controller: widget.topicController,
            minLines: 1,
            maxLines: 3,
            maxLength: 500,
            enabled: !_busy,
            style: const TextStyle(
              color: AppColors.primary,
              fontSize: 15,
              height: 1.4,
              fontWeight: FontWeight.w500,
            ),
            cursorColor: AppColors.primary,
            decoration: _inputDecoration(
              hint: widget.topicHint,
              radius: AppRadius.md,
            ),
          ),
          if (widget.choiceOptions.isNotEmpty &&
              widget.selectedChoice != null &&
              widget.onChoiceChanged != null) ...<Widget>[
            const SizedBox(height: 20),
            _label(widget.choiceLabel),
            const SizedBox(height: 10),
            Wrap(
              spacing: 10,
              runSpacing: 10,
              children: <Widget>[
                for (final value in widget.choiceOptions)
                  _ChoicePill(
                    label: widget.choiceFormatter?.call(value) ??
                        durationLabel(value),
                    semanticsLabel: '${widget.choiceLabel}: $value',
                    selected: value == widget.selectedChoice,
                    enabled: !_busy,
                    onTap: () => widget.onChoiceChanged!(value),
                  ),
              ],
            ),
          ],
          if (widget.extraContent != null) ...<Widget>[
            const SizedBox(height: 20),
            widget.extraContent!,
          ],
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
            'Tell the tutor what to emphasize. You can edit the AI draft.',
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
                controller: widget.descriptionController,
                minLines: 6,
                maxLines: 10,
                maxLength: 2000,
                enabled: !_busy,
                style: const TextStyle(
                  color: AppColors.primary,
                  fontSize: 14.5,
                  height: 1.5,
                ),
                cursorColor: AppColors.primary,
                decoration: _inputDecoration(
                  hint: widget.descriptionHint,
                  radius: 20,
                ).copyWith(contentPadding: const EdgeInsets.fromLTRB(16, 14, 56, 14)),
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
                      onTap: _busy ? null : _generateDescription,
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
                          child: _generatingDescription
                              ? const SizedBox(
                                  width: 16,
                                  height: 16,
                                  child: CircularProgressIndicator(
                                    strokeWidth: 2,
                                    color: AppColors.primary,
                                  ),
                                )
                              : const ClasrumIcon(
                                  ClasrumIconKind.magicWand,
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
          if (error != null) ...<Widget>[
            const SizedBox(height: 10),
            Text(
              error,
              style: const TextStyle(
                color: AppColors.darkGraphite,
                fontSize: 12.5,
              ),
            ),
          ],
          const SizedBox(height: 22),
          FilledButton(
            onPressed: _busy ? null : () => widget.onAction(),
            style: FilledButton.styleFrom(
              backgroundColor: AppColors.primary,
              foregroundColor: AppColors.pureWhite,
              side: BorderSide(color: AppColors.pureWhite.withValues(alpha: 0.2)),
              minimumSize: const Size(double.infinity, 54),
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(AppRadius.capsule),
              ),
              elevation: 0,
            ),
            child: widget.loading
                ? const Row(
                    mainAxisSize: MainAxisSize.min,
                    children: <Widget>[
                      SizedBox(
                        width: 17,
                        height: 17,
                        child: CircularProgressIndicator(
                          strokeWidth: 2,
                          color: AppColors.pureWhite,
                        ),
                      ),
                      SizedBox(width: 10),
                      Text(
                        'Working…',
                        style: TextStyle(
                          fontSize: 15,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                    ],
                  )
                : Row(
                    mainAxisSize: MainAxisSize.min,
                    children: <Widget>[
                      Text(
                        widget.actionLabel,
                        style: const TextStyle(
                          fontSize: 15,
                          fontWeight: FontWeight.w600,
                        ),
                      ),
                      const SizedBox(width: 8),
                      ClasrumIcon(
                        widget.actionIcon,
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

class _ChoicePill extends StatelessWidget {
  const _ChoicePill({
    required this.label,
    required this.semanticsLabel,
    required this.selected,
    required this.enabled,
    required this.onTap,
  });

  final String label;
  final String semanticsLabel;
  final bool selected;
  final bool enabled;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    return Semantics(
      button: true,
      selected: selected,
      enabled: enabled,
      label: semanticsLabel,
      child: Material(
        color: Colors.transparent,
        child: InkWell(
          onTap: enabled ? onTap : null,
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
