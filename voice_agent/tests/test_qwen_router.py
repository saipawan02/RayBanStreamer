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
        self.assertEqual(final_payload["tool_choice"], "required")

    def test_follow_up_can_answer_after_required_tool_result(self):
        history = [
            {"type": "user_input", "content": [{"type": "text", "text": "TonyPi status"}]},
            {"type": "function_call", "id": "call-1", "name": "tonypi_call_tool",
             "arguments": {"tool_name": "balance_status", "arguments": {}}},
            {"type": "function_result", "call_id": "call-1", "name": "tonypi_call_tool",
             "result": [{"type": "text", "text": "TonyPi is balancing."}]},
        ]
        response = {"content": "TonyPi is balancing."}
        with patch.object(self.router, "_complete", return_value=response) as complete:
            result = self.router.route("TonyPi status", self.skills, connected=None,
                                       frame=None, history=history, glasses_available=False)
        self.assertEqual(result, {"answer": "TonyPi is balancing."})
        self.assertNotIn("tool_choice", complete.call_args.args[0])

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

    def test_conversation_does_not_wait_for_photo(self):
        with patch.object(self.router, "_complete", return_value={
            "content": '{"scope":"conversation","answer":"Hello"}'
        }), patch.object(self.router, "_model_image", side_effect=lambda image: image):
            result = self.router.route("hi", self.skills, connected=None, frame=None,
                                       frame_wait=lambda: self.fail("photo was requested"))
        self.assertEqual(result, {"answer": "Hello"})

    def test_visual_request_waits_for_photo_after_scope(self):
        photo = b"\xff\xd8photo\xff\xd9"
        with patch.object(self.router, "_complete", side_effect=[
            {"content": '{"scope":"glasses_view"}'},
            {"content": "I see a robot."},
        ]) as complete, patch.object(self.router, "_model_image", side_effect=lambda image: image):
            result = self.router.route("what do you see", self.skills, connected=None,
                                       frame=None, frame_wait=lambda: photo)
        self.assertEqual(result, {"answer": "I see a robot."})
        self.assertIn("image_url", str(complete.call_args_list[1].args[0]))
