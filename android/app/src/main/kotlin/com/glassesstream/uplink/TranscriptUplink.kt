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
    scope: CoroutineScope,
    private val onStatus: (String) -> Unit,
    private val onDelivered: () -> Unit = {},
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
                            response.isSuccessful to (if (response.isSuccessful) {
                                "Transcript delivered to laptop"
                            } else {
                                "Transcript upload failed (HTTP ${response.code})"
                            })
                        }
                    } catch (error: Exception) {
                        Log.w("TranscriptUplink", "Transcript id=${item.id} upload failed", error)
                        false to "Transcript upload failed: laptop unavailable"
                    }
                }
                onStatus(delivered.second)
                if (delivered.first && enabled && item.generation == generation) {
                    onDelivered()
                }
            }
        }
    }

    fun send(host: String, text: String, jpeg: ByteArray? = null) {
        if (!enabled || text.isBlank()) return
        val activated = TranscriptGate.activatedText(text)
        if (activated == null) {
            onStatus("Waiting for Hey Glasses; transcript stays on phone")
            return
        }
        if (host.isBlank()) {
            onStatus("Configure the server host before uploading transcripts")
        } else if (pending.trySend(Pending(host, activated, jpeg, UUID.randomUUID().toString(),
                       generation, clocks.elapsedRealtimeNanos())).isFailure) {
            Log.w("TranscriptUplink", "Transcript upload queue full")
            onStatus("Transcript upload queue full")
        }
    }
}
