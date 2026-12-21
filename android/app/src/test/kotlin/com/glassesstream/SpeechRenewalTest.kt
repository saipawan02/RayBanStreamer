package com.glassesstream

import com.glassesstream.util.FakeClocks
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SpeechRenewalTest {
    private val clocks = FakeClocks()
    private val renewal = SpeechRenewal(clocks)

    @Test
    fun activePhraseDelaysRenewalUntilFinal() {
        assertFalse(renewal.awaitingFinal())
        renewal.onTranscript(false)
        clocks.advance(elapsedNanos = 3_000_000_000L)
        renewal.onTranscript(false)
        clocks.advance(elapsedNanos = 2_000_000_000L)
        assertTrue(renewal.awaitingFinal())
        renewal.onTranscript(true)
        assertFalse(renewal.awaitingFinal())
    }

    @Test
    fun missingFinalDoesNotBlockRenewalForever() {
        renewal.onTranscript(false)
        clocks.advance(elapsedNanos = 4_000_000_000L)
        assertFalse(renewal.awaitingFinal())
    }
}
