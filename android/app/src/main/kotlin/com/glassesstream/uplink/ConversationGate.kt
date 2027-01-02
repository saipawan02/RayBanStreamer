package com.glassesstream.uplink

import com.glassesstream.util.Clocks
import com.glassesstream.util.SystemClocks

/** Keeps a short hands-free conversation open after Hey Glasses. */
class ConversationGate(private val clocks: Clocks = SystemClocks()) {
    private var activeUntil = 0L
    private var waitingUntil = 0L
    private var replyPlaying = false
    private var partialActive = false
    private var speakingUntil = 0L
    private var interrupted = false

    /**
     * True when the wearer is talking over a reply. The glasses remove their own playback from the
     * microphone, but the phone speaker does not, so there the reply's own words are ignored.
     */
    fun shouldInterrupt(text: String, reply: String, onPhoneSpeaker: Boolean): Boolean {
        val heard = words(text)
        if (heard.isEmpty()) return false
        if (TranscriptGate.activatedText(text) != null) return true
        if (!isActive() || !replyPlaying) return false
        if (heard.size == 1 && heard.single() in ACKNOWLEDGEMENTS) return false
        return !(onPhoneSpeaker &&
            " ${words(reply).joinToString(" ")} ".contains(" ${heard.joinToString(" ")} "))
    }

    /** Playback has been stopped for the wearer; keep listening to what they are saying. */
    fun onInterrupted() {
        interrupted = true
        onReplyFinished()
    }

    /** True between partial results, so a new reply does not start over the wearer. */
    fun isUserSpeaking(): Boolean = speakingUntil > clocks.elapsedRealtimeNanos()

    fun acceptFinal(text: String): String? {
        val now = clocks.elapsedRealtimeNanos()
        val wasInterrupted = interrupted
        interrupted = false
        speakingUntil = 0L
        val wake = TranscriptGate.activatedText(text)
        if (wake != null) {
            activeUntil = now + PROCESSING_NS
            waitingUntil = 0L
            replyPlaying = false
            partialActive = false
            return wake
        }
        if (now >= activeUntil || replyPlaying || text.isBlank()) return null
        if (wasInterrupted && words(text).joinToString(" ") in LISTEN_REQUESTS) {
            onReplyFinished()
            return null
        }
        activeUntil = now + PROCESSING_NS
        waitingUntil = 0L
        partialActive = false
        return text.trim()
    }

    fun onPartial(text: String) {
        if (text.isNotBlank() && isActive() && !replyPlaying) {
            speakingUntil = clocks.elapsedRealtimeNanos() + SPEAKING_NS
        }
        if (text.isBlank() || (!isWaiting() && !partialActive)) return
        partialActive = true
        waitingUntil = 0L
        activeUntil = clocks.elapsedRealtimeNanos() + PARTIAL_NS
    }

    fun onReplyStarted() {
        if (!isActive()) return
        replyPlaying = true
        partialActive = false
        waitingUntil = 0L
        activeUntil = clocks.elapsedRealtimeNanos() + PROCESSING_NS
    }

    fun onReplyFinished() {
        if (!isActive()) return
        replyPlaying = false
        partialActive = false
        waitingUntil = clocks.elapsedRealtimeNanos() + IDLE_NS
        activeUntil = waitingUntil
    }

    /** A progress update is not the answer: keep the request open without the waiting cue. */
    fun onProgressFinished() {
        if (!isActive()) return
        replyPlaying = false
        partialActive = false
        waitingUntil = 0L
        activeUntil = clocks.elapsedRealtimeNanos() + PROCESSING_NS
    }

    fun isWaiting(): Boolean = !replyPlaying && waitingUntil > clocks.elapsedRealtimeNanos()

    fun isActive(): Boolean = activeUntil > clocks.elapsedRealtimeNanos()

    fun close() {
        activeUntil = 0L
        waitingUntil = 0L
        replyPlaying = false
        partialActive = false
        speakingUntil = 0L
        interrupted = false
    }

    private fun words(text: String): List<String> =
        text.lowercase().split(Regex("[^a-z0-9']+")).filter { it.isNotEmpty() }

    companion object {
        /** Murmurs that people make while listening. */
        private val ACKNOWLEDGEMENTS = setOf("okay", "ok", "yeah", "yep", "right", "mm", "mhm",
            "hmm", "uh", "um", "oh", "ah", "and", "the", "a", "so", "i")
        /** Requests for silence only: stop talking and wait, without asking the agent anything. */
        private val LISTEN_REQUESTS = setOf("wait", "wait wait", "hold on", "listen", "listen to me",
            "stop talking", "be quiet", "quiet", "stop and listen", "one second", "one moment",
            "wait a second", "wait a minute", "hang on", "excuse me")
        private const val SPEAKING_NS = 2_500_000_000L
        const val IDLE_NS = 5_000_000_000L
        private const val PARTIAL_NS = 8_000_000_000L
        private const val PROCESSING_NS = 180_000_000_000L
    }
}
