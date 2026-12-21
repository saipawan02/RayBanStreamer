"""Tests for projector skill routing and process lifecycle."""

import unittest
from unittest.mock import MagicMock, patch

import agent as agent_module
from skills.cast_projector.skill import CastProjectorSkill
from skills.cast_projector.tools import CastProjectorTools
from skills.tonypi.skill import TonyPiSkill


class ProjectorTests(unittest.TestCase):
    def setUp(self):
        self.sessions = patch.object(
            agent_module, "get_json", return_value={"sessions": ["session-one"]}
        )
        self.sessions.start()
        self.projector = CastProjectorSkill()
        self.router = MagicMock()
        self.agent = agent_module.VoiceAgent(
            self.router, [TonyPiSkill("192.168.1.9", dry_run=True), self.projector], feedback=False
        )

    def tearDown(self):
        self.sessions.stop()

    def select_tool(self, name, arguments):
        self.router.route.side_effect = [
            {"name": name, "arguments": arguments, "id": "cast-test", "history": []}, None,
        ]

    def test_projector_phrase_selects_projector_skill(self):
        self.select_tool("start_cast_projector", {"source": "sample"})
        with patch.object(self.projector.tools, "start_cast_projector", return_value="started"):
            self.assertEqual(
                self.agent.handle_transcript("Hey Glasses, project sample"), "started"
            )
        self.assertIs(self.agent.skill, self.projector)

    def test_unspecified_source_uses_default_image(self):
        self.assertEqual(self.projector.tool_schemas[0]["parameters"]["required"], [])
        with patch.object(self.projector.tools, "start_cast_projector", return_value="started") as cast:
            self.assertEqual(self.projector.execute("start_cast_projector", {}), "started")
            cast.assert_called_once_with("sample")
        self.assertIn("would cast default image", CastProjectorTools(dry_run=True).start_cast_projector())

    def test_gemini_selects_projector_stop(self):
        self.select_tool("stop_cast_projector", {})
        self.projector.tools.process = MagicMock()
        self.projector.tools.process.poll.return_value = None
        with patch.object(self.projector.tools, "stop_cast_projector", return_value="stopped"):
            self.assertEqual(
                self.agent.handle_transcript("Hey Glasses, stop projector"), "stopped"
            )

    def test_robot_connect_after_projector_selection(self):
        self.select_tool("tonypi_call_tool", {"tool_name": "balance_status", "arguments": {}})
        self.agent.skill = self.projector
        with patch.object(self.projector.tools, "cast_projector_status", return_value="inactive"):
            self.assertEqual(self.agent.handle_transcript("Hey Glasses, connect Tony Pie"),
                             "TonyPi is balancing (dry run).")

    def test_composite_cast_command_goes_through_graph(self):
        robot = TonyPiSkill("192.0.2.30", dry_run=True)
        projector = CastProjectorSkill(dry_run=True)
        router = MagicMock()
        router.route.side_effect = [
            {"name": "start_cast_projector", "arguments": {"source": "TonyPi camera"},
             "id": "cast-1", "history": []},
            {"name": "tonypi_call_tool", "arguments": {"tool_name": "balanced_move", "arguments": {"direction": "turn_left"}},
             "id": "turn-1", "history": []},
            {"answer": "Simulated cast and turn complete."},
        ]
        agent = agent_module.VoiceAgent(router, [robot, projector], feedback=False)
        robot.start()
        with patch("skills.cast_projector.tools.subprocess.Popen") as launched, \
             patch.object(robot.tools, "call", wraps=robot.tools.call) as motion:
            reply = agent.handle_transcript("Hey Glasses, cast TonyPi camera and turn TonyPi left")
        self.assertEqual(reply, "Simulated cast and turn complete.")
        self.assertEqual([call.args[0] for call in motion.call_args_list], ["balanced_move"])
        launched.assert_not_called()
        history = router.route.call_args_list[1].kwargs["history"]
        self.assertIn("http://192.0.2.30:8081/stream", history[-1]["result"][0]["text"])

    def test_glasses_stream_casts_browser_player(self):
        self.select_tool("start_cast_projector", {"source": "glasses stream"})
        with patch.object(self.projector.tools, "start_cast_projector", return_value="started") as cast:
            self.assertEqual(self.agent.handle_transcript("Hey Glasses, show my glasses feed"), "started")
            cast.assert_called_once_with("http://localhost:8090")

    def test_model_selected_control_room_url_is_accepted(self):
        self.select_tool("start_cast_projector", {"source": "http://localhost:8090"})
        with patch.object(self.projector.tools, "start_cast_projector", return_value="started") as cast:
            self.assertEqual(self.agent.handle_transcript("Hey Glasses, cast control room"), "started")
            cast.assert_called_once_with("http://localhost:8090")

    def test_stream_phrasing_resolves_from_provider_configuration(self):
        robot = TonyPiSkill("192.168.1.77", dry_run=True)
        self.projector.bind_skills([robot, self.projector])
        for source in ("tonypi", "tony pie", "tony pi camera", "TonyPi camera"):
            with self.subTest(source=source):
                self.assertEqual(self.projector.resolve_stream(source), "http://192.168.1.77:8081/stream")

    def test_agent_resolves_gemini_selected_named_stream(self):
        self.select_tool("start_cast_projector", {"source": "TonyPi camera"})
        with patch.object(self.projector.tools, "start_cast_projector", return_value="started") as cast:
            self.assertEqual(self.agent.handle_transcript(
                "Hey Glasses, cast the stream from TonyPi"), "started")
            cast.assert_called_once_with("http://192.168.1.9:8081/stream")

    def test_both_configured_feeds_resolve_and_cast(self):
        projector = CastProjectorSkill(
            tonypi_feed_url="http://192.168.1.7:8081/stream",
            rospug_feed_url="http://192.168.1.6:8001",
        )
        self.assertEqual(projector.resolve_stream("TonyPi camera"),
                         "http://192.168.1.7:8081/stream")
        self.assertEqual(projector.resolve_stream("RoSPug processed feed"),
                         "http://192.168.1.6:8001")
        self.assertEqual(projector.resolve_stream("robot dog feed"),
                         "http://192.168.1.6:8001")
        with patch.object(projector.tools, "start_cast_projector", return_value="started") as cast:
            self.assertEqual(projector.execute("start_cast_projector", {
                "source": "RoSPug processed feed",
            }), "started")
            cast.assert_called_once_with("http://192.168.1.6:8001")

    def test_tonypi_published_feed_overrides_fallback(self):
        projector = CastProjectorSkill()
        robot = TonyPiSkill("192.168.1.77", dry_run=True)
        projector.bind_skills([robot, projector])
        self.assertEqual(projector.resolve_stream("TonyPi camera"),
                         "http://192.168.1.77:8081/stream")

    def test_new_provider_can_publish_stream_without_projector_changes(self):
        provider = MagicMock()
        provider.stream_resources = [{"name": "Bench camera", "aliases": ("bench camera",),
                                      "url": "http://192.168.1.80/live"}]
        self.projector.bind_skills([provider, self.projector])
        self.assertEqual(self.projector.resolve_stream("the stream from bench camera"),
                         "http://192.168.1.80/live")

    def test_new_cast_stops_previous_cast_before_starting(self):
        tools = CastProjectorTools(dry_run=True)
        previous = MagicMock()
        previous.poll.return_value = None
        tools.process = previous
        tools.source = "previous page"
        reply = tools.start_cast_projector("sample")
        previous.stdin.write.assert_called_once_with("\n")
        previous.wait.assert_called_once_with(timeout=8)
        self.assertIsNone(tools.process)
        self.assertEqual(tools.source, "")
        self.assertIn("would cast default image", reply)

    def test_invalid_replacement_keeps_previous_cast(self):
        tools = CastProjectorTools(dry_run=True)
        previous = MagicMock()
        previous.poll.return_value = None
        tools.process = previous
        self.assertIn("not found", tools.start_cast_projector("missing-source.pdf"))
        previous.stdin.write.assert_not_called()
        self.assertIs(tools.process, previous)


if __name__ == "__main__":
    unittest.main()
