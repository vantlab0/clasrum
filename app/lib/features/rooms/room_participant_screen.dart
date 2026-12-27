import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:flutter/rendering.dart';
import 'package:record/record.dart';
import 'package:web_socket_channel/web_socket_channel.dart';

import '../../blackboard/blackboard.dart';
import '../../core/config.dart';
import '../../core/storage.dart';
import '../../core/theme.dart';
import '../live/ai_pcm_player.dart';
import '../live/student_board_controller.dart';

class RoomParticipantScreen extends StatefulWidget {
  const RoomParticipantScreen({
    super.key,
    required this.config,
    required this.storage,
    required this.room,
  });

  final AppConfig config;
  final AppStorage storage;
  final Map<String, dynamic> room;

  @override
  State<RoomParticipantScreen> createState() => _RoomParticipantScreenState();
}

class _RoomParticipantScreenState extends State<RoomParticipantScreen> {
  WebSocketChannel? _channel;
  StreamSubscription<dynamic>? _sub;
  final BlackboardController _board = BlackboardController();
  late final StudentBoardController _studentBoard;
  final GlobalKey _boardCaptureKey = GlobalKey();
  final AiPcmPlayer _player = AiPcmPlayer();
  String _status = 'Connecting...';
  bool _speaking = false;
  bool _listening = true;
  int _participantCount = 0;
  String? _roomStatus;
  String? _lessonId;
  bool _ended = false;
  bool _playerReady = false;
  final AudioRecorder _recorder = AudioRecorder();
  StreamSubscription<Uint8List>? _micSub;
  bool _micActive = false;
  bool _requestingMic = false;
  String? _leaseId;
  String _speakingStatus = 'Microphone available';
  Timer? _leaseRenewTimer;
  bool _drawMode = false;
  bool _pendingBoardSubmission = false;
  bool _submittingBoard = false;
  final List<List<Offset>> _localStrokes = <List<Offset>>[];

  @override
  void initState() {
    super.initState();
    _studentBoard = StudentBoardController(
      sendOp: (_) {},
      document: () => _board.document,
    );
    _participantCount = (widget.room['participant_count'] as num?)?.toInt() ?? 0;
    _roomStatus = widget.room['status'] as String?;
    _lessonId = widget.room['lesson_id'] as String?;
    _connect();
  }

  Future<void> _ensurePlayer(int sampleRate) async {
    if (_playerReady) return;
    await _player.setup(sampleRate: sampleRate, feedThresholdFrames: sampleRate ~/ 3);
    _playerReady = true;
  }

  void _connect() {
    final token = widget.storage.token;
    if (token == null) {
      setState(() => _status = 'Sign in required');
      return;
    }
    final roomId = widget.room['id'] as String? ?? '';
    final uri = widget.config.roomSocketUri(roomId, token: token);
    _channel = WebSocketChannel.connect(uri);
    _sub = _channel!.stream.listen(_onData, onError: (_) {
      if (mounted && !_ended) setState(() => _status = 'Connection error');
    }, onDone: () {
      if (mounted && !_ended) setState(() => _status = 'Disconnected');
    });
  }

  Future<void> _onData(dynamic data) async {
    if (data is! String) return;
    final decoded = jsonDecode(data);
    if (decoded is! Map) return;
    final msg = decoded.cast<String, dynamic>();
    final type = msg['type'] as String? ?? '';
    switch (type) {
      case 'room.connected':
        setState(() {
          _status = 'Connected';
          _roomStatus = msg['room_status'] as String? ?? _roomStatus;
          _lessonId = msg['lesson_id'] as String? ?? _lessonId;
          _participantCount = (msg['participant_count'] as num?)?.toInt() ?? _participantCount;
        });
        break;
      case 'room.speaking_state':
        final active = msg['active'] == true;
        final name = msg['display_name'] as String?;
        setState(() {
          _speakingStatus = active ? '${name ?? "Someone"} is currently speaking' : 'Microphone available';
        });
        break;
      case 'room.speaking_granted':
        _leaseId = msg['lease_id'] as String? ?? _leaseId;
        _startLeaseRenew();
        await _startMic();
        break;
      case 'room.speaking_denied':
        setState(() {
          _requestingMic = false;
          _speakingStatus = (msg['message'] as String?) ?? 'Microphone is busy';
        });
        break;
      case 'board.snapshot':
        final board = msg['board'];
        if (board is Map) {
          final b = board.cast<String, dynamic>();
          final snap = b['snapshot'];
          BoardDocument doc = BoardDocument.empty();
          if (snap is Map) {
            doc = BoardDocument.fromJson(snap.cast<String, dynamic>());
          }
          final events = (b['events'] as List?) ?? const [];
          final parsed = <BoardEvent>[];
          for (final e in events) {
            if (e is Map) parsed.add(BoardEvent.fromJson(e.cast<String, dynamic>()));
          }
          _board.loadSnapshot(doc);
          if (parsed.isNotEmpty) _board.enqueueAll(parsed);
        }
        break;
      case 'board.event':
        final event = msg['event'];
        if (event is Map) {
          _board.enqueue(BoardEvent.fromJson(event.cast<String, dynamic>()));
        }
        break;
      case 'board.events':
        final events = msg['events'];
        if (events is List) {
          final parsed = <BoardEvent>[];
          for (final e in events) {
            if (e is Map) parsed.add(BoardEvent.fromJson(e.cast<String, dynamic>()));
          }
          if (parsed.isNotEmpty) _board.enqueueAll(parsed);
        }
        break;
      case 'audio.delta':
        final b64 = msg['data'] as String?;
        if (b64 != null && b64.isNotEmpty) {
          final sampleRate = (msg['sample_rate'] as num?)?.toInt() ?? 24000;
          await _ensurePlayer(sampleRate);
          final bytes = base64Decode(b64);
          final data = bytes.buffer.asByteData();
          final samples = Int16List(bytes.length ~/ 2);
          for (var i = 0; i < samples.length; i++) {
            samples[i] = data.getInt16(i * 2, Endian.little);
          }
          await _player.feed(samples);
        }
        break;
      case 'audio.done':
      case 'audio.truncated':
        await _player.stop();
        break;
      case 'teacher.state':
        if (mounted) {
          setState(() {
            _speaking = msg['speaking'] == true;
            _listening = msg['listening'] == true;
          });
        }
        break;
      case 'lesson.state':
      case 'room.ended':
      case 'session.ended':
        if (type == 'room.ended' || type == 'session.ended' || (msg['lesson'] is Map && ((msg['lesson'] as Map)['status'] == 'completed'))) {
          if (mounted) {
            setState(() { _ended = true; _status = 'Class ended'; _speaking = false; });
          }
          await _releaseMic();
          await _player.stop();
        }
        break;
      case 'error':
        if (mounted) setState(() => _status = (msg['message'] as String?) ?? 'Error');
        break;
      default:
        break;
    }
  }

  Future<void> _requestMic() async {
    if (_micActive || _requestingMic) {
      await _releaseMic();
      return;
    }
    setState(() => _requestingMic = true);
    _channel?.sink.add(jsonEncode({'type': 'speaking.request'}));
  }

  Future<void> _startMic() async {
    try {
      final ok = await _recorder.hasPermission();
      if (!ok) {
        setState(() { _requestingMic = false; _speakingStatus = 'Microphone permission denied'; });
        return;
      }
      final stream = await _recorder.startStream(const RecordConfig(encoder: AudioEncoder.pcm16bits, sampleRate: 16000, numChannels: 1));
      _micSub = stream.listen((data) {
        if (_leaseId != null) {
          _channel?.sink.add(data);
        }
      });
      setState(() { _micActive = true; _requestingMic = false; _speakingStatus = 'You are speaking'; });
    } catch (_) {
      setState(() { _requestingMic = false; _speakingStatus = 'Could not start microphone'; });
    }
  }

  void _startLeaseRenew() {
    _leaseRenewTimer?.cancel();
    _leaseRenewTimer = Timer.periodic(const Duration(seconds: 8), (_) {
      final id = _leaseId;
      if (id == null) return;
      _channel?.sink.add(jsonEncode({'type': 'speaking.renew', 'lease_id': id}));
    });
  }

  Future<void> _releaseMic() async {
    _leaseRenewTimer?.cancel();
    _leaseRenewTimer = null;
    try { await _micSub?.cancel(); } catch (_) {}
    _micSub = null;
    try { if (await _recorder.isRecording()) await _recorder.stop(); } catch (_) {}
    final leaseId = _leaseId;
    _leaseId = null;
    if (leaseId != null) {
      _channel?.sink.add(jsonEncode({'type': 'speaking.release', 'lease_id': leaseId}));
    }
    if (mounted) setState(() { _micActive = false; _requestingMic = false; });
  }

  Offset _worldOf(Offset local) {
    return local; // simplified; board is rendered in view coordinates
  }

  Future<void> _submitBoardWriting() async {
    if (_submittingBoard || !_pendingBoardSubmission) return;
    setState(() => _submittingBoard = true);
    try {
      final boundary = _boardCaptureKey.currentContext?.findRenderObject() as RenderRepaintBoundary?;
      if (boundary == null) throw Exception('no boundary');
      await Future<void>.delayed(const Duration(milliseconds: 120));
      final image = await boundary.toImage(pixelRatio: 1.0);
      final byteData = await image.toByteData(format: ui.ImageByteFormat.png);
      if (byteData == null) throw Exception('no image');
      final bytes = byteData.buffer.asUint8List();
      if (bytes.length > 1500000) throw Exception('too large');
      final b64 = base64Encode(bytes);
      _channel?.sink.add(jsonEncode({'type': 'board.student_snapshot', 'image_base64': b64}));
      if (!mounted) return;
      setState(() { _submittingBoard = false; _pendingBoardSubmission = false; });
    } catch (_) {
      if (!mounted) return;
      setState(() => _submittingBoard = false);
      ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Could not submit board writing. Please try again.')));
    }
  }

  Future<void> _leave() async {
    await _releaseMic();
    try { _channel?.sink.add(jsonEncode({'type': 'room.leave'})); } catch (_) {}
    await _sub?.cancel();
    await _channel?.sink.close();
    try { await _player.release(); } catch (_) {}
    if (mounted) Navigator.of(context).pop();
  }

  @override
  void dispose() {
    _leaseRenewTimer?.cancel();
    _micSub?.cancel();
    _recorder.dispose();
    _sub?.cancel();
    _channel?.sink.close();
    _player.release();
    _studentBoard.dispose();
    _board.dispose();
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final topic = (widget.room['topic'] as String?) ?? 'Classroom';
    return Scaffold(
      backgroundColor: AppColors.background,
      appBar: AppBar(
        title: Text(topic, maxLines: 1, overflow: TextOverflow.ellipsis),
        actions: [TextButton(onPressed: _leave, child: const Text('Leave'))],
      ),
      body: Column(
        children: [
          Padding(
            padding: const EdgeInsets.fromLTRB(16, 8, 16, 8),
            child: Row(
              children: [
                Expanded(child: Text(_status, style: const TextStyle(color: AppColors.mediumGraphite))),
                Text(
                  '${_speaking ? "Tutor speaking" : (_listening ? "Listening" : "Live")} · $_participantCount participants',
                  style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 12),
                ),
              ],
            ),
          ),
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 4),
            child: Row(
              children: [
                Expanded(child: Text(_speakingStatus, style: const TextStyle(color: AppColors.mediumGraphite, fontSize: 12))),
                FilledButton.icon(
                  onPressed: _ended ? null : _requestMic,
                  icon: Icon(_micActive ? Icons.mic_off : Icons.mic),
                  label: Text(_micActive ? 'Release mic' : (_requestingMic ? 'Requesting...' : 'Speak')),
                ),
              ],
            ),
          ),
          Padding(
            padding: const EdgeInsets.symmetric(horizontal: 16, vertical: 4),
            child: Row(
              children: [
                OutlinedButton.icon(
                  onPressed: _ended ? null : () => setState(() => _drawMode = !_drawMode),
                  icon: Icon(_drawMode ? Icons.edit_off : Icons.edit),
                  label: Text(_drawMode ? 'Drawing on' : 'Draw'),
                ),
                const SizedBox(width: 8),
                FilledButton.icon(
                  onPressed: (!_drawMode || _ended || !_pendingBoardSubmission || _submittingBoard) ? null : _submitBoardWriting,
                  icon: _submittingBoard
                      ? const SizedBox(width: 16, height: 16, child: CircularProgressIndicator(strokeWidth: 2))
                      : const Icon(Icons.check, color: Colors.white),
                  label: Text(_submittingBoard ? 'Submitting...' : 'Submit'),
                ),
                const SizedBox(width: 8),
                if (_drawMode)
                  const Expanded(child: Text('Draw, then tap check to submit to AI.', style: TextStyle(fontSize: 12, color: AppColors.mediumGraphite))),
              ],
            ),
          ),
          if (_ended)
            const Padding(
              padding: EdgeInsets.all(12),
              child: Text('This classroom has ended.', style: TextStyle(color: AppColors.darkGraphite)),
            ),
          Expanded(
            child: Padding(
              padding: const EdgeInsets.all(12),
              child: ClipRRect(
                borderRadius: BorderRadius.circular(16),
                child: ColoredBox(
                  color: Colors.white,
                  child: RepaintBoundary(
                    key: _boardCaptureKey,
                    child: GestureDetector(
                      onPanStart: _drawMode ? (d) {
                        _studentBoard.pointerDown(_worldOf(d.localPosition));
                      } : null,
                      onPanUpdate: _drawMode ? (d) {
                        _studentBoard.pointerMove(_worldOf(d.localPosition));
                      } : null,
                      onPanEnd: _drawMode ? (_) {
                        final pts = List<Offset>.from(_studentBoard.pendingPoints);
                        _studentBoard.pointerUp();
                        if (pts.length > 1) _localStrokes.add(pts);
                        setState(() => _pendingBoardSubmission = true);
                      } : null,
                      child: Stack(
                        children: [
                          BlackboardView(controller: _board),
                          Positioned.fill(
                            child: IgnorePointer(
                              ignoring: !_drawMode,
                              child: CustomPaint(painter: _StrokePainter(_studentBoard, _localStrokes)),
                            ),
                          ),
                        ],
                      ),
                    ),
                  ),
                ),
              ),
            ),
          ),
        ],
      ),
    );
  }
}


class _StrokePainter extends CustomPainter {
  _StrokePainter(this.controller, this.committed) : super(repaint: controller);
  final StudentBoardController controller;
  final List<List<Offset>> committed;
  @override
  void paint(Canvas canvas, Size size) {
    final paint = Paint()
      ..color = controller.color
      ..style = PaintingStyle.stroke
      ..strokeWidth = controller.width
      ..strokeCap = StrokeCap.round
      ..strokeJoin = StrokeJoin.round;
    for (final stroke in committed) {
      if (stroke.length < 2) continue;
      final path = Path()..moveTo(stroke.first.dx, stroke.first.dy);
      for (final p in stroke.skip(1)) { path.lineTo(p.dx, p.dy); }
      canvas.drawPath(path, paint);
    }
    final pts = controller.pendingPoints;
    if (pts.length > 1) {
      final path = Path()..moveTo(pts.first.dx, pts.first.dy);
      for (final p in pts.skip(1)) { path.lineTo(p.dx, p.dy); }
      canvas.drawPath(path, paint);
    }
  }
  @override
  bool shouldRepaint(covariant _StrokePainter oldDelegate) => true;
}
