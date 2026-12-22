import unittest
from types import SimpleNamespace
from unittest.mock import patch

from agent import QwenRouter


def skill(name, tool_name):
    return SimpleNamespace(
        identifier=name,
        description=f"{name} device",
        target_aliases=(name,),
        instructions=f"Instructions for {name}",
        tool_schemas=[{
            "type": "function", "name": tool_name, "description": tool_name,
            "parameters": {"type": "object", "properties": {}},
        }],
        stream_resources=(),
    )


class QwenLazyRoutingTests(unittest.TestCase):
    def setUp(self):
        self.router = QwenRouter("http://localhost:8010/v1/chat/completions", "qwen-test")
        self.skills = [skill("tonypi", "tonypi_call_tool"), skill("rospug", "rospug_call_tool")]

    def test_conversation_skips_full_skill_catalog_and_tools(self):
        with patch.object(self.router, "_complete", side_effect=[
            {"content": '{"scope":"conversation","answer":"Hello!"}'},
        ]) as complete:
            result = self.router.route("hi", self.skills, connected=None, frame=None,
                                      glasses_available=False)
        self.assertEqual(result, {"answer": "Hello!"})
        self.assertEqual(complete.call_count, 1)
        scope_payload = complete.call_args.args[0]
        self.assertEqual(scope_payload["max_tokens"], 128)

    def test_skill_request_loads_only_selected_skill(self):
        with patch.object(self.router, "_complete", side_effect=[
            {"content": '{"scope":"skill","skill":"tonypi"}'},
            {"tool_calls": [{
                "id": "call-1", "function": {
                    "name": "tonypi_call_tool", "arguments": "{}",
                },
            }]},
        ]) as complete:
            result = self.router.route("TonyPi status", self.skills, connected=None,
                                      frame=None, glasses_available=False)
        self.assertEqual(result["name"], "tonypi_call_tool")
        final_payload = complete.call_args_list[1].args[0]
        self.assertEqual([tool["function"]["name"] for tool in final_payload["tools"]],
                         ["tonypi_call_tool"])
        self.assertIn("Instructions for tonypi", final_payload["messages"][0]["content"])
        self.assertNotIn("Instructions for rospug", final_payload["messages"][0]["content"])
        self.assertEqual(final_payload["max_tokens"], 512)

    def test_invalid_scope_uses_full_router(self):
        with patch.object(self.router, "_complete", side_effect=[
            {"content": '{"scope":"tony pie"}'},
            {"content": "Thanks for correcting me. That's TonyPi."},
        ]) as complete:
            result = self.router.route("this is a tony pie", self.skills,
                                       connected=None, frame=None, glasses_available=False)
        self.assertEqual(result, {"answer": "Thanks for correcting me. That's TonyPi."})
        final_payload = complete.call_args_list[1].args[0]
        self.assertEqual(len(final_payload["tools"]), 2)
