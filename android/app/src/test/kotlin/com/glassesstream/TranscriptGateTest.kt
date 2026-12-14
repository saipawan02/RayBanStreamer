package com.glassesstream

import com.glassesstream.uplink.TranscriptGate
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class TranscriptGateTest {
    @Test
    fun backgroundSpeechAndUnactivatedCommandsStayOnPhone() {
        for (text in listOf("Cricket commentary", "move forward", "stop robot",
                            "They glasses", "Hey glasseswear", "Hi")) {
            assertNull(TranscriptGate.activatedText(text))
        }
    }

    @Test
    fun uploadsOnlyTheWakePhraseAndFollowingText() {
        assertEquals("Hey glasses, hi.",
            TranscriptGate.activatedText("Background commentary. Hey glasses, hi."))
        assertEquals("HEY, GLASSES! Stop robot.",
            TranscriptGate.activatedText("HEY, GLASSES! Stop robot."))
        assertEquals("hey glasses", TranscriptGate.activatedText("hey glasses"))
    }

    @Test
    fun streamCommandsStayOnPhone() {
        for (phrase in listOf(
            "Hey Glasses, connect camera stream",
            "Hey Glasses, start camera stream",
            "Hey glasess, start voice stream",
            "Hey Glasses, stop camera stream",
            "Hey Glasses, stop voice stream"
        )) assertNull(TranscriptGate.activatedText(phrase))
        assertEquals("Hey Glasses, move forward",
            TranscriptGate.activatedText("Hey Glasses, move forward"))
    }
}
