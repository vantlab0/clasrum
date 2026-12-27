import 'dart:convert' as convert;

import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:http/http.dart' as http;

import '../../core/config.dart';
import '../../core/errors.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';
import '../../core/widgets/glass_widgets.dart';
import '../../core/widgets/premium_bottom_sheet.dart';
import '../home/lesson_config_sheet.dart';

/// Rooms bottom drawer: create and manage classroom rooms.
class RoomsScreen extends StatefulWidget {
  const RoomsScreen({
    super.key,
    required this.config,
    required this.storage,
  });

  final AppConfig config;
  final AppStorage storage;

  @override
  State<RoomsScreen> createState() => _RoomsScreenState();
}

class _RoomsScreenState extends State<RoomsScreen> {
  bool _loading = true;
  String? _error;
  List<Map<String, dynamic>> _scheduled = const <Map<String, dynamic>>[];
  List<Map<String, dynamic>> _recent = const <Map<String, dynamic>>[];
  String? _highlightRoomId;

  @override
  void initState() {
    super.initState();
    _loadRooms();
  }

  Future<Map<String, String>> _authHeaders() async {
    final token = widget.storage.token;
    return <String, String>{
      if (token != null && token.isNotEmpty) 'Authorization': 'Bearer $token',
      'Content-Type': 'application/json',
    };
  }

  Map<String, dynamic> _decodeBody(http.Response response) {
    if (response.bodyBytes.isEmpty) return <String, dynamic>{};
    try {
      final decoded =
          convert.jsonDecode(convert.utf8.decode(response.bodyBytes));
      if (decoded is Map<String, dynamic>) return decoded;
      if (decoded is Map<Object?, Object?>)
        return Map<String, dynamic>.from(decoded);
      return <String, dynamic>{};
    } catch (_) {
      return <String, dynamic>{};
    }
  }

  Exception _apiError(http.Response response) {
    final api = ApiException.fromEnvelope(
      statusCode: response.statusCode,
      body: _decodeBody(response),
    );
    return Exception(api.friendlyMessage);
  }

  List<Map<String, dynamic>> _roomList(dynamic value) {
    return (value as List? ?? const <dynamic>[])
        .whereType<Map<Object?, Object?>>()
        .map((item) => Map<String, dynamic>.from(item))
        .toList(growable: false);
  }

  Future<void> _loadRooms() async {
    setState(() {
      _loading = true;
      _error = null;
    });
    try {
      final response = await http.get(
        widget.config.apiUri('/rooms'),
        headers: await _authHeaders(),
      );
      if (response.statusCode != 200) {
        throw _apiError(response);
      }
      final data = _decodeBody(response);
      if (!mounted) return;
      setState(() {
        _scheduled = _roomList(data['scheduled']);
        _recent = _roomList(data['recent']);
        _loading = false;
      });
    } catch (e) {
      if (!mounted) return;
      setState(() {
        _loading = false;
        _error = friendlyErrorMessage(e);
      });
    }
  }

  Future<void> _openCreateRoom() async {
    final created = await showPremiumBottomSheet<Map<String, dynamic>>(
      context: context,
      title: 'Create room',
      builder: (_) => LessonConfigSheet(
        config: widget.config,
        storage: widget.storage,
        initialTopic: '',
        initialDescription: '',
        attachedImages: const <Uint8List>[],
        onRemoveAttachedImage: (_) {},
        onTopicChanged: (_) {},
        onDescriptionChanged: (_) {},
        onGenerateDescription: (topic) async {
          final response = await http.post(
            widget.config.apiUri('/ai/learning-context'),
            headers: await _authHeaders(),
            body: convert.jsonEncode(<String, dynamic>{
              'topic': topic,
              'feature': 'lesson',
            }),
          );
          if (response.statusCode != 200) {
            throw _apiError(response);
          }
          final data = _decodeBody(response);
          return (data['description'] as String? ?? '').trim();
        },
        onAwaitImageDescription: () async => null,
        onStart: ({
          required topic,
          required description,
          required teachingMode,
          subjectCategory,
          teachingMethodology,
          lessonObjective,
          objectiveMode,
          studentQuestion,
        }) async {
          return 'Room creation is unavailable in this flow.';
        },
        submitMode: LessonConfigSubmitMode.room,
        onCreateRoom: _createRoom,
      ),
    );
    if (created != null && mounted) {
      setState(() => _highlightRoomId = created['id'] as String?);
      await _loadRooms();
      if (mounted) {
        await _showRoomCreated(created);
      }
    }
  }

  Future<String?> _createRoom({
    required String topic,
    required String description,
    required String teachingMode,
    required String subjectCategory,
    required String teachingMethodology,
    required String lessonObjective,
    String? objectiveMode,
    String? studentQuestion,
    required RoomCreationConfig room,
  }) async {
    try {
      final response = await http.post(
        widget.config.apiUri('/rooms'),
        headers: await _authHeaders(),
        body: convert.jsonEncode(<String, dynamic>{
          'topic': topic.trim(),
          'subject_category': subjectCategory,
          'learning_level':
              widget.storage.defaultLearningLevel ?? 'high_school',
          'teaching_methodology': teachingMethodology,
          'lesson_objective': lessonObjective,
          'objective_mode': objectiveMode,
          'teaching_mode': teachingMode,
          'learning_description':
              description.trim().isEmpty ? null : description.trim(),
          'member_capacity': room.memberCapacity,
          'duration_minutes': room.durationMinutes,
          'scheduled_start_at':
              room.scheduledStartAt?.toUtc().toIso8601String(),
          'access_mode': room.accessMode,
        }),
      );
      if (response.statusCode != 200) {
        final err = _apiError(response);
        return err.toString().replaceFirst('Exception: ', '');
      }
      final data = _decodeBody(response);
      if (mounted) {
        Navigator.of(context).pop(data);
      }
      return null;
    } catch (e) {
      return friendlyErrorMessage(e);
    }
  }

  Future<void> _showRoomCreated(Map<String, dynamic> room) async {
    final code = (room['room_code'] as String? ?? '').trim();
    final topic = (room['topic'] as String? ?? 'Room').trim();
    final when = _formatSchedule(room);
    final invite = 'Join my MingBai classroom "$topic". Room code: $code';
    if (!mounted) return;
    await showDialog<void>(
      context: context,
      builder: (context) {
        return AlertDialog(
          title: const Text('Room created'),
          content: Column(
            mainAxisSize: MainAxisSize.min,
            crossAxisAlignment: CrossAxisAlignment.start,
            children: <Widget>[
              Text(topic, style: const TextStyle(fontWeight: FontWeight.w700)),
              const SizedBox(height: 8),
              Text(when),
              const SizedBox(height: 4),
              Text('Capacity: ${room['member_capacity']} members'),
              const SizedBox(height: 4),
              Text('Duration: ${room['duration_minutes']} minutes'),
              const SizedBox(height: 4),
              Text('Status: ${room['status']}'),
              const SizedBox(height: 12),
              Container(
                width: double.infinity,
                padding: const EdgeInsets.all(12),
                decoration: BoxDecoration(
                  color: AppColors.softWhite,
                  borderRadius: BorderRadius.circular(12),
                  border: Border.all(color: AppColors.silver),
                ),
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: <Widget>[
                    const Text(
                      'ROOM CODE',
                      style: TextStyle(
                        color: AppColors.mediumGraphite,
                        fontSize: 11,
                        fontWeight: FontWeight.w700,
                        letterSpacing: 0.8,
                      ),
                    ),
                    const SizedBox(height: 4),
                    SelectableText(
                      code,
                      style: const TextStyle(
                        color: AppColors.ink,
                        fontSize: 20,
                        fontWeight: FontWeight.w700,
                        letterSpacing: 1.2,
                      ),
                    ),
                  ],
                ),
              ),
            ],
          ),
          actions: <Widget>[
            TextButton(
              onPressed: () async {
                await Clipboard.setData(ClipboardData(text: invite));
                if (context.mounted) {
                  ScaffoldMessenger.of(context).showSnackBar(
                    const SnackBar(content: Text('Room invitation copied')),
                  );
                }
              },
              child: const Text('Copy invite'),
            ),
            FilledButton(
              onPressed: () => Navigator.of(context).pop(),
              child: const Text('Done'),
            ),
          ],
        );
      },
    );
  }

  Future<void> _copyInvite(Map<String, dynamic> room) async {
    final code = (room['room_code'] as String? ?? '').trim();
    final topic = (room['topic'] as String? ?? 'Room').trim();
    final invite = 'Join my MingBai classroom "$topic". Room code: $code';
    await Clipboard.setData(ClipboardData(text: invite));
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(content: Text('Room invitation copied')),
    );
  }

  Future<void> _cancelRoom(Map<String, dynamic> room) async {
    final roomId = room['id'] as String? ?? '';
    if (roomId.isEmpty) return;
    final confirmed = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('Cancel room?'),
        content: Text(
            'Cancel "${room['topic'] ?? 'this room'}"? This cannot be undone.'),
        actions: <Widget>[
          TextButton(
              onPressed: () => Navigator.of(context).pop(false),
              child: const Text('Keep')),
          FilledButton(
              onPressed: () => Navigator.of(context).pop(true),
              child: const Text('Cancel room')),
        ],
      ),
    );
    if (confirmed != true) return;
    try {
      final response = await http.post(
        widget.config.apiUri('/rooms/$roomId/cancel'),
        headers: await _authHeaders(),
      );
      if (response.statusCode != 200) throw _apiError(response);
      await _loadRooms();
    } catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context).showSnackBar(
        SnackBar(content: Text(friendlyErrorMessage(e))),
      );
    }
  }

  String _formatSchedule(Map<String, dynamic> room) {
    final raw = room['scheduled_start_at'] as String?;
    if (raw == null || raw.isEmpty) return 'Starts now';
    final dt = DateTime.tryParse(raw)?.toLocal();
    if (dt == null) return 'Scheduled';
    final time = TimeOfDay.fromDateTime(dt);
    final hour = time.hourOfPeriod == 0 ? 12 : time.hourOfPeriod;
    final minute = time.minute.toString().padLeft(2, '0');
    final suffix = time.period == DayPeriod.am ? 'AM' : 'PM';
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
    return '${months[dt.month - 1]} ${dt.day}, ${dt.year} · $hour:$minute $suffix';
  }

  @override
  Widget build(BuildContext context) {
    return RefreshIndicator(
      color: AppColors.primary,
      onRefresh: _loadRooms,
      child: ListView(
        padding: const EdgeInsets.fromLTRB(24, 0, 24, 24),
        children: <Widget>[
          const Text(
            'Learn together in a shared classroom.',
            style: TextStyle(
              color: AppColors.mediumGraphite,
              fontSize: 13.5,
              height: 1.4,
            ),
          ),
          const SizedBox(height: 16),
          FilledButton.icon(
            onPressed: _openCreateRoom,
            style: FilledButton.styleFrom(
              backgroundColor: AppColors.primary,
              foregroundColor: AppColors.pureWhite,
              minimumSize: const Size.fromHeight(50),
              shape: RoundedRectangleBorder(
                borderRadius: BorderRadius.circular(AppRadius.capsule),
              ),
            ),
            icon: const Icon(Icons.add, size: 18),
            label: const Text(
              'Create Room',
              style: TextStyle(fontSize: 14.5, fontWeight: FontWeight.w600),
            ),
          ),
          const SizedBox(height: 22),
          if (_loading)
            const Padding(
              padding: EdgeInsets.symmetric(vertical: 28),
              child: Center(
                child: SizedBox(
                  width: 20,
                  height: 20,
                  child: CircularProgressIndicator(strokeWidth: 2),
                ),
              ),
            )
          else if (_error != null)
            _ErrorBlock(message: _error!, onRetry: _loadRooms)
          else ...<Widget>[
            _SectionHeader(
                title: 'Scheduled classes', count: _scheduled.length),
            const SizedBox(height: 10),
            if (_scheduled.isEmpty)
              const _EmptyBlock(
                message:
                    'No classes scheduled yet. Create a room to plan your next session.',
              )
            else
              for (final room in _scheduled) ...<Widget>[
                _RoomCard(
                  room: room,
                  scheduleLabel: _formatSchedule(room),
                  highlighted: room['id'] == _highlightRoomId,
                  onCopyInvite: () => _copyInvite(room),
                  onCancel: () => _cancelRoom(room),
                ),
                const SizedBox(height: 10),
              ],
            const SizedBox(height: 14),
            _SectionHeader(title: 'Recent rooms', count: _recent.length),
            const SizedBox(height: 10),
            if (_recent.isEmpty)
              const _EmptyBlock(
                message: 'Your completed and cancelled rooms will appear here.',
              )
            else
              for (final room in _recent) ...<Widget>[
                _RoomCard(
                  room: room,
                  scheduleLabel: _formatSchedule(room),
                  highlighted: room['id'] == _highlightRoomId,
                  onCopyInvite: () => _copyInvite(room),
                  onCancel: null,
                ),
                const SizedBox(height: 10),
              ],
          ],
        ],
      ),
    );
  }
}

class _SectionHeader extends StatelessWidget {
  const _SectionHeader({required this.title, required this.count});
  final String title;
  final int count;

  @override
  Widget build(BuildContext context) {
    return Row(
      children: <Widget>[
        Text(
          title,
          style: const TextStyle(
            color: AppColors.ink,
            fontSize: 16,
            fontWeight: FontWeight.w600,
            letterSpacing: -0.2,
          ),
        ),
        const SizedBox(width: 8),
        Container(
          padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 2),
          decoration: BoxDecoration(
            color: AppColors.softWhite,
            borderRadius: BorderRadius.circular(999),
            border: Border.all(color: AppColors.silver),
          ),
          child: Text(
            '$count',
            style: const TextStyle(
              color: AppColors.mediumGraphite,
              fontSize: 11,
              fontWeight: FontWeight.w700,
            ),
          ),
        ),
      ],
    );
  }
}

class _EmptyBlock extends StatelessWidget {
  const _EmptyBlock({required this.message});
  final String message;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: AppColors.softWhite,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: AppColors.silver),
      ),
      child: Text(
        message,
        style: const TextStyle(
          color: AppColors.mediumGraphite,
          fontSize: 13,
          height: 1.4,
        ),
      ),
    );
  }
}

class _ErrorBlock extends StatelessWidget {
  const _ErrorBlock({required this.message, required this.onRetry});
  final String message;
  final VoidCallback onRetry;

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.all(16),
      decoration: BoxDecoration(
        color: AppColors.softWhite,
        borderRadius: BorderRadius.circular(16),
        border: Border.all(color: AppColors.silver),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Text(message,
              style:
                  const TextStyle(color: AppColors.darkGraphite, fontSize: 13)),
          const SizedBox(height: 8),
          TextButton(onPressed: onRetry, child: const Text('Retry')),
        ],
      ),
    );
  }
}

class _RoomCard extends StatelessWidget {
  const _RoomCard({
    required this.room,
    required this.scheduleLabel,
    required this.highlighted,
    required this.onCopyInvite,
    required this.onCancel,
  });

  final Map<String, dynamic> room;
  final String scheduleLabel;
  final bool highlighted;
  final VoidCallback onCopyInvite;
  final VoidCallback? onCancel;

  @override
  Widget build(BuildContext context) {
    final topic = (room['topic'] as String? ?? 'Untitled room').trim();
    final status = (room['status'] as String? ?? '').trim();
    final code = (room['room_code'] as String? ?? '').trim();
    final capacity = room['member_capacity'];
    final duration = room['duration_minutes'];
    final access = (room['access_mode'] as String? ?? '') == 'link'
        ? 'Link access'
        : 'Invite only';

    return GlassContainer(
      light: true,
      radius: 18,
      blurSigma: 14,
      backgroundOpacity: highlighted ? 0.82 : 0.68,
      borderOpacity: highlighted ? 1.0 : 0.9,
      padding: const EdgeInsets.all(14),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: <Widget>[
          Row(
            crossAxisAlignment: CrossAxisAlignment.start,
            children: <Widget>[
              Expanded(
                child: Text(
                  topic,
                  maxLines: 2,
                  overflow: TextOverflow.ellipsis,
                  style: const TextStyle(
                    color: AppColors.ink,
                    fontSize: 14.5,
                    fontWeight: FontWeight.w700,
                    height: 1.25,
                  ),
                ),
              ),
              const SizedBox(width: 8),
              _StatusPill(status: status),
            ],
          ),
          const SizedBox(height: 8),
          Text(
            scheduleLabel,
            style: const TextStyle(
                color: AppColors.darkGraphite,
                fontSize: 12.5,
                fontWeight: FontWeight.w500),
          ),
          const SizedBox(height: 4),
          Text(
            '$capacity members · $duration min · $access',
            style: const TextStyle(
                color: AppColors.mediumGraphite, fontSize: 12, height: 1.35),
          ),
          const SizedBox(height: 10),
          Row(
            children: <Widget>[
              Expanded(
                child: Text(
                  'Code: $code',
                  style: const TextStyle(
                      color: AppColors.ink,
                      fontSize: 12,
                      fontWeight: FontWeight.w600,
                      letterSpacing: 0.4),
                ),
              ),
              IconButton(
                onPressed: onCopyInvite,
                icon: const Icon(Icons.copy_outlined, size: 18),
                color: AppColors.primary,
                tooltip: 'Copy invite',
                visualDensity: VisualDensity.compact,
              ),
              if (onCancel != null)
                IconButton(
                  onPressed: onCancel,
                  icon: const Icon(Icons.close, size: 18),
                  color: AppColors.mediumGraphite,
                  tooltip: 'Cancel room',
                  visualDensity: VisualDensity.compact,
                ),
            ],
          ),
        ],
      ),
    );
  }
}

class _StatusPill extends StatelessWidget {
  const _StatusPill({required this.status});
  final String status;

  @override
  Widget build(BuildContext context) {
    final label = status.isEmpty ? 'room' : status;
    final isScheduled = status == 'scheduled' || status == 'waiting';
    return Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
      decoration: BoxDecoration(
        color: isScheduled
            ? AppColors.primary.withValues(alpha: 0.08)
            : AppColors.softWhite,
        borderRadius: BorderRadius.circular(999),
        border: Border.all(
            color: isScheduled
                ? AppColors.primary.withValues(alpha: 0.25)
                : AppColors.silver),
      ),
      child: Text(
        label,
        style: TextStyle(
          color: isScheduled ? AppColors.primary : AppColors.mediumGraphite,
          fontSize: 10.5,
          fontWeight: FontWeight.w700,
        ),
      ),
    );
  }
}
