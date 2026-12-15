"""Qwen chat completion translation for the shared skill workflow."""

import io
import json
import unittest
from unittest.mock import patch

from agent import QwenRouter


class QwenRouterTests(unittest.TestCase):
    def test_previous_completed_turns_precede_current_command(self):
        router = QwenRouter("http://localhost:8080/v1/chat/completions", "qwen-test")
        response = {"choices": [{"message": {"content": "Follow-up answer."}}]}
        with patch("agent.urlopen") as open_url:
            open_url.return_value.__enter__.return_value = io.BytesIO(json.dumps(response).encode())
            router.route("tell me more", [], connected=None, frame=None,
                         recent_turns=(("last run", "It was busy."),))
            payload = json.loads(open_url.call_args.args[0].data)
        self.assertEqual([item["role"] for item in payload["messages"]],
                         ["system", "user", "assistant", "user"])
        self.assertEqual(payload["messages"][2]["content"], "It was busy.")

    def test_tool_call_and_result_continue_in_chat_format(self):
        skill = type("Skill", (), {
            "identifier": "timer", "instructions": "Read the timer.",
            "tool_schemas": [{"type": "function", "name": "read_timer",
                              "description": "Read the timer", "parameters": {
                                  "type": "object", "properties": {}}}],
        })()
        router = QwenRouter("http://localhost:8080/v1/chat/completions", "qwen-test")
        responses = [
            {"choices": [{"message": {"tool_calls": [{"id": "call-1", "type": "function",
                "function": {"name": "read_timer", "arguments": "{}"}}]}}]},
            {"choices": [{"message": {"content": "Five minutes remain."}}]},
        ]
        with patch("agent.urlopen") as open_url:
            open_url.return_value.__enter__.side_effect = [
                io.BytesIO(json.dumps(response).encode()) for response in responses]
            first = router.route("time?", [skill], connected=None, frame=None, history=[])
            history = [*first["history"], {"type": "function_result", "name": "read_timer",
                "call_id": "call-1", "result": [{"type": "text", "text": "Five minutes"}]}]
            second = router.route("time?", [skill], connected=None, frame=None, history=history)
            payload = json.loads(open_url.call_args.args[0].data)
        self.assertEqual(first["name"], "read_timer")
        self.assertEqual(second["answer"], "Five minutes remain.")
        self.assertEqual(payload["messages"][-2]["tool_calls"][0]["id"], "call-1")
        self.assertEqual(payload["messages"][-1]["content"], "Five minutes")
        self.assertFalse(payload["stream"])


if __name__ == "__main__":
    unittest.main()
