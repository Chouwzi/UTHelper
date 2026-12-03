package com.uthelper.backgroundsync.network

import androidx.work.ListenableWorker
import com.uthelper.backgroundsync.data.NativeSettings
import com.uthelper.backgroundsync.data.SettingsStore
import com.uthelper.backgroundsync.security.MoodleCredential
import com.uthelper.backgroundsync.worker.MoodleSyncWorker
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertThrows
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.InputStream
import java.io.OutputStream
import java.net.HttpURLConnection
import java.net.URL

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35])
class MoodleWsClientTest {
    private fun fakeConnection(
        endpoint: String,
        statusCode: Int,
        body: String,
        contentTypeHeader: String? = null,
    ): HttpURLConnection = object : HttpURLConnection(URL(endpoint)) {
        private val bytes = body.toByteArray(Charsets.UTF_8)
        override fun connect() = Unit
        override fun disconnect() = Unit
        override fun usingProxy(): Boolean = false
        override fun getOutputStream(): OutputStream = ByteArrayOutputStream()
        override fun getResponseCode(): Int = statusCode
        override fun getHeaderField(name: String?): String? =
            if (name.equals("content-type", ignoreCase = true)) contentTypeHeader else null

        override fun getInputStream(): InputStream = ByteArrayInputStream(bytes)
        override fun getErrorStream(): InputStream = ByteArrayInputStream(bytes)
    }

    @Test
    fun parseEventExtractsCmidThenStripsUntrustedUrl() {
        val client = MoodleWsClient(MoodleCredential("https://courses.ut.edu.vn", "tok"))

        val trustedEvent = JSONObject(
            mapOf(
                "id" to "10",
                "timesort" to 1_900_000_000L,
                "modulename" to "assign",
                "name" to "Lab 1",
                "url" to "https://courses.ut.edu.vn/mod/assign/view.php?id=555",
            ),
        )
        val parsedTrusted = client.parseEvent(trustedEvent, 1L)
        assertNotNull(parsedTrusted)
        assertEquals("assign:555", parsedTrusted!!.activityKey)
        assertEquals("https://courses.ut.edu.vn/mod/assign/view.php?id=555", parsedTrusted.url)

        val evilEvent = JSONObject(
            mapOf(
                "id" to "11",
                "timesort" to 1_900_000_000L,
                "modulename" to "quiz",
                "name" to "Quiz 1",
                "url" to "https://evil.example/mod/quiz/view.php?id=777",
            ),
        )
        val parsedEvil = client.parseEvent(evilEvent, 1L)
        assertNotNull(parsedEvil)
        assertEquals("quiz:777", parsedEvil!!.activityKey)
        assertEquals("", parsedEvil.url)
    }

    @Test
    fun callObjectRejectsCleartextAndRedirects() {
        val httpClient = MoodleWsClient(MoodleCredential("http://courses.ut.edu.vn", "tok"))
        assertThrows(MoodleWsException::class.java) {
            httpClient.callObject("core_calendar_get_action_events_by_timesort", emptyMap())
        }

        var observedFollowRedirects: Boolean? = null
        val redirectClient = MoodleWsClient(MoodleCredential("https://courses.ut.edu.vn", "tok")) { endpoint ->
            object : HttpURLConnection(URL(endpoint)) {
                override fun connect() = Unit
                override fun disconnect() = Unit
                override fun usingProxy(): Boolean = false
                override fun getOutputStream(): OutputStream = ByteArrayOutputStream()
                override fun getResponseCode(): Int {
                    observedFollowRedirects = instanceFollowRedirects
                    return 302
                }
                override fun getInputStream(): InputStream = throw AssertionError("Should not read body")
            }
        }
        assertThrows(MoodleWsException::class.java) {
            redirectClient.callObject("core_calendar_get_action_events_by_timesort", emptyMap())
        }
        assertFalse(observedFollowRedirects!!)
    }

    @Test
    fun callObjectThrowsWsDisabledExceptionOnHttp403HtmlInsteadOfJsonException() {
        val html403 = "<!DOCTYPE html><html><head><title>403 Forbidden</title></head><body>Hệ thống bảo trì 01h00-04h00</body></html>"
        val client = MoodleWsClient(MoodleCredential("https://courses.ut.edu.vn", "tok")) { endpoint ->
            fakeConnection(endpoint, 403, html403, "text/html; charset=UTF-8")
        }

        val thrown = assertThrows(WsDisabledException::class.java) {
            client.callObject("core_calendar_get_action_events_by_timesort", emptyMap())
        }
        assertEquals(403, thrown.httpStatus)
        assertEquals("http_403", thrown.errorCode)
    }

    @Test
    fun callObjectThrowsWsDisabledExceptionOnHttp200NonJsonHtmlResponse() {
        val client = MoodleWsClient(MoodleCredential("https://courses.ut.edu.vn", "tok")) { endpoint ->
            fakeConnection(endpoint, 200, "<html><body>Login required</body></html>", "text/html; charset=utf-8")
        }

        val thrown = assertThrows(WsDisabledException::class.java) {
            client.callObject("core_calendar_get_action_events_by_timesort", emptyMap())
        }
        assertEquals(200, thrown.httpStatus)
        assertEquals("non_json_response", thrown.errorCode)
    }

    @Test
    fun callObjectThrowsWsDisabledExceptionOnEnableWsDescriptionAndServiceNotAvailable() {
        val enableWsClient = MoodleWsClient(MoodleCredential("https://courses.ut.edu.vn", "tok")) { endpoint ->
            fakeConnection(
                endpoint,
                200,
                """{"error":"Web services must be enabled in Advanced features.","errorcode":"enablewsdescription"}""",
                "application/json; charset=utf-8",
            )
        }
        val enableWsThrown = assertThrows(WsDisabledException::class.java) {
            enableWsClient.callObject("core_calendar_get_action_events_by_timesort", emptyMap())
        }
        assertEquals("enablewsdescription", enableWsThrown.errorCode)

        val unavailableClient = MoodleWsClient(MoodleCredential("https://courses.ut.edu.vn", "tok")) { endpoint ->
            fakeConnection(
                endpoint,
                200,
                """{"exception":"moodle_exception","errorcode":"servicenotavailable","message":"The Web service is not available."}""",
                "application/json",
            )
        }
        val unavailableThrown = assertThrows(WsDisabledException::class.java) {
            unavailableClient.callObject("core_calendar_get_action_events_by_timesort", emptyMap())
        }
        assertEquals("servicenotavailable", unavailableThrown.errorCode)
    }

    @Test
    fun moodleSyncWorkerTreatsWsDisabledExceptionAsNonRetryableFailure() {
        assertEquals(
            ListenableWorker.Result.failure(),
            MoodleSyncWorker.classifyFailureResult(
                WsDisabledException("WS disabled", "enablewsdescription", 403),
            ),
        )
        assertEquals(
            ListenableWorker.Result.failure(),
            MoodleSyncWorker.classifyFailureResult(
                MoodleWsException("Invalid token", "invalidtoken"),
            ),
        )
        assertEquals(
            ListenableWorker.Result.retry(),
            MoodleSyncWorker.classifyFailureResult(
                MoodleWsException("Transient failure", "servererror"),
            ),
        )
        assertEquals(
            ListenableWorker.Result.retry(),
            MoodleSyncWorker.classifyFailureResult(RuntimeException("Network timeout")),
        )
    }

    @Test
    fun callObjectHandlesNullErrorStream403Transient503HtmlAndValidJson() {
        val empty403Client = MoodleWsClient(MoodleCredential("https://courses.ut.edu.vn", "tok")) { endpoint ->
            object : HttpURLConnection(URL(endpoint)) {
                override fun connect() = Unit
                override fun disconnect() = Unit
                override fun usingProxy(): Boolean = false
                override fun getOutputStream(): OutputStream = ByteArrayOutputStream()
                override fun getResponseCode(): Int = 403
                override fun getInputStream(): InputStream = throw AssertionError("No input stream on 403")
                override fun getErrorStream(): InputStream? = null
            }
        }
        val thrown403 = assertThrows(WsDisabledException::class.java) {
            empty403Client.callObject("core_calendar_get_action_events_by_timesort", emptyMap())
        }
        assertEquals(403, thrown403.httpStatus)

        val transient503Client = MoodleWsClient(MoodleCredential("https://courses.ut.edu.vn", "tok")) { endpoint ->
            fakeConnection(endpoint, 503, "<html><body>503 Service Unavailable</body></html>", "text/html")
        }
        val thrown503 = assertThrows(MoodleWsException::class.java) {
            transient503Client.callObject("core_calendar_get_action_events_by_timesort", emptyMap())
        }
        assertFalse(thrown503 is WsDisabledException)
        assertEquals(ListenableWorker.Result.retry(), MoodleSyncWorker.classifyFailureResult(thrown503))

        val okClient = MoodleWsClient(MoodleCredential("https://courses.ut.edu.vn", "tok")) { endpoint ->
            fakeConnection(endpoint, 200, """{"events":[]}""", "application/json; charset=utf-8")
        }
        assertEquals(0, okClient.callObject("core_calendar_get_action_events_by_timesort", emptyMap()).getJSONArray("events").length())
    }

    @Test
    fun callObjectTreatsHttp429And408HtmlAsRetryableAndAllowsBlankOrNullErrorCode() {
        for (transientCode in listOf(429, 408)) {
            val transientClient = MoodleWsClient(MoodleCredential("https://courses.ut.edu.vn", "tok")) { endpoint ->
                fakeConnection(
                    endpoint,
                    transientCode,
                    "<html><body>Rate limited / timeout ($transientCode)</body></html>",
                    "text/html; charset=utf-8",
                )
            }
            val thrown = assertThrows(MoodleWsException::class.java) {
                transientClient.callObject("core_calendar_get_action_events_by_timesort", emptyMap())
            }
            assertFalse(
                "HTTP $transientCode HTML must stay retryable, not WsDisabledException",
                thrown is WsDisabledException,
            )
            assertEquals(ListenableWorker.Result.retry(), MoodleSyncWorker.classifyFailureResult(thrown))
        }

        val blankErrorCodeClient = MoodleWsClient(MoodleCredential("https://courses.ut.edu.vn", "tok")) { endpoint ->
            fakeConnection(endpoint, 200, """{"events":[],"errorcode":""}""", "application/json")
        }
        assertEquals(
            0,
            blankErrorCodeClient.callObject("core_calendar_get_action_events_by_timesort", emptyMap())
                .getJSONArray("events").length(),
        )

        val nullErrorCodeClient = MoodleWsClient(MoodleCredential("https://courses.ut.edu.vn", "tok")) { endpoint ->
            fakeConnection(endpoint, 200, """{"events":[],"errorcode":null}""", "application/json")
        }
        assertEquals(
            0,
            nullErrorCodeClient.callObject("core_calendar_get_action_events_by_timesort", emptyMap())
                .getJSONArray("events").length(),
        )
    }

    @Test
    fun settingsStoreParsesForegroundSnapshotWorkerModeAndDefaultsToWsPeriodic() {
        val context = RuntimeEnvironment.getApplication()
        val store = SettingsStore(context)
        store.clear()

        assertEquals(NativeSettings.WORKER_MODE_WS_PERIODIC, store.read().workerMode)

        store.update(mapOf("enabled" to true, "worker_mode" to "foreground_snapshot"))
        assertEquals(NativeSettings.WORKER_MODE_FOREGROUND_SNAPSHOT, store.read().workerMode)

        store.update(mapOf("enabled" to true))
        assertEquals(NativeSettings.WORKER_MODE_WS_PERIODIC, store.read().workerMode)
    }
}
