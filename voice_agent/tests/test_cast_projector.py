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
        self.projector = CastProjectorSkill()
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


if __name__ == "__main__":
    unittest.main()
