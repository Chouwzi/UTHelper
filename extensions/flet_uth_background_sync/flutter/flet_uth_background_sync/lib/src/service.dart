import 'dart:async';

import 'package:flet/flet.dart';
import 'package:flutter/services.dart';
import 'package:posthog_flutter/posthog_flutter.dart';

import 'posthog.dart';
import 'posthog_log.dart';

class UthBackgroundSyncService extends FletService {
  UthBackgroundSyncService({required super.control});

  static const MethodChannel _channel =
      MethodChannel('com.uthelper/background_sync');

  @override
  void init() {
    super.init();
    control.addInvokeMethodListener(_invokeMethod);
    unawaited(PostHogBackgroundSyncLogger.serviceInitialized());
  }

  Future<dynamic> _invokeMethod(String name, dynamic args) async {
    try {
      final result = await _channel.invokeMethod<dynamic>(name, args);
      unawaited(
        _captureMethodOutcome('background_sync_method_completed', name),
      );
      unawaited(PostHogBackgroundSyncLogger.methodCompleted(name));
      return result;
    } catch (_) {
      unawaited(_captureMethodOutcome('background_sync_method_failed', name));
      unawaited(PostHogBackgroundSyncLogger.methodFailed(name));
      rethrow;
    }
  }

  Future<void> _captureMethodOutcome(String eventName, String methodName) async {
    try {
      await ensurePostHogSetup();
      await Posthog().capture(
        eventName: eventName,
        properties: {'method_name': methodName},
      );
    } catch (_) {
      // Analytics must never interrupt the background-sync operation.
    }
  }

  @override
  void dispose() {
    control.removeInvokeMethodListener(_invokeMethod);
    super.dispose();
  }
}
