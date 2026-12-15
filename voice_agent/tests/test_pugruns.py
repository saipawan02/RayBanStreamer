"""Read-only PugRuns skill and archived snapshot handling."""

import base64
import io
import json
import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from agent import VoiceAgent
from skills.pugruns.skill import PugRunsSkill
from skills.pugruns.tools import PugRunsTools
from skills.registry import load_skills
from workflow import ToolFailure, ToolImageResult


class PugRunsTests(unittest.TestCase):
    def setUp(self):
        self.skill = PugRunsSkill("http://192.0.2.6:8010")

    def test_loads_separately_from_robot_control(self):
        skills = load_skills({"VOICE_AGENT_SKILLS": "pugruns,rospug",
                              "PUGRUNS_URL": "http://192.0.2.6:8010"}, dry_run=True)
        self.assertEqual({skill.identifier for skill in skills}, {"pugruns", "rospug"})
        self.assertFalse(any(tool["name"].startswith("rospug_")
                             for tool in self.skill.tool_schemas))

    def test_reads_remote_skill_and_health(self):
        with patch("skills.pugruns.tools.urlopen") as request:
            request.return_value.__enter__.side_effect = [
                io.BytesIO(b"# Run reports"), io.BytesIO(b'{"ok":true,"runs":2}')]
            self.assertIn("Run reports", self.skill.instructions)
            self.assertIn('"runs":2', self.skill.execute("pugruns_health", {}))
        self.assertEqual(request.call_args_list[0].args[0].full_url,
                         "http://192.0.2.6:8010/skill.md")

    def test_auto_discovers_and_validates_arguments(self):
        tools = PugRunsTools("http://192.0.2.6:8010", dry_run=True)
        discovered = [{"name": "get_run", "description": "Run", "input_schema": {
            "type": "object", "properties": {"run_id": {"type": "string"}},
            "required": ["run_id"],
        }}]
        with patch.object(tools, "_list_tools", return_value=discovered) as listing:
            invalid = tools.call_tool("get_run", {}, Event())
            valid = tools.call_tool("get_run", {"run_id": "run-1"}, Event())
        self.assertIsInstance(invalid, ToolFailure)
        self.assertIn("Dry run", valid)
        listing.assert_called_once()
        self.assertIsInstance(tools.call_tool("go_to", {"place": "dock"}, Event()),
                              ToolFailure)

    def test_report_result_unwraps_mcp_result_string(self):
        result = SimpleNamespace(isError=False, structuredContent={"result": '{"runs":2}'},
                                 content=[])
        self.skill.tools._schemas["last_run"] = {"type": "object", "properties": {}}
        with patch.object(self.skill.tools, "_call", return_value=result):
            answer = self.skill.execute("pugruns_call_tool", {
                "tool_name": "last_run", "arguments": {},
            })
        self.assertEqual(json.loads(answer), {"runs": 2})

    def test_snapshot_is_archived_image_without_changing_live_viewpoint(self):
        image = SimpleNamespace(type="image", mimeType="image/jpeg",
                                data=base64.b64encode(b"jpeg").decode())
        caption = SimpleNamespace(type="text", text='{"caption":"empty room"}')
        result = SimpleNamespace(isError=False, structuredContent=None,
                                 content=[image, caption])
        self.skill.tools._schemas["get_snapshot"] = {"type": "object", "properties": {}}
        with patch.object(self.skill.tools, "_call", return_value=result):
            snapshot = self.skill.execute("pugruns_call_tool", {
                "tool_name": "get_snapshot", "arguments": {},
            })
        self.assertIsInstance(snapshot, ToolImageResult)
        self.assertIn("Archived", snapshot.text)
        agent = VoiceAgent(object(), [self.skill], feedback=False)
        with patch.object(self.skill, "execute_step", return_value=snapshot):
            agent._execute(self.skill, "pugruns_call_tool", {}, Event())
        self.assertIsNone(agent.recent_view)


if __name__ == "__main__":
    unittest.main()
