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
import '../../core/widgets/water_loading_button.dart';
import '../home/lesson_config_sheet.dart';
import 'room_participant_screen.dart';

/// Rooms bottom drawer: create and manage classroom rooms.
class RoomsScreen extends StatefulWidget {
  const RoomsScreen({
    super.key,
    required this.config,
    required this.storage,
    this.onStartLesson,
  });

  final AppConfig config;
  final AppStorage storage;
  final void Function(String lessonId, {String? roomId})? onStartLesson;

  @override
  State<RoomsScreen> createState() => _RoomsScreenState();
}

class _RoomsScreenState extends State<RoomsScreen> {
  bool _loading = true;
  String? _error;
  List<Map<String, dynamic>> _scheduled = const <Map<String, dynamic>>[];
  List<Map<String, dynamic>> _recent = const <Map<String, dynamic>>[];
  String? _highlightRoomId;
  String? _myId;

  @override
  void initState() {
    super.initState();
    _loadRooms();
  }

  Future<Map<String, String>> _authHeaders() async {
    final token = widget.storage.token;
    if (token == null || token.isEmpty) {
      throw ApiException.fromEnvelope(
        statusCode: 401,
        body: const {
          'error': {
            'code': 'unauthorized',
            'message': 'Please sign in to use rooms.',
          }
        },
      );
    }
    return <String, String>{
      'Authorization': 'Bearer $token',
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
    return ApiException.fromEnvelope(
      statusCode: response.statusCode,
      body: _decodeBody(response),
    );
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
      final headers = await _authHeaders();
      final results = await Future.wait<http.Response>([
        http.get(widget.config.apiUri('/rooms'), headers: headers),
        http.get(widget.config.apiUri('/me'), headers: headers),
      ]);
      final response = results[0];
      final meRes = results[1];
      if (response.statusCode != 200) {
        throw _apiError(response);
      }
      final data = _decodeBody(response);
      String? myId;
      if (meRes.statusCode == 200) {
        final me = _decodeBody(meRes);
        final id = me['id']?.toString();
        if (id != null && id.isNotEmpty) myId = id;
      }
      if (!mounted) return;
      setState(() {
        _scheduled = _roomList(data['scheduled']);
        _recent = _roomList(data['recent']);
        _myId = myId ?? _myId;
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
          lessonConfig,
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
    Map<String, dynamic>? lessonConfig,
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
          if (lessonConfig != null) 'lesson_config': lessonConfig,
        }),
      );
      if (response.statusCode != 200) {
        final err = _apiError(response);
        return friendlyErrorMessage(err);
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

  String _formatSchedule(Map<String, dynamic> room) {
    final raw = room['scheduled_start_at'] ?? room['scheduled_start'] ?? room['scheduled_at'] ?? room['start_time'];
    if (raw is String && raw.isNotEmpty) {
      final dt = DateTime.tryParse(raw)?.toLocal();
      if (dt != null) {
        final h = dt.hour % 12 == 0 ? 12 : dt.hour % 12;
        final m = dt.minute.toString().padLeft(2, '0');
        final ampm = dt.hour >= 12 ? 'PM' : 'AM';
        return '${dt.day}/${dt.month}/${dt.year} $h:$m $ampm';
      }
    }
    return 'No schedule';
  }

  String _inviteLink(String code) {
    String base = 'https://mingbai.vantlabltd.com';
    try {
      final uri = Uri.base;
      if (uri.scheme == 'http' || uri.scheme == 'https') {
        final origin = uri.origin;
        if (origin.isNotEmpty && origin != 'null') base = origin;
      }
    } catch (_) {}
    return '$base/?join=${Uri.encodeComponent(code)}';
  }

  Future<void> _showRoomCreated(Map<String, dynamic> room) async {
    final code = (room['room_code'] as String? ?? '').trim();
    final topic = (room['topic'] as String? ?? 'Room').trim();
    final when = _formatSchedule(room);
    final inviteLink = _inviteLink(code);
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
                      style: TextStyle(color: AppColors.mediumGraphite, fontSize: 11, fontWeight: FontWeight.w700, letterSpacing: 0.8),
                    ),
                    const SizedBox(height: 4),
                    SelectableText(code, style: const TextStyle(color: AppColors.ink, fontSize: 20, fontWeight: FontWeight.w700, letterSpacing: 1.2)),
                    const SizedBox(height: 10),
                    const Text('INVITE LINK', style: TextStyle(color: AppColors.mediumGraphite, fontSize: 11, fontWeight: FontWeight.w700, letterSpacing: 0.8)),
                    const SizedBox(height: 4),
                    SelectableText(inviteLink, style: const TextStyle(color: AppColors.primary, fontSize: 13, height: 1.4)),
                  ],
                ),
              ),
            ],
          ),
          actions: <Widget>[
            TextButton(
              onPressed: () async {
                await Clipboard.setData(ClipboardData(text: inviteLink));
                if (context.mounted) {
                  ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Invite link copied')));
                }
              },
              child: const Text('Copy invite link'),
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
    final inviteLink = _inviteLink(code);
    await Clipboard.setData(ClipboardData(text: inviteLink));
    if (!mounted) return;
    ScaffoldMessenger.of(context).showSnackBar(
      const SnackBar(content: Text('Invite link copied')),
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

  Future<void> _joinWithCode(String code) async {
    final trimmed = code.trim();
    if (trimmed.isEmpty) return;
    try {
      final response = await http.post(
        widget.config.apiUri('/rooms/join'),
        headers: await _authHeaders(),
        body: convert.jsonEncode(<String, dynamic>{'room_code': trimmed}),
      );
      if (response.statusCode != 200) throw _apiError(response);
      final data = _decodeBody(response);
      var room = (data['room'] as Map?)?.cast<String, dynamic>() ?? <String, dynamic>{};
      if (room.isEmpty) {
        final topId = (data['id'] ?? data['room_id'])?.toString() ?? '';
        if (topId.isNotEmpty) room = Map<String, dynamic>.from(data);
      }
      try {
        await _loadRooms();
      } catch (_) {
        // non-fatal: we can still open the joined room
      }
      if (!mounted) return;
      if (room.isEmpty || (room['id'] as String? ?? '').isEmpty) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('Joined room. Open it from your rooms list.')),
        );
        return;
      }
      try {
        await _openRoom(room);
      } catch (_) {
        // Join already succeeded; avoid a false "something went wrong".
        if (!mounted) return;
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(content: Text('Joined room. Open it from your rooms list.')),
        );
      }
    } catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context)
          .showSnackBar(SnackBar(content: Text(friendlyErrorMessage(e))));
    }
  }

  Future<void> _startRoom(Map<String, dynamic> room) async {
    final roomId = room['id'] as String? ?? '';
    if (roomId.isEmpty) return;
    try {
      final response = await http.post(
        widget.config.apiUri('/rooms/$roomId/start'),
        headers: await _authHeaders(),
      );
      if (response.statusCode != 200) throw _apiError(response);
      final data = _decodeBody(response);
      await _loadRooms();
      if (!mounted) return;
      // Ensure room-owned tutor session is started for room mode.
      try {
        await http.post(
          widget.config.apiUri('/rooms/$roomId/ai/start'),
          headers: await _authHeaders(),
        );
      } catch (_) {}
      if (!mounted) return;
      final roomMap = (data['room'] as Map?)?.cast<String, dynamic>() ?? <String, dynamic>{...room, 'id': roomId, 'status': 'live'};
      await Navigator.of(context).push(
        MaterialPageRoute<void>(
          builder: (_) => RoomParticipantScreen(
            config: widget.config,
            storage: widget.storage,
            room: roomMap,
          ),
        ),
      );
      await _loadRooms();
    } catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context)
          .showSnackBar(SnackBar(content: Text(friendlyErrorMessage(e))));
    }
  }

  Future<void> _endRoom(Map<String, dynamic> room) async {
    final roomId = room['id'] as String? ?? '';
    if (roomId.isEmpty) return;
    try {
      final response = await http.post(
        widget.config.apiUri('/rooms/$roomId/end'),
        headers: await _authHeaders(),
      );
      if (response.statusCode != 200) throw _apiError(response);
      await _loadRooms();
    } catch (e) {
      if (!mounted) return;
      ScaffoldMessenger.of(context)
          .showSnackBar(SnackBar(content: Text(friendlyErrorMessage(e))));
    }
  }

  Future<void> _openRoom(Map<String, dynamic> room) async {
    final status = (room['status'] as String? ?? '').trim().toLowerCase();
    final role = await _myRole(room);
    if (!mounted) return;
    final hostId = (room['host_student_id'] as String? ?? '').trim();
    final isHost = role == 'host' || (_myId != null && _myId!.isNotEmpty && hostId == _myId);
    final isLive = status == 'live';
    final ended = status == 'ended' || status == 'completed' || status == 'cancelled';

    if (isHost && (isLive || ended)) {
      // Room-owned classroom (independent from 1:1 lessons).
      if (isLive) {
        try {
          await http.post(
            widget.config.apiUri('/rooms/${room['id']}/ai/start'),
            headers: await _authHeaders(),
          );
        } catch (_) {}
      }
      if (!mounted) return;
      await Navigator.of(context).push(
        MaterialPageRoute<void>(
          builder: (_) => RoomParticipantScreen(
            config: widget.config,
            storage: widget.storage,
            room: room,
          ),
        ),
      );
      await _loadRooms();
      return;
    }

    if (!isHost && isLive) {
      await Navigator.of(context).push(
        MaterialPageRoute<void>(
          builder: (_) => RoomParticipantScreen(
            config: widget.config,
            storage: widget.storage,
            room: room,
          ),
        ),
      );
      await _loadRooms();
      return;
    }

    if (!isHost && !isLive) {
      await showDialog<void>(
        context: context,
        builder: (context) => AlertDialog(
          title: const Text('Class not active'),
          content: const Text('This class is not active right now. Please wait for the host to start or continue the session.'),
          actions: [
            TextButton(onPressed: () => Navigator.of(context).pop(), child: const Text('OK')),
          ],
        ),
      );
      return;
    }

    await _showMembers(room);
  }

  Future<String?> _myRole(Map<String, dynamic> room) async {
    try {
      final me = await http.get(widget.config.apiUri('/me'),
          headers: await _authHeaders());
      if (me.statusCode != 200) return null;
      final meData = _decodeBody(me);
      final myId = meData['id'] as String?;
      if (myId != null && myId == room['host_student_id']) return 'host';
      if (myId != null) return 'participant';
    } catch (_) {}
    return null;
  }

  Future<void> _showMembers(Map<String, dynamic> room) async {
    final roomId = room['id'] as String? ?? '';
    if (roomId.isEmpty) return;
    try {
      final response = await http.get(widget.config.apiUri('/rooms/$roomId/members'), headers: await _authHeaders());
      if (response.statusCode != 200) throw _apiError(response);
      final data = _decodeBody(response);
      final members = (data['members'] as List? ?? const <dynamic>[])
          .whereType<Map<Object?, Object?>>()
          .map((m) => Map<String, dynamic>.from(m))
          .toList();
      if (!mounted) return;
      await showDialog<void>(
        context: context,
        barrierColor: Colors.black.withValues(alpha: 0.25),
        builder: (context) {
          return Center(
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 420),
              child: Padding(
                padding: const EdgeInsets.all(20),
                child: Material(
                  color: Colors.transparent,
                  child: Container(
                    padding: const EdgeInsets.fromLTRB(20, 18, 20, 16),
                    decoration: BoxDecoration(
                      color: Colors.white.withValues(alpha: 0.88),
                      borderRadius: BorderRadius.circular(28),
                      border: Border.all(color: Colors.white.withValues(alpha: 0.9)),
                      boxShadow: [BoxShadow(color: Colors.black.withValues(alpha: 0.10), blurRadius: 40, offset: const Offset(0, 18))],
                    ),
                    child: Column(
                      mainAxisSize: MainAxisSize.min,
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Row(children: [
                          const Expanded(child: Text('Participants', style: TextStyle(color: Color(0xFF111827), fontSize: 20, fontWeight: FontWeight.w700, letterSpacing: -0.2))),
                          Container(
                            padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
                            decoration: BoxDecoration(color: const Color(0xFFF3F4F6), borderRadius: BorderRadius.circular(999)),
                            child: Text('${members.length} joined', style: const TextStyle(color: Color(0xFF374151), fontSize: 12, fontWeight: FontWeight.w600)),
                          ),
                        ]),
                        const SizedBox(height: 6),
                        const Text('People in this classroom', style: TextStyle(color: Color(0xFF6B7280), fontSize: 13)),
                        const SizedBox(height: 16),
                        if (members.isEmpty)
                          Container(width: double.infinity, padding: const EdgeInsets.all(18), decoration: BoxDecoration(color: const Color(0xFFF9FAFB), borderRadius: BorderRadius.circular(18), border: Border.all(color: const Color(0xFFE5E7EB))),
                            child: const Text('No participants yet.', style: TextStyle(color: Color(0xFF6B7280))))
                        else
                          ConstrainedBox(constraints: const BoxConstraints(maxHeight: 320), child: ListView.separated(shrinkWrap: true, itemCount: members.length, separatorBuilder: (_, __) => const SizedBox(height: 10), itemBuilder: (context, i) {
                            final m = members[i];
                            final name = (m['display_name'] as String?) ?? 'Student';
                            final role = (m['role'] as String?) ?? 'participant';
                            final status = (m['status'] as String?) ?? '';
                            final initial = name.trim().isNotEmpty ? name.trim()[0].toUpperCase() : '?';
                            final joined = status.toLowerCase() == 'joined';
                            return Container(padding: const EdgeInsets.symmetric(horizontal: 12, vertical: 12), decoration: BoxDecoration(color: Colors.white.withValues(alpha: 0.72), borderRadius: BorderRadius.circular(18), border: Border.all(color: const Color(0xFFEAECEF))),
                              child: Row(children: [
                                CircleAvatar(radius: 18, backgroundColor: const Color(0xFF111827), child: Text(initial, style: const TextStyle(color: Colors.white, fontWeight: FontWeight.w700))),
                                const SizedBox(width: 12),
                                Expanded(child: Column(crossAxisAlignment: CrossAxisAlignment.start, children: [
                                  Text(name, style: const TextStyle(color: Color(0xFF111827), fontSize: 14, fontWeight: FontWeight.w600)),
                                  const SizedBox(height: 2),
                                  Text('$role${status.isNotEmpty ? " · $status" : ""}', style: const TextStyle(color: Color(0xFF6B7280), fontSize: 12)),
                                ])),
                                Container(width: 8, height: 8, decoration: BoxDecoration(color: joined ? const Color(0xFF34C759) : const Color(0xFFD1D5DB), borderRadius: BorderRadius.circular(99))),
                              ]));
                          })),
                        const SizedBox(height: 16),
                        Align(alignment: Alignment.centerRight, child: TextButton(onPressed: () => Navigator.of(context).pop(), child: const Text('Close', style: TextStyle(color: Color(0xFF111827), fontWeight: FontWeight.w600)))),
                      ],
                    ),
                  ),
                ),
              ),
            ),
          );
        },
      );
    } catch (e) {
      if (mounted) ScaffoldMessenger.of(context).showSnackBar(SnackBar(content: Text('$e')));
    }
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
          const SizedBox(height: 10),
          _JoinRoomRow(onJoin: _joinWithCode),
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
                Builder(builder: (context) {
                  final role = (room['role'] as String? ?? '').toLowerCase();
                  final status = (room['status'] as String? ?? '').toLowerCase();
                  final hostId = (room['host_student_id'] as String? ?? '');
                  final isHost = role == 'host' || (_myId != null && _myId!.isNotEmpty && hostId == _myId);
                  final isLive = status == 'live';
                  return _RoomCard(
                    room: room,
                    scheduleLabel: _formatSchedule(room),
                    highlighted: room['id'] == _highlightRoomId,
                    onCopyInvite: () => _copyInvite(room),
                    onCancel: isHost ? () => _cancelRoom(room) : null,
                    onStart: isHost && !isLive ? () => _startRoom(room) : null,
                    onOpen: (!isHost || isLive) ? () => _openRoom(room) : null,
                    onMembers: () => _showMembers(room),
                  );
                }),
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
                Builder(builder: (context) {
                  final role = (room['role'] as String? ?? '').toLowerCase();
                  final status = (room['status'] as String? ?? '').toLowerCase();
                  final hostId = (room['host_student_id'] as String? ?? '');
                  final isHost = role == 'host' || (_myId != null && _myId!.isNotEmpty && hostId == _myId);
                  final isLive = status == 'live';
                  final ended = status == 'ended' || status == 'completed' || status == 'cancelled';
                  final hasLesson = (room['lesson_id']?.toString().isNotEmpty ?? false);
                  final canOpenParticipant = !isHost && isLive && hasLesson;
                  return _RoomCard(
                    room: room,
                    scheduleLabel: _formatSchedule(room),
                    highlighted: room['id'] == _highlightRoomId,
                    onCopyInvite: () => _copyInvite(room),
                    onCancel: null,
                    onStart: isHost && !isLive && hasLesson && ended ? () => _openRoom(room) : null,
                    onOpen: (isHost && isLive && hasLesson) || canOpenParticipant ? () => _openRoom(room) : null,
                    onMembers: () => _showMembers(room),
                    onEnd: isLive && isHost ? () => _endRoom(room) : null,
                  );
                }),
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

class _JoinRoomRow extends StatefulWidget {
  const _JoinRoomRow({required this.onJoin});
  final Future<void> Function(String code) onJoin;
  @override
  State<_JoinRoomRow> createState() => _JoinRoomRowState();
}

class _JoinRoomRowState extends State<_JoinRoomRow> {
  final TextEditingController _controller = TextEditingController();
  bool _joining = false;
  @override
  void dispose() {
    _controller.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    return Row(
      children: [
        Expanded(
          child: TextField(
            controller: _controller,
            textCapitalization: TextCapitalization.characters,
            style: const TextStyle(color: AppColors.ink),
            decoration: InputDecoration(
              hintText: 'Enter room code',
              hintStyle: const TextStyle(color: AppColors.mediumGraphite),
              filled: true,
              fillColor: AppColors.softWhite,
              contentPadding:
                  const EdgeInsets.symmetric(horizontal: 14, vertical: 12),
              border: OutlineInputBorder(
                  borderRadius: BorderRadius.circular(14),
                  borderSide: const BorderSide(color: AppColors.silver)),
              enabledBorder: OutlineInputBorder(
                  borderRadius: BorderRadius.circular(14),
                  borderSide: const BorderSide(color: AppColors.silver)),
            ),
          ),
        ),
        const SizedBox(width: 8),
        FilledButton(
          onPressed: _joining
              ? null
              : () async {
                  setState(() => _joining = true);
                  try {
                    await widget.onJoin(_controller.text);
                  } finally {
                    if (mounted) setState(() => _joining = false);
                  }
                },
          child: _joining
              ? const SizedBox(
                  width: 16,
                  height: 16,
                  child: CircularProgressIndicator(strokeWidth: 2))
              : const Text('Join'),
        ),
      ],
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
    this.onStart,
    this.onOpen,
    this.onMembers,
    this.onEnd,
  });

  final Map<String, dynamic> room;
  final String scheduleLabel;
  final bool highlighted;
  final VoidCallback onCopyInvite;
  final VoidCallback? onCancel;
  final Future<void> Function()? onStart;
  final VoidCallback? onOpen;
  final VoidCallback? onMembers;
  final VoidCallback? onEnd;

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
          Text(
            'Code: $code',
            style: const TextStyle(
                color: AppColors.ink,
                fontSize: 12,
                fontWeight: FontWeight.w600,
                letterSpacing: 0.4),
          ),
          const SizedBox(height: 8),
          Wrap(
            spacing: 8,
            runSpacing: 8,
            children: [
              if (onStart != null)
                _StartSessionButton(
                  label: (status == 'live' || status == 'ended' || status == 'completed') ? 'Continue session' : 'Start session',
                  onPressed: onStart!,
                ),
              if (onOpen != null)
                FilledButton(
                    onPressed: onOpen,
                    style: FilledButton.styleFrom(backgroundColor: AppColors.primary, foregroundColor: Colors.white),
                    child: Text(status == 'live' ? 'Continue session' : 'Open')),
              if (onMembers != null)
                OutlinedButton(
                    onPressed: onMembers,
                    style: OutlinedButton.styleFrom(foregroundColor: AppColors.primary, side: const BorderSide(color: AppColors.primary)),
                    child: const Text('Participants')),
              OutlinedButton(
                  onPressed: onCopyInvite,
                  style: OutlinedButton.styleFrom(foregroundColor: AppColors.primary, side: const BorderSide(color: AppColors.primary)),
                  child: const Text('Copy invite')),
              if (onEnd != null)
                OutlinedButton(
                    onPressed: onEnd,
                    style: OutlinedButton.styleFrom(foregroundColor: const Color(0xFFB24A4A), side: const BorderSide(color: Color(0xFFB24A4A))),
                    child: const Text('End')),
              if (onCancel != null)
                OutlinedButton(
                    onPressed: onCancel,
                    style: OutlinedButton.styleFrom(foregroundColor: const Color(0xFFB24A4A), side: const BorderSide(color: Color(0xFFB24A4A))),
                    child: const Text('Cancel')),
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


class _StartSessionButton extends StatefulWidget {
  const _StartSessionButton({required this.label, required this.onPressed});
  final String label;
  final Future<void> Function() onPressed;

  @override
  State<_StartSessionButton> createState() => _StartSessionButtonState();
}

class _StartSessionButtonState extends State<_StartSessionButton> {
  bool _loading = false;

  Future<void> _handle() async {
    if (_loading) return;
    setState(() => _loading = true);
    try {
      await widget.onPressed();
    } finally {
      if (mounted) setState(() => _loading = false);
    }
  }

  @override
  Widget build(BuildContext context) {
    return SizedBox(
      height: 40,
      child: WaterLoadingButton(
        label: widget.label,
        loading: _loading,
        onPressed: _loading ? null : _handle,
        expand: false,
        minHeight: 40,
        fontSize: 13,
      ),
    );
  }
}
