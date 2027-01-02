package com.glassesstream

import com.glassesstream.uplink.ConversationGate
import com.glassesstream.util.FakeClocks
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class ConversationGateTest {
    private val clocks = FakeClocks()
    private val gate = ConversationGate(clocks)

    @Test
    fun wakeOnlyOpensConversationAndFollowUpNeedsNoWake() {
        assertNull(gate.acceptFinal("What time is it?"))
        assertEquals("Hey glasses", gate.acceptFinal("Hey glasses"))
        assertTrue(gate.isActive())
        gate.onReplyStarted()
        assertNull(gate.acceptFinal("Echo from the glasses"))
        gate.onReplyFinished()
        assertTrue(gate.isWaiting())
        assertEquals("What time is it?", gate.acceptFinal("What time is it?"))
        assertFalse(gate.isWaiting())
    }

    @Test
    fun partialSpeechStopsWaitingCueAndFinalStillPasses() {
        gate.acceptFinal("Hey glasses")
        gate.onReplyFinished()
        gate.onPartial("Tell me")
        assertFalse(gate.isWaiting())
        clocks.advance(elapsedNanos = 5_000_000_000L)
        gate.onPartial("Tell me the status")
        clocks.advance(elapsedNanos = 5_000_000_000L)
        assertEquals("Tell me the status", gate.acceptFinal("Tell me the status"))
    }

    @Test
    fun idleTimeoutClosesConversation() {
        gate.acceptFinal("Hey glasses")
        gate.onReplyFinished()
        clocks.advance(elapsedNanos = ConversationGate.IDLE_NS)
        assertFalse(gate.isWaiting())
        assertNull(gate.acceptFinal("Move forward"))
        assertEquals("Hey glasses, move forward", gate.acceptFinal("Hey glasses, move forward"))
    }

    @Test
    fun progressUpdateDoesNotStartTheIdleTimeout() {
        gate.acceptFinal("Hey glasses, check Reachy")
        gate.onReplyStarted()
        gate.onProgressFinished()
        assertFalse(gate.isWaiting())
        clocks.advance(elapsedNanos = ConversationGate.IDLE_NS * 2)
        assertTrue(gate.isActive())
        gate.onReplyStarted()
        gate.onReplyFinished()
        assertTrue(gate.isWaiting())
    }

    private fun startReply() {
        gate.acceptFinal("Hey glasses")
        gate.onReplyStarted()
    }

    @Test
    fun wearerCanInterruptAReplyAndTheirRequestIsAccepted() {
        startReply()
        assertTrue(gate.shouldInterrupt("No I mean", "Reachy is asleep.", false))
        gate.onInterrupted()
        gate.onPartial("No I mean")
        assertFalse(gate.isWaiting())
        assertTrue(gate.isUserSpeaking())
        assertEquals("No I mean TonyPi", gate.acceptFinal("No I mean TonyPi"))
        assertFalse(gate.isUserSpeaking())
    }

    @Test
    fun murmursAndOutsideSpeechDoNotInterrupt() {
        assertFalse(gate.shouldInterrupt("What a day", "Reachy is asleep.", false))
        startReply()
        assertFalse(gate.shouldInterrupt("Okay.", "Reachy is asleep.", false))
        assertTrue(gate.shouldInterrupt("Stop.", "Reachy is asleep.", false))
        gate.close()
        assertFalse(gate.shouldInterrupt("Stop.", "Goodbye.", false))
        assertTrue(gate.shouldInterrupt("Hey glasses", "Goodbye.", false))
    }

    @Test
    fun phoneSpeakerEchoDoesNotInterrupt() {
        startReply()
        assertFalse(gate.shouldInterrupt("Reachy is", "Reachy is asleep.", true))
        assertTrue(gate.shouldInterrupt("Wake it up", "Reachy is asleep.", true))
    }

    @Test
    fun askingItToListenStopsTheReplyAndWaits() {
        startReply()
        gate.onInterrupted()
        gate.onPartial("Hold on")
        assertNull(gate.acceptFinal("Hold on."))
        assertTrue(gate.isWaiting())
        assertEquals("Wave", gate.acceptFinal("Wave"))
    }

    @Test
    fun explicitCloseRequiresNewWake() {
        gate.acceptFinal("Hey glasses")
        gate.onReplyFinished()
        gate.close()
        assertFalse(gate.isWaiting())
        assertNull(gate.acceptFinal("Reachy status"))
        assertEquals("Hey glasses", gate.acceptFinal("Hey glasses"))
    }
}
