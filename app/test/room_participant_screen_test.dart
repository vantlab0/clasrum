import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/core/config.dart';
import 'package:pwony/core/storage.dart';
import 'package:pwony/features/rooms/room_participant_screen.dart';
import 'package:shared_preferences/shared_preferences.dart';

AppConfig _config() => AppConfig(
      apiBaseUrl: 'http://localhost',
      supabaseUrl: '',
      supabaseAnonKey: '',
    );

void main() {
  testWidgets('Participant screen shows classroom controls', (tester) async {
    SharedPreferences.setMockInitialValues({});
    final prefs = await SharedPreferences.getInstance();
    final storage = AppStorage(prefs);
    await tester.pumpWidget(MaterialApp(
      home: RoomParticipantScreen(
        config: _config(),
        storage: storage,
        room: const {
          'id': 'room1',
          'topic': 'Algebra',
          'status': 'live',
          'participant_count': 2,
        },
      ),
    ));
    await tester.pump();

    expect(find.text('Algebra'), findsOneWidget);
    // Full-screen classroom UI: leave control and participant status visible.
    expect(find.byIcon(Icons.arrow_back), findsOneWidget);
    expect(find.textContaining('participants'), findsOneWidget);
  });
}
