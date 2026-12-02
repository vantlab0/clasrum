import 'dart:convert';

import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:http/http.dart' as http;
import 'package:http/testing.dart';
import 'package:pwony/core/config.dart';
import 'package:pwony/core/storage.dart';
import 'package:pwony/core/theme.dart';
import 'package:pwony/features/topics/topics_bottom_drawer.dart';
import 'package:pwony/services/course_service.dart';
import 'package:pwony/services/conversation_service.dart';
import 'package:shared_preferences/shared_preferences.dart';

final _config = AppConfig(apiBaseUrl: 'http://test', supabaseUrl: '', supabaseAnonKey: '');

Future<AppStorage> _storage() async {
  SharedPreferences.setMockInitialValues({});
  final prefs = await SharedPreferences.getInstance();
  final s = AppStorage(prefs);
  await s.setToken('test-token');
  return s;
}

CourseService _courses(AppStorage storage, http.Client client) =>
    CourseService(config: _config, storage: storage, httpClient: client);

Widget _app(Widget child) => MaterialApp(theme: AppTheme.dark(), home: Scaffold(body: child));

String _coursesBody(List<Map<String, dynamic>> items, {int total = -1}) =>
    jsonEncode({'items': items, 'total': total < 0 ? items.length : total, 'limit': 50, 'offset': 0});

void main() {
  testWidgets('loads actual courses, shows count, compact cards; search filters', (tester) async {
    final storage = await _storage();
    final client = MockClient((req) async {
      if (req.url.path.endsWith('/courses')) {
        return http.Response(_coursesBody([
          {'id': 'c1', 'title': 'Calculus', 'order_index': 0, 'topic_count': 2},
          {'id': 'c2', 'title': 'Physics', 'order_index': 1, 'topic_count': 3},
        ]), 200);
      }
      return http.Response('{}', 200);
    });
    await tester.pumpWidget(_app(TopicsBottomDrawer(
      config: _config, storage: storage, courseService: _courses(storage, client),
    )));
    await tester.pumpAndSettle();

    expect(find.text('Your Courses'), findsOneWidget);
    expect(find.text('2 courses'), findsOneWidget);
    expect(find.text('Calculus'), findsOneWidget);
    expect(find.text('Physics'), findsOneWidget);
    expect(find.text('2 topics'), findsOneWidget);
    // no placeholder data
    expect(find.textContaining('Introduction to Calculus'), findsNothing);

    // search filters actual courses
    await tester.enterText(find.byType(TextField), 'calc');
    await tester.pumpAndSettle();
    expect(find.text('Calculus'), findsOneWidget);
    expect(find.text('Physics'), findsNothing);
  });

  testWidgets('course selection shows two-column topic grid + search; back works', (tester) async {
    final storage = await _storage();
    final client = MockClient((req) async {
      if (req.url.path.endsWith('/courses')) {
        return http.Response(_coursesBody([{'id': 'c1', 'title': 'Calculus', 'topic_count': 4}]), 200);
      }
      if (req.url.path.endsWith('/courses/c1/topics')) {
        return http.Response(jsonEncode({'items': [
          {'id': 't1', 'course_id': 'c1', 'title': 'Limits', 'order_index': 0},
          {'id': 't2', 'course_id': 'c1', 'title': 'Derivatives', 'order_index': 1},
          {'id': 't3', 'course_id': 'c1', 'title': 'Integrals', 'order_index': 2},
          {'id': 't4', 'course_id': 'c1', 'title': 'Series', 'order_index': 3},
        ], 'total': 4, 'limit': 200, 'offset': 0}), 200);
      }
      return http.Response('{}', 200);
    });
    await tester.pumpWidget(_app(TopicsBottomDrawer(config: _config, storage: storage, courseService: _courses(storage, client))));
    await tester.pumpAndSettle();

    await tester.tap(find.text('Calculus'));
    await tester.pumpAndSettle();

    expect(find.text('Limits'), findsOneWidget);
    expect(find.text('Derivatives'), findsOneWidget);
    expect(find.text('4 topics'), findsOneWidget);
    expect(find.text('Search topics'), findsOneWidget);
    // two-column grid
    final grid = tester.widget<GridView>(find.byType(GridView));
    final delegate = grid.gridDelegate as SliverGridDelegateWithFixedCrossAxisCount;
    expect(delegate.crossAxisCount, 2);

    // topic search filters
    await tester.enterText(find.byType(TextField), 'deriv');
    await tester.pumpAndSettle();
    expect(find.text('Derivatives'), findsOneWidget);
    expect(find.text('Limits'), findsNothing);

    // back to courses (same sheet)
    await tester.tap(find.byTooltip('Back to courses'));
    await tester.pumpAndSettle();
    expect(find.text('Your Courses'), findsOneWidget);
    expect(find.byType(GridView), findsNothing);
  });

  testWidgets('topic ordering preserved', (tester) async {
    final storage = await _storage();
    final client = MockClient((req) async {
      if (req.url.path.endsWith('/courses')) return http.Response(_coursesBody([{'id': 'c1', 'title': 'C', 'topic_count': 3}]), 200);
      if (req.url.path.endsWith('/courses/c1/topics')) {
        return http.Response(jsonEncode({'items': [
          {'id': 't3', 'course_id': 'c1', 'title': 'Third', 'order_index': 2},
          {'id': 't1', 'course_id': 'c1', 'title': 'First', 'order_index': 0},
          {'id': 't2', 'course_id': 'c1', 'title': 'Second', 'order_index': 1},
        ], 'total': 3, 'limit': 200, 'offset': 0}), 200);
      }
      return http.Response('{}', 200);
    });
    // backend returns ordered; UI preserves order returned
    await tester.pumpWidget(_app(TopicsBottomDrawer(config: _config, storage: storage, courseService: _courses(storage, client))));
    await tester.pumpAndSettle();
    await tester.tap(find.text('C'));
    await tester.pumpAndSettle();
    expect(find.text('First'), findsOneWidget);
    expect(find.text('Second'), findsOneWidget);
    expect(find.text('Third'), findsOneWidget);
  });

  testWidgets('empty state when no courses', (tester) async {
    final storage = await _storage();
    final client = MockClient((req) async => http.Response(_coursesBody([], total: 0), 200));
    await tester.pumpWidget(_app(TopicsBottomDrawer(config: _config, storage: storage, courseService: _courses(storage, client))));
    await tester.pumpAndSettle();
    expect(find.text('No courses yet.'), findsOneWidget);
  });

  testWidgets('error state + retry', (tester) async {
    final storage = await _storage();
    var calls = 0;
    final client = MockClient((req) async {
      calls++;
      if (calls == 1) return http.Response(jsonEncode({'error': {'message': 'boom'}}), 500);
      return http.Response(_coursesBody([{'id': 'c1', 'title': 'Calculus', 'topic_count': 0}]), 200);
    });
    await tester.pumpWidget(_app(TopicsBottomDrawer(config: _config, storage: storage, courseService: _courses(storage, client))));
    await tester.pumpAndSettle();
    expect(find.text('Retry'), findsOneWidget);
    await tester.tap(find.text('Retry'));
    await tester.pumpAndSettle();
    expect(find.text('Calculus'), findsOneWidget);
  });
testWidgets('selecting a topic creates a NEW topic-learning conversation via backend', (tester) async {
  final storage = await _storage();
  Map<String, dynamic>? createdBody;
  var postCount = 0;
  final client = MockClient((req) async {
    if (req.url.path.endsWith('/courses')) return http.Response(_coursesBody([{'id': 'c1', 'title': 'Calculus', 'topic_count': 1}]), 200);
    if (req.url.path.endsWith('/courses/c1/topics')) {
      return http.Response(jsonEncode({'items': [{'id': 't1', 'course_id': 'c1', 'title': 'Limits', 'order_index': 0}], 'total': 1, 'limit': 200, 'offset': 0}), 200);
    }
    if (req.method == 'POST' && req.url.path.endsWith('/conversations')) {
      postCount++;
      createdBody = jsonDecode(req.body) as Map<String, dynamic>;
      return http.Response(jsonEncode({
        'id': 'conv-123', 'conversation_mode': 'topic_learning', 'title': 'Limits',
        'course_id': 'c1', 'course_title': 'Calculus', 'topic_id': 't1', 'topic_title': 'Limits',
        'status': 'created', 'progress': 0.0,
      }), 201);
    }
    // MiniGPT restore
    if (req.url.path.contains('/conversations/conv-123')) {
      return http.Response(jsonEncode({'id': 'conv-123', 'conversation_mode': 'topic_learning', 'title': 'Limits', 'course_id': 'c1', 'course_title': 'Calculus', 'topic_id': 't1', 'topic_title': 'Limits', 'status': 'created', 'progress': 0.0}), 200);
    }
    if (req.url.path.endsWith('/messages')) return http.Response(jsonEncode({'messages': []}), 200);
    return http.Response('{}', 200);
  });
  final conversations = ConversationService(config: _config, storage: storage, httpClient: client);
  await tester.pumpWidget(MaterialApp(
    theme: AppTheme.dark(),
    home: Scaffold(body: TopicsBottomDrawer(
      config: _config, storage: storage,
      courseService: _courses(storage, client), conversationService: conversations,
    )),
  ));
  await tester.pumpAndSettle();
  await tester.tap(find.text('Calculus'));
  await tester.pumpAndSettle();
  await tester.tap(find.text('Limits'));
  await tester.pumpAndSettle();

  expect(postCount, 1);
  expect(createdBody!['conversation_mode'], 'topic_learning');
  expect(createdBody!['course_id'], 'c1');
  expect(createdBody!['topic_id'], 't1');
  // no client system prompt smuggled
  expect(createdBody!.containsKey('system_prompt'), isFalse);
});
}
