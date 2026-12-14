package com.glassesstream

import java.util.Locale

enum class VoiceCommand {
    START_VIDEO, START_AUDIO, START_AUDIO_VIDEO,
    STOP_VIDEO, STOP_AUDIO, STOP_STREAMING, DISCONNECT, UNKNOWN
}

class VoiceCommandClassifier {
    private val punctuation = Regex("""[.!?,]+""")
    private val whitespace = Regex("""\s+""")
    private val wakeWord = Regex("^hey (?:glasses|glasess) +")
    private val start = "(?:start|begin|enable|connect|turn on|stream|start streaming)"
    private val stop = "(?:stop|end|disable|turn off|stop streaming)"
    private val video = "(?:video|the video|camera|the camera)"
    private val audio = "(?:audio|the audio|microphone|the microphone|mic|the mic)"
    private val rules = listOf(
        Regex("$start (?:$audio and $video|$video and $audio)") to VoiceCommand.START_AUDIO_VIDEO,
        Regex("$start (?:$video|camera stream|video stream)") to VoiceCommand.START_VIDEO,
        Regex("$start (?:$audio|voice|voice stream|audio stream)") to VoiceCommand.START_AUDIO,
        Regex("$stop (?:$video|camera stream|video stream)") to VoiceCommand.STOP_VIDEO,
        Regex("$stop (?:$audio|voice|voice stream|audio stream)") to VoiceCommand.STOP_AUDIO,
        Regex("(?:stop streaming|end streaming|(?:stop|end) (?:the )?stream)") to VoiceCommand.STOP_STREAMING,
        Regex("disconnect(?: (?:the )?glasses)?") to VoiceCommand.DISCONNECT,
    )

    fun classify(transcription: String): VoiceCommand {
        val normalized = transcription.lowercase(Locale.ROOT)
            .trim()
            .replace(punctuation, " ")
            .replace(whitespace, " ")
            .trim()
        val commandText = wakeWord.replaceFirst(normalized, "")
        if (commandText == normalized) return VoiceCommand.UNKNOWN

        val phrase = commandText
            .removePrefix("please ")
            .removeSuffix(" please")

        return rules.firstOrNull { (rule, _) -> rule.matches(phrase) }?.second
            ?: VoiceCommand.UNKNOWN
    }
}
