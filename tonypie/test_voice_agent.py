"""Unit tests for wake gating, robot context, Gemini tool routing, and safe actions."""

import io
import json
import unittest
from unittest.mock import patch

import voice_agent as module


class FakeRouter:
    def choose(self, command, connected):
        if "disconnect tonypi" in command:
            return "disconnect_tonypi", {}
        if "connect tonypi" in command:
            return "connect_tonypi", {}
        if "forward" in command:
            return "robot_action", {"action": "forward"}
        if "status" in command:
            return "robot_status", {}
        return None


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.sessions = patch.object(
            module, "get_json", return_value={"sessions": ["session-one"]}
        )
        self.sessions.start()
        self.robot = module.TonyPiTools("192.168.1.9", dry_run=True, pulse_seconds=0)
        self.agent = module.VoiceAgent(FakeRouter(), self.robot, feedback=False)

    def tearDown(self):
        self.sessions.stop()

    def test_wake_word_and_missing_robot(self):
        self.assertIsNone(self.agent.handle_transcript("move forward"))
        self.assertFalse(self.robot.connected)
        self.assertIn(
            "Please connect", self.agent.handle_transcript("Hey, Glasses, move forward")
        )
        self.assertFalse(self.robot.connected)

    def test_connect_move_disconnect_and_session_reset(self):
        self.assertEqual(
            self.agent.handle_transcript("Hey Glasses, connect TonyPi"),
            "Connected to TonyPi.",
        )
        self.assertTrue(self.robot.connected)
        self.assertIn(
            "Moved TonyPi forward",
            self.agent.handle_transcript("Hey Glasses, move forward"),
        )
        self.assertEqual(
            self.agent.handle_transcript("Hey Glasses, disconnect TonyPi"),
            "Disconnected from TonyPi.",
        )
        self.agent.handle_transcript("Hey Glasses, connect TonyPi")
        with patch.object(
            module, "get_json", return_value={"sessions": ["session-two"]}
        ):
            self.assertIn(
                "No robot is connected",
                self.agent.handle_transcript("Hey Glasses, status"),
            )

    def test_unallowlisted_action_never_reaches_http(self):
        self.robot.connected = True
        with patch.object(self.robot, "_send_action") as send:
            self.assertEqual(
                self.robot.robot_action("left_shot_fast"),
                "That TonyPi action is not available.",
            )
            send.assert_not_called()

    def test_split_wake_phrase(self):
        self.assertIsNone(self.agent.handle_transcript("Hey Glasses"))
        self.assertEqual(
            self.agent.handle_transcript("connect TonyPi"), "Connected to TonyPi."
        )


class GeminiTests(unittest.TestCase):
    def test_function_call_is_parsed_from_interactions_response(self):
        response = io.BytesIO(
            json.dumps(
                {
                    "steps": [
                        {
                            "type": "function_call",
                            "name": "connect_tonypi",
                            "arguments": {},
                        }
                    ]
                }
            ).encode()
        )
        response.status = 200
        with patch.object(module, "urlopen") as open_url:
            open_url.return_value.__enter__.return_value = response
            chosen = module.GeminiRouter("test-key", "gemini-3.5-flash-lite").choose(
                "connect tonypi", False
            )
            request = open_url.call_args.args[0]
            payload = json.loads(request.data)
        self.assertEqual(chosen, ("connect_tonypi", {}))
        self.assertEqual(payload["model"], "gemini-3.5-flash-lite")
        self.assertFalse(payload["store"])
        self.assertEqual(request.get_header("X-goog-api-key"), "test-key")


if __name__ == "__main__":
    unittest.main()
