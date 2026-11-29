import 'dart:typed_data';

import 'package:flet/flet.dart';
import 'package:flutter/services.dart';

class UthBackgroundSyncService extends FletService {
  UthBackgroundSyncService({required super.control});

  static const MethodChannel _channel =
      MethodChannel('com.uthelper/background_sync');

  @override
  void init() {
    super.init();
    control.addInvokeMethodListener(_invokeMethod);
  }

  static dynamic _normalizeForMethodChannel(
    dynamic value, {
    required bool dropPrivateKeys,
    Set<Object>? seen,
  }) {
    if (value == null ||
        value is bool ||
        value is int ||
        value is String ||
        value is TypedData) {
      return value;
    }
    if (value is double) {
      if (value.isNaN || value.isInfinite) {
        return null;
      }
      return value;
    }
    if (value is DateTime) {
      return value.toIso8601String();
    }
    if (value is Duration) {
      return value.inMicroseconds;
    }
    if (value is Map) {
      final activeSeen = seen ?? Set<Object>.identity();
      if (!activeSeen.add(value)) {
        return null;
      }
      try {
        final normalized = <String, dynamic>{};
        for (final entry in value.entries) {
          if (entry.key == null) {
            continue;
          }
          final key = entry.key.toString();
          if (dropPrivateKeys && key.startsWith('_')) {
            continue;
          }
          normalized[key] = _normalizeForMethodChannel(
            entry.value,
            dropPrivateKeys: dropPrivateKeys,
            seen: activeSeen,
          );
        }
        return normalized;
      } finally {
        activeSeen.remove(value);
      }
    }
    if (value is Iterable) {
      final activeSeen = seen ?? Set<Object>.identity();
      if (!activeSeen.add(value)) {
        return null;
      }
      try {
        return value
            .map<dynamic>(
              (item) => _normalizeForMethodChannel(
                item,
                dropPrivateKeys: dropPrivateKeys,
                seen: activeSeen,
              ),
            )
            .toList();
      } finally {
        activeSeen.remove(value);
      }
    }
    return value.toString();
  }

  Future<dynamic> _invokeMethod(String name, dynamic args) {
    final dropPrivateKeys =
        name != 'write_app_secrets' && name != 'read_app_secrets';
    return _channel.invokeMethod<dynamic>(
      name,
      _normalizeForMethodChannel(args, dropPrivateKeys: dropPrivateKeys),
    );
  }

  @override
  void dispose() {
    control.removeInvokeMethodListener(_invokeMethod);
    super.dispose();
  }
}
