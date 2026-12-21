package com.glassesstream

import android.util.Log
import com.glassesstream.util.Clocks
import com.glassesstream.util.SystemClocks
import com.meta.wearable.dat.core.Wearables
import com.meta.wearable.dat.core.session.DeviceSession
import com.meta.wearable.dat.core.session.DeviceSessionState
import com.meta.wearable.dat.core.types.Permission
import com.meta.wearable.dat.core.types.PermissionStatus
import com.meta.wearable.dat.speech.addSpeech
import com.meta.wearable.dat.speech.removeSpeech
import com.meta.wearable.dat.speech.types.SpeechState
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Job
import kotlinx.coroutines.cancelAndJoin
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull
import kotlin.math.min

internal class SpeechRenewal(private val clocks: Clocks) {
    private var lastPartial: Long? = null

    fun onTranscript(isFinal: Boolean) {
        lastPartial = if (isFinal) null else clocks.elapsedRealtimeNanos()
    }

    fun awaitingFinal(): Boolean {
        val partial = lastPartial ?: return false
        return clocks.elapsedRealtimeNanos() - partial < 4_000_000_000L
    }
}

class SpeechManager(
    private val scope: CoroutineScope,
    private val onStatus: (String) -> Unit,
    private val onTranscription: (String, Boolean) -> Unit,
    private val onSessionReady: () -> Unit = {},
    private val clocks: Clocks = SystemClocks(),
    private val onCommand: (VoiceCommand) -> Unit,
) {
    private val classifier = VoiceCommandClassifier()
    private var sessionJob: Job? = null

    /**
     * Local speech is independent of any camera or voice stream. Once requested it keeps running until
     * [stop] is called: a paused, stopped or failed glasses session is reopened with a short backoff.
     */
    fun start(openSession: () -> DeviceSession?) {
        if (sessionJob?.isActive == true) return
        sessionJob = scope.launch {
            var failures = 0
            while (isActive) {
                val permission = Wearables.checkPermissionStatus(Permission.MICROPHONE).getOrNull()
                if (permission == null) {
                    onStatus("Waiting for glasses to reconnect...")
                    delay(retryDelay(++failures))
                    continue
                }
                if (permission != PermissionStatus.Granted) {
                    onStatus("Allow glasses microphone access in Meta AI, then tap Start listening.")
                    return@launch
                }
                val session = openSession()
                if (session == null) {
                    onStatus("Couldn't open a glasses session. Retrying...")
                    delay(retryDelay(++failures))
                    continue
                }
                var reachedStarted = false
                coroutineScope {
                    val worker = launch {
                        session.state.collectLatest { state ->
                            when (state) {
                                DeviceSessionState.STARTED -> {
                                    reachedStarted = true
                                    onSessionReady()
                                    listen(session)
                                }
                                DeviceSessionState.PAUSED -> onStatus("Glasses session paused. Listening will resume when ready.")
                                DeviceSessionState.STOPPING -> onStatus("Glasses session stopping")
                                DeviceSessionState.STOPPED -> Unit
                                else -> onStatus("Glasses session: $state")
                            }
                        }
                    }
                    session.state.first { it == DeviceSessionState.STOPPED }
                    worker.cancelAndJoin()
                }
                failures = if (reachedStarted) 0 else failures + 1
                onStatus(if (reachedStarted) "Glasses session ended. Reconnecting..."
                         else "Can't start glasses. Check they're on and unfolded. Retrying...")
                delay(retryDelay(failures))
            }
        }
    }

    fun stop() {
        sessionJob?.cancel()
        sessionJob = null
    }

    private fun retryDelay(failures: Int): Long = min(1_000L shl min(failures, 3), 8_000L)

    /** Attach and run glasses speech, retrying while the session stays STARTED. */
    private suspend fun listen(session: DeviceSession) {
        var failures = 0
        while (currentCoroutineContext().isActive && session.state.value == DeviceSessionState.STARTED) {
            val ran = listenOnce(session)
            failures = if (ran) 0 else failures + 1
            delay(if (ran) 300L else retryDelay(failures))
        }
    }

    /** Returns true if speech started and later ended; false if it could not start. */
    private suspend fun listenOnce(session: DeviceSession): Boolean {
        var started = false
        session.addSpeech().onSuccess { speech ->
            coroutineScope {
                var previousCommand = VoiceCommand.UNKNOWN
                var previousAt = 0L
                val renewal = SpeechRenewal(clocks)
                val transcriptions = launch(start = CoroutineStart.UNDISPATCHED) {
                    speech.transcriptions.collect { result ->
                        if (result == null) return@collect
                        renewal.onTranscript(result.isFinal)
                        onTranscription(result.text, result.isFinal)
                        if (!result.isFinal) return@collect
                        val command = classifier.classify(result.text)
                        if (command == VoiceCommand.UNKNOWN) return@collect
                        val now = clocks.elapsedRealtimeNanos()
                        if (command == previousCommand && now - previousAt < 1_000_000_000L) return@collect
                        previousCommand = command
                        previousAt = now
                        onCommand(command)
                    }
                }
                val errors = launch(start = CoroutineStart.UNDISPATCHED) {
                    speech.errors.collect { error ->
                        if (error == null) return@collect
                        Log.e("SpeechManager", "Speech error: $error")
                        onStatus("Glasses speech interrupted")
                    }
                }
                val stateJob = launch(start = CoroutineStart.UNDISPATCHED) {
                    var hasStarted = false
                    speech.state.collect { state ->
                        Log.i("SpeechManager", "Speech state: $state")
                        when (state) {
                            SpeechState.STARTED -> {
                                hasStarted = true
                                onStatus("Listening on glasses. Say Hey Glasses, then a command.")
                            }
                            SpeechState.STOPPED -> {
                                if (hasStarted && session.state.value == DeviceSessionState.STARTED && isActive) {
                                    hasStarted = false
                                    onStatus("Speech session completed. Resuming listening...")
                                    delay(300)
                                    if (session.state.value == DeviceSessionState.STARTED && isActive) {
                                        speech.start().onFailure { error, _ ->
                                            Log.e("SpeechManager", "Speech resume failed: $error")
                                            onStatus("Could not resume glasses speech")
                                        }
                                    }
                                }
                            }
                            else -> Unit
                        }
                    }
                }
                // Safety net: if speech stopped and the fast resume above missed it, start it again.
                val watchdog = launch {
                    while (isActive) {
                        delay(3_000)
                        if (session.state.value == DeviceSessionState.STARTED &&
                            speech.state.value == SpeechState.STOPPED
                        ) {
                            speech.start().onFailure { error, _ ->
                                Log.e("SpeechManager", "Speech watchdog restart failed: $error")
                                onStatus("Could not resume glasses speech")
                            }
                        }
                    }
                }
                try {
                    speech.start()
                        .onSuccess {
                            started = true
                            onStatus("Listening on glasses. Say Hey Glasses, then a command.")
                            // DAT 1.1 can complete recognition after a minute while
                            // still reporting STARTED. Renew only speech, not the camera.
                            delay(50_000)
                            while (renewal.awaitingFinal()) {
                                delay(250)
                            }
                            Log.i("SpeechManager", "Renewing glasses speech")
                        }
                        .onFailure { error, _ ->
                            Log.e("SpeechManager", "Speech start failed: $error")
                            onStatus("Couldn't start glasses speech")
                        }
                } finally {
                    transcriptions.cancel()
                    errors.cancel()
                    stateJob.cancel()
                    watchdog.cancel()
                    speech.stop()
                    try {
                        if (isActive && started) {
                            withTimeoutOrNull(1_500) {
                                speech.state.first { it == SpeechState.STOPPED }
                            }
                        }
                    } finally {
                        session.removeSpeech()
                    }
                }
            }
        }.onFailure { error, _ ->
            Log.e("SpeechManager", "Speech attach failed: $error")
            onStatus("Couldn't attach glasses speech")
        }
        return started
    }
}
