package com.glassesstream

import android.content.Context
import kotlinx.coroutines.CompletableDeferred
import org.json.JSONObject
import org.vosk.Model
import org.vosk.Recognizer
import org.vosk.android.StorageService

/** Recognizes stop commands from the same glasses PCM sent to the voice relay. */
class OfflineStopRecognizer private constructor(
    private val model: Model,
    private val recognizer: Recognizer,
) : AutoCloseable {
    private val classifier = VoiceCommandClassifier()
    private var lastPartial = ""

    fun accept(audio: ByteArray, length: Int, onTranscription: (String, Boolean) -> Unit): VoiceCommand {
        val isFinal = recognizer.acceptWaveForm(audio, length)
        val text = if (isFinal) {
            JSONObject(recognizer.result).optString("text")
        } else {
            JSONObject(recognizer.partialResult).optString("partial")
        }
        if (text.isNotBlank() && (isFinal || text != lastPartial)) {
            onTranscription(text, isFinal)
        }
        lastPartial = if (isFinal) "" else text
        val command = classifier.classify(text)
        return if (command == VoiceCommand.STOP_AUDIO || command == VoiceCommand.STOP_STREAMING ||
            command == VoiceCommand.DISCONNECT
        ) command else VoiceCommand.UNKNOWN
    }

    override fun close() {
        recognizer.close()
        model.close()
    }

    companion object {
        suspend fun load(context: Context): OfflineStopRecognizer {
            val ready = CompletableDeferred<Model>()
            StorageService.unpack(
                context,
                "model-en-us",
                "offline-speech-model",
                { model -> ready.complete(model) },
                { error -> ready.completeExceptionally(error) },
            )
            val model = ready.await()
            try {
                val recognizer = Recognizer(model, 16000f)
                return OfflineStopRecognizer(model, recognizer)
            } catch (error: Exception) {
                model.close()
                throw error
            }
        }
    }
}
