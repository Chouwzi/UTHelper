import 'package:flutter/foundation.dart';
import 'package:posthog_flutter/posthog_flutter.dart';

/// Build-time configuration supplied with `--dart-define` by the host app.
class PosthogEnv {
  static const projectToken = String.fromEnvironment('POSTHOG_PROJECT_TOKEN');
  static const host = String.fromEnvironment('POSTHOG_HOST');
}

Future<void>? _setupFuture;

/// Configures PostHog once for the host app.
///
/// The host application must pass `POSTHOG_PROJECT_TOKEN` and `POSTHOG_HOST`
/// through `--dart-define`. The `.env` file documents their configured values.
Future<void> ensurePostHogSetup() {
  return _setupFuture ??= _setupPostHog();
}

Future<void> _setupPostHog() async {
  if (PosthogEnv.projectToken.isEmpty) {
    _reportMissingConfiguration('POSTHOG_PROJECT_TOKEN');
    return;
  }
  if (PosthogEnv.host.isEmpty) {
    _reportMissingConfiguration('POSTHOG_HOST');
    return;
  }

  final config = PostHogConfig(PosthogEnv.projectToken);
  config.host = PosthogEnv.host;
  config.debug = kDebugMode;

  // Resource attributes for the dedicated background-sync log stream.
  // Only logs explicitly emitted through PostHogBackgroundSyncLogger are sent.
  config.logsConfig.serviceName = 'flet_uth_background_sync';

  // Report otherwise-uncaught Flutter framework and platform dispatcher
  // exceptions through PostHog Error Tracking from this single global setup.
  config.errorTrackingConfig.captureFlutterErrors = true;
  config.errorTrackingConfig.capturePlatformDispatcherErrors = true;
  config.errorTrackingConfig.inAppIncludes.add(
    'package:flet_uth_background_sync',
  );

  try {
    await Posthog().setup(config);
  } catch (error, stackTrace) {
    if (kDebugMode) {
      FlutterError.reportError(
        FlutterErrorDetails(
          exception: error,
          stack: stackTrace,
          library: 'flet_uth_background_sync PostHog setup',
        ),
      );
    }
  }
}

void _reportMissingConfiguration(String variable) {
  if (!kDebugMode) {
    return;
  }

  FlutterError.reportError(
    FlutterErrorDetails(
      exception: StateError(
        '$variable variable required by PostHog is missing or un-configured, '
        'this causes events to be silently missed. This error stops appearing '
        'once $variable is configured',
      ),
      library: 'flet_uth_background_sync PostHog setup',
    ),
  );
}
