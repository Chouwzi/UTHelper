import 'dart:async';

import 'package:flet/flet.dart';

import 'posthog.dart';
import 'service.dart';

class Extension extends FletExtension {
  @override
  FletService? createService(Control control) {
    if (control.type != 'UthBackgroundSync') {
      return null;
    }

    unawaited(ensurePostHogSetup());
    return UthBackgroundSyncService(control: control);
  }
}
