import 'dart:convert';
import 'dart:io';

import 'package:flutter/foundation.dart'
    show TargetPlatform, defaultTargetPlatform, visibleForTesting;
import 'package:path/path.dart' as path;
import 'package:path_provider/path_provider.dart';

/// Lowest/highest page zoom UTHelper will restore for a Moodle quiz page.
const double quizMinZoomScale = 0.5;
const double quizMaxZoomScale = 3.0;

/// Scale differences below this are treated as "already at the wanted zoom".
const double quizZoomTolerance = 0.02;

/// Platforms whose native WebView resets the page zoom whenever a new document
/// commits, and that expose both `getZoomScale()` and `zoomBy()` through
/// `flutter_inappwebview`.
///
/// Android resets the page scale on every navigation, so a student who pinched
/// in to read a question loses that zoom as soon as Moodle serves the next page
/// of the attempt. iOS behaves the same way through `UIScrollView.zoomScale`.
/// Windows WebView2 keeps its own per-origin zoom and the plugin does not
/// implement `zoomBy` there, so it is excluded.
bool supportsQuizZoomMemory({TargetPlatform? platform}) {
  final active = platform ?? defaultTargetPlatform;
  return active == TargetPlatform.android || active == TargetPlatform.iOS;
}

double clampQuizZoomScale(double scale) {
  if (!scale.isFinite) return 1.0;
  if (scale < quizMinZoomScale) return quizMinZoomScale;
  if (scale > quizMaxZoomScale) return quizMaxZoomScale;
  return scale;
}

/// What the caller should do after one `zoomBy` attempt.
enum QuizZoomRestoreOutcome {
  /// The WebView is already at the remembered zoom; stop.
  settled,

  /// The scale moved but is still off; apply the remaining factor again.
  retry,

  /// The scale did not move, so the platform has not reported it yet (or
  /// refused the call). Never re-apply blindly: `zoomBy` multiplies, so a
  /// second application would overshoot the reader's zoom.
  stop,
}

/// Remembers the reader's quiz zoom across Moodle page navigations.
///
/// A document navigation always resets the native page scale, so the widget
/// keeps the last scale the *reader* chose and re-applies it after each load.
///
/// Scale events are only recorded once a document is settled and listening is
/// armed. Listening is off from the start of a navigation until the restore
/// sequence finishes plus a short settle delay, so neither the platform's own
/// reset nor the echo of our `zoomBy` can be mistaken for a reader gesture.
class QuizZoomMemory {
  QuizZoomMemory({
    this.minScale = quizMinZoomScale,
    this.maxScale = quizMaxZoomScale,
    this.tolerance = quizZoomTolerance,
  });

  final double minScale;
  final double maxScale;
  final double tolerance;

  double? _rememberedScale;
  double _documentScale = 1.0;
  bool _documentStarted = false;
  bool _recording = false;
  double? _lastAppliedScale;

  /// Last scale the reader actually chose, or null when they never zoomed.
  double? get rememberedScale => _rememberedScale;

  /// Scale the current document started at, before any restore was applied.
  double get documentScale => _documentScale;

  /// Whether scale events are currently treated as reader gestures.
  bool get isRecording => _recording;

  double _clamp(double scale) {
    if (!scale.isFinite) return 1.0;
    if (scale < minScale) return minScale;
    if (scale > maxScale) return maxScale;
    return scale;
  }

  double _sane(double? scale) =>
      (scale != null && scale.isFinite && scale > 0) ? _clamp(scale) : 1.0;

  /// Seeds the remembered zoom from a persisted preference.
  ///
  /// Never overwrites a fresher reader choice.
  void seed(double? scale) {
    if (scale == null || !scale.isFinite || scale <= 0) return;
    _rememberedScale ??= _clamp(scale);
  }

  /// Marks the start of a document navigation.
  ///
  /// The zoom reset that follows is not a reader choice, so scale events stay
  /// ignored until the restore for this document finishes.
  void beginDocument() {
    _recording = false;
    _documentStarted = false;
    _lastAppliedScale = null;
  }

  /// Records an `onZoomScaleChanged` event reported by the native WebView.
  void recordScale(double scale) {
    if (!_recording || !scale.isFinite || scale <= 0) return;
    final next = _clamp(scale);
    final applied = _lastAppliedScale;
    if (applied != null && (next - applied).abs() <= tolerance) {
      // Echo of our own `zoomBy` call, not a reader gesture.
      return;
    }
    _lastAppliedScale = null;
    _rememberedScale = next;
  }

  /// Computes the `zoomBy` factor needed to bring the freshly loaded document
  /// back to the remembered zoom.
  ///
  /// Returns null when there is nothing to apply. Recording is deliberately
  /// left paused: the platform may still settle its own reset after this point,
  /// so the caller arms recording only after its settle delay.
  double? planRestore(double? currentScale) {
    final current = _sane(currentScale);
    if (!_documentStarted) {
      _documentStarted = true;
      _documentScale = current;
    }
    final remembered = _rememberedScale;
    if (remembered == null) return null;
    final factor = remembered / current;
    if (!factor.isFinite || factor <= 0) return null;
    if ((factor - 1.0).abs() <= tolerance) {
      _lastAppliedScale = current;
      return null;
    }
    return factor;
  }

  /// Whether the WebView now sits at the reader's remembered zoom.
  bool isSettled(double? observedScale) {
    final remembered = _rememberedScale;
    if (remembered == null) return true;
    if (observedScale == null ||
        !observedScale.isFinite ||
        observedScale <= 0) {
      return false;
    }
    final observed = _clamp(observedScale);
    if (remembered <= 0) return true;
    return ((observed / remembered) - 1.0).abs() <= tolerance;
  }

  /// Decides whether to retry the restore after reading [observedScale].
  ///
  /// [previousScale] is the scale read just before `zoomBy`. When the platform
  /// has not reported the new scale yet the two are equal, and retrying would
  /// apply the factor twice.
  QuizZoomRestoreOutcome resolveRestoreOutcome(
    double? observedScale, {
    double? previousScale,
  }) {
    if (isSettled(observedScale)) return QuizZoomRestoreOutcome.settled;
    final observed = _sane(observedScale);
    final previous = _sane(previousScale);
    if ((observed - previous).abs() <= tolerance) {
      return QuizZoomRestoreOutcome.stop;
    }
    return QuizZoomRestoreOutcome.retry;
  }

  /// Ends the restore sequence for this document.
  ///
  /// [observedScale] is read back from the WebView after `zoomBy`, so its echo
  /// can be recognised even when the real starting scale differed from the
  /// estimate. Listening stays off; call [armRecording] after the settle delay.
  void finishRestore(double? observedScale) {
    _lastAppliedScale = _sane(observedScale);
    _recording = false;
  }

  /// Starts treating scale events as the reader's own gestures again.
  void armRecording() {
    _recording = true;
  }

  @visibleForTesting
  void reset() {
    _rememberedScale = null;
    _documentScale = 1.0;
    _documentStarted = false;
    _recording = false;
    _lastAppliedScale = null;
  }
}

/// Best-effort on-disk store for the reader's quiz zoom.
///
/// The payload is a single number: never a URL, cookie, question, or account
/// identity. Every failure is swallowed, because a missing zoom memory must
/// never block a quiz.
class QuizZoomStore {
  QuizZoomStore({
    Future<Directory> Function()? supportDirectory,
    this.fileName = 'zoom.json',
  }) : _supportDirectory = supportDirectory ?? getApplicationSupportDirectory;

  final Future<Directory> Function() _supportDirectory;
  final String fileName;

  Future<File> _storeFile() async {
    final support = await _supportDirectory();
    final directory = Directory(
      path.join(support.path, 'uthhelper', 'quiz-prefs'),
    );
    return File(path.join(directory.path, fileName));
  }

  Future<double?> load() async {
    try {
      final file = await _storeFile();
      if (!await file.exists()) return null;
      final decoded = jsonDecode(await file.readAsString());
      if (decoded is! Map) return null;
      final raw = decoded['page_zoom'];
      if (raw is! num) return null;
      final scale = raw.toDouble();
      if (!scale.isFinite || scale <= 0) return null;
      return scale;
    } catch (_) {
      return null;
    }
  }

  Future<void> save(double scale) async {
    if (!scale.isFinite || scale <= 0) return;
    try {
      final file = await _storeFile();
      await file.parent.create(recursive: true);
      await file.writeAsString(
        jsonEncode({'page_zoom': clampQuizZoomScale(scale)}),
        flush: true,
      );
    } catch (_) {
      // A zoom preference is not worth failing a quiz over.
    }
  }
}
