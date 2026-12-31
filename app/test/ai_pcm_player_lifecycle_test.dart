import 'dart:typed_data';

import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:clasrum/features/live/ai_pcm_player_io.dart' as io_player;

/// PCM player lifecycle regressions (epoch invalidation).
///
/// A feed suspended across a barge-in stop must never start playback
/// afterwards: tutor audio surviving the stop would leak back into the
/// microphone. Stop invalidates the epoch and re-setups the native
/// player while keeping the controller-owned feed callback; release
/// clears everything. (The web player shares this epoch design but its
/// dart:js_interop bindings cannot load on the VM test platform, so the
/// IO implementation is exercised with a mocked method channel.)
void main() {
  TestWidgetsFlutterBinding.ensureInitialized();
  setUp(() {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(
      const MethodChannel('flutter_pcm_sound/methods'),
      (call) async => null,
    );
  });

  test('setup/stop/release advance epoch; release clears callback', () async {
    final player = io_player.AiPcmPlayer();
    addTearDown(player.release);

    var callbacks = 0;
    player.setFeedCallback((_) => callbacks++);
    expect(player.hasFeedCallback, isTrue);

    await player.setup(sampleRate: 24000, feedThresholdFrames: 7200);
    expect(player.isSetup, isTrue);
    final epochAfterSetup = player.debugEpoch;

    await player.stop();
    expect(player.debugEpoch, greaterThan(epochAfterSetup));
    expect(player.isSetup, isTrue, reason: 'stop re-setups for the next response');
    expect(player.hasFeedCallback, isTrue,
        reason: 'stop keeps the controller-owned callback');

    await player.release();
    expect(player.debugEpoch, greaterThan(epochAfterSetup + 1));
    expect(player.hasFeedCallback, isFalse);
    expect(player.isSetup, isFalse);
  });

  test('feed after release is a no-op', () async {
    final player = io_player.AiPcmPlayer();
    addTearDown(player.release);
    await player.setup(sampleRate: 24000, feedThresholdFrames: 7200);
    await player.release();
    final epoch = player.debugEpoch;
    await player.feed(Int16List.fromList(<int>[1, 2, 3, 4]));
    expect(player.isSetup, isFalse);
    expect(player.debugEpoch, epoch);
  });

  test('native channel contract carries PCM16 format, threshold and release',
      () async {
    final calls = <MethodCall>[];
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(
      const MethodChannel('flutter_pcm_sound/methods'),
      (call) async {
        calls.add(call);
        return null;
      },
    );
    final player = io_player.AiPcmPlayer();
    addTearDown(player.release);
    await player.setup(sampleRate: 24000, feedThresholdFrames: 7200);
    await player.feed(Int16List.fromList(<int>[1, 2, 3, 4]));
    await player.stop();
    await player.release();

    final setupCalls = calls.where((call) => call.method == 'setup').toList();
    expect(setupCalls, isNotEmpty);
    expect(setupCalls.first.arguments['sample_rate'], 24000);
    expect(setupCalls.first.arguments['num_channels'], 1);
    final threshold = calls.firstWhere((call) => call.method == 'setFeedThreshold');
    expect(threshold.arguments['feed_threshold'], 7200);
    final feed = calls.firstWhere((call) => call.method == 'feed');
    expect((feed.arguments['buffer'] as List<int>).length, 8); // 4 samples * 2 bytes
    // stop() releases and re-setups; release() releases again.
    expect(calls.where((call) => call.method == 'release').length, 2);
  });
}
