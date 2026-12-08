"""Tests for projector skill routing and process lifecycle."""

import unittest
from unittest.mock import MagicMock, patch

import agent as agent_module
from skills.cast_projector.skill import CastProjectorSkill
from skills.tonypi.skill import TonyPiSkill


class Router:
    def choose(self, command, skill):
        return None


class ProjectorTests(unittest.TestCase):
    def setUp(self):
        self.sessions = patch.object(
            agent_module, "get_json", return_value={"sessions": ["session-one"]}
        )
        self.sessions.start()
        self.projector = CastProjectorSkill(tonypi_host="192.168.1.9")
        self.agent = agent_module.VoiceAgent(
            Router(), [TonyPiSkill("192.168.1.9", dry_run=True), self.projector], feedback=False
        )

    def tearDown(self):
        self.sessions.stop()

    def test_projector_phrase_selects_projector_skill(self):
        with patch.object(self.projector.tools, "start_cast_projector", return_value="started"):
            self.assertEqual(
                self.agent.handle_transcript("Hey Glasses, project sample"), "started"
            )
        self.assertIs(self.agent.skill, self.projector)

    def test_stop_is_local_and_does_not_need_gemini(self):
        self.projector.tools.process = MagicMock()
        self.projector.tools.process.poll.return_value = None
        with patch.object(self.projector.tools, "stop_cast_projector", return_value="stopped"):
            self.assertEqual(
                self.agent.handle_transcript("Hey Glasses, stop projector"), "stopped"
            )

    def test_robot_connect_after_projector_selection(self):
        self.agent.skill = self.projector
        with patch.object(self.projector.tools, "cast_projector_status", return_value="inactive"):
            self.assertEqual(self.agent.handle_transcript("Hey Glasses, connect Tony Pie"),
                             "Connected to TonyPi.")

    def test_tonypi_live_stream_shortcut_uses_camera_feed(self):
        choice = self.projector.local_choice("cast tonypi stream")
        self.assertEqual(choice, (
            "start_cast_projector", {"source": "http://192.168.1.9:8081/stream"}
        ))

    def test_composite_cast_command_goes_through_graph(self):
        robot = TonyPiSkill("192.0.2.30", dry_run=True)
        projector = CastProjectorSkill(dry_run=True)
        router = MagicMock()
        router.route.side_effect = [
            {"name": "start_cast_projector", "arguments": {"source": "TonyPi camera"},
             "id": "cast-1", "history": []},
            {"name": "robot_action", "arguments": {"action": "turn_left"},
             "id": "turn-1", "history": []},
            {"answer": "Simulated cast and turn complete."},
        ]
        agent = agent_module.VoiceAgent(router, [robot, projector], feedback=False)
        agent.handle_transcript("Hey Glasses, connect Tony Pie")
        robot.tools.pulse_seconds = 0
        with patch("skills.cast_projector.tools.subprocess.Popen") as launched, \
             patch.object(robot.tools, "_send_action") as motion:
            reply = agent.handle_transcript("Hey Glasses, cast TonyPi camera and turn TonyPi left")
        self.assertEqual(reply, "Simulated cast and turn complete.")
        self.assertEqual([call.args[0] for call in motion.call_args_list], ["turn_left", "stand"])
        launched.assert_not_called()
        history = router.route.call_args_list[1].kwargs["history"]
        self.assertIn("http://192.0.2.30:8081/stream", history[-1]["result"][0]["text"])

    def test_start_and_stop_aliases_route_without_gemini(self):
        for phrase in ("start the projector", "start casting", "cast something"):
            self.assertEqual(self.projector.local_choice(phrase),
                             ("start_cast_projector", {"source": "sample"}))
        for phrase in ("stop the projector", "stop casting"):
            self.assertEqual(self.projector.local_choice(phrase), ("stop_cast_projector", {}))

    def test_glasses_stream_casts_browser_player(self):
        for phrase in ("cast glasses stream", "cast camera stream", "cast dashboard"):
            self.assertEqual(self.projector.local_choice(phrase),
                             ("start_cast_projector", {"source": "http://localhost:8090"}))

    def test_stream_phrasing_resolves_from_provider_configuration(self):
        robot = TonyPiSkill("192.168.1.77", dry_run=True)
        self.projector.bind_skills([robot, self.projector])
        for phrase in ("cast the stream from tonypi", "show the stream from tony pie",
                       "cast tony pi s camera", "project tonypi video"):
            with self.subTest(phrase=phrase):
                self.assertEqual(self.projector.local_choice(phrase), (
                    "start_cast_projector", {"source": "http://192.168.1.77:8081/stream"}
                ))

    def test_named_stream_works_through_agent_without_model_or_file_lookup(self):
        with patch.object(self.projector.tools, "start_cast_projector", return_value="started") as cast:
            self.assertEqual(self.agent.handle_transcript(
                "Hey Glasses, cast the stream from TonyPi"), "started")
            cast.assert_called_once_with("http://192.168.1.9:8081/stream")

    def test_new_provider_can_publish_stream_without_projector_changes(self):
        provider = MagicMock()
        provider.stream_resources = [{"name": "Bench camera", "aliases": ("bench camera",),
                                      "url": "http://192.168.1.80/live"}]
        self.projector.bind_skills([provider, self.projector])
        self.assertEqual(self.projector.resolve_stream("the stream from bench camera"),
                         "http://192.168.1.80/live")


if __name__ == "__main__":
    unittest.main()
