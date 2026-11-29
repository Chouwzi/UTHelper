import 'package:posthog_flutter/posthog_flutter.dart';

import 'posthog.dart';

/// Emits only purpose-built background-sync operational logs to PostHog.
///
/// Existing application and native logs remain on their current outputs and
/// are deliberately not forwarded by this package.
class PostHogBackgroundSyncLogger {
  const PostHogBackgroundSyncLogger._();

  static Future<void> serviceInitialized() {
    return _info('background_sync_service_initialized');
  }

  static Future<void> methodCompleted(String methodName) {
    return _info(
      'background_sync_method_completed',
      {'method_name': methodName},
    );
  }

  static Future<void> methodFailed(String methodName) {
    return _error('background_sync_method_failed', {'method_name': methodName});
  }

  static Future<void> _info(
    String body, [
    Map<String, Object>? attributes,
  ]) async {
    try {
      await ensurePostHogSetup();
      Posthog().logger.info(body, attributes);
    } catch (_) {
      // Logging must never interrupt the background-sync operation.
    }
  }

  static Future<void> _error(
    String body, [
    Map<String, Object>? attributes,
  ]) async {
    try {
      await ensurePostHogSetup();
      Posthog().logger.error(body, attributes);
    } catch (_) {
      // Logging must never interrupt the background-sync operation.
    }
  }
}
