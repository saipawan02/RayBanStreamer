package com.glassesstream.uplink

import com.glassesstream.util.SystemClocks
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.channels.Channel
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody
import org.json.JSONObject
import android.util.Base64
import android.util.Log
import java.util.UUID
import java.util.concurrent.TimeUnit

/** Ordered, bounded delivery of final DAT transcripts. Never retry device commands. */
class TranscriptUplink(
    private val scope: CoroutineScope,
    private val onStatus: (String) -> Unit,
    private val onDelivered: () -> Unit = {},
    private val onConversationClosed: () -> Unit = {},
) {
    private data class Pending(val host: String, val text: String, val jpeg: ByteArray?, val id: String,
                               val generation: Int, val capturedAt: Long)
    private val clocks = SystemClocks()
    private var generation = 0
    private val pending = Channel<Pending>(8)
    private val client = OkHttpClient.Builder().callTimeout(5, TimeUnit.SECONDS).build()
    @Volatile var enabled = false
        set(value) {
            if (field != value) generation++
            field = value
        }

    init {
        scope.launch {
            for (item in pending) {
                if (!enabled || item.generation != generation) continue
                if (clocks.elapsedRealtimeNanos() - item.capturedAt > 3_000_000_000L) {
                    Log.w("TranscriptUplink", "Discarded stale transcript id=${item.id}")
                    onStatus("Old transcript discarded: laptop connection too slow")
                    continue
                }
                val delivered = withContext(Dispatchers.IO) {
                    try {
                        val scheme = if (item.host.contains(".trycloudflare.com")) "https" else "http"
                        val body = JSONObject().put("text", item.text).put("id", item.id).apply {
                            item.jpeg?.let { put("image_jpeg", Base64.encodeToString(it, Base64.NO_WRAP)) }
                        }.toString()
                        val request = Request.Builder()
                            .url("$scheme://${item.host}:8090/api/agent/transcript")
                            .post(body.toRequestBody("application/json".toMediaType())).build()
                        client.newCall(request).execute().use { response ->
                            Log.i("TranscriptUplink", "Transcript id=${item.id} HTTP ${response.code}")
                            val closed = response.isSuccessful && runCatching {
                                // The laptop may also have timed out before this transcript arrived.
                                JSONObject(response.body?.string() ?: "{}").optString("status") in
                                    setOf("conversation_closed", "waiting_for_wake")
                            }.getOrDefault(false)
                            Triple(response.isSuccessful, if (response.isSuccessful) {
                                "Transcript delivered to laptop"
                            } else {
                                "Transcript upload failed (HTTP ${response.code})"
                            }, closed)
                        }
                    } catch (error: Exception) {
                        Log.w("TranscriptUplink", "Transcript id=${item.id} upload failed", error)
                        Triple(false, "Transcript upload failed: laptop unavailable", false)
                    }
                }
                onStatus(delivered.second)
                if (delivered.first && enabled && item.generation == generation) {
                    if (delivered.third) onConversationClosed()
                    onDelivered()
                }
            }
        }
    }

    fun send(host: String, text: String, jpeg: ByteArray? = null): String? {
        if (!enabled || text.isBlank()) return null
        val activated = TranscriptGate.activatedText(text)
        if (activated == null) {
            onStatus("Waiting for Hey Glasses; transcript stays on phone")
            return null
        }
        return sendActivated(host, activated, jpeg)
    }

    fun sendActivated(host: String, text: String, jpeg: ByteArray? = null): String? {
        if (!enabled || text.isBlank()) return null
        val id = UUID.randomUUID().toString()
        if (host.isBlank()) {
            onStatus("Configure the server host before uploading transcripts")
            return null
        } else if (pending.trySend(Pending(host, text, jpeg, id,
                       generation, clocks.elapsedRealtimeNanos())).isFailure) {
            Log.w("TranscriptUplink", "Transcript upload queue full")
            onStatus("Transcript upload queue full")
            return null
        }
        return id
    }

    fun sendFrame(host: String, id: String, jpeg: ByteArray) {
        if (!enabled || host.isBlank() || jpeg.size > 180_000) return
        scope.launch(Dispatchers.IO) {
            try {
                val scheme = if (host.contains(".trycloudflare.com")) "https" else "http"
                val body = JSONObject().put("id", id)
                    .put("image_jpeg", Base64.encodeToString(jpeg, Base64.NO_WRAP)).toString()
                val request = Request.Builder().url("$scheme://$host:8090/api/agent/frame")
                    .post(body.toRequestBody("application/json".toMediaType())).build()
                client.newCall(request).execute().close()
            } catch (error: Exception) {
                Log.w("TranscriptUplink", "Wake frame id=$id upload failed", error)
            }
        }
    }
}
