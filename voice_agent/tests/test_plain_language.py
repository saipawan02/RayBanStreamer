import unittest

from plain_language import (NO_ANSWER, NOT_DONE, STOPPED, explain_failure, is_technical,
                            plain_answer)


class PlainLanguageTests(unittest.TestCase):
    def test_failures_say_what_they_mean_for_the_wearer(self):
        cases = {
            "motors too hot (servo 6 at 65 C); resting until it is below 58 C": "too warm",
            'TonyPi is not ready for movement. {"state": "cooling", "temps": {"6": 73}}':
                "TonyPi is too warm",
            "Could not discover Reachy Mini MCP tools: ExceptionGroup": "can't reach Reachy",
            "Could not reach RoSPug MCP status: ExceptionGroup": "can't reach RoSPug",
            "RoSPug status service is unreachable.": "can't reach RoSPug",
            "TonyPi did not confirm balance_status (URLError).": "can't reach TonyPi",
            "TonyPi did not confirm do_action (URLError).": "couldn't tell whether",
            'Reachy Mini wake_up: {"ok": true}. Follow-up status failed: x': "couldn't tell whether",
            "Gemini returned invalid tool arguments. Please try again.": NOT_DONE,
            "Workflow stopped while waiting for Reachy Mini.": STOPPED,
        }
        for raw, expected in cases.items():
            with self.subTest(raw):
                spoken = explain_failure(raw)
                self.assertIn(expected, spoken)
                self.assertFalse(is_technical(spoken))

    def test_everyday_messages_are_unchanged(self):
        for text in ("I couldn't tell which robot that is. Which robot do you mean?",
                     "Reachy is asleep. Its motors are off.",
                     "I turned on the camera and the microphone."):
            self.assertEqual(explain_failure(text), text)
            self.assertEqual(plain_answer(text), text)

    def test_answers_keep_only_the_useful_part(self):
        self.assertEqual(plain_answer("Reachy is now awake. The LLM session is connected."),
                         "Reachy is now awake.")
        self.assertEqual(plain_answer("TonyPi is running and ready. The balance service is active."),
                         "TonyPi is running and ready.")
        self.assertEqual(plain_answer('{"ready": false, "robot": {"error": null}}'), NO_ANSWER)
