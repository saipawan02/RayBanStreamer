package com.glassesstream.uplink

import com.glassesstream.VoiceCommand
import com.glassesstream.VoiceCommandClassifier

/** Keep background speech on the phone; upload only the wake phrase and what follows. */
object TranscriptGate {
    private val wake = Regex("""\bhey[\s,!.?]+(?:glasses|glasess)\b""", RegexOption.IGNORE_CASE)
    private val classifier = VoiceCommandClassifier()

    fun activatedText(text: String): String? {
        val match = wake.find(text) ?: return null
        val activated = text.substring(match.range.first).trim()
        if (classifier.classify(activated) in setOf(
                VoiceCommand.START_VIDEO, VoiceCommand.START_AUDIO,
                VoiceCommand.STOP_VIDEO, VoiceCommand.STOP_AUDIO
            )) return null
        return activated
    }
}
