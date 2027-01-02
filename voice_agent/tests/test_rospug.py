"""RoSPug skill contract and safe MCP dispatch."""

import io
import json
import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from agent import VoiceAgent, visual_skill
from skills.registry import load_skills
from skills.rospug.skill import RoSPugSkill
from skills.tonypi.skill import TonyPiSkill
from workflow import ToolFailure


class RoSPugSkillTest(unittest.TestCase):
    def setUp(self):
        self.skill = RoSPugSkill("http://192.0.2.5:8765", dry_run=True)

    def test_loads_from_registry(self):
        [skill] = load_skills({
            "VOICE_AGENT_SKILLS": "rospug", "ROSPUG_URL": "http://192.0.2.5:8765",
        }, dry_run=True)
        self.assertEqual(skill.identifier, "rospug")
        self.assertEqual(skill.tools.base_url, "http://192.0.2.5:8765")

    def test_visual_identification_retains_target_without_status_probe(self):
        tonypi = TonyPiSkill("192.0.2.9", dry_run=True)
        agent = VoiceAgent(SimpleNamespace(identify=lambda *_: "rospug"),
                           [tonypi, self.skill], feedback=False)
        identified = {"name": None}
        with patch.object(self.skill.tools, "status", return_value="RoSPug is online") as status:
            answer, frame = agent._apply_decision(
                {"name": "identify_device", "arguments": {}}, b"jpeg frame", "what robot is this", Event(), from_glasses=False,
                identified_target=identified,
            )
        self.assertEqual((answer, frame), ("This robot is rospug.", None))
        self.assertEqual(identified["name"], "rospug")
        self.assertFalse(self.skill.connected)
        self.assertIsNone(agent._connected_device())
        self.assertIsNone(agent.active_visual_device)
        status.assert_not_called()
        self.assertTrue(visual_skill(self.skill))

    def test_health_and_remote_instructions_use_documented_paths(self):
        with patch("skills.rospug.tools.urlopen") as request:
            request.return_value.__enter__.side_effect = [
                io.BytesIO(b'{"ok":true}'), io.BytesIO(b"# RoSPug\nUse tools"),
                io.BytesIO(b"# RoSPug\nUse tools"),
                io.BytesIO(b"# RoSPug\nUse tools"),
            ]
            self.assertIn('"ok":true', self.skill.tools.health())
            self.assertIn("Use tools", self.skill.execute("rospug_read_skill", {}))
            self.assertIn("Use tools", self.skill.execute("rospug_capabilities", {}))
            self.assertIn("Use tools", self.skill.execute("rospug_help", {"question": "what can it do?"}))
        self.assertEqual(request.call_args_list[0].args[0], "http://192.0.2.5:8765/health")
        self.assertEqual(request.call_args_list[1].args[0], "http://192.0.2.5:8765/skill.md")

    def test_prompt_uses_remote_instructions(self):
        with patch.object(self.skill.tools, "read_skill", return_value="Live RoSPug instructions") as read:
            self.assertIn("Live RoSPug instructions", self.skill.instructions)
            self.assertIn("Live RoSPug instructions", self.skill.instructions)
        read.assert_called_once()

    def test_token_applies_to_http_reads_and_mcp(self):
        from skills.rospug.tools import RoSPugTools

        tools = RoSPugTools("http://192.0.2.5:8765", token="test-token")
        with patch("skills.rospug.tools.urlopen") as request:
            request.return_value.__enter__.return_value = io.BytesIO(b"# RoSPug")
            self.assertEqual(tools.read_skill(), "# RoSPug")
        self.assertEqual(request.call_args.args[0].get_header("Authorization"),
                         "Bearer test-token")
        self.assertEqual(tools._headers()["Authorization"], "Bearer test-token")

    def test_status_response_retains_posture_after_large_navigation_state(self):
        from types import SimpleNamespace
        from skills.rospug.tools import RoSPugTools

        body = {"navigation": "x" * 2500, "posture": {"posture": "lying_down"}}
        result = SimpleNamespace(isError=False, structuredContent=body, content=[])
        output = RoSPugTools._result("robot_status", result)
        self.assertEqual(json.loads(output)["posture"]["posture"], "lying_down")

    def test_discovers_schema_and_rejects_invalid_action_before_dispatch(self):
        discovered = [{"name": "move", "description": "Move one step", "input_schema": {
            "type": "object", "properties": {"direction": {
                "type": "string", "enum": ["forward", "backward"],
            }}, "required": ["direction"], "additionalProperties": False,
        }}]
        with patch.object(self.skill.tools, "_list_tools", return_value=discovered):
            names = json.loads(self.skill.execute("rospug_list_tools", {}))
        self.assertEqual(names[0]["name"], "move")
        invalid = self.skill.execute("rospug_call_tool", {
            "tool_name": "move", "arguments": {"direction": "sideways"},
        })
        self.assertIsInstance(invalid, ToolFailure)
        with patch.object(self.skill.tools, "_call") as call:
            valid = self.skill.execute_step("rospug_call_tool", {
                "tool_name": "move", "arguments": {"direction": "forward"},
            }, Event())
            self.assertIn("Dry run", valid)
            call.assert_not_called()

    def test_requires_discovery_and_honours_cancellation(self):
        command = {"tool_name": "move", "arguments": {}}
        with patch.object(self.skill.tools, "list_tools", return_value=ToolFailure("offline")) as discover:
            self.assertEqual(self.skill.execute("rospug_call_tool", command), "offline")
        discover.assert_called_once()
        cancelled = Event()
        cancelled.set()
        self.assertEqual(self.skill.execute_step("rospug_call_tool", command, cancelled),
                         "Workflow stopped.")

    def test_call_auto_discovers_schema_before_dispatch(self):
        self.skill.tools._schemas.clear()
        with patch.object(self.skill.tools, "_list_tools", return_value=[{
            "name": "list_places", "description": "List places", "input_schema": {
                "type": "object", "properties": {},
            },
        }]) as discover:
            result = self.skill.execute("rospug_call_tool", {
                "tool_name": "list_places", "arguments": {},
            })
        self.assertIn("Dry run", result)
        discover.assert_called_once()

    def test_live_mcp_response_must_confirm_success(self):
        from types import SimpleNamespace

        self.skill.tools.dry_run = False
        self.skill.tools._schemas["move"] = {"type": "object", "properties": {}}
        accepted = SimpleNamespace(isError=False, structuredContent={"ok": True}, content=[])
        rejected = SimpleNamespace(isError=False, structuredContent={"ok": False}, content=[])
        with patch.object(self.skill.tools, "status", return_value="RoSPug healthy") as status, \
             patch.object(self.skill.tools, "_call", side_effect=[accepted, rejected]) as call:
            self.assertIn('{"ok": true}', self.skill.tools.call_tool("move", {}, Event()))
            self.assertIsInstance(self.skill.tools.call_tool("move", {}, Event()), ToolFailure)
        self.assertEqual(call.call_count, 2)
        self.assertEqual(status.call_count, 3)

    def test_rospug_status_dispatches_to_rospug_even_when_tonypi_is_present(self):
        tonypi = TonyPiSkill("192.0.2.9", dry_run=True)
        agent = VoiceAgent(object(), [tonypi, self.skill], feedback=False)
        self.assertNotIn("robot_status", agent.tools)
        self.assertNotIn("balance_status", agent.tools)
        self.assertNotIn("rospug_status", agent.tools)
        with patch.object(self.skill.tools, "status", return_value="RoSPug is docked") as status, \
                patch.object(tonypi.tools, "call") as wrong_robot:
            result, frame = agent._apply_decision(
                {"name": "rospug_call_tool", "arguments": {"tool_name": "robot_status", "arguments": {}}}, None,
                "is rospug connected", Event(), from_glasses=False,
            )
        self.assertEqual((result, frame), ("RoSPug is docked", None))
        status.assert_called_once()
        wrong_robot.assert_not_called()


if __name__ == "__main__":
    unittest.main()
