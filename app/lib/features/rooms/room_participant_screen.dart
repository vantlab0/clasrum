import 'dart:async';
import 'dart:convert';
import 'dart:math' as math;
import 'dart:typed_data';
import 'dart:ui' as ui;

import 'package:flutter/material.dart';
import 'package:flutter/foundation.dart';
import 'package:flutter/services.dart';
import 'package:flutter/rendering.dart';
import 'package:record/record.dart';
import 'package:http/http.dart' as http;
import 'package:web_socket_channel/web_socket_channel.dart';

import '../../blackboard/blackboard.dart';
import '../../blackboard/model/board_transform.dart';
import '../../blackboard/runtime/board_viewport_controller.dart';
import '../../core/config.dart';
import '../../core/storage.dart';
import '../live/ai_pcm_player.dart';
import '../live/student_board_controller.dart';
import '../live/student_toolbar.dart';
import '../live/widgets/tutor_avatar_overlay.dart';
import '../live/widgets/tutor_avatar_bridge.dart';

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

class _RoomParticipantScreenState extends State<RoomParticipantScreen>
    with TickerProviderStateMixin {
  WebSocketChannel? _channel;
  StreamSubscription<dynamic>? _sub;
  final BlackboardController _board = BlackboardController();
  late final StudentBoardController _studentBoard;
  late final BoardViewportController _viewportController;
  final GlobalKey _boardCaptureKey = GlobalKey();
  final AiPcmPlayer _player = AiPcmPlayer();
  String _status = 'Connecting...';
  String _role = 'participant';
  bool _speaking = false;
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
  bool _someoneElseSpeaking = false;
  Timer? _leaseRenewTimer;
  DateTime? _lastVoiceAt;
  bool _speechDetected = false;
  Timer? _silenceTimer;
  static const Duration _silenceAutoMuteAfter = Duration(milliseconds: 1400);
  static const Duration _maxSpeakDuration = Duration(seconds: 20);
  bool _drawMode = false;
  bool _pendingBoardSubmission = false;
  bool _submittingBoard = false;
  Size _lastViewportSize = const Size(1280, 720);
  int _lastSequence = 0;
  bool _manualLeave = false;
  Timer? _reconnectTimer;
  int _reconnectAttempts = 0;
  bool _boundsSyncScheduled = false;
  bool _boundsSyncFollow = false;
  Timer? _roomPollTimer;
  bool _waitingForHost = false;

  @override
  void initState() {
    super.initState();
    _viewportController = BoardViewportController(tickerProvider: this);
    _studentBoard = StudentBoardController(
      sendOp: _sendStudentOp,
      document: () => _board.document,
    );
    _studentBoard.addListener(_onStudentBoardChanged);
    // Mirror the host live screen: keep the viewport extent/content bounds in
    // sync and follow new content, otherwise measured bounds never trigger a
    // repaint and the participant board stays blank.
    _board.addListener(_handleBoardChanged);
    _board.renderCache.bounds.onChanged = _handleRenderBoundsChanged;
    _participantCount = (widget.room['participant_count'] as num?)?.toInt() ?? 0;
    _roomStatus = widget.room['status'] as String?;
    _lessonId = widget.room['lesson_id'] as String?;
    SystemChrome.setPreferredOrientations(const <DeviceOrientation>[
      DeviceOrientation.landscapeLeft,
      DeviceOrientation.landscapeRight,
    ]);
    _waitingForHost = !_isRoomLive();
    _connect();
    _startRoomPoll();
  }

  bool _isRoomLive() {
    final s = (_roomStatus ?? '').toLowerCase();
    return s == 'live' && (_lessonId ?? '').isNotEmpty;
  }

  void _startRoomPoll() {
    _roomPollTimer?.cancel();
    _roomPollTimer = Timer.periodic(const Duration(seconds: 3), (_) {
      if (!mounted || _manualLeave) return;
      if (_isRoomLive() && !_waitingForHost) return;
      // Ask server for latest state/snapshot; server will answer if lesson exists.
      _send({'type': 'board.request_snapshot'});
      _send({'type': 'board.backfill', 'after_sequence': _lastSequence});
    });
  }
  void _onStudentBoardChanged() {
    if (mounted) setState(() {});
  }

  void _handleBoardChanged() {
    if (!mounted) return;
    _syncBoardViewportBounds();
    _scheduleBoardBoundsSync(follow: true);
  }

  void _handleRenderBoundsChanged() => _scheduleBoardBoundsSync(follow: true);

  void _syncBoardViewportBounds() {
    if (!mounted) return;
    final bounds = _board.measuredContentBounds(clampToExtent: false);
    _viewportController.onContentBoundsChanged(bounds);
  }

  void _scheduleBoardBoundsSync({bool follow = false}) {
    _boundsSyncFollow = _boundsSyncFollow || follow;
    if (_boundsSyncScheduled) return;
    _boundsSyncScheduled = true;
    WidgetsBinding.instance.addPostFrameCallback((_) {
      _boundsSyncScheduled = false;
      final shouldFollow = _boundsSyncFollow;
      _boundsSyncFollow = false;
      if (!mounted) return;
      _viewportController.onViewportSizeChanged(_lastViewportSize);
      _syncBoardViewportBounds();
      if (shouldFollow &&
          _viewportController.followLatest &&
          !_viewportController.isManuallyInteracting) {
        unawaited(
          _viewportController.followLatestContent(
            contentBounds: _viewportController.contentBounds,
            animate: true,
          ),
        );
      }
    });
  }

  void _sendStudentOp(Map<String, dynamic> operation) {
    _send({'type': 'board.student_op', 'operation': operation});
  }

  void _send(Map<String, dynamic> message) {
    final channel = _channel;
    if (channel == null) return;
    try {
      channel.sink.add(jsonEncode(message));
    } catch (_) {}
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
      _scheduleReconnect();
    }, onDone: () {
      if (mounted && !_ended) setState(() => _status = 'Disconnected');
      _scheduleReconnect();
    });
  }

  Future<void> _rejoinClass() async {
    if (!mounted) return;
    _reconnectTimer?.cancel();
    _reconnectAttempts = 0;
    setState(() {
      _ended = false;
      _status = 'Rejoining...';
      _speaking = false;
    });
    try {
      await _releaseMic();
      await _player.stop();
    } catch (_) {}
    try { await _sub?.cancel(); } catch (_) {}
    _sub = null;
    try { await _channel?.sink.close(); } catch (_) {}
    _channel = null;
    _connect();
    // Request an authoritative snapshot after reconnect; if the host has
    // continued the class this will pull the current broadcast board state.
    Future<void>.delayed(const Duration(milliseconds: 800), () {
      if (!mounted || _ended) return;
      _send({'type': 'board.request_snapshot'});
      _send({'type': 'board.backfill', 'after_sequence': _lastSequence});
    });
  }

  void _scheduleReconnect() {
    if (_manualLeave || _ended) return;
    _reconnectTimer?.cancel();
    final delay = Duration(seconds: (2 + _reconnectAttempts).clamp(2, 8));
    _reconnectAttempts = (_reconnectAttempts + 1).clamp(0, 10);
    _reconnectTimer = Timer(delay, () {
      if (_manualLeave || _ended || !mounted) return;
      try { _sub?.cancel(); } catch (_) {}
      try { _channel?.sink.close(); } catch (_) {}
      _connect();
      Future<void>.delayed(const Duration(milliseconds: 600), () {
        if (_manualLeave || _ended) return;
        _send({'type': 'board.backfill', 'after_sequence': _lastSequence});
      });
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
          _role = (msg['role'] as String?) ?? _role;
          _roomStatus = msg['room_status'] as String? ?? _roomStatus;
          _lessonId = msg['lesson_id'] as String? ?? _lessonId;
          _participantCount = (msg['participant_count'] as num?)?.toInt() ?? _participantCount;
          _waitingForHost = !_isRoomLive();
          if (_isRoomLive()) _status = 'Class is live';
        });
        // Fallback: request an authoritative snapshot in case the initial
        // push was missed or the lesson started before this join.
        if (_lessonId != null || _roomStatus == 'live') {
          _send({'type': 'board.request_snapshot'});
          _send({'type': 'board.backfill', 'after_sequence': _lastSequence});
        }
        break;
      case 'room.state':
        setState(() {
          _roomStatus = msg['room_status'] as String? ?? _roomStatus;
          _lessonId = msg['lesson_id'] as String? ?? _lessonId;
          _participantCount = (msg['participant_count'] as num?)?.toInt() ?? _participantCount;
          final live = _isRoomLive();
          _waitingForHost = !live;
          if (live) {
            _ended = false;
            _status = 'Class is live';
          }
        });
        if (_isRoomLive()) {
          _send({'type': 'board.request_snapshot'});
          _send({'type': 'board.backfill', 'after_sequence': _lastSequence});
        }
        break;
      case 'room.speaking_state':
        final active = msg['active'] == true;
        final name = msg['display_name'] as String?;
        final isMe = _micActive && _leaseId != null; // we hold it locally
        if (active && !isMe) {
          // someone else has the floor
          if (_micActive || _requestingMic) {
            await _releaseMic();
          }
          setState(() {
            _someoneElseSpeaking = true;
            _speakingStatus = '${name ?? "Someone"} is currently speaking';
          });
        } else if (!active) {
          setState(() {
            _someoneElseSpeaking = false;
            if (!_micActive && !_requestingMic) _speakingStatus = 'Microphone available';
          });
        } else {
          setState(() { _someoneElseSpeaking = false; });
        }
        break;
      case 'room.speaking_granted':
        _leaseId = msg['lease_id'] as String? ?? _leaseId;
        _startLeaseRenew();
        await _startMic();
        break;
      case 'room.speaking_denied':
        setState(() {
          _requestingMic = false;
          _someoneElseSpeaking = true;
          _speakingStatus = (msg['message'] as String?) ?? 'Microphone is busy';
        });
        break;
      case 'board.snapshot':
        final board = msg['board'];
        if (board is Map) {
          final b = board.cast<String, dynamic>();
          final snap = b['snapshot'];
          final ls = (b['last_sequence'] as num?)?.toInt() ?? 0;
          // Ignore stale snapshots that would rewind already-applied live events.
          if (ls > 0 && ls < _lastSequence) break;
          BoardDocument doc = BoardDocument.empty();
          if (snap is Map) {
            doc = BoardDocument.fromJson(snap.cast<String, dynamic>());
          }
          final events = (b['board_events'] as List?) ?? (b['events'] as List?) ?? const [];
          final parsed = <BoardEvent>[];
          for (final e in events) {
            if (e is Map) {
              final ev = BoardEvent.fromJson(e.cast<String, dynamic>());
              parsed.add(ev);
            }
          }
          final hasContent = doc.elements.isNotEmpty || parsed.isNotEmpty;
          final isNewer = ls > _lastSequence;
          if (hasContent || isNewer || _lastSequence == 0) {
            _board.loadSnapshot(doc);
            if (parsed.isNotEmpty) _board.enqueueAll(parsed);
          }
          if (ls > _lastSequence) _lastSequence = ls;
          if (mounted && (_isRoomLive() || hasContent) && _waitingForHost) {
            setState(() { _waitingForHost = false; _status = 'Class is live'; _ended = false; });
          }
          for (final ev in parsed) {
            if (ev.sequence > _lastSequence) _lastSequence = ev.sequence;
          }
          _lastSequence = _lastSequence < (doc.lastSequence) ? doc.lastSequence : _lastSequence;
          // If snapshot was partial/empty, ask for any missing events.
          if (_lastSequence == 0 && _lessonId != null) {
            _send({'type': 'board.request_snapshot'});
          }
        }
        break;
      case 'board.event':
        final event = msg['event'];
        if (event is Map) {
          final ev = BoardEvent.fromJson(event.cast<String, dynamic>());
          _studentBoard.onBoardEvent(ev);
          _board.enqueue(ev);
          if (ev.sequence > _lastSequence) _lastSequence = ev.sequence;
          if (mounted && _waitingForHost) {
            setState(() { _waitingForHost = false; _ended = false; _status = 'Class is live'; _roomStatus = _roomStatus ?? 'live'; });
          }
        }
        break;
      case 'board.events':
        final events = msg['events'];
        if (events is List) {
          final parsed = <BoardEvent>[];
          for (final e in events) {
            if (e is Map) {
              final ev = BoardEvent.fromJson(e.cast<String, dynamic>());
              _studentBoard.onBoardEvent(ev);
              parsed.add(ev);
              if (ev.sequence > _lastSequence) _lastSequence = ev.sequence;
            }
          }
          if (parsed.isNotEmpty) _board.enqueueAll(parsed);
        }
        break;
      case 'audio.delta':
        final b64 = msg['data'] as String?;
        if (b64 != null && b64.isNotEmpty) {
          final sampleRate = (msg['sample_rate'] as num?)?.toInt() ?? 24000;
          final useWebViewAvatarAudio = kIsWeb || defaultTargetPlatform == TargetPlatform.android;
          if (useWebViewAvatarAudio) {
            TutorAvatarBridge.instance.send({
              'type': 'audio_chunk',
              'pcm16': b64,
              'sampleRate': sampleRate,
              'responseId': msg['response_id']?.toString(),
            });
            if (mounted) setState(() => _speaking = true);
          } else {
            await _ensurePlayer(sampleRate);
            final bytes = base64Decode(b64);
            final dataBytes = bytes.buffer.asByteData();
            final samples = Int16List(bytes.length ~/ 2);
            for (var i = 0; i < samples.length; i++) {
              samples[i] = dataBytes.getInt16(i * 2, Endian.little);
            }
            await _player.feed(samples);
          }
        }
        break;
      case 'audio.done':
      case 'audio.truncated':
        final useWebViewAvatarAudio = kIsWeb || defaultTargetPlatform == TargetPlatform.android;
        if (useWebViewAvatarAudio) {
          TutorAvatarBridge.instance.send({'type': msg['type'] == 'audio.truncated' ? 'audio_interrupt' : 'audio_done'});
          if (mounted) setState(() => _speaking = false);
        }
        await _player.stop();
        break;
      case 'teacher.state':
        if (mounted) {
          setState(() {
            _speaking = msg['speaking'] == true;
          });
        }
        break;
      case 'lesson.state':
      case 'room.ended':
      case 'session.ended':
        if (msg['lesson'] is Map) {
          final lesson = (msg['lesson'] as Map).cast<String, dynamic>();
          _lessonId = lesson['id'] as String? ?? _lessonId;
          final st = (lesson['status'] as String? ?? '').toLowerCase();
          if (st == 'active' || st == 'ready' || st == 'live') {
            // Lesson became active/continued after this participant connected.
            if (mounted) {
              setState(() {
                _ended = false;
                _waitingForHost = false;
                _status = 'Class is live';
                _roomStatus = 'live';
              });
            }
            _send({'type': 'board.request_snapshot'});
            _send({'type': 'board.backfill', 'after_sequence': _lastSequence});
          }
          if (st == 'completed' || st == 'abandoned' || st == 'ended') {
            final wasEnded = _ended;
            if (mounted) {
              setState(() { _ended = true; _status = 'Class not active'; _speaking = false; });
            }
            await _releaseMic();
            await _player.stop();
            if (mounted && !wasEnded) {
              await showDialog<void>(
                context: context,
                builder: (context) => AlertDialog(
                  title: const Text('Class not active'),
                  content: const Text('The host has ended this class. You can rejoin when the host continues the session.'),
                  actions: [
                    TextButton(onPressed: () => Navigator.of(context).pop(), child: const Text('OK')),
                  ],
                ),
              );
            }
            break;
          }
        }
        if (type == 'room.ended' || type == 'session.ended') {
          final wasEnded = _ended;
          if (mounted) {
            setState(() { _ended = true; _status = 'Class not active'; _speaking = false; });
          }
          await _releaseMic();
          await _player.stop();
          if (mounted && !wasEnded) {
            await showDialog<void>(
              context: context,
              builder: (context) => AlertDialog(
                title: const Text('Class not active'),
                content: const Text('The host has ended this class. You can rejoin when the host continues the session.'),
                actions: [
                  TextButton(onPressed: () => Navigator.of(context).pop(), child: const Text('OK')),
                ],
              ),
            );
          }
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
    if (_someoneElseSpeaking) {
      setState(() { _speakingStatus = 'Someone else is speaking. Please wait.'; });
      return;
    }
    setState(() => _requestingMic = true);
    _send({'type': 'speaking.request'});
  }

  bool _hasSpeech(Uint8List data) {
    if (data.length < 2) return false;
    // PCM16 little-endian RMS.
    var sumSquares = 0.0;
    final samples = data.length ~/ 2;
    for (var i = 0; i < data.length - 1; i += 2) {
      final lo = data[i];
      final hi = data[i + 1];
      var v = (hi << 8) | lo;
      if (v >= 0x8000) v = v - 0x10000;
      final d = v / 32768.0;
      sumSquares += d * d;
    }
    if (samples == 0) return false;
    final rms = math.sqrt(sumSquares / samples);
    return rms > 0.012; // conservative speech threshold
  }

  void _startSilenceWatchdog() {
    _silenceTimer?.cancel();
    final startedAt = DateTime.now();
    _speechDetected = false;
    _lastVoiceAt = null;
    _silenceTimer = Timer.periodic(const Duration(milliseconds: 250), (_) {
      if (!_micActive) return;
      final now = DateTime.now();
      if (now.difference(startedAt) >= _maxSpeakDuration) {
        _releaseMic();
        return;
      }
      if (_speechDetected) {
        final last = _lastVoiceAt;
        if (last != null && now.difference(last) >= _silenceAutoMuteAfter) {
          _releaseMic();
        }
      } else {
        // If user never spoke, auto-mute after a short grace period.
        if (now.difference(startedAt) >= const Duration(seconds: 5)) {
          _releaseMic();
        }
      }
    });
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
        if (_leaseId == null) return;
        _channel?.sink.add(data);
        if (_hasSpeech(data)) {
          _speechDetected = true;
          _lastVoiceAt = DateTime.now();
          if (mounted && _speakingStatus != 'You are speaking') {
            setState(() { _speakingStatus = 'You are speaking'; });
          }
        }
      });
      _startSilenceWatchdog();
      setState(() { _micActive = true; _requestingMic = false; _speakingStatus = 'Listening... speak now'; });
    } catch (_) {
      setState(() { _requestingMic = false; _speakingStatus = 'Could not start microphone'; });
    }
  }

  void _startLeaseRenew() {
    _leaseRenewTimer?.cancel();
    _leaseRenewTimer = Timer.periodic(const Duration(seconds: 8), (_) {
      final id = _leaseId;
      if (id == null) return;
      _send({'type': 'speaking.renew', 'lease_id': id});
    });
  }

  Future<void> _releaseMic() async {
    _leaseRenewTimer?.cancel();
    _leaseRenewTimer = null;
    _silenceTimer?.cancel();
    _silenceTimer = null;
    _speechDetected = false;
    _lastVoiceAt = null;
    try { await _micSub?.cancel(); } catch (_) {}
    _micSub = null;
    try { if (await _recorder.isRecording()) await _recorder.stop(); } catch (_) {}
    final leaseId = _leaseId;
    _leaseId = null;
    if (leaseId != null) {
      _send({'type': 'speaking.release', 'lease_id': leaseId});
    }
    if (mounted) setState(() { _micActive = false; _requestingMic = false; _speakingStatus = 'Microphone available'; });
  }

  Offset _worldOf(Offset local) {
    final size = _lastViewportSize;
    final transform = BoardTransform.fromSize(size, cameraX: _viewportController.cameraX);
    final point = transform.toWorld(local);
    return Offset(point.x, point.y);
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
      _send({'type': 'board.student_snapshot', 'image_base64': b64});
      if (!mounted) return;
      setState(() { _submittingBoard = false; _pendingBoardSubmission = false; });
    } catch (_) {
      if (!mounted) return;
      setState(() => _submittingBoard = false);
      ScaffoldMessenger.of(context).showSnackBar(const SnackBar(content: Text('Could not submit board writing. Please try again.')));
    }
  }

  Future<void> _leave() async {
    _manualLeave = true;
    _reconnectTimer?.cancel();
    await _releaseMic();
    try { _send({'type': 'room.leave'}); } catch (_) {}
    await _sub?.cancel();
    await _channel?.sink.close();
    try { await _player.release(); } catch (_) {}
    if (mounted) Navigator.of(context).pop();
  }

  Future<void> _endRoomSession() async {
    if (_role != 'host') return;
    final ok = await showDialog<bool>(
      context: context,
      builder: (context) => AlertDialog(
        title: const Text('End session?'),
        content: const Text('This will end the class for everyone.'),
        actions: [
          TextButton(onPressed: () => Navigator.of(context).pop(false), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.of(context).pop(true), child: const Text('End')),
        ],
      ),
    );
    if (ok != true || !mounted) return;
    try {
      final token = widget.storage.token;
      await http.post(
        widget.config.apiUri('/rooms/${widget.room['id']}/end'),
        headers: <String, String>{
          'Content-Type': 'application/json',
          if (token != null && token.isNotEmpty) 'Authorization': 'Bearer $token',
        },
      );
    } catch (_) {}
    if (!mounted) return;
    Navigator.of(context).pop();
  }

  @override
  void dispose() {
    _silenceTimer?.cancel();
    _manualLeave = true;
    _reconnectTimer?.cancel();
    _roomPollTimer?.cancel();
    _leaseRenewTimer?.cancel();
    _micSub?.cancel();
    _recorder.dispose();
    _sub?.cancel();
    _channel?.sink.close();
    _player.release();
    _board.removeListener(_handleBoardChanged);
    _board.renderCache.bounds.onChanged = null;
    _studentBoard.removeListener(_onStudentBoardChanged);
    _studentBoard.dispose();
    _viewportController.dispose();
    _board.dispose();
    SystemChrome.setPreferredOrientations(const <DeviceOrientation>[
      DeviceOrientation.portraitUp,
      DeviceOrientation.portraitDown,
      DeviceOrientation.landscapeLeft,
      DeviceOrientation.landscapeRight,
    ]);
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final topic = (widget.room['topic'] as String?) ?? 'Classroom';
    return Scaffold(
      backgroundColor: const Color(0xFF0F1115),
      body: SafeArea(
        child: Stack(
          children: [
            Positioned.fill(
              child: LayoutBuilder(builder: (context, constraints) {
                final boardSize = Size(constraints.maxWidth, constraints.maxHeight);
                if (_lastViewportSize != boardSize) {
                  _lastViewportSize = boardSize;
                  WidgetsBinding.instance.addPostFrameCallback((_) {
                    if (!mounted) return;
                    _viewportController.onViewportSizeChanged(boardSize);
                    _scheduleBoardBoundsSync(follow: true);
                  });
                }
                return RepaintBoundary(
                  key: _boardCaptureKey,
                  child: GestureDetector(
                    behavior: HitTestBehavior.opaque,
                    onPanStart: _drawMode ? (d) {
                      final world = _worldOf(d.localPosition);
                      if (_studentBoard.tool == StudentTool.text) {
                        _promptStudentText(world);
                        return;
                      }
                      _studentBoard.pointerDown(world);
                    } : (_) => _viewportController.onManualInteractionStart(),
                    onPanUpdate: _drawMode ? (d) {
                      if (_studentBoard.tool == StudentTool.text) return;
                      _studentBoard.pointerMove(_worldOf(d.localPosition));
                    } : (d) => _viewportController.panByPixels(d.delta.dx),
                    onPanEnd: _drawMode ? (_) {
                      if (_studentBoard.tool == StudentTool.text) return;
                      _studentBoard.pointerUp();
                      setState(() => _pendingBoardSubmission = true);
                    } : (_) => _viewportController.onManualInteractionEnd(),
                    child: Stack(
                      fit: StackFit.expand,
                      children: [
                        BlackboardView(controller: _board, viewportController: _viewportController),
                        IgnorePointer(
                          child: CustomPaint(
                            painter: _PendingStrokePainter(
                              controller: _studentBoard,
                              viewport: _lastViewportSize,
                              cameraX: _viewportController.cameraX,
                            ),
                          ),
                        ),
                        Positioned.fill(
                          child: IgnorePointer(
                            child: _AuthorLabelOverlay(
                              controller: _board,
                              viewport: _lastViewportSize,
                              cameraX: _viewportController.cameraX,
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
                );
              }),
            ),
            if (_waitingForHost && !_ended)
              Positioned.fill(
                child: Container(
                  color: const Color(0xFF0F1115).withValues(alpha: 0.45),
                  alignment: Alignment.center,
                  child: Center(
                    child: ConstrainedBox(
                      constraints: const BoxConstraints(maxWidth: 420),
                      child: Container(
                        margin: const EdgeInsets.symmetric(horizontal: 24),
                        padding: const EdgeInsets.symmetric(horizontal: 24, vertical: 24),
                        decoration: BoxDecoration(
                          color: Colors.white.withValues(alpha: 0.14),
                          borderRadius: BorderRadius.circular(20),
                          border: Border.all(color: Colors.white.withValues(alpha: 0.22)),
                          boxShadow: const [BoxShadow(color: Color(0x33000000), blurRadius: 24, offset: Offset(0, 10))],
                        ),
                        child: Column(
                          mainAxisSize: MainAxisSize.min,
                          children: [
                            const SizedBox(
                              width: 28,
                              height: 28,
                              child: CircularProgressIndicator(strokeWidth: 2.5, color: Colors.white),
                            ),
                            const SizedBox(height: 16),
                            const Text(
                              'Waiting for host to start class',
                              textAlign: TextAlign.center,
                              style: TextStyle(color: Colors.white, fontSize: 18, fontWeight: FontWeight.w700),
                            ),
                            const SizedBox(height: 8),
                            Text(
                              (_roomStatus ?? '').toLowerCase() == 'live'
                                  ? 'The host is connecting. The live board will appear here automatically.'
                                  : 'Class is not active yet. Hold on — this screen will open automatically when the host starts or continues the session.',
                              textAlign: TextAlign.center,
                              style: const TextStyle(color: Colors.white70, fontSize: 13, height: 1.45),
                            ),
                          ],
                        ),
                      ),
                    ),
                  ),
                ),
              ),
            Positioned(
              top: 10,
              left: 12,
              right: 12,
              child: Row(
                children: [
                  IconButton(
                    onPressed: _leave,
                    icon: const Icon(Icons.arrow_back, color: Colors.white),
                  ),
                  Expanded(
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      mainAxisSize: MainAxisSize.min,
                      children: [
                        Text(topic, maxLines: 1, overflow: TextOverflow.ellipsis,
                            style: const TextStyle(color: Colors.white, fontSize: 16, fontWeight: FontWeight.w600)),
                        Text(
                          '${_ended ? "Class ended" : (_speaking ? "Tutor speaking" : "Live")} · $_participantCount participants · $_status',
                          maxLines: 1,
                          overflow: TextOverflow.ellipsis,
                          style: const TextStyle(color: Colors.white70, fontSize: 12),
                        ),
                      ],
                    ),
                  ),
                  Container(
                    padding: const EdgeInsets.symmetric(horizontal: 10, vertical: 6),
                    decoration: BoxDecoration(color: Colors.black45, borderRadius: BorderRadius.circular(999)),
                    child: Text(_speakingStatus, style: const TextStyle(color: Colors.white70, fontSize: 11)),
                  ),
                ],
              ),
            ),
            Positioned(
              left: 4,
              bottom: MediaQuery.of(context).padding.bottom + 56,
              child: IgnorePointer(
                ignoring: true,
                child: TutorAvatarOverlay(
                  level: _speaking ? 0.7 : 0.0,
                  speaking: _speaking,
                  size: 120,
                ),
              ),
            ),
            Positioned(
              left: 0,
              right: 0,
              bottom: 8,
              child: Column(
                mainAxisSize: MainAxisSize.min,
                children: [
                  if (_ended)
                    Padding(
                      padding: const EdgeInsets.only(bottom: 10),
                      child: FilledButton.icon(
                        onPressed: _rejoinClass,
                        icon: const Icon(Icons.refresh),
                        label: const Text('Rejoin class'),
                        style: FilledButton.styleFrom(
                          backgroundColor: const Color(0xFF2563EB),
                          foregroundColor: Colors.white,
                          padding: const EdgeInsets.symmetric(horizontal: 20, vertical: 12),
                        ),
                      ),
                    ),
                  if (_drawMode)
                    Padding(
                      padding: const EdgeInsets.only(bottom: 8),
                      child: Wrap(
                        spacing: 8,
                        children: [
                          ChoiceChip(label: const Text('Pen'), selected: _studentBoard.tool == StudentTool.pen, onSelected: (_) => _studentBoard.setTool(StudentTool.pen)),
                          ChoiceChip(label: const Text('Eraser'), selected: _studentBoard.tool == StudentTool.eraser, onSelected: (_) => _studentBoard.setTool(StudentTool.eraser)),
                          ChoiceChip(label: const Text('Text'), selected: _studentBoard.tool == StudentTool.text, onSelected: (_) => _studentBoard.setTool(StudentTool.text)),
                          ActionChip(label: const Text('Undo'), onPressed: _studentBoard.canUndo ? () => _studentBoard.undo() : null),
                        ],
                      ),
                    ),
                  StudentToolbar(
                    controller: _studentBoard,
                    locked: !_drawMode,
                    onUnlock: () => setState(() => _drawMode = true),
                    onLock: () => setState(() => _drawMode = false),
                    micListening: _micActive,
                    micBusy: _requestingMic,
                    onMicTap: _ended ? null : _requestMic,
                    canSubmitBoard: _drawMode && _pendingBoardSubmission && !_submittingBoard && !_ended,
                    submittingBoard: _submittingBoard,
                    onSubmitBoard: _submitBoardWriting,
                    showEndCall: _role == 'host',
                    onEndCall: _role == 'host' ? _endRoomSession : null,
                  ),
                ],
              ),
            ),
          ],
        ),
      ),
    );
  }

  Future<void> _promptStudentText(Offset at) async {
    final controller = TextEditingController();
    final text = await showDialog<String>(
      context: context,
      builder: (dialogContext) => AlertDialog(
        title: const Text('Add text'),
        content: TextField(
          controller: controller,
          autofocus: true,
          decoration: const InputDecoration(hintText: 'Write a note'),
          onSubmitted: (value) => Navigator.of(dialogContext).pop(value),
        ),
        actions: <Widget>[
          TextButton(onPressed: () => Navigator.of(dialogContext).pop(), child: const Text('Cancel')),
          FilledButton(onPressed: () => Navigator.of(dialogContext).pop(controller.text), child: const Text('Add')),
        ],
      ),
    );
    controller.dispose();
    if (text != null && text.trim().isNotEmpty) {
      _studentBoard.sendText(at, text);
      if (mounted) setState(() => _pendingBoardSubmission = true);
    }
  }
}

class _PendingStrokePainter extends CustomPainter {
  _PendingStrokePainter({required this.controller, required this.viewport, required this.cameraX}) : super(repaint: controller);
  final StudentBoardController controller;
  final Size viewport;
  final double cameraX;

  @override
  void paint(Canvas canvas, Size size) {
    final pts = controller.pendingPoints;
    if (pts.length < 2) return;
    final transform = BoardTransform.fromSize(viewport, cameraX: cameraX);
    final paint = Paint()
      ..color = controller.color
      ..style = PaintingStyle.stroke
      ..strokeWidth = controller.width
      ..strokeCap = StrokeCap.round
      ..strokeJoin = StrokeJoin.round;
    final path = Path()..moveTo(transform.toPixels(BoardPoint(pts.first.dx, pts.first.dy)).dx, transform.toPixels(BoardPoint(pts.first.dx, pts.first.dy)).dy);
    for (final p in pts.skip(1)) {
      final sp = transform.toPixels(BoardPoint(p.dx, p.dy));
      path.lineTo(sp.dx, sp.dy);
    }
    canvas.drawPath(path, paint);
  }

  @override
  bool shouldRepaint(covariant _PendingStrokePainter oldDelegate) =>
      oldDelegate.viewport != viewport || oldDelegate.cameraX != cameraX;
}

class _AuthorLabelOverlay extends StatelessWidget {
  const _AuthorLabelOverlay({required this.controller, required this.viewport, required this.cameraX});
  final BlackboardController controller;
  final Size viewport;
  final double cameraX;

  @override
  Widget build(BuildContext context) {
    return AnimatedBuilder(
      animation: controller,
      builder: (context, _) {
        final transform = BoardTransform.fromSize(viewport, cameraX: cameraX);
        final labels = <Widget>[];
        final seen = <String>{};
        for (final element in controller.document.elements.values) {
          if (!element.isVisible || !element.isStudentOwned) continue;
          final name = element.authorDisplayName;
          final authorId = element.authorId ?? name;
          if (name == null || name.isEmpty) continue;
          if (authorId != null && !seen.add(authorId)) continue;
          final pos = element.position;
          if (pos == null) continue;
          final screen = transform.toPixels(pos);
          final dx = screen.dx.clamp(0.0, viewport.width - 80.0);
          final dy = (screen.dy - 18).clamp(0.0, viewport.height - 18.0);
          labels.add(Positioned(
            left: dx,
            top: dy,
            child: Container(
              padding: const EdgeInsets.symmetric(horizontal: 6, vertical: 2),
              decoration: BoxDecoration(
                color: Colors.black54,
                borderRadius: BorderRadius.circular(8),
                border: Border.all(color: Colors.white24),
              ),
              child: Text(name, style: const TextStyle(color: Colors.white70, fontSize: 10, fontWeight: FontWeight.w600)),
            ),
          ));
        }
        return Stack(children: labels);
      },
    );
  }
}
