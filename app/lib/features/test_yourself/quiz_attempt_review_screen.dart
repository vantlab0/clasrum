import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;

import '../../core/config.dart';
import '../../core/errors.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';

/// Read-only review of a persisted quiz attempt: score, every question, the
/// selected answer, the correct answer and the explanation.
class QuizAttemptReviewScreen extends StatefulWidget {
  const QuizAttemptReviewScreen({
    super.key,
    required this.config,
    required this.storage,
    required this.noteId,
    required this.attemptId,
  });

  final AppConfig config;
  final AppStorage storage;
  final String noteId;
  final String attemptId;

  @override
  State<QuizAttemptReviewScreen> createState() => _QuizAttemptReviewScreenState();
}

class _QuizAttemptReviewScreenState extends State<QuizAttemptReviewScreen> {
  Map<String, dynamic>? _attempt;
  bool _loading = true;
  String? _error;

  @override
  void initState() {
    super.initState();
    _load();
  }

  Future<void> _load() async {
    final token = widget.storage.token;
    if (token == null) {
      setState(() {
        _loading = false;
        _error = 'Please sign in again.';
      });
      return;
    }
    try {
      final response = await http.get(
        widget.config
            .apiUri('/notes/${widget.noteId}/quiz-attempts/${widget.attemptId}'),
        headers: <String, String>{'Authorization': 'Bearer $token'},
      );
      if (!mounted) return;
      if (response.statusCode == 200) {
        setState(() {
          _attempt = jsonDecode(response.body) as Map<String, dynamic>;
          _loading = false;
        });
      } else {
        final body = response.bodyBytes.isEmpty
            ? <String, dynamic>{}
            : Map<String, dynamic>.from(jsonDecode(response.body) as Map);
        final api = ApiException.fromEnvelope(
          statusCode: response.statusCode,
          body: body,
        );
        setState(() {
          _loading = false;
          _error = api.friendlyMessage;
        });
      }
    } catch (error) {
      if (mounted) {
        setState(() {
          _loading = false;
          _error = friendlyErrorMessage(error);
        });
      }
    }
  }

  @override
  Widget build(BuildContext context) {
    final attempt = _attempt;
    final answers = (attempt?['answers'] as List?)?.cast<dynamic>() ??
        const <dynamic>[];
    return Scaffold(
      backgroundColor: AppColors.background,
      appBar: AppBar(
        title: Text(
          attempt?['topic']?.toString() ?? 'Test review',
          maxLines: 1,
          overflow: TextOverflow.ellipsis,
        ),
      ),
      body: _loading
          ? const Center(child: CircularProgressIndicator(strokeWidth: 2))
          : _error != null
              ? Center(
                  child: Padding(
                    padding: const EdgeInsets.all(24),
                    child: Text(_error!,
                        style: const TextStyle(color: AppColors.muted)),
                  ),
                )
              : SingleChildScrollView(
                  padding: const EdgeInsets.fromLTRB(18, 8, 18, 32),
                  child: Center(
                    child: ConstrainedBox(
                      constraints: const BoxConstraints(maxWidth: 760),
                      child: Column(
                        crossAxisAlignment: CrossAxisAlignment.stretch,
                        children: <Widget>[
                          _scoreCard(attempt!),
                          const SizedBox(height: 14),
                          if (answers.isEmpty)
                            const Text(
                              'This test has not been submitted yet.',
                              style: TextStyle(color: AppColors.muted),
                            )
                          else
                            for (var i = 0; i < answers.length; i++)
                              _answerCard(i, answers[i] as Map),
                        ],
                      ),
                    ),
                  ),
                ),
    );
  }

  Widget _scoreCard(Map<String, dynamic> attempt) {
    final percentage = (attempt['percentage'] as num?)?.toInt() ?? 0;
    final correct = (attempt['correct_answers'] as num?)?.toInt() ?? 0;
    final total = (attempt['total_questions'] as num?)?.toInt() ?? 0;
    final submitted = attempt['submitted_at']?.toString();
    return Container(
      padding: const EdgeInsets.all(18),
      decoration: BoxDecoration(
        color: AppColors.surface.withValues(alpha: 0.6),
        borderRadius: BorderRadius.circular(18),
        border: Border.all(color: AppColors.border.withValues(alpha: 0.5)),
      ),
      child: Row(
        children: <Widget>[
          Text(
            '$percentage%',
            style: const TextStyle(
              color: AppColors.white,
              fontSize: 30,
              fontWeight: FontWeight.w700,
            ),
          ),
          const SizedBox(width: 14),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.start,
              children: <Widget>[
                Text(
                  '$correct of $total correct',
                  style: const TextStyle(color: AppColors.white, fontSize: 14),
                ),
                if (submitted != null)
                  Text(
                    'Submitted ${submitted.substring(0, submitted.length > 10 ? 10 : submitted.length)}',
                    style: const TextStyle(color: AppColors.muted, fontSize: 11.5),
                  ),
              ],
            ),
          ),
        ],
      ),
    );
  }

  Widget _answerCard(int index, Map answer) {
    final options = (answer['options'] as List?)?.cast<dynamic>() ??
        const <dynamic>[];
    final selected = (answer['selected_option'] as num?)?.toInt();
    final correct = (answer['correct_index'] as num?)?.toInt();
    final isCorrect = answer['is_correct'] == true;
    final explanation = answer['explanation']?.toString();
    return Container(
      margin: const EdgeInsets.only(bottom: 12),
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: AppColors.surface.withValues(alpha: 0.45),
        borderRadius: BorderRadius.circular(16),
        border: Border.all(
          color: (isCorrect ? const Color(0xFF8CFFB8) : const Color(0xFFFF8A8A))
              .withValues(alpha: 0.35),
        ),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Text(
            '${index + 1}. ${answer['question'] ?? ''}',
            style: const TextStyle(
              color: AppColors.white,
              fontSize: 14.5,
              fontWeight: FontWeight.w600,
              height: 1.35,
            ),
          ),
          const SizedBox(height: 8),
          for (var i = 0; i < options.length; i++)
            Padding(
              padding: const EdgeInsets.only(bottom: 3),
              child: Text(
                '${i == correct ? '✓ ' : i == selected ? '✗ ' : '•  '}${options[i]}',
                style: TextStyle(
                  color: i == correct
                      ? const Color(0xFF8CFFB8)
                      : i == selected
                          ? const Color(0xFFFF8A8A)
                          : AppColors.muted,
                  fontSize: 12.5,
                  height: 1.35,
                ),
              ),
            ),
          if (explanation != null && explanation.isNotEmpty) ...<Widget>[
            const SizedBox(height: 7),
            Text(
              explanation,
              style: const TextStyle(
                color: AppColors.muted,
                fontSize: 11.5,
                height: 1.4,
              ),
            ),
          ],
        ],
      ),
    );
  }
}
