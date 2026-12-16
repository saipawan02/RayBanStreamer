package com.glassesstream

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
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.isActive
import kotlinx.coroutines.launch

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

    fun start(openSession: () -> DeviceSession?) {
        if (sessionJob?.isActive == true) return
        sessionJob = scope.launch {
            if (Wearables.checkPermissionStatus(Permission.MICROPHONE)
                    .getOrDefault(PermissionStatus.Denied) != PermissionStatus.Granted
            ) {
                onStatus("Allow glasses microphone access in Meta AI, then tap Start listening.")
                return@launch
            }
            val session = openSession()
            if (session == null) {
                onStatus("Couldn't open a glasses session.")
                return@launch
            }
            session.state.collectLatest { state ->
                when (state) {
                    DeviceSessionState.STARTED -> {
                        onSessionReady()
                        listen(session)
                    }
                    DeviceSessionState.PAUSED -> onStatus("Glasses session paused. Listening will resume when ready.")
                    DeviceSessionState.STOPPING -> onStatus("Glasses session stopping")
                    DeviceSessionState.STOPPED -> {
                        onStatus("Glasses session stopped")
                        stop()
                    }
                    else -> onStatus("Glasses session: $state")
                }
            }
        }
    }

    fun stop() {
        sessionJob?.cancel()
        sessionJob = null
    }

    private suspend fun listen(session: DeviceSession) {
        session.addSpeech().onSuccess { speech ->
            coroutineScope {
                var previousCommand = VoiceCommand.UNKNOWN
                var previousAt = 0L
                val transcriptions = launch(start = CoroutineStart.UNDISPATCHED) {
                    speech.transcriptions.collect { result ->
                        if (result == null) return@collect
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
                    speech.errors.collect { onStatus("Glasses speech interrupted") }
                }
                val stateJob = launch(start = CoroutineStart.UNDISPATCHED) {
                    var hasStarted = false
                    speech.state.collect { state ->
                        when (state) {
                            SpeechState.STARTED -> hasStarted = true
                            SpeechState.STOPPED -> {
                                if (hasStarted && session.state.value == DeviceSessionState.STARTED && isActive) {
                                    hasStarted = false
                                    onStatus("Speech session completed. Resuming listening...")
                                    delay(300)
                                    if (session.state.value == DeviceSessionState.STARTED && isActive) {
                                        speech.start().onFailure { _, _ ->
                                            onStatus("Could not resume glasses speech")
                                        }
                                    }
                                }
                            }
                            else -> Unit
                        }
                    }
                }
                val refreshJob = launch {
                    while (isActive) {
                        delay(50_000)
                        if (session.state.value == DeviceSessionState.STARTED &&
                            speech.state.value == SpeechState.STARTED
                        ) {
                            speech.stop()
                        }
                    }
                }
                try {
                    speech.start()
                        .onSuccess {
                            onStatus("Listening on glasses. Say Hey Glasses, then a command.")
                            transcriptions.join()
                        }
                        .onFailure { _, _ -> onStatus("Couldn't start glasses speech") }
                } finally {
                    transcriptions.cancel()
                    errors.cancel()
                    stateJob.cancel()
                    refreshJob.cancel()
                    speech.stop()
                    session.removeSpeech()
                }
            }
        }.onFailure { _, _ -> onStatus("Couldn't attach glasses speech") }
    }
}
