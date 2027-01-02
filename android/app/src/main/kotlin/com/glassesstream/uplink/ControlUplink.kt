package com.glassesstream.uplink

import android.util.Log
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import okhttp3.HttpUrl.Companion.toHttpUrl
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import org.json.JSONObject
import java.util.concurrent.TimeUnit

/** Receives backend speech requests independently of media streaming. */
class ControlUplink(
    private val serverHost: String,
    private val token: String,
    private val sessionId: String,
    private val scope: CoroutineScope,
    private val onSpeak: (String, String, Boolean) -> Unit,
    private val onStatus: (String) -> Unit,
) {
    private val client = OkHttpClient.Builder()
        .readTimeout(0, TimeUnit.MILLISECONDS)
        .pingInterval(20, TimeUnit.SECONDS)
        .build()
    @Volatile private var running = false
    @Volatile private var socket: WebSocket? = null
    private var reconnectJob: Job? = null

    fun start() {
        if (running) return
        running = true
        connect()
    }

    fun stop() {
        running = false
        reconnectJob?.cancel()
        reconnectJob = null
        socket?.close(1000, "Session inactive")
        socket = null
        onStatus("Backend messages offline")
    }

    fun reportResult(id: String, status: String) {
        if (!running || status !in listOf("played", "failed")) return
        socket?.send(JSONObject().put("type", "speak_result").put("id", id)
            .put("status", status).toString())
    }

    private fun connect() {
        if (!running) return
        val scheme = if (serverHost.contains(".trycloudflare.com")) "https" else "http"
        val url = "$scheme://$serverHost:8001/control/$sessionId".toHttpUrl().newBuilder()
            .addQueryParameter("token", token).build()
        val request = Request.Builder().url(url).build()
        onStatus("Connecting to backend messages")
        socket = client.newWebSocket(request, object : WebSocketListener() {
            override fun onOpen(webSocket: WebSocket, response: Response) {
                if (!running) {
                    webSocket.close(1000, "Session inactive")
                    return
                }
                onStatus("Backend messages connected")
            }

            override fun onMessage(webSocket: WebSocket, text: String) {
                try {
                    val message = JSONObject(text)
                    if (message.optString("type") != "speak") return
                    val id = message.optString("id")
                    val spokenText = message.optString("text").trim()
                    if (id.isBlank() || spokenText.isBlank() || spokenText.length > 300) return
                    if (running) onSpeak(id, spokenText, message.optBoolean("final", true))
                } catch (error: Exception) {
                    Log.w("ControlUplink", "Invalid backend control message", error)
                }
            }

            override fun onClosed(webSocket: WebSocket, code: Int, reason: String) = disconnected(webSocket)

            override fun onFailure(webSocket: WebSocket, error: Throwable, response: Response?) {
                Log.w("ControlUplink", "Backend control connection failed: ${error.message}")
                disconnected(webSocket)
            }
        })
    }

    private fun disconnected(webSocket: WebSocket) {
        if (socket !== webSocket) return
        socket = null
        if (!running) return
        onStatus("Backend messages disconnected; retrying")
        reconnectJob?.cancel()
        reconnectJob = scope.launch {
            delay(2_000)
            connect()
        }
    }
}
