package com.glassesstream

import android.content.Context
import android.media.AudioAttributes
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.media.MediaPlayer
import android.os.SystemClock
import android.util.Log
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.math.PI
import kotlin.math.sin
import kotlin.math.pow

/** A quiet two-note acknowledgement played through the connected glasses output. */
class TranscriptFeedbackTone(context: Context, private val scope: CoroutineScope) {
    private val audioManager = context.getSystemService(AudioManager::class.java)
    private val cueFile = File(context.cacheDir, "transcript-delivered-cue.wav")
    private val waitingFile = File(context.cacheDir, "conversation-waiting-cue.wav")
    private var lastPlayedAt = 0L

    fun play() = playCue(cueFile, ::writeCue)

    fun playWaiting() = playCue(waitingFile, ::writeWaitingCue)

    private fun playCue(file: File, write: (File) -> Unit) {
        val now = SystemClock.elapsedRealtime()
        if (now - lastPlayedAt < 500) return
        lastPlayedAt = now
        val outputs = audioManager.getDevices(AudioManager.GET_DEVICES_OUTPUTS)
        val output = if (audioManager.mode == AudioManager.MODE_IN_COMMUNICATION) {
            outputs.firstOrNull { it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO }
        } else {
            outputs.firstOrNull { it.type == AudioDeviceInfo.TYPE_BLUETOOTH_A2DP }
                ?: outputs.firstOrNull { it.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO }
        }
        if (output == null) {
            Log.w("TranscriptFeedbackTone", "No connected glasses audio output for cue")
            return
        }
        scope.launch(Dispatchers.IO) {
            try {
                if (!file.exists()) write(file)
                withContext(Dispatchers.Main) { playFile(output, file) }
            } catch (error: Exception) {
                Log.w("TranscriptFeedbackTone", "Could not prepare glasses cue", error)
            }
        }
    }

    private fun playFile(output: AudioDeviceInfo, file: File) {
        val player = MediaPlayer()
        try {
            player.setAudioAttributes(AudioAttributes.Builder()
                .setUsage(if (output.type == AudioDeviceInfo.TYPE_BLUETOOTH_SCO) {
                    AudioAttributes.USAGE_VOICE_COMMUNICATION
                } else {
                    AudioAttributes.USAGE_MEDIA
                })
                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                .build())
            player.setDataSource(file.absolutePath)
            if (!player.setPreferredDevice(output)) {
                Log.i("TranscriptFeedbackTone", "Using Android media route for output=${output.type}")
            }
            player.setOnPreparedListener {
                it.start()
                Log.i("TranscriptFeedbackTone", "Cue started; output=${output.type}, routed=${it.routedDevice?.type}")
            }
            player.setOnCompletionListener {
                Log.i("TranscriptFeedbackTone", "Cue completed; routed=${it.routedDevice?.type}")
                it.release()
            }
            player.setOnErrorListener { failed, _, _ ->
                Log.w("TranscriptFeedbackTone", "Cue playback failed")
                failed.release()
                true
            }
            player.prepareAsync()
        } catch (error: Exception) {
            player.release()
            Log.w("TranscriptFeedbackTone", "Could not play glasses cue", error)
        }
    }

    private fun writeCue(file: File) {
        val sampleRate = 44_100
        val noteSamples = sampleRate * 140 / 1_000
        val gapSamples = sampleRate * 75 / 1_000
        val samples = ShortArray(noteSamples * 2 + gapSamples)
        for ((index, frequency) in intArrayOf(880, 1_175).withIndex()) {
            val offset = index * (noteSamples + gapSamples)
            for (sample in 0 until noteSamples) {
                val envelope = minOf(sample, noteSamples - sample, sampleRate / 100).toDouble() /
                    (sampleRate / 100)
                samples[offset + sample] = (6_000 * envelope *
                    sin(2.0 * PI * frequency * sample / sampleRate)).toInt().toShort()
            }
        }
        writeWav(file, samples, sampleRate)
    }

    private fun writeWaitingCue(file: File) {
        val sampleRate = 44_100
        val samples = ShortArray(sampleRate * 220 / 1_000)
        for (sample in samples.indices) {
            val progress = sample.toDouble() / samples.size
            val envelope = sin(PI * progress).pow(2)
            samples[sample] = (2_500 * envelope *
                sin(2.0 * PI * 560 * sample / sampleRate)).toInt().toShort()
        }
        writeWav(file, samples, sampleRate)
    }

    private fun writeWav(file: File, samples: ShortArray, sampleRate: Int) {
        val dataBytes = samples.size * Short.SIZE_BYTES
        val wav = ByteBuffer.allocate(44 + dataBytes).order(ByteOrder.LITTLE_ENDIAN)
        wav.put("RIFF".toByteArray(Charsets.US_ASCII))
        wav.putInt(36 + dataBytes)
        wav.put("WAVEfmt ".toByteArray(Charsets.US_ASCII))
        wav.putInt(16)
        wav.putShort(1)
        wav.putShort(1)
        wav.putInt(sampleRate)
        wav.putInt(sampleRate * Short.SIZE_BYTES)
        wav.putShort(Short.SIZE_BYTES.toShort())
        wav.putShort(16)
        wav.put("data".toByteArray(Charsets.US_ASCII))
        wav.putInt(dataBytes)
        samples.forEach { wav.putShort(it) }
        file.writeBytes(wav.array())
    }
}
