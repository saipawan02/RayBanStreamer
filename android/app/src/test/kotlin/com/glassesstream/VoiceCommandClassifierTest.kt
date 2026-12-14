package com.glassesstream

import org.junit.Assert.assertEquals
import org.junit.Test

class VoiceCommandClassifierTest {
    private val classifier = VoiceCommandClassifier()

    @Test
    fun recognizesCompleteCommands() {
        val examples = mapOf(
            " Hey Glasses, please   STREAM video! " to VoiceCommand.START_VIDEO,
            "Hey, Glasses, start, video." to VoiceCommand.START_VIDEO,
            "Hey Glasses, start camera stream" to VoiceCommand.START_VIDEO,
            "Hey Glasses, connect camera stream" to VoiceCommand.START_VIDEO,
            "Hey glasess, start camera stream" to VoiceCommand.START_VIDEO,
            "Hey Glasses, start voice stream" to VoiceCommand.START_AUDIO,
            "Hey Glasses, stop, streaming." to VoiceCommand.STOP_STREAMING,
            "hey glasses start streaming microphone" to VoiceCommand.START_AUDIO,
            "hey glasses begin the audio and the camera" to VoiceCommand.START_AUDIO_VIDEO,
            "hey glasses turn off the camera please" to VoiceCommand.STOP_VIDEO,
            "hey glasses disable the mic" to VoiceCommand.STOP_AUDIO,
            "Hey Glasses, stop voice stream" to VoiceCommand.STOP_AUDIO,
            "Hey, Glasses, stop camera stream" to VoiceCommand.STOP_VIDEO,
            "hey glasses end the stream" to VoiceCommand.STOP_STREAMING,
            "hey glasses disconnect the glasses" to VoiceCommand.DISCONNECT,
        )
        examples.forEach { (phrase, expected) ->
            assertEquals(phrase, expected, classifier.classify(phrase))
        }
    }

    @Test
    fun ignoresNegationAmbiguityAndConversation() {
        listOf(
            "",
            "start video",
            "stop streaming",
            "hey glasses",
            "she said hey glasses start video",
            "don't stream video",
            "hey glasses please do not stop streaming",
            "start streaming",
            "hey glasses start video or audio",
            "she told me to disconnect the glasses",
            "hey glasses start video but stop audio",
        ).forEach { phrase ->
            assertEquals(phrase, VoiceCommand.UNKNOWN, classifier.classify(phrase))
        }
    }
}
