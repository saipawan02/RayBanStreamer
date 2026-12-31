"""Reachy Mini skill registration and safe MCP dispatch."""

import io
import json
import unittest
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from agent import VoiceAgent
from skills.registry import load_skills
from skills.reachy_mini.skill import ReachyMiniSkill
from workflow import ToolFailure


class ReachyMiniSkillTest(unittest.TestCase):
    def setUp(self):
        self.skill = ReachyMiniSkill("http://192.0.2.2:8091", dry_run=True)

    def test_status_ignores_invented_qwen_wrapper_arguments(self):
        agent = VoiceAgent(Mock(), self.skill, feedback=False)
        decision = {"name": "reachy_mini_status", "arguments": {
            "tool_name": "get_status", "arguments": "{}",
        }}
        with patch.object(self.skill.tools, "status", return_value='{"robot":{"awake":true}}') \
                as status:
            result, frame = agent._apply_decision(
                decision, None, "is reachy awake", Event(), from_glasses=False,
            )
        self.assertIn('"awake":true', result)
        self.assertIsNone(frame)
        status.assert_called_once()

    def test_registers_and_reads_live_guide_and_status(self):
        [skill] = load_skills({
            "VOICE_AGENT_SKILLS": "reachy_mini",
            "REACHY_MINI_URL": "http://192.0.2.2:8091",
        }, dry_run=True)
        self.assertEqual(skill.identifier, "reachy-mini")
        with patch("skills.reachy_mini.tools.urlopen") as read:
            read.return_value.__enter__.side_effect = [
                io.BytesIO(b"# Live Reachy guide"),
                io.BytesIO(b'{"robot":{"linked":false},"ready":false}'),
            ]
            self.assertIn("Live Reachy guide", skill.instructions)
            self.assertFalse(json.loads(skill.execute("reachy_mini_status", {}))["ready"])
        self.assertEqual(read.call_args_list[0].args[0].full_url,
                         "http://192.0.2.2:8091/skill.md")
        self.assertEqual(read.call_args_list[1].args[0].full_url,
                         "http://192.0.2.2:8091/status")

    def test_reachy_is_a_visual_target(self):
        self.assertTrue(self.skill.visually_identifiable)
        self.assertIn("black circular eyes", self.skill.visual_description)

    def test_current_status_connected_field_is_recognized(self):
        payload = '{"ready":false,"robot":{"connected":true,"awake":false}}'
        with patch.object(self.skill.tools, "_read", return_value=payload):
            state = self.skill.tools.status_data(Event())
        self.assertFalse(state["robot"]["awake"])
        self.assertTrue(self.skill.connected)

    def test_live_schema_rejects_invalid_volume_before_dispatch(self):
        discovered = [{"name": "set_volume", "description": "Set volume", "input_schema": {
            "type": "object", "properties": {"volume": {"type": "integer", "minimum": 0,
                                                       "maximum": 100}},
            "required": ["volume"],
        }}]
        with patch.object(self.skill.tools, "_list_tools", new_callable=AsyncMock,
                          return_value=discovered):
            self.assertIn("set_volume", self.skill.execute("reachy_mini_list_tools", {}))
        with patch.object(self.skill.tools, "_call", new_callable=AsyncMock) as call:
            invalid = self.skill.execute("reachy_mini_call_tool", {
                "tool_name": "set_volume", "arguments": {"volume": 101},
            })
            valid = self.skill.execute("reachy_mini_call_tool", {
                "tool_name": "set_volume", "arguments": {"volume": 42},
            })
        self.assertIsInstance(invalid, ToolFailure)
        self.assertIn("Dry run", valid)
        call.assert_not_called()

    def test_mutation_checks_status_before_and_after_mcp(self):
        skill = ReachyMiniSkill("http://192.0.2.2:8091")
        skill.tools._schemas["set_speaker"] = {
            "type": "object", "properties": {"enabled": {"type": "boolean"}},
            "required": ["enabled"],
        }
        before = {"robot": {"linked": True}, "speaker": {"enabled": False}}
        after = {"robot": {"linked": True}, "speaker": {"enabled": True}}
        result = SimpleNamespace(isError=False, structuredContent={"ok": True}, content=[])
        with patch.object(skill.tools, "status_data", side_effect=[before, after]) as status, \
             patch.object(skill.tools, "_call", new_callable=AsyncMock,
                          return_value=result) as call:
            output = skill.execute("reachy_mini_call_tool", {
                "tool_name": "set_speaker", "arguments": {"enabled": True},
            })
        self.assertIn('"enabled": true', output.lower())
        self.assertEqual(status.call_count, 2)
        call.assert_awaited_once_with("set_speaker", {"enabled": True})

    def test_queued_action_waits_for_new_result(self):
        tools = self.skill.tools
        previous = {"robot": {"busy": None, "result": {"ok": True, "action": "old"}}}
        busy = {"robot": {"busy": "wake_up", "result": previous["robot"]["result"]}}
        done = {"robot": {"busy": None, "result": {"ok": True, "action": "wake_up"}}}
        cancel = Mock(spec=Event)
        cancel.wait.return_value = False
        with patch.object(tools, "status_data", side_effect=[busy, done]):
            output = tools._wait_for_action("wake_up", previous, cancel)
        self.assertIn('"action": "wake_up"', output)
        self.assertEqual(cancel.wait.call_count, 2)


if __name__ == "__main__":
    unittest.main()
