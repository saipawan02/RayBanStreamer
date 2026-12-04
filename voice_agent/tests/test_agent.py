"""Unit tests for wake gating, robot context, Gemini tool routing, and safe actions."""

import io
import json
import threading
import time
import unittest
from unittest.mock import patch

import agent as module
from skills.tonypi.skill import TonyPiSkill


class FakeRouter:
    def choose(self, command, skill):
        if "disconnect tonypi" in command:
            return "disconnect_tonypi", {}
        if "connect tonypi" in command:
            return "connect_tonypi", {}
        if "forward" in command:
            return "robot_action", {"action": "forward"}
        if "status" in command:
            return "robot_status", {}
        return None


class FakeVision:
    def __init__(self, match):
        self.match = match

    def identify(self, frame, skills):
        assert frame == b"jpeg frame"
        return self.match


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.sessions = patch.object(
            module, "get_json", return_value={"sessions": ["session-one"]}
        )
        self.sessions.start()
        self.skill = TonyPiSkill("192.168.1.9", dry_run=True)
        self.robot = self.skill.tools
        self.robot.pulse_seconds = 0
        self.agent = module.VoiceAgent(FakeRouter(), self.skill, feedback=False)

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

    def test_connect_and_disconnect_use_local_tools(self):
        with patch.object(self.agent.router, "choose", side_effect=AssertionError("Gemini called")):
            self.assertEqual(
                self.agent.handle_transcript("Hey Glasses, connect to TonyPi"),
                "Connected to TonyPi.",
            )
            self.assertEqual(
                self.agent.handle_transcript("Hey Glasses, disconnect TonyPi"),
                "Disconnected from TonyPi.",
            )

    def test_feedback_wait_does_not_block_next_command(self):
        agent = module.VoiceAgent(FakeRouter(), self.skill, feedback=True)
        release = threading.Event()
        with patch.object(agent, "_send_feedback", side_effect=lambda *_: release.wait(2)):
            start = time.monotonic()
            self.assertEqual(
                agent.handle_transcript("Hey Glasses, connect TonyPi"),
                "Connected to TonyPi.",
            )
            self.assertEqual(
                agent.handle_transcript("Hey Glasses, robot status"),
                "TonyPi is connected.",
            )
            self.assertLess(time.monotonic() - start, 0.5)
            release.set()
            agent.feedback_queue.join()

    def test_wake_word_split_after_hey(self):
        self.agent.vision = FakeVision(self.skill)
        self.agent.frame_capture = lambda session: b"jpeg frame"
        self.assertIsNone(self.agent.handle_transcript("hey"))
        self.assertEqual(
            self.agent.handle_transcript("glasses which robot is this"),
            "That is tonypi.",
        )

    def test_camera_command_selects_and_connects_visible_robot(self):
        self.agent.vision = FakeVision(self.skill)
        self.agent.frame_capture = lambda session: b"jpeg frame"
        self.assertEqual(
            self.agent.handle_transcript("Hey Glasses, start this robot"),
            "Connected to TonyPi.",
        )
        self.assertTrue(self.robot.connected)

    def test_camera_command_does_not_connect_unknown_robot(self):
        self.agent.vision = FakeVision(None)
        self.agent.frame_capture = lambda session: b"jpeg frame"
        self.assertIn(
            "could not identify",
            self.agent.handle_transcript("Hey Glasses, start this robot"),
        )
        self.assertFalse(self.robot.connected)

    def test_spoken_identify_variant_uses_camera_without_connecting(self):
        self.agent.vision = FakeVision(self.skill)
        self.agent.frame_capture = lambda session: b"jpeg frame"
        self.assertEqual(
            self.agent.handle_transcript("Hey Glasses, what is this robot"),
            "That is tonypi.",
        )
        self.assertFalse(self.robot.connected)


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
                "connect tonypi", TonyPiSkill("192.168.1.9", dry_run=True)
            )
            request = open_url.call_args.args[0]
            payload = json.loads(request.data)
        self.assertEqual(chosen, ("connect_tonypi", {}))
        self.assertEqual(payload["model"], "gemini-3.5-flash-lite")
        self.assertFalse(payload["store"])
        self.assertEqual(request.get_header("X-goog-api-key"), "test-key")


if __name__ == "__main__":
    unittest.main()
