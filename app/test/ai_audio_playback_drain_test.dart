import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/features/live/ai_audio_playback.dart';

void main() {
  test('not active/drained initially', () {
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);
    expect(c.isPlaying, isFalse);
    expect(c.hasBufferedAudio, isFalse);
    expect(c.state, AiPlaybackState.idle);
  });

  test('interrupt clears buffered tutor audio (no tutor frames re-transmitted)', () async {
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);
    await c.interrupt(keepNewer: true);
    expect(c.state, AiPlaybackState.interrupted);
    expect(c.hasBufferedAudio, isFalse);
  });

  test('reset drops all buffered audio', () async {
    final c = AiAudioPlaybackController();
    addTearDown(c.dispose);
    await c.reset(endState: AiPlaybackState.idle);
    expect(c.hasBufferedAudio, isFalse);
    expect(c.isPlaying, isFalse);
  });
}
