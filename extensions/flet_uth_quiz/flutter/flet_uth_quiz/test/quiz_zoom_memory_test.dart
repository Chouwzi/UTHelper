import 'dart:convert';
import 'dart:io';

import 'package:flet_uth_quiz/src/quiz_zoom_memory.dart';
import 'package:flutter/foundation.dart' show TargetPlatform;
import 'package:flutter_test/flutter_test.dart';
import 'package:path/path.dart' as path;

void main() {
  group('supportsQuizZoomMemory', () {
    test('covers the platforms that reset page zoom on navigation', () {
      expect(supportsQuizZoomMemory(platform: TargetPlatform.android), isTrue);
      expect(supportsQuizZoomMemory(platform: TargetPlatform.iOS), isTrue);
      expect(supportsQuizZoomMemory(platform: TargetPlatform.windows), isFalse);
      expect(supportsQuizZoomMemory(platform: TargetPlatform.macOS), isFalse);
      expect(supportsQuizZoomMemory(platform: TargetPlatform.linux), isFalse);
    });
  });

  group('clampQuizZoomScale', () {
    test('keeps values inside the supported range and repairs junk', () {
      expect(clampQuizZoomScale(1.0), 1.0);
      expect(clampQuizZoomScale(0.01), quizMinZoomScale);
      expect(clampQuizZoomScale(99.0), quizMaxZoomScale);
      expect(clampQuizZoomScale(double.nan), 1.0);
      expect(clampQuizZoomScale(double.infinity), 1.0);
    });
  });

  group('QuizZoomMemory', () {
    test('restores the reader zoom on the next document', () {
      final memory = QuizZoomMemory();

      // Page 1 commits at the default scale, reader pinches to 1.6.
      expect(memory.planRestore(1.0), isNull);
      memory.armRecording();
      expect(memory.isRecording, isTrue);
      memory.recordScale(1.6);
      expect(memory.rememberedScale, 1.6);

      // "Trang tiếp" navigates: the platform resets the scale to 1.0.
      memory.beginDocument();
      expect(memory.isRecording, isFalse);
      memory.recordScale(1.0);
      expect(
        memory.rememberedScale,
        1.6,
        reason: 'the navigation reset must not overwrite the reader choice',
      );

      final factor = memory.planRestore(1.0);
      expect(factor, closeTo(1.6, 1e-9));

      memory.finishRestore(1.6);
      memory.armRecording();
      expect(memory.isRecording, isTrue);
      // The echo of our own zoomBy must be ignored.
      memory.recordScale(1.6);
      expect(memory.rememberedScale, closeTo(1.6, 1e-9));
    });

    test('reapplies zoom through several quiz pages', () {
      final memory = QuizZoomMemory()..seed(1.35);

      for (var page = 0; page < 4; page++) {
        memory.beginDocument();
        memory.recordScale(1.0);
        final factor = memory.planRestore(1.0);
        expect(factor, closeTo(1.35, 1e-9), reason: 'page $page');
        memory.finishRestore(1.35);
        memory.armRecording();
      }
      expect(memory.rememberedScale, closeTo(1.35, 1e-9));
    });

    test('a real reader change after a restore is still recorded', () {
      final memory = QuizZoomMemory()..seed(1.4);
      memory.beginDocument();
      expect(memory.planRestore(1.0), closeTo(1.4, 1e-9));
      memory.finishRestore(1.4);
      memory.armRecording();

      memory.recordScale(2.2);
      expect(memory.rememberedScale, closeTo(2.2, 1e-9));
    });

    test('does nothing when the reader never zoomed', () {
      final memory = QuizZoomMemory();
      expect(memory.planRestore(1.0), isNull);
      memory.beginDocument();
      expect(memory.planRestore(1.0), isNull);
      memory.armRecording();
      expect(memory.isRecording, isTrue);
    });

    test('avoids a redundant restore already within tolerance', () {
      final memory = QuizZoomMemory()..seed(1.01);
      expect(memory.planRestore(1.0), isNull);
    });

    test('restores zoom-out below the default scale too', () {
      final memory = QuizZoomMemory()..seed(0.7);
      memory.beginDocument();
      final factor = memory.planRestore(1.0);
      expect(factor, closeTo(0.7, 1e-9));
    });

    test('falls back to a sane document scale when the platform reports junk',
        () {
      final memory = QuizZoomMemory()..seed(1.5);
      memory.beginDocument();
      expect(memory.planRestore(null), closeTo(1.5, 1e-9));
      expect(memory.documentScale, 1.0);
      memory.beginDocument();
      expect(memory.planRestore(0), closeTo(1.5, 1e-9));
      memory.beginDocument();
      expect(memory.planRestore(double.nan), closeTo(1.5, 1e-9));
    });

    test('ignores scale events that arrive before any document settles', () {
      final memory = QuizZoomMemory()..seed(1.5);
      memory.beginDocument();
      // Reset event before onLoadStop: must not be recorded as a choice.
      memory.recordScale(1.0);
      expect(memory.rememberedScale, 1.5);
    });

    test('a late platform reset during the restore window is still ignored', () {
      final memory = QuizZoomMemory()..seed(1.6);
      memory.beginDocument();
      final factor = memory.planRestore(1.0);
      expect(factor, closeTo(1.6, 1e-9));
      // Platform reports the reset AFTER planRestore but before finishRestore.
      memory.recordScale(1.0);
      memory.finishRestore(1.6);
      expect(memory.rememberedScale, 1.6);
    });

    test('converges when the observed scale differs from the estimate', () {
      final memory = QuizZoomMemory()..seed(1.6);
      memory.beginDocument();
      expect(memory.planRestore(1.0), closeTo(1.6, 1e-9));
      // The real starting scale was 0.8, so we only reached 1.28.
      memory.finishRestore(1.28);
      final second = memory.planRestore(1.28);
      expect(second, closeTo(1.6 / 1.28, 1e-9));
      memory.finishRestore(1.6);
      expect(memory.planRestore(1.6), isNull);
    });

    test('isSettled reports whether the applied zoom took effect', () {
      final memory = QuizZoomMemory()..seed(1.6);
      memory.beginDocument();
      expect(memory.planRestore(1.0), closeTo(1.6, 1e-9));
      expect(memory.isSettled(1.0), isFalse);
      expect(memory.isSettled(1.28), isFalse);
      expect(memory.isSettled(1.6), isTrue);
      memory.finishRestore(1.6);
      expect(memory.isSettled(1.61), isTrue);
    });

    test('isSettled is true when the reader never zoomed', () {
      final memory = QuizZoomMemory();
      expect(memory.isSettled(1.0), isTrue);
      expect(memory.isSettled(null), isTrue);
    });

    test('isSettled is false for an unreadable scale', () {
      final memory = QuizZoomMemory()..seed(1.6);
      memory.beginDocument();
      expect(memory.isSettled(null), isFalse);
      expect(memory.isSettled(double.nan), isFalse);
      expect(memory.isSettled(0), isFalse);
    });

    group('resolveRestoreOutcome', () {
      test('settles once the remembered zoom is reached', () {
        final memory = QuizZoomMemory()..seed(1.6);
        memory.beginDocument();
        memory.planRestore(1.0);
        expect(
          memory.resolveRestoreOutcome(1.6, previousScale: 1.0),
          QuizZoomRestoreOutcome.settled,
        );
      });

      test('retries when the scale moved but is still off', () {
        final memory = QuizZoomMemory()..seed(1.6);
        memory.beginDocument();
        memory.planRestore(1.0);
        expect(
          memory.resolveRestoreOutcome(1.28, previousScale: 1.0),
          QuizZoomRestoreOutcome.retry,
        );
      });

      test('never retries when the platform has not reported the change yet', () {
        final memory = QuizZoomMemory()..seed(1.6);
        memory.beginDocument();
        memory.planRestore(1.0);
        // A stale read equals the pre-zoomBy scale: retrying would overshoot.
        expect(
          memory.resolveRestoreOutcome(1.0, previousScale: 1.0),
          QuizZoomRestoreOutcome.stop,
        );
        expect(
          memory.resolveRestoreOutcome(null, previousScale: 1.0),
          QuizZoomRestoreOutcome.stop,
        );
      });
    });

    test('restore keeps recording paused until armed', () {
      final memory = QuizZoomMemory()..seed(1.6);
      memory.beginDocument();
      final factor = memory.planRestore(1.0);
      expect(factor, closeTo(1.6, 1e-9));
      expect(
        memory.isRecording,
        isFalse,
        reason: 'the zoomBy echo must not be recorded as a reader gesture',
      );
      memory.finishRestore(1.6);
      expect(
        memory.isRecording,
        isFalse,
        reason: 'the platform may still settle its own reset',
      );
      memory.recordScale(1.0);
      expect(memory.rememberedScale, closeTo(1.6, 1e-9));

      memory.armRecording();
      expect(memory.isRecording, isTrue);
      memory.recordScale(2.4);
      expect(memory.rememberedScale, closeTo(2.4, 1e-9));
    });

    test('a document already at the remembered zoom needs no zoomBy', () {
      final memory = QuizZoomMemory()..seed(1.0);
      memory.beginDocument();
      expect(memory.planRestore(1.0), isNull);
      memory.armRecording();
      expect(memory.isRecording, isTrue);
    });

    test('finishRestore never lets later pinches be dropped after arming', () {
      final memory = QuizZoomMemory()..seed(1.5);
      memory.beginDocument();
      expect(memory.isRecording, isFalse);
      memory.finishRestore(null);
      memory.armRecording();
      memory.recordScale(2.4);
      expect(memory.rememberedScale, closeTo(2.4, 1e-9));
    });

    test('clamps extreme reader zooms into the supported range', () {
      final memory = QuizZoomMemory();
      memory.planRestore(1.0);
      memory.armRecording();
      memory.recordScale(9.5);
      expect(memory.rememberedScale, quizMaxZoomScale);
      memory.recordScale(0.05);
      expect(memory.rememberedScale, quizMinZoomScale);
    });

    test('seed never overwrites an existing reader choice', () {
      final memory = QuizZoomMemory();
      memory.planRestore(1.0);
      memory.armRecording();
      memory.recordScale(1.4);
      memory.seed(1.9);
      expect(memory.rememberedScale, 1.4);
    });

    test('seed ignores junk values', () {
      final memory = QuizZoomMemory()
        ..seed(null)
        ..seed(0)
        ..seed(-2)
        ..seed(double.nan);
      expect(memory.rememberedScale, isNull);
    });
  });

  group('QuizZoomStore', () {
    late Directory tempDir;

    setUp(() async {
      tempDir = await Directory.systemTemp.createTemp('uth_quiz_zoom_test');
    });

    tearDown(() async {
      if (await tempDir.exists()) {
        await tempDir.delete(recursive: true);
      }
    });

    test('round-trips the page zoom without storing anything else', () async {
      final store = QuizZoomStore(supportDirectory: () async => tempDir);
      expect(await store.load(), isNull);

      await store.save(1.45);
      expect(await store.load(), closeTo(1.45, 1e-9));

      final file = File(
        path.join(tempDir.path, 'uthhelper', 'quiz-prefs', 'zoom.json'),
      );
      expect(await file.exists(), isTrue);
      expect(jsonDecode(await file.readAsString()), {'page_zoom': 1.45});
    });

    test('clamps persisted values into the supported range', () async {
      final store = QuizZoomStore(supportDirectory: () async => tempDir);
      await store.save(50);
      expect(await store.load(), quizMaxZoomScale);
    });

    test('returns null for a corrupt or foreign payload', () async {
      final store = QuizZoomStore(supportDirectory: () async => tempDir);
      final file = File(
        path.join(tempDir.path, 'uthhelper', 'quiz-prefs', 'zoom.json'),
      );
      await file.parent.create(recursive: true);

      await file.writeAsString('not json');
      expect(await store.load(), isNull);

      await file.writeAsString(jsonEncode({'other': 1}));
      expect(await store.load(), isNull);

      await file.writeAsString(jsonEncode({'page_zoom': 'big'}));
      expect(await store.load(), isNull);

      await file.writeAsString(jsonEncode({'page_zoom': -1}));
      expect(await store.load(), isNull);
    });

    test('swallows storage failures instead of breaking a quiz', () async {
      final store = QuizZoomStore(
        supportDirectory: () async => throw const FileSystemException('nope'),
      );
      expect(await store.load(), isNull);
      await store.save(1.3);
    });
  });
}
