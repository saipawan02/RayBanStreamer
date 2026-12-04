"""Wake gating, one Gemini decision, and retained TonyPi connection."""

import io
import json
import threading
import time
import unittest
from unittest.mock import patch

import agent as module
from skills.tonypi.skill import TonyPiSkill


class FakeRouter:
    def __init__(self):
        self.target = "tonypi"
        self.calls = []

    def route(self, command, skills, *, connected, frame):
        self.calls.append((command, connected, frame))
        if "wave" in command:
            return {"target": self.target, "intent": "action", "action": "wave", "answer": ""}
        return {
            "target": self.target, "intent": "question", "action": "none",
            "answer": "That is TonyPi.",
        }


class AgentTests(unittest.TestCase):
    def setUp(self):
        self.sessions = patch.object(module, "get_json", return_value={"sessions": ["session-one"]})
        self.sessions.start()
        self.skill = TonyPiSkill("192.168.1.9", dry_run=True)
        self.router = FakeRouter()
        self.captures = []
        self.agent = module.VoiceAgent(
            self.router, self.skill, feedback=False,
            frame_capture=lambda session: self.captures.append(session) or b"jpeg frame",
        )

    def tearDown(self):
        self.skill.reset()
        self.sessions.stop()

    def test_question_identifies_connects_and_retains_connection(self):
        self.assertIsNone(self.agent.handle_transcript("what is this"))
        self.assertIn("Connected to tonypi", self.agent.handle_transcript("Hey Glasses, what is this"))
        self.assertTrue(self.skill.connected)
        self.assertEqual(self.captures, ["session-one"])
        with patch.object(module, "get_json", return_value={"sessions": ["session-two"]}):
            self.assertEqual(self.agent.handle_transcript("Hey Glasses, wave"), "TonyPi is waving.")
        self.assertTrue(self.skill.connected)
        self.assertEqual(self.captures, ["session-one"])
        self.assertEqual(self.router.calls[-1], ("wave", "tonypi", None))

    def test_wave_connects_when_no_robot_is_connected(self):
        with patch.object(self.skill.tools, "connect_tonypi", wraps=self.skill.tools.connect_tonypi) as connect, \
             patch.object(self.skill.tools, "_send_action") as send:
            self.assertEqual(self.agent.handle_transcript("Hey Glasses, wave"), "TonyPi is waving.")
            self.assertEqual(self.agent.handle_transcript("Hey Glasses, stand"), "TonyPi is standing still.")
        connect.assert_called_once_with()
        self.assertEqual([call.args[0] for call in send.call_args_list], ["wave", "stand"])
        self.assertEqual(self.router.calls[0], ("wave", None, b"jpeg frame"))

    def test_unclear_image_never_connects_or_moves(self):
        self.router.target = "none"
        with patch.object(self.skill.tools, "connect_tonypi") as connect, \
             patch.object(self.skill.tools, "_send_action") as send:
            self.assertIn("not sure which robot", self.agent.handle_transcript("Hey Glasses, wave"))
            connect.assert_not_called()
            send.assert_not_called()

    def test_camera_required_only_until_connected(self):
        self.agent.frame_capture = lambda session: (_ for _ in ()).throw(RuntimeError("no frame"))
        self.assertIn("live camera", self.agent.handle_transcript("Hey Glasses, wave"))
        self.assertFalse(self.skill.connected)
        self.agent.handle_transcript("Hey Glasses, connect TonyPi")
        self.assertEqual(self.agent.handle_transcript("Hey Glasses, wave"), "TonyPi is waving.")

    def test_disconnect_forgets_robot_and_next_action_needs_camera(self):
        self.agent.handle_transcript("Hey Glasses, connect TonyPi")
        self.assertEqual(
            self.agent.handle_transcript("Hey Glasses, disconnect TonyPi"),
            "Disconnected from TonyPi.",
        )
        self.agent.frame_capture = lambda session: (_ for _ in ()).throw(RuntimeError("no frame"))
        self.assertIn("live camera", self.agent.handle_transcript("Hey Glasses, wave"))

    def test_invalid_action_is_rejected_before_connection(self):
        self.router.route = lambda *args, **kwargs: {
            "target": "tonypi", "intent": "action", "action": "fly", "answer": "",
        }
        with patch.object(self.skill.tools, "connect_tonypi") as connect:
            self.assertIn("did not understand", self.agent.handle_transcript("Hey Glasses, fly"))
            connect.assert_not_called()

    def test_feedback_does_not_block_next_command(self):
        live_agent = module.VoiceAgent(self.router, self.skill, feedback=True)
        release = threading.Event()
        with patch.object(live_agent, "_send_feedback", side_effect=lambda *_: release.wait(2)):
            start = time.monotonic()
            self.assertEqual(live_agent.handle_transcript("Hey Glasses, connect TonyPi"), "Connected to TonyPi.")
            self.assertEqual(live_agent.handle_transcript("Hey Glasses, robot status"), "TonyPi is connected.")
            self.assertLess(time.monotonic() - start, 0.5)
            release.set()
            live_agent.feedback_queue.join()


class GeminiTests(unittest.TestCase):
    def test_one_request_contains_command_image_and_route_tool(self):
        response = io.BytesIO(json.dumps({"steps": [{
            "type": "function_call", "name": "route_robot_request",
            "arguments": {"target": "tonypi", "intent": "action", "action": "wave", "answer": ""},
        }]}).encode())
        with patch.object(module, "urlopen") as open_url:
            open_url.return_value.__enter__.return_value = response
            result = module.GeminiRouter("test-key", "test-model").route(
                "wave", [TonyPiSkill("192.168.1.9", dry_run=True)],
                connected=None, frame=b"jpeg frame",
            )
            payload = json.loads(open_url.call_args.args[0].data)
        self.assertEqual(result["action"], "wave")
        self.assertEqual(len(payload["input"]), 2)
        self.assertEqual(payload["input"][1]["type"], "image")
        self.assertEqual(payload["tools"][0]["name"], "route_robot_request")


if __name__ == "__main__":
    unittest.main()
