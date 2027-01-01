import 'dart:async';

class TutorAvatarBridge {
  TutorAvatarBridge._();
  static final TutorAvatarBridge instance = TutorAvatarBridge._();

  final StreamController<Map<String, dynamic>> _messages =
      StreamController<Map<String, dynamic>>.broadcast();

  Stream<Map<String, dynamic>> get stream => _messages.stream;

  void send(Map<String, dynamic> message) {
    if (_messages.isClosed) return;
    _messages.add(message);
  }
}
