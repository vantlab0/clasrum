import 'package:flutter_test/flutter_test.dart';
import 'package:pwony/blackboard/blackboard.dart';

/// Multi-page blackboard: fit decisions, page transitions, history access.
void main() {
  BoardEvent textEvent(
    int sequence,
    String id, {
    Map<String, dynamic>? payloadExtra,
    double y = 0.1,
  }) {
    return BoardEvent.fromJson(<String, dynamic>{
      'event_id': id,
      'session_id': 'lesson-1',
      'sequence': sequence,
      'type': 'write_text',
      'board_revision': sequence,
      'element_id': 'el_$id',
      'payload': <String, dynamic>{
        'text': 'Line $id',
        'position': <String, dynamic>{'x': 0.05, 'y': y},
        'size': <String, dynamic>{'w': 0.5, 'h': 0.08},
        ...?payloadExtra,
      },
      'depends_on': <String>[],
      'animate': false,
      'created_at': '2026-01-01T00:00:00.000Z',
    });
  }

  BoardEvent transitionEvent(
    int sequence, {
    required int fromPage,
    required int toPage,
    String transitionId = 'pt-1',
  }) {
    return BoardEvent.fromJson(<String, dynamic>{
      'event_id': 'pt_$sequence',
      'session_id': 'lesson-1',
      'sequence': sequence,
      'type': 'clear',
      'board_revision': sequence,
      'element_id': null,
      'payload': <String, dynamic>{
        'scope': 'all',
        'page_transition': true,
        'from_page': fromPage,
        'to_page': toPage,
        'page_id': 'page_$toPage',
        'transition_id': transitionId,
      },
      'depends_on': <String>[],
      'animate': false,
      'created_at': '2026-01-01T00:00:00.000Z',
    });
  }

  BoardDocument docWithPages() {
    var doc = BoardDocument.empty(sessionId: 'lesson-1');
    doc = doc.apply(textEvent(1, 'a', y: 0.1));
    doc = doc.apply(textEvent(2, 'b', y: 0.3));
    doc = doc.apply(transitionEvent(3, fromPage: 0, toPage: 1));
    doc = doc.apply(textEvent(4, 'c', y: 0.1));
    return doc;
  }

  group('BoardPageFit', () {
    test('sufficient space below current content fits', () {
      final result = BoardPageFit.evaluate(
        currentBounds: const BoardRect(0.04, 0.1, 0.5, 0.3),
        incoming: const BoardRect(0.04, 0.45, 0.5, 0.1),
      );
      expect(result.fits, isTrue, reason: result.reason);
    });

    test('next block past the usable bottom does not fit', () {
      final result = BoardPageFit.evaluate(
        currentBounds: const BoardRect(0.04, 0.7, 0.5, 0.2),
        incoming: const BoardRect(0.04, 0.92, 0.5, 0.1),
      );
      expect(result.fits, isFalse);
    });

    test('block beside current content fits when it does not collide', () {
      final result = BoardPageFit.evaluate(
        currentBounds: const BoardRect(0.04, 0.1, 0.4, 0.2),
        incoming: const BoardRect(0.55, 0.1, 0.4, 0.2),
      );
      expect(result.fits, isTrue, reason: result.reason);
    });

    test('colliding block does not fit even inside the usable rect', () {
      final result = BoardPageFit.evaluate(
        currentBounds: const BoardRect(0.04, 0.1, 0.5, 0.2),
        incoming: const BoardRect(0.04, 0.15, 0.5, 0.1),
      );
      expect(result.fits, isFalse);
    });

    test('fits on a fresh page but not on the filled page', () {
      const incoming = BoardRect(0.04, 0.85, 0.5, 0.1);
      expect(BoardPageFit.fitsOnFreshPage(incoming), isTrue);
      final onFilled = BoardPageFit.evaluate(
        currentBounds: const BoardRect(0.04, 0.6, 0.5, 0.3),
        incoming: incoming,
      );
      expect(onFilled.fits, isFalse);
      expect(onFilled.remainingHeight, closeTo(0.055, 0.01));
    });
  });

  group('BoardDocument pages', () {
    test('transition advances active page without removing history', () {
      final doc = docWithPages();
      expect(doc.activePage, 1);
      expect(doc.pageCount, 2);
      // Only the new page is visible...
      expect(
        doc.visibleElements.map((e) => e.elementId),
        <String>['el_c'],
      );
      // ...but page 0 content is retained untouched.
      final page0 = doc.elementsOnPage(0).map((e) => e.elementId).toList();
      expect(page0, <String>['el_a', 'el_b']);
      expect(doc.pageIdFor(1), 'page_1');
    });

    test('documentForPage revisits previous pages', () {
      final doc = docWithPages();
      final previous = doc.documentForPage(0);
      expect(previous.activePage, 0);
      expect(
        previous.visibleElements.map((e) => e.elementId),
        <String>['el_a', 'el_b'],
      );
      // Sequence state is unchanged by viewing history.
      expect(previous.lastSequence, doc.lastSequence);
    });

    test('multiple consecutive transitions accumulate pages', () {
      var doc = docWithPages();
      doc = doc.apply(
          transitionEvent(5, fromPage: 1, toPage: 2, transitionId: 'pt-2'));
      doc = doc.apply(textEvent(6, 'd', y: 0.12));
      expect(doc.activePage, 2);
      expect(doc.pageCount, 3);
      expect(doc.pageIndexes, <int>[0, 1, 2]);
      expect(doc.visibleElements.single.elementId, 'el_d');
      expect(doc.elementsOnPage(1).single.elementId, 'el_c');
    });

    test('explicit payload page stamp wins over active page', () {
      var doc = BoardDocument.empty(sessionId: 'lesson-1');
      doc = doc.apply(textEvent(1, 'a'));
      doc = doc.apply(transitionEvent(2, fromPage: 0, toPage: 1));
      doc = doc.apply(textEvent(3, 'x', payloadExtra: {'page_index': 1}));
      expect(doc.visibleElements.single.elementId, 'el_x');
      expect(doc.visibleElements.single.pageIndex, 1);
    });

    test('legacy clear still empties the displayed page only', () {
      var doc = docWithPages();
      final legacyClear = BoardEvent.fromJson(<String, dynamic>{
        'event_id': 'legacy',
        'session_id': 'lesson-1',
        'sequence': 5,
        'type': 'clear',
        'board_revision': 5,
        'element_id': null,
        'payload': <String, dynamic>{'scope': 'all'},
        'depends_on': <String>[],
        'animate': false,
        'created_at': '2026-01-01T00:00:00.000Z',
      });
      doc = doc.apply(legacyClear);
      expect(doc.visibleElements, isEmpty);
      // History page content was not destroyed.
      expect(doc.elementsOnPage(0), hasLength(2));
    });

    test('snapshot round-trip preserves pages', () {
      final doc = docWithPages();
      final restored = BoardDocument.fromJson(doc.toJson());
      expect(restored.activePage, 1);
      expect(restored.pageCount, 2);
      expect(restored.pageIdFor(1), 'page_1');
      expect(restored.visibleElements.single.elementId, 'el_c');
      expect(restored.elementsOnPage(0), hasLength(2));
    });

    test('controller preview does not disturb live sequence state', () {
      final controller = BlackboardController(animationsEnabled: false);
      addTearDown(controller.dispose);
      controller.loadReplay(<BoardEvent>[
        textEvent(1, 'a'),
        transitionEvent(2, fromPage: 0, toPage: 1),
        textEvent(3, 'b'),
      ]);
      expect(controller.appliedSequence, 3);
      expect(controller.document.visibleElements.single.elementId, 'el_b');

      controller.setPreviewDocument(
        controller.liveDocument.documentForPage(0),
      );
      expect(controller.isPreviewingPage, isTrue);
      expect(controller.document.visibleElements.single.elementId, 'el_a');
      expect(controller.appliedSequence, 3);

      controller.setPreviewDocument(null);
      expect(controller.document.visibleElements.single.elementId, 'el_b');
    });
  });
}
