import 'package:flet/flet.dart';
import 'package:flet_uth_background_sync/src/service.dart';
import 'package:flutter/services.dart';
import 'package:flutter_test/flutter_test.dart';

class _FakeControl extends Fake implements Control {
  InvokeControlMethodCallback? listener;

  @override
  void addInvokeMethodListener(InvokeControlMethodCallback callback) {
    listener = callback;
  }

  @override
  void removeInvokeMethodListener(InvokeControlMethodCallback callback) {
    if (listener == callback) {
      listener = null;
    }
  }
}

void main() {
  TestWidgetsFlutterBinding.ensureInitialized();

  const channel = MethodChannel('com.uthelper/background_sync');

  tearDown(() {
    TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
        .setMockMethodCallHandler(channel, null);
  });

  test(
    'UthBackgroundSyncService normalizes DateTime, Duration, Iterables, and strips underscore keys before StandardMessageCodec',
    () async {
      MethodCall? capturedCall;
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(channel, (MethodCall call) async {
        capturedCall = call;
        return <String, dynamic>{'imported': 1, 'scheduled': 1, 'cancelled': 0};
      });

      final control = _FakeControl();
      final service = UthBackgroundSyncService(control: control);
      service.init();
      addTearDown(service.dispose);

      final rawBytes = Uint8List.fromList(<int>[1, 2, 3]);
      final inputActivity = <Object?, Object?>{
        'id': 'quiz_101',
        'title': 'Quiz 3',
        '_deadline_dt': DateTime.utc(2026, 11, 30, 16, 59, 0),
        '_title_lower': 'quiz 3',
        'tags': <String>{'urgent'},
        'raw_bytes': rawBytes,
        'details': <String, Object?>{
          'open_time': DateTime.utc(2026, 11, 29, 1, 0, 0),
          'window': const Duration(minutes: 45),
          'status_data': <String, String>{'Trạng thái nộp bài': 'submitted'},
          '_internal_cache': DateTime.utc(2026, 11, 29),
        },
      };

      final response = await control.listener!(
        'import_activities',
        <String, Object?>{
          'activities': <Map<Object?, Object?>>[inputActivity],
          'authoritative': true,
          '_debug_meta': DateTime.utc(2026, 11, 29),
        },
      );

      expect(response, <String, dynamic>{
        'imported': 1,
        'scheduled': 1,
        'cancelled': 0,
      });
      expect(capturedCall?.method, 'import_activities');

      final args = capturedCall!.arguments as Map<Object?, Object?>;
      expect(args.containsKey('_debug_meta'), isFalse);
      expect(args['authoritative'], isTrue);

      final activities = args['activities'] as List<Object?>;
      expect(activities, hasLength(1));
      final forwarded = activities.single as Map<Object?, Object?>;
      expect(forwarded.containsKey('_deadline_dt'), isFalse);
      expect(forwarded.containsKey('_title_lower'), isFalse);
      expect(forwarded['id'], 'quiz_101');
      expect(forwarded['tags'], <Object?>['urgent']);
      expect(forwarded['raw_bytes'], Uint8List.fromList(<int>[1, 2, 3]));

      final details = forwarded['details'] as Map<Object?, Object?>;
      expect(details.containsKey('_internal_cache'), isFalse);
      expect(details['open_time'], '2026-11-29T01:00:00.000Z');
      expect(details['window'], const Duration(minutes: 45).inMicroseconds);
      expect(
        details['status_data'],
        <Object?, Object?>{'Trạng thái nộp bài': 'submitted'},
      );

      // Caller map is untouched.
      expect(inputActivity.containsKey('_deadline_dt'), isTrue);
    },
  );

  test(
    'UthBackgroundSyncService breaks cycles, preserves shared DAG nodes and non-finite doubles, and keeps underscore keys for write_app_secrets',
    () async {
      final capturedCalls = <MethodCall>[];
      TestDefaultBinaryMessengerBinding.instance.defaultBinaryMessenger
          .setMockMethodCallHandler(channel, (MethodCall call) async {
        capturedCalls.add(call);
        return true;
      });

      final control = _FakeControl();
      final service = UthBackgroundSyncService(control: control);
      service.init();
      addTearDown(service.dispose);

      final cyclicMap = <String, Object?>{'id': 'cycle'};
      cyclicMap['self'] = cyclicMap;
      final cyclicList = <Object?>['head'];
      cyclicList.add(cyclicList);
      cyclicMap['list'] = cyclicList;

      final sharedLeaf = <String, Object?>{
        'label': 'shared',
        'at': DateTime.utc(2026, 11, 29, 8, 0, 0),
        'nan': double.nan,
        'inf': double.infinity,
        'neg_inf': double.negativeInfinity,
      };

      await control.listener!(
        'import_activities',
        <String, Object?>{
          'activities': <Object?>[
            cyclicMap,
            <String, Object?>{'first': sharedLeaf, 'second': sharedLeaf},
          ],
          'authoritative': true,
        },
      );

      await control.listener!(
        'write_app_secrets',
        <String, Object?>{
          'secrets': <String, Object?>{
            'password': 'pw',
            '_legacy_secret_key': 'keep-me',
          },
        },
      );

      expect(capturedCalls, hasLength(2));

      final importArgs = capturedCalls[0].arguments as Map<Object?, Object?>;
      final activities = importArgs['activities'] as List<Object?>;
      final decodedCycle = activities[0] as Map<Object?, Object?>;
      expect(decodedCycle['id'], 'cycle');
      expect(decodedCycle['self'], isNull);
      expect(decodedCycle['list'], <Object?>['head', null]);

      final decodedDag = activities[1] as Map<Object?, Object?>;
      final expectedLeaf = <Object?, Object?>{
        'label': 'shared',
        'at': '2026-11-29T08:00:00.000Z',
        'nan': null,
        'inf': null,
        'neg_inf': null,
      };
      expect(decodedDag['first'], expectedLeaf);
      expect(decodedDag['second'], expectedLeaf);

      final secretArgs = capturedCalls[1].arguments as Map<Object?, Object?>;
      final secrets = secretArgs['secrets'] as Map<Object?, Object?>;
      expect(secrets, <Object?, Object?>{
        'password': 'pw',
        '_legacy_secret_key': 'keep-me',
      });
    },
  );
}
