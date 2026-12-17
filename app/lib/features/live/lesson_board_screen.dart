import 'dart:async';
import 'dart:convert' as convert;
import 'dart:math' as math;

import 'package:flutter/material.dart';
import 'package:http/http.dart' as http;

import '../../blackboard/blackboard_view.dart';
import '../../blackboard/model/board_document.dart';
import '../../blackboard/runtime/blackboard_controller.dart';
import '../../blackboard/runtime/board_viewport_controller.dart';
import '../../core/config.dart';
import '../../core/formatters.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';

/// Read-only view of a closed (completed) session's saved board.
///
/// Ended sessions never re-enter a live tutor session; the board content
/// stays here for the student to revisit. No microphone, audio, or model
/// connection is involved — the snapshot is fetched over REST.
class LessonBoardScreen extends StatefulWidget {
  const LessonBoardScreen({
    super.key,
    required this.config,
    required this.storage,
    required this.lessonId,
    this.title,
  });

  final AppConfig config;
  final AppStorage storage;
  final String lessonId;
  final String? title;

  @override
  State<LessonBoardScreen> createState() => _LessonBoardScreenState();
}

class _LessonBoardScreenState extends State<LessonBoardScreen> {
  final BlackboardController _board = BlackboardController();
  final BoardViewportController _viewport = BoardViewportController();
  bool _loading = true;
  String? _error;
  String? _statsLabel;
  double _gestureBaseScale = 1.0;

  @override
  void initState() {
    super.initState();
    _load();
  }

  @override
  void dispose() {
    _viewport.dispose();
    _board.dispose();
    super.dispose();
  }

  Future<void> _load() async {
    final token = widget.storage.token;
    final headers = <String, String>{
      if (token != null && token.isNotEmpty) 'Authorization': 'Bearer $token',
    };
    try {
      final boardResponse = await http.get(
        widget.config.apiUri('/lessons/${widget.lessonId}/board'),
        headers: headers,
      );
      if (!mounted) return;
      if (boardResponse.statusCode != 200) {
        setState(() {
          _error = 'Could not load this session board.';
          _loading = false;
        });
        return;
      }
      final envelope =
          convert.jsonDecode(boardResponse.body) as Map<String, dynamic>;
      _board.loadSnapshot(BoardDocument.fromSnapshotEnvelope(envelope));
      _viewport
          .setHorizontalExtent(math.max(1.0, _board.liveDocument.worldExtent));

      // Best-effort stats line (time spent + tokens for this session).
      String? stats;
      try {
        final detailResponse = await http.get(
          widget.config.apiUri('/lessons/${widget.lessonId}'),
          headers: headers,
        );
        if (detailResponse.statusCode == 200) {
          final detail =
              convert.jsonDecode(detailResponse.body) as Map<String, dynamic>;
          final spent =
              (detail['time_spent_seconds'] as num?)?.toInt() ?? 0;
          final tokens = (detail['total_tokens'] as num?)?.toInt() ?? 0;
          final parts = <String>[
            if (spent > 0) '${spentLabel(spent)} spent',
            if (tokens > 0) '${compactTokens(tokens)} tokens',
          ];
          if (parts.isNotEmpty) stats = parts.join(' · ');
        }
      } catch (_) {
        // Stats are decorative here; the board itself already loaded.
      }
      if (!mounted) return;
      setState(() {
        _statsLabel = stats;
        _loading = false;
      });
    } catch (_) {
      if (!mounted) return;
      setState(() {
        _error = 'Could not load this session board.';
        _loading = false;
      });
    }
  }

  @override
  Widget build(BuildContext context) {
    return Scaffold(
      backgroundColor: AppColors.pureBlack,
      body: SafeArea(
        child: Column(
          children: <Widget>[
            Padding(
              padding: const EdgeInsets.fromLTRB(4, 4, 16, 8),
              child: Row(
                children: <Widget>[
                  IconButton(
                    tooltip: 'Back',
                    onPressed: () => Navigator.of(context).pop(),
                    icon: const Icon(Icons.arrow_back, color: AppColors.white),
                  ),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      mainAxisSize: MainAxisSize.min,
                      children: <Widget>[
                        Text(
                          widget.title ?? 'Session board',
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(
                            color: AppColors.white,
                            fontSize: 16,
                            fontWeight: FontWeight.w600,
                          ),
                        ),
                        if (_statsLabel != null)
                          Text(
                            _statsLabel!,
                            style: const TextStyle(
                              color: AppColors.muted,
                              fontSize: 12,
                            ),
                          ),
                      ],
                    ),
                  ),
                ],
              ),
            ),
            Expanded(
              child: _loading
                  ? const Center(
                      child: CircularProgressIndicator(color: AppColors.white),
                    )
                  : _error != null
                      ? Center(
                          child: Padding(
                            padding: const EdgeInsets.all(24),
                            child: Text(
                              _error!,
                              textAlign: TextAlign.center,
                              style: const TextStyle(
                                color: AppColors.muted,
                                fontSize: 14,
                              ),
                            ),
                          ),
                        )
                      : GestureDetector(
                          onPanUpdate: (details) {
                            final size = MediaQuery.sizeOf(context);
                            if (size.width <= 0 || size.height <= 0) return;
                            _viewport.setViewport(
                              _viewport.offset +
                                  Offset(
                                    details.delta.dx / size.width,
                                    details.delta.dy / size.height,
                                  ),
                              _viewport.scale,
                              userInitiated: true,
                            );
                          },
                          onScaleStart: (_) {
                            _gestureBaseScale = _viewport.scale;
                          },
                          onScaleUpdate: (details) {
                            _viewport.setViewport(
                              _viewport.offset,
                              (_gestureBaseScale * details.scale)
                                  .clamp(0.5, 2.0),
                              userInitiated: true,
                            );
                          },
                          child: BlackboardView(
                            controller: _board,
                            viewportController: _viewport,
                            interactive: false,
                            canvasMode: true,
                          ),
                        ),
            ),
          ],
        ),
      ),
    );
  }
}
